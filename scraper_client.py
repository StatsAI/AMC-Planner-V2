"""Reads theatres and showtimes from the public amctheatres.com website.

Used while an official AMC API key is pending. Two sources:

* Theatre search:  GET https://www.amctheatres.com/api/theatres/search?q=<ZIP>
  JSON the site's own "Find a Theatre" box uses: name, slug, market slug,
  distance (miles), lat/lon, address.
* Showtimes:       GET https://www.amctheatres.com/movie-theatres/<market>/<theatre>/showtimes?date=YYYY-MM-DD
  Server-rendered HTML. Each movie is a <section aria-label="Showtimes for …">;
  each showtime is an <a href="/showtimes/<id>"> (or a disabled <button> when
  sold out) wrapping <time dateTime="…UTC…">. Part of the list is streamed:
  hidden <div id="S:n"> blocks replace <template id="P:n"> placeholders, so
  those are stitched back in before parsing.

The site can change its markup at any time, which breaks this module. Requests
are sequential and cached by the app. No attempt is made to get around bot
protection: if the site refuses a request, the app reports it.
"""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta, timezone
from typing import Optional

import requests
from bs4 import BeautifulSoup

SITE = "https://www.amctheatres.com"
USER_AGENT = "amc-alist-planner/2.0 (personal showtime planner; python-requests)"


class ScrapeError(RuntimeError):
    pass


# ---------------------------------------------------------------- HTTP

def _session() -> requests.Session:
    s = requests.Session()
    s.headers.update({"User-Agent": USER_AGENT, "Accept-Language": "en-US,en;q=0.9"})
    return s


def _get(session: requests.Session, url: str, **kw) -> requests.Response:
    try:
        resp = session.get(url, timeout=25, **kw)
    except requests.RequestException as e:
        raise ScrapeError(f"Couldn't reach amctheatres.com: {e}") from e
    if resp.status_code in (403, 429, 503) and (
        "cf-" in " ".join(resp.headers).lower() or "challenge" in resp.text[:3000].lower()
    ):
        raise ScrapeError(
            f"amctheatres.com refused the request (HTTP {resp.status_code}, bot protection). "
            "Try again later or from another network, or use demo data until your API key is live."
        )
    if not resp.ok:
        raise ScrapeError(f"amctheatres.com returned HTTP {resp.status_code} for {url}")
    return resp


# ------------------------------------------------------------ theatres

def search_theatres(query: str, session: Optional[requests.Session] = None) -> list[dict]:
    """Theatres the site returns for a ZIP/city search, nearest first."""
    session = session or _session()
    data = _get(session, f"{SITE}/api/theatres/search", params={"q": query},
                headers={"Accept": "application/json"}).json()
    blocks = data if isinstance(data, list) else [data]
    out = []
    for block in blocks:
        for edge in ((block or {}).get("theatres") or {}).get("edges", []):
            n = edge.get("node") or {}
            if n.get("slug") and n.get("marketSlug"):
                out.append(n)
    return out


# ----------------------------------------------------------- showtimes

def fetch_showtimes_html(market_slug: str, theatre_slug: str, day: date,
                         session: Optional[requests.Session] = None) -> str:
    session = session or _session()
    url = f"{SITE}/movie-theatres/{market_slug}/{theatre_slug}/showtimes"
    return _get(session, url, params={"date": day.isoformat()}).text


_RUNTIME_RE = re.compile(r"(?:(\d+)\s*HR)?\s*(?:(\d+)\s*MIN)?", re.I)
_OFFSET_RE = re.compile(r'utcOffset\\?"\s*:\s*\\?"([+-]\d\d):(\d\d)')
_LOCAL_TIME_RE = re.compile(r"(\d{1,2}):(\d{2})\s*([ap])m", re.I)


def _parse_runtime(text: str) -> Optional[int]:
    for m in _RUNTIME_RE.finditer(text or ""):
        h, mnt = m.group(1), m.group(2)
        if h or mnt:
            return int(h or 0) * 60 + int(mnt or 0)
    return None


def _stitch_streamed_chunks(soup: BeautifulSoup) -> None:
    """Move each hidden <div id="S:n"> into the place of <template id="P:n">."""
    for _ in range(25):  # chunks can nest; a few passes resolve them
        moved = False
        for tpl in soup.select('template[id^="P:"]'):
            chunk = soup.find(id="S:" + tpl["id"][2:])
            if chunk is None:
                continue
            for child in list(chunk.contents):
                tpl.insert_before(child.extract())
            tpl.decompose()
            chunk.decompose()
            moved = True
        if not moved:
            break


