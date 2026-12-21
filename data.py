"""Data layer: ZIP geocoding, theatre search, showtimes (AMC API, website, built-in sample)."""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Optional

from planner import DEFAULT_RUNTIME, Showing

NON_MOVIE_TITLES = ("private theatre rental",)


@dataclass(frozen=True)
class Theatre:
    id: str
    name: str
    address: str
    city: str
    state: str
    postal_code: str
    lat: Optional[float]
    lon: Optional[float]
    url: Optional[str] = None
    distance_mi: Optional[float] = None

    @property
    def label(self) -> str:
        dist = f" · {self.distance_mi:.1f} mi" if self.distance_mi is not None else ""
        return f"{self.name}{dist}"


# --------------------------------------------------------------------------- geo

def haversine_mi(lat1, lon1, lat2, lon2) -> float:
    r = 3958.8
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def geocode_zip(zip_code: str) -> Optional[tuple[float, float, str]]:
    """(lat, lon, place name) for a US ZIP, or None. Uses the offline-ish pgeocode
    dataset (downloaded once on first use)."""
    try:
        import pgeocode

        rec = pgeocode.Nominatim("us").query_postal_code(zip_code)
        if rec is None or math.isnan(rec.latitude):
            return None
        place = f"{rec.place_name}, {rec.state_code}"
        return float(rec.latitude), float(rec.longitude), place
    except Exception:
        return None


def nearby(theatres: list[Theatre], zip_code: str, radius_mi: float,
           origin: Optional[tuple[float, float]]) -> list[Theatre]:
    """Theatres in the ZIP itself, plus any within radius of the ZIP's centre."""
    out = []
    for t in theatres:
        dist = None
        if origin and t.lat is not None and t.lon is not None:
            dist = haversine_mi(origin[0], origin[1], t.lat, t.lon)
        in_zip = (t.postal_code or "")[:5] == zip_code
        if in_zip or (dist is not None and dist <= radius_mi):
            out.append(Theatre(**{**t.__dict__, "distance_mi": dist}))
    out.sort(key=lambda t: (t.distance_mi if t.distance_mi is not None else 0, t.name))
    return out


# ------------------------------------------------------------- live normalisation

def theatre_from_api(rec: dict) -> Theatre:
    loc = rec.get("location") or {}
    return Theatre(
        id=str(rec.get("id")),
        name=rec.get("longName") or rec.get("name") or f"AMC #{rec.get('id')}",
        address=loc.get("addressLine1") or "",
        city=loc.get("city") or "",
        state=loc.get("stateName") or loc.get("state") or "",
        postal_code=str(loc.get("postalCode") or ""),
        lat=loc.get("latitude"),
        lon=loc.get("longitude"),
        url=rec.get("websiteUrl") or rec.get("url"),
    )


def showing_from_api(rec: dict) -> Optional[Showing]:
    raw = rec.get("showDateTimeLocal")
    if not raw:
        return None
    listed = datetime.fromisoformat(raw.replace("Z", ""))
    runtime = rec.get("runTime")
    formats = tuple(
        a.get("name") or a.get("code")
        for a in rec.get("attributes") or []
        if (a.get("code") or "").upper() in PREMIUM_FORMAT_CODES
        or any(k in (a.get("name") or "") for k in PREMIUM_FORMAT_WORDS)
    )
    return Showing(
        showtime_id=str(rec.get("id")),
        movie=rec.get("movieName") or rec.get("sortableMovieName") or "Unknown title",
        listed=listed,
        runtime_min=int(runtime) if runtime else DEFAULT_RUNTIME,
        runtime_estimated=not runtime,
        formats=formats,
        sold_out=bool(rec.get("isSoldOut")),
        purchase_url=rec.get("purchaseUrl") or rec.get("mobilePurchaseUrl"),
        rating=rec.get("mpaaRating"),
    )


PREMIUM_FORMAT_CODES = {"IMAX", "IMAXWITHLASER", "DOLBYCINEMAATAMCPRIME", "DOLBYCINEMA",
                        "PRIME", "REALD3D", "3D", "LASER", "SCREENX", "4DX", "PLF", "BIGD"}
PREMIUM_FORMAT_WORDS = ("IMAX", "Dolby", "3D", "PRIME", "Laser", "ScreenX", "4DX", "BigD")


# ------------------------------------------------------------------ sample

def _sample_theatre(t: dict) -> tuple[list[Showing], dict]:
    shows = [Showing(showtime_id=s["id"], movie=s["movie"], listed=datetime.fromisoformat(s["listed"]),
                     runtime_min=s["runtime"], formats=tuple(s["formats"]), sold_out=s["sold_out"],
                     purchase_url=s["url"], rating=s["rating"], alist_excluded=s["alist_excluded"],
                     almost_full=s["almost_full"]) for s in t["showings"]]
    extra = {k: t.get(k) for k in ("name", "distance", "address", "postalCode", "latitude", "longitude")}
    return shows, extra


def load_sample(path) -> list[tuple[str, str, date, list[Showing], dict]]:
    """Built-in demo: real showtimes pre-parsed from pages saved with the bookmark.
    Returns (region, theatre name, date, showings, theatre details) per theatre page.
    Version 2 files group theatres by region (e.g. Chicago, Philadelphia); older files
    have a single unnamed region."""
    import json
    data = json.loads(open(path, encoding="utf-8").read())
    regions = data.get("regions") or {"Demo": {"days": data.get("days", {})}}
    out = []
    for region, r in regions.items():
        for day_str, theatres in r.get("days", {}).items():
            day = date.fromisoformat(day_str)
            for t in theatres:
                shows, extra = _sample_theatre(t)
                if shows:
                    out.append((region, t["name"], day, shows, extra))
    return out


# ------------------------------------------------------ website scraping

def theatre_from_scrape(n: dict) -> Theatre:
    """Map a node from amctheatres.com/api/theatres/search to a Theatre.
    The id is "<market-slug>/<theatre-slug>", which is what the showtimes URL needs."""
    addr = ", ".join(x for x in [n.get("addressLine1"), n.get("addressLine2")] if x)
    return Theatre(
        id=f"{n['marketSlug']}/{n['slug']}",
        name=n.get("longName") or n.get("name") or n["slug"],
        address=addr, city=n.get("city") or "", state=n.get("state") or "",
        postal_code=str(n.get("postalCode") or "")[:5],
        lat=n.get("latitude"), lon=n.get("longitude"),
        url=f"https://www.amctheatres.com/movie-theatres/{n['marketSlug']}/{n['slug']}",
        distance_mi=n.get("distance"),
    )


def showing_from_scrape(r: dict) -> Optional[Showing]:
    if r["movie"].lower() in NON_MOVIE_TITLES:
        return None
    fmt = r.get("format") or ""
    is_standard = (not fmt) or fmt.lower() in ("digital", "standard", "amc digital")
    return Showing(
        showtime_id=r["id"], movie=r["movie"], listed=r["local"],
        runtime_min=r["runtime"] or DEFAULT_RUNTIME, runtime_estimated=not r["runtime"],
        formats=() if is_standard else (fmt,), sold_out=r["sold_out"],
        purchase_url=r.get("url"), rating=r.get("rating"),
        alist_excluded=r.get("alist_excluded", False), almost_full=r.get("almost_full", False),
    )
