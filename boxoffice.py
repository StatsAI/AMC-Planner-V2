"""Box office vs. budget, and a flop/hit verdict, for the movies on an itinerary.

Data: the film's Wikipedia infobox ("budget", "gross" = worldwide box office,
"released" = premiere and wide-release dates), read through the free MediaWiki
API (no key). boxoffice_data.json ships the demo movies' figures; other movies
are looked up live, only for the cards of a selected itinerary.

Verdict (rules of thumb, not studio accounting):
* Breakeven is about 2.5x the production budget worldwide. Marketing usually
  costs a large share of the budget again, and theatres keep roughly half of
  ticket sales.
* A movie still in theatres is judged on a *projected* final gross:
  gross so far x a multiplier for how long it has been out (opening weekends
  typically end up ~2.5x by the end of the run; after ~2 months little is added).
  Holiday openings play longer: Christmas season (Dec 10 – Jan 3) ~3.5x the
  opening, Thanksgiving window (Nov 15 – Dec 9) ~2.9x.
* Older films (re-releases like Elf) are judged on their original run.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Optional

import requests

WIKI_API = "https://en.wikipedia.org/w/api.php"
USER_AGENT = "amc-alist-planner/2.0 (personal showtime planner; contact via GitHub StatsAI)"
BREAKEVEN_MULTIPLE = 2.5
_HERE = Path(__file__).resolve().parent

# (max days since wide release, multiplier from gross-so-far to projected final gross)
LEGS = [(3, 2.5), (10, 1.9), (17, 1.5), (24, 1.3), (31, 1.18), (45, 1.08), (60, 1.03)]
# Holiday releases play longer: school breaks and days off keep audiences coming for weeks.
LEGS_CHRISTMAS = [(3, 3.5), (10, 2.4), (17, 1.7), (24, 1.4), (31, 1.22), (45, 1.1), (60, 1.04)]     # Dec 10 – Jan 3
LEGS_THANKSGIVING = [(3, 2.9), (10, 2.1), (17, 1.6), (24, 1.35), (31, 1.2), (45, 1.09), (60, 1.03)]  # Nov 15 – Dec 9


def legs_for(released: Optional[date]) -> tuple[list[tuple[int, float]], str]:
    """Multiplier table for a wide-release date, and the season's name ("" for a normal week)."""
    if released is None:
        return LEGS, ""
    md = (released.month, released.day)
    if md >= (12, 10) or md <= (1, 3):
        return LEGS_CHRISTMAS, "Christmas"
    if (11, 15) <= md <= (12, 9):
        return LEGS_THANKSGIVING, "Thanksgiving"
    return LEGS, ""


@dataclass
class BoxOffice:
    wiki_title: Optional[str] = None
    budget: Optional[float] = None       # dollars (midpoint if a range)
    gross: Optional[float] = None        # worldwide, dollars, to date
    released: Optional[date] = None      # wide release
    as_of: Optional[date] = None

    @property
    def url(self) -> Optional[str]:
        return f"https://en.wikipedia.org/wiki/{self.wiki_title.replace(' ', '_')}" if self.wiki_title else None


@dataclass
class Verdict:
    emoji: str
    label: str            # e.g. "Hit", "On track to be a flop", "Too early to tell"
    detail: str           # one line with the numbers behind it
    projected: Optional[float] = None
    multiple: Optional[float] = None
    note: str = ""        # e.g. "early estimate" or "original 1946 release"


# ------------------------------------------------------------------- parsing

def _clean(field: str) -> str:
    s = re.sub(r"<!--.*?-->", "", field or "", flags=re.S)
    s = re.sub(r"<ref[^>]*/>", "", s)
    s = re.sub(r"<ref[^>]*>.*?</ref>", "", s, flags=re.S)
    s = re.sub(r"<ref.*$", "", s)
    s = re.sub(r"\{\{#tag:ref.*?\}\}", "", s, flags=re.S)
    return s.replace("&nbsp;", " ").replace("\u00a0", " ").strip()