def _local_offset(html: str, samples: list[tuple[datetime, str]]) -> timedelta:
    m = _OFFSET_RE.search(html)
    if m:
        sign = -1 if m.group(1).startswith("-") else 1
        return sign * timedelta(hours=abs(int(m.group(1))), minutes=int(m.group(2)))
    # Fallback: compare a UTC time with the local time printed on the button.
    for utc, label in samples:
        lm = _LOCAL_TIME_RE.search(label)
        if not lm:
            continue
        hour = int(lm.group(1)) % 12 + (12 if lm.group(3).lower() == "p" else 0)
        for h in range(-12, 15):
            local = utc + timedelta(hours=h)
            if local.hour == hour and local.minute == int(lm.group(2)):
                return timedelta(hours=h)
    return timedelta(hours=-6)


def parse_showtimes(html: str) -> list[dict]:
    """Turn a showtimes page into a list of plain dicts (one per showtime)."""
    soup = BeautifulSoup(html, "html.parser")
    _stitch_streamed_chunks(soup)

    raw = []
    for sec in soup.select('section[aria-label^="Showtimes for "]'):
        movie = sec["aria-label"][len("Showtimes for "):].strip()
        details = sec.select_one('ul[id$="-details"]')
        runtime = _parse_runtime(details.get_text(" ", strip=True) if details else "")
        rating_el = sec.select_one('[aria-label^="MPAA Rating:"]')
        rating = rating_el.get_text(strip=True) if rating_el else None

        for group in sec.select('li[role="listitem"]'):
            h3 = group.find("h3")
            first_span = h3.find("span") if h3 else None
            fmt = first_span.get_text(strip=True) if first_span else ""
            attrs = [li.get_text(strip=True) for li in group.select('ul[id$="-attributes"] li')]
            excluded = any("excluded from a-list" in a.lower() for a in attrs)

            for t in group.find_all("time"):
                el = t.find_parent(["a", "button"])
                if el is None or not t.get("datetime"):
                    continue
                utc = datetime.fromisoformat(t["datetime"].replace("Z", "+00:00")).astimezone(timezone.utc)
                status = el.get_text(" ", strip=True)
                sid = el.get("id")
                if not sid:
                    det = el.find_next_sibling(id=re.compile(r"-details$"))
                    sid = det["id"].removesuffix("-details") if det else f"{movie}-{utc.isoformat()}"
                sold_out = el.name == "button" or el.has_attr("disabled") or "sold out" in status.lower()
                raw.append({
                    "id": str(sid), "movie": movie, "runtime": runtime, "rating": rating,
                    "format": fmt, "attributes": attrs, "alist_excluded": excluded,
                    "utc": utc, "label": t.get_text("", strip=True), "sold_out": sold_out,
                    "almost_full": "almost full" in status.lower(),
                    "url": f"{SITE}/showtimes/{sid}" if str(sid).isdigit() else None,
                })

    offset = _local_offset(html, [(r["utc"], r["label"]) for r in raw[:5]])
    for r in raw:
        r["local"] = (r["utc"] + offset).replace(tzinfo=None)
    return raw


# ------------------------------------------------- pages saved by the user

def page_theatre_name(html: str) -> str:
    """Theatre name from a saved showtimes page ("AMC River East 21 Showtimes")."""
    soup = BeautifulSoup(html[:200_000], "html.parser")
    title = soup.title.get_text(strip=True) if soup.title else ""
    title = re.sub(r"\s*(Showtimes|\|.*|-\s*AMC Theatres)\s*$", "", title).strip()
    if title:
        return title
    h2 = BeautifulSoup(html, "html.parser").select_one('div[role="group"] h2')
    return h2.get_text(strip=True) if h2 else "Uploaded theatre"


def business_day(rows: list[dict]) -> Optional[date]:
    """The date a page is for. Shows before 4 AM count toward the previous day."""
    days = [(r["local"] - timedelta(hours=4)).date() for r in rows]
    return max(set(days), key=days.count) if days else None


# -------------------------------------------- bundle from the browser bookmark

def load_bundle(text: str) -> tuple[Optional[str], list[dict]]:
    """Read the amc_showtimes_<date>.json file made by bookmarklet.js.
    Returns (date string, theatre entries). Each entry keeps the page HTML
    under "html", or an "error" message if that theatre couldn't be fetched."""
    import json
    data = json.loads(text)
    if not isinstance(data, dict) or data.get("kind") != "amc-alist-showtimes":
        raise ScrapeError("This JSON file wasn't made by the AMC Showtimes bookmark.")
    return data.get("date"), list(data.get("theatres") or [])
