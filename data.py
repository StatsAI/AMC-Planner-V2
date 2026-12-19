"""Data layer: ZIP geocoding, theatre search, and showtimes (live AMC API or demo)."""

from __future__ import annotations

import math
import random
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


# -------------------------------------------------------------------------- demo

DEMO_MOVIES = [
    ("The Last Lighthouse", 128, "PG-13"),
    ("Neon Orchard", 104, "R"),
    ("Paper Comets", 96, "PG"),
    ("Saltwater Kings", 141, "PG-13"),
    ("The Quiet Algorithm", 117, "PG-13"),
    ("Midnight at the Depot", 109, "R"),
    ("Grandma vs. the Robots", 92, "PG"),
    ("Iron Prairie", 152, "R"),
    ("A Map of Small Hours", 121, "PG-13"),
    ("Velvet Static", 99, "R"),
]
DEMO_THEATRE_NAMES = ["Demo Riverfront 14", "Demo Northgate 10", "Demo Lakeside 24",
                      "Demo Union Station 8", "Demo Westfield 16"]


def demo_theatres(zip_code: str, origin: Optional[tuple[float, float]]) -> list[Theatre]:
    lat0, lon0 = origin or (41.9839, -87.6644)  # fallback: north side of Chicago
    rng = random.Random(f"theatres-{zip_code}")
    out = []
    for i, name in enumerate(DEMO_THEATRE_NAMES):
        # first theatre sits inside the ZIP; the rest are 2–14 miles out
        dlat = 0 if i == 0 else rng.uniform(-0.18, 0.18)
        dlon = 0.005 if i == 0 else rng.uniform(-0.22, 0.22)
        out.append(Theatre(
            id=f"demo-{zip_code}-{i}", name=f"AMC {name} (demo)",
            address=f"{100 + i * 111} Example St", city="Demo City", state="",
            postal_code=zip_code if i == 0 else "00000",
            lat=lat0 + dlat, lon=lon0 + dlon,
        ))
    return out


def demo_showings(theatre_id: str, day: date) -> list[Showing]:
    rng = random.Random(f"{theatre_id}-{day.isoformat()}")
    movies = rng.sample(DEMO_MOVIES, k=rng.randint(7, len(DEMO_MOVIES)))
    out = []
    for title, runtime, rating in movies:
        fmt_options = [(), (), (), ("IMAX",), ("Dolby Cinema",), ("RealD 3D",)]
        n = rng.randint(3, 7)
        base = datetime.combine(day, datetime.min.time()) + timedelta(hours=10)
        minutes = sorted(rng.sample(range(0, 13 * 60, 5), n))  # 10:00 AM – 10:55 PM
        for m in minutes:
            fmt = rng.choice(fmt_options)
            sid = f"{theatre_id}-{title}-{m}"
            out.append(Showing(
                showtime_id=sid, movie=title, listed=base + timedelta(minutes=m),
                runtime_min=runtime, formats=fmt, sold_out=rng.random() < 0.06,
                purchase_url=None, rating=rating,
            ))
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