def parse_money(field: Optional[str]) -> Optional[float]:
    """'$400–500 million' -> 450e6; '$1.2 billion' -> 1.2e9; '{{US$|90 million}}' -> 90e6; '' -> None."""
    s = _clean(field or "")
    if not s:
        return None
    s = re.sub(r"\{\{\s*(?:US\$|USD)\s*\|", "$", s, flags=re.I).replace("}}", "")
    m = re.search(r"\$\s*([\d.,]+)(?:\s*(?:–|-|—|to)\s*\$?\s*([\d.,]+))?\s*(million|billion)?", s, re.I)
    if not m:
        return None
    lo = float(m.group(1).replace(",", ""))
    hi = float(m.group(2).replace(",", "")) if m.group(2) else lo
    unit = (m.group(3) or "").lower()
    scale = 1e9 if unit == "billion" else 1e6 if unit == "million" else 1.0
    value = (lo + hi) / 2 * scale
    return value if value >= 1000 else None


def parse_release(field: Optional[str]) -> Optional[date]:
    """The US wide release from {{Film date|...}} when one is labeled "United States";
    otherwise the last date listed (the wide release usually follows the premiere)."""
    s = _clean(field or "")
    found = []
    for m in re.finditer(r"\|\s*((?:19|20)\d\d)\s*\|\s*(\d{1,2})\s*\|\s*(\d{1,2})\s*(?:\|\s*([^|}]*))?", s):
        try:
            found.append((date(int(m.group(1)), int(m.group(2)), int(m.group(3))), (m.group(4) or "").strip()))
        except ValueError:
            continue
    us = [d for d, label in found if "united states" in label.lower()]
    if us:
        return us[0]
    if found:
        return found[-1][0]
    m = re.search(r"\b((?:19|20)\d\d)\b", s)
    return date(int(m.group(1)), 1, 1) if m else None


def infobox_field(wikitext: str, name: str) -> Optional[str]:
    m = re.search(r"^\s*\|\s*" + name + r"\s*=(.*)$", wikitext, re.I | re.M)
    return m.group(1) if m else None


def from_wikitext(title: str, wikitext: str, as_of: Optional[date] = None) -> BoxOffice:
    return BoxOffice(wiki_title=title,
                     budget=parse_money(infobox_field(wikitext, "budget")),
                     gross=parse_money(infobox_field(wikitext, "gross")),
                     released=parse_release(infobox_field(wikitext, "released")),
                     as_of=as_of or date.today())


# ------------------------------------------------------------------- verdict

def money(v: float) -> str:
    if v >= 1e9:
        return f"${v / 1e9:.2f}B"
    if v >= 1e7:
        return f"${v / 1e6:.0f}M"
    if v >= 1e6:
        return f"${v / 1e6:.1f}M"
    return f"${v:,.0f}"


def _grade(multiple: float) -> tuple[str, str]:
    if multiple < 1.0:
        return "💣", "flop"
    if multiple < BREAKEVEN_MULTIPLE:
        return "⚠️", "money-loser"
    if multiple < 4.0:
        return "✅", "hit"
    return "🚀", "big hit"


def assess(bo: Optional[BoxOffice], today: Optional[date] = None) -> Verdict:
    today = today or date.today()
    if bo is None or (bo.budget is None and bo.gross is None and bo.released is None):
        return Verdict("❔", "No box office data", "No budget or box office figures found.")
    if bo.released and bo.released > today:
        return Verdict("🗓️", "Not released yet", f"Opens {bo.released:%b %d, %Y}.".replace(" 0", " "))
    days = (today - bo.released).days if bo.released else None
    if bo.gross is None:
        return Verdict("⏳", "Too early to tell", "No box office reported yet.")
    if bo.budget is None:
        return Verdict("❔", "Budget not reported", f"{money(bo.gross)} worldwide; the budget isn't public, "
                                                    "so profit can't be judged.")
    in_run = days is not None and days <= LEGS[-1][0]
    if in_run:
        table, season = legs_for(bo.released)
        mult = next(m for limit, m in table if days <= limit)
        projected = bo.gross * mult
        multiple = projected / bo.budget
        emoji, grade = _grade(multiple)
        label = f"On track to be a {grade}"
        season_txt = f" (with longer {season}-season legs)" if season else ""
        detail = (f"{money(bo.gross)} worldwide after {days} day{'s' if days != 1 else ''}, projected to finish "
                  f"near {money(projected)}{season_txt}: {multiple:.1f}× its {money(bo.budget)} budget. "
                  f"Breakeven is about {BREAKEVEN_MULTIPLE}×.")
        note = "early estimate" if days <= 10 else "projection"
        if season:
            note += f", {season} release"
        return Verdict(emoji, label, detail, projected, multiple, note)
    multiple = bo.gross / bo.budget
    emoji, grade = _grade(multiple)
    note = f"original {bo.released.year} release" if bo.released and bo.released.year < today.year - 1 else "final"
    detail = (f"{money(bo.gross)} worldwide: {multiple:.1f}× its {money(bo.budget)} budget. "
              f"Breakeven is about {BREAKEVEN_MULTIPLE}×.")
    return Verdict(emoji, grade.capitalize(), detail, None, multiple, note)


