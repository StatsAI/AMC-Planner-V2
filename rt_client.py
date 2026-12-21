"""Rotten Tomatoes critic (Tomatometer) and audience (Popcornmeter) scores,
plus short likes/dislikes, for the movies on an AMC showtimes list.

Order of lookup:
1. rt_data.json, shipped with the app (scores + hand-written summaries).
2. Live: rottentomatoes.com search page -> movie page, whose
   <script id="media-scorecard-json"> holds both scores.
3. Gemini (gemini-robotics-er-2-preview via langchain_google_genai, key in
   st.secrets["openai_api_key"]) writes 1-2 short likes and dislikes in its
   own words from the newest critic and audience reviews (falling back to the
   consensus blurbs, then Wikipedia). Review text is never shown or stored.

Live lookups fail quietly (scores show as "—") if the site refuses the request.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Optional

import requests
from bs4 import BeautifulSoup

SITE = "https://www.rottentomatoes.com"
USER_AGENT = "amc-alist-planner/2.0 (personal showtime planner; python-requests)"
_HERE = Path(__file__).resolve().parent


@dataclass
class RTInfo:
    title: str
    url: Optional[str] = None
    critics: Optional[int] = None
    audience: Optional[int] = None
    likes: list[str] = field(default_factory=list)
    dislikes: list[str] = field(default_factory=list)
    summary_by: str = "built-in"   # "built-in" or "Gemini"

    @property
    def badge(self) -> str:
        """'🍅 77% · 🍿 91%' (or dashes when a score isn't out yet)."""
        c = f"{self.critics}%" if self.critics is not None else "—"
        a = f"{self.audience}%" if self.audience is not None else "—"
        return f"🍅 {c} · 🍿 {a}"


# ------------------------------------------------------------ title matching

def is_event_title(title: str) -> bool:
    """Mystery screenings and the like have no Rotten Tomatoes page."""
    t = title.lower()
    return t.startswith("amc ") or "private theatre rental" in t or "unseen" in t


def is_rerelease(title: str) -> bool:
    return bool(re.search(r"\b\d+(st|nd|rd|th) anniversary\b|re-?release", title, re.I))


def normalize(title: str) -> str:
    """'Disney's Hexed' -> 'hexed'; 'Avengers: Doomsday RealD 3D Fan Event' ->
    'avengers doomsday'; 'It's a Wonderful Life 80th Anniversary' -> 'it s a wonderful life'."""
    t = title.lower().replace("’", "'").replace("`", "'")
    t = re.sub(r"\b(reald 3d|imax|dolby|3d)\b.*\bfan event\b", "", t)
    t = re.sub(r"\bfan event\b|\bearly access\b|\(re-?release\)|\b\d+(st|nd|rd|th) anniversary\b", "", t)
    t = re.sub(r"^(disney's|disney pixar's|disney and pixar's|dr\.? seuss'?s?)\s+", "", t)
    t = t.replace("&", " and ")
    t = re.sub(r"[^a-z0-9 ]", " ", t)
    return re.sub(r"\s+", " ", t).strip()


# --------------------------------------------------------------- built-in data

def load_builtin() -> dict[str, RTInfo]:
    for p in (_HERE / "rt_data.json", _HERE / "sample_data" / "rt_data.json"):
        if p.exists():
            data = json.loads(p.read_text(encoding="utf-8"))
            return {k: RTInfo(**v) for k, v in data.get("movies", {}).items()}
    return {}


# ----------------------------------------------------------------- live lookup

def _session() -> requests.Session:
    s = requests.Session()
    s.headers.update({"User-Agent": USER_AGENT, "Accept-Language": "en-US,en;q=0.9"})
    return s


def parse_search(html: str) -> list[dict]:
    soup = BeautifulSoup(html, "html.parser")
    rows = []
    for row in soup.select("search-page-media-row"):
        a = row.select_one('a[href*="/m/"]')
        title_el = row.select_one('[slot="title"]')
        if not a:
            continue
        year = row.get("release-year") or ""
        rows.append({"title": (title_el.get_text(strip=True) if title_el else a.get_text(strip=True)),
                     "year": int(year) if year.isdigit() else 0,
                     "url": a["href"] if a["href"].startswith("http") else SITE + a["href"]})
    return rows


def pick_match(title: str, rows: list[dict], today: Optional[date] = None) -> Optional[dict]:
    """Exact normalized-title match. A re-release takes the oldest film; anything
    else takes the newest film that isn't from the future."""
    year_now = (today or date.today()).year
    want = normalize(title)
    exact = [r for r in rows if normalize(r["title"]) == want and r["year"] > 0 and r["year"] <= year_now + 1]
    if not exact:
        return None
    exact.sort(key=lambda r: r["year"], reverse=not is_rerelease(title))
    return exact[0]


def parse_movie_page(html: str) -> tuple[Optional[int], Optional[int], dict[str, str]]:
    """(critics %, audience %, consensus blurbs) from a movie page."""
    def pct(v):
        m = re.search(r"\d+", str(v or ""))
        return int(m.group()) if m else None

    critics = audience = None
    m = re.search(r'<script[^>]*id="media-scorecard-json"[^>]*>(.*?)</script>', html, re.S)
    if m:
        try:
            d = json.loads(m.group(1))
            critics = pct((d.get("criticsScore") or {}).get("scorePercent"))
            audience = pct((d.get("audienceScore") or {}).get("scorePercent"))
        except ValueError:
            pass
    soup = BeautifulSoup(html, "html.parser")
    blurbs = {}
    for key in ("critics-consensus", "audience-consensus"):
        el = soup.find(id=key)
        if el:
            blurbs[key] = re.sub(r"\s+", " ", el.get_text(" ", strip=True))[:600]
    return critics, audience, blurbs


_EMS_RE = re.compile(r'"emsID"\s*:\s*"([0-9a-f-]{36})"')


def ems_id(movie_page_html: str) -> Optional[str]:
    """Rotten Tomatoes' internal id for a movie, needed for its reviews endpoint."""
    m = _EMS_RE.search(movie_page_html)
    return m.group(1) if m else None


MAX_REVIEWS = 60          # per type (critic / audience); Rotten Tomatoes serves 20 per page
PAGE_PAUSE_SECONDS = 0.6  # be gentle: the endpoint rate-limits bursts of requests


def fetch_reviews(ems: str, kind: str, count: int = MAX_REVIEWS, session=None) -> list[dict]:
    """Up to `count` of the newest reviews, following page cursors 20 at a time.
    kind: "critic" or "audience". If a later page is refused (rate limit) or fails,
    the reviews already fetched are returned."""
    import time

    s = session or _session()
    out: list[dict] = []
    after = ""
    while len(out) < count:
        try:
            resp = s.get(f"{SITE}/napi/rtcf/v1/movies/{ems}/reviews",
                         params={"after": after, "before": "", "pageCount": 20, "topOnly": "false",
                                 "type": kind, "verified": "false"}, timeout=8)
            if not resp.ok:
                break
            data = resp.json()
        except Exception:
            break
        out.extend(data.get("reviews") or [])
        info = data.get("pageInfo") or {}
        if not info.get("hasNextPage") or not info.get("endCursor") or not data.get("reviews"):
            break
        after = info["endCursor"]
        time.sleep(PAGE_PAUSE_SECONDS)
    return out[:count]


def reviews_digest(critics: list[dict], audience: list[dict], per_review: int = 280,
                   max_chars: int = 36000) -> Optional[str]:
    """Compact text of the reviews for the LLM prompt (never shown to the user)."""
    lines = []
    if critics:
        pos = sum(1 for c in critics if (c.get("scoreSentiment") or "").upper() == "POSITIVE")
        lines.append(f"CRITIC REVIEWS ({pos} positive, {len(critics) - pos} negative, the {len(critics)} newest):")
        for c in critics:
            quote = re.sub(r"\s+", " ", c.get("reviewQuote") or "").strip()
            if quote:
                mark = "+" if (c.get("scoreSentiment") or "").upper() == "POSITIVE" else "-"
                top = " (top critic)" if c.get("isTopReview") or (c.get("critic") or {}).get("isTopCritic") else ""
                lines.append(f"{mark}{top} {quote[:per_review]}")
    if audience:
        lines.append(f"\nAUDIENCE REVIEWS ({len(audience)} newest, star rating out of 5):")
        for a in audience:
            text = re.sub(r"\s+", " ", a.get("review") or "").strip()
            if text:
                lines.append(f"[{a.get('rating') or '?'}★] {text[:per_review]}")
    digest = "\n".join(lines).strip()
    return digest[:max_chars] if digest else None


# Same model and client as the StatsAI image-search app (streamlit_image_search_db).
GEMINI_MODEL = "gemini-robotics-er-2-preview"


def _summary_prompt(title: str, blurbs: dict[str, str]) -> str:
    return (
        f"Here are reviews of the movie {title!r}:\n\n"
        + "\n".join(f"- {k}: {v}" for k, v in blurbs.items())
        + "\n\nIn your own words (never quote the text), give 1-2 things people liked and 1-2 things "
          "they disliked, each under 10 words. Count any drawback, reservation, negative review or 'but' in the text as a "
          "dislike (for example a slow pace, a heavy tone or a familiar story). Reflect what most reviewers "
          "said, not a single outlier, and use the negative reviews for the dislikes. Only if the text mentions no "
          "drawback at all, return an empty dislikes list; never invent one. Reply with JSON only: "
          '{"likes": [...], "dislikes": [...]}'
    )


def _parse_summary(text: str) -> tuple[list[str], list[str]]:
    data = json.loads(text[text.find("{"): text.rfind("}") + 1])
    return [str(x) for x in data.get("likes", [])][:2], [str(x) for x in data.get("dislikes", [])][:2]


def summarize(title: str, blurbs: dict[str, str], api_key: str) -> tuple[list[str], list[str]]:
    """Short likes/dislikes written by Gemini. Returns ([], []) without a key or on any problem."""
    if not blurbs or not api_key:
        return [], []
    try:
        from langchain_google_genai import ChatGoogleGenerativeAI

        llm = ChatGoogleGenerativeAI(model=GEMINI_MODEL, temperature=0.7, max_tokens=None, timeout=25,
                                     max_retries=2, google_api_key=api_key)
        response = llm.invoke(_summary_prompt(title, blurbs))
        text = response.content if isinstance(response.content, str) else response.content[0]["text"]
        return _parse_summary(text)
    except Exception:
        return [], []


def lookup_live(title: str, gemini_key: str = "") -> Optional[RTInfo]:
    """Search Rotten Tomatoes and read the matching movie page. None if not found or refused."""
    s = _session()
    try:
        res = s.get(f"{SITE}/search", params={"search": normalize(title)}, timeout=8)
        if not res.ok:
            return None
        match = pick_match(title, parse_search(res.text))
        if not match:
            return None
        page = s.get(match["url"], timeout=8)
        if not page.ok:
            return RTInfo(title=f"{match['title']} ({match['year']})", url=match["url"])
    except requests.RequestException:
        return None
    critics, audience, blurbs = parse_movie_page(page.text)
    likes, dislikes = summarize(match["title"], blurbs, gemini_key)
    return RTInfo(title=f"{match['title']} ({match['year']})", url=match["url"], critics=critics,
                  audience=audience, likes=likes, dislikes=dislikes,
                  summary_by="Gemini" if (likes or dislikes) else "built-in")


def refresh_with_gemini(info: RTInfo, gemini_key: str,
                        backup_text: Optional[str] = None,
                        backup_fn=None) -> Optional[RTInfo]:
    """Re-read a known movie page: fresh scores, and likes/dislikes written by Gemini.

    Gemini summarizes, in order of preference: the newest critic and audience reviews on
    Rotten Tomatoes (up to 60 each), RT's consensus blurbs, or backup_text (the movie's
    Wikipedia "Critical response" section). The review text is only sent to Gemini, never
    shown or stored. backup_fn (optional) is called only if Rotten Tomatoes gives nothing, so
    the backup is fetched lazily and Rotten Tomatoes is asked only once.
    None if nothing works (caller keeps the built-in entry)."""
    if not info.url or not gemini_key:
        return None
    critics = audience = None
    blurbs: dict[str, str] = {}
    digest = None
    s = _session()
    try:
        page = s.get(info.url, timeout=8)
        if page.ok:
            critics, audience, blurbs = parse_movie_page(page.text)
            ems = ems_id(page.text)
            if ems:
                digest = reviews_digest(fetch_reviews(ems, "critic", session=s),
                                        fetch_reviews(ems, "audience", session=s))
    except requests.RequestException:
        pass
    # Best source first: the actual reviews, then RT's consensus blurbs, then Wikipedia.
    if digest:
        source_text, source = {"rotten-tomatoes-reviews": digest}, "Gemini (from Rotten Tomatoes reviews)"
    elif blurbs:
        source_text, source = blurbs, "Gemini (from Rotten Tomatoes consensus)"
    else:
        if not backup_text and backup_fn is not None:
            backup_text = backup_fn()
        if not backup_text:
            return None
        source_text, source = {"wikipedia-critical-response": backup_text}, "Gemini (from Wikipedia reviews)"
    likes, dislikes = summarize(info.title, source_text, gemini_key)
    if not (likes or dislikes):
        return None
    return RTInfo(title=info.title, url=info.url,
                  critics=critics if critics is not None else info.critics,
                  audience=audience if audience is not None else info.audience,
                  likes=likes, dislikes=dislikes, summary_by=source)