# ------------------------------------------------------------- data sources

def load_builtin() -> dict[str, BoxOffice]:
    for p in (_HERE / "boxoffice_data.json", _HERE / "sample_data" / "boxoffice_data.json"):
        if p.exists():
            data = json.loads(p.read_text(encoding="utf-8"))
            as_of = date.fromisoformat(data["as_of"])
            out = {}
            for k, v in data["movies"].items():
                out[k] = BoxOffice(wiki_title=v.get("wiki"), budget=v.get("budget"), gross=v.get("gross"),
                                   released=date.fromisoformat(v["released"]) if v.get("released") else None,
                                   as_of=as_of)
            return out
    return {}


def _get(params: dict) -> dict:
    r = requests.get(WIKI_API, params={**params, "format": "json", "formatversion": 2},
                     headers={"User-Agent": USER_AGENT}, timeout=8)
    r.raise_for_status()
    return r.json()


def lookup_live(title: str, year_hint: Optional[int] = None, today: Optional[date] = None) -> Optional[BoxOffice]:
    """Find the film's Wikipedia article and read its infobox. None if not found or unreachable.
    year_hint: the film's release year if known (e.g. from Rotten Tomatoes); otherwise a film
    released this year or last year is preferred."""
    today = today or date.today()
    query = f"{title} {year_hint} film" if year_hint else f"{title} film"
    try:
        hits = _get({"action": "query", "list": "search", "srsearch": query, "srlimit": 5}).get(
            "query", {}).get("search", [])
        for hit in hits:
            page = _get({"action": "query", "prop": "revisions", "rvprop": "content", "rvslots": "main",
                         "titles": hit["title"]})["query"]["pages"][0]
            text = (page.get("revisions") or [{}])[0].get("slots", {}).get("main", {}).get("content", "")
            if not re.search(r"\{\{\s*Infobox film", text, re.I):
                continue
            bo = from_wikitext(hit["title"], text, today)
            years = {int(y) for y in re.findall(r"\b((?:19|20)\d\d)\b", _clean(infobox_field(text, "released") or ""))}
            wanted = {year_hint} if year_hint else {today.year, today.year - 1}
            if years & wanted:
                return bo
    except (requests.RequestException, KeyError, ValueError, IndexError):
        return None
    return None


def wiki_critical_response(wiki_title: Optional[str], max_chars: int = 3000) -> Optional[str]:
    """Plain text of the article's "Critical response" (or "Critical reception") section, used as
    input for review summaries when Rotten Tomatoes has no consensus yet. None if missing."""
    if not wiki_title:
        return None
    try:
        page = _get({"action": "query", "prop": "extracts", "explaintext": 1, "exsectionformat": "wiki",
                     "titles": wiki_title})["query"]["pages"][0]
    except (requests.RequestException, KeyError, ValueError, IndexError):
        return None
    text = page.get("extract") or ""
    m = re.search(r"^(={2,4})\s*(Critical (?:response|reception)|Reviews)\s*\1\s*$", text, re.M | re.I)
    if not m:
        return None
    body = text[m.end():]
    nxt = re.search(r"^={2," + str(len(m.group(1))) + r"}[^=].*$", body, re.M)
    body = (body[:nxt.start()] if nxt else body).strip()
    return body[:max_chars] or None
