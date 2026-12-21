"""Itinerary planning logic for AMC A-List triple features.

Pure Python, no Streamlit imports, so it can be unit tested on its own.

Timing model
------------
* The *listed* showtime is what AMC publishes (e.g. 6:00 PM).
* The *feature* actually starts after the trailers/ads, assumed to be
  ``preview_offset`` minutes later (default 25 -> 6:25 PM).
* The feature ends ``runtime`` minutes after it starts.
* A later showing is reachable if its feature start is at least
  ``buffer_min`` minutes after the previous feature ends. Because you can
  walk in during the previews, the comparison uses feature start times,
  not listed showtimes.
"""

from __future__ import annotations

import bisect
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Iterable, Optional, Sequence

DEFAULT_PREVIEW_OFFSET = 25
DEFAULT_RUNTIME = 120  # used only when the API gives no runtime


@dataclass(frozen=True)
class Showing:
    showtime_id: str
    movie: str
    listed: datetime
    runtime_min: int
    formats: tuple[str, ...] = ()
    sold_out: bool = False
    purchase_url: Optional[str] = None
    runtime_estimated: bool = False
    rating: Optional[str] = None
    alist_excluded: bool = False
    almost_full: bool = False

    def feature_start(self, offset: int) -> datetime:
        return self.listed + timedelta(minutes=offset)

    def feature_end(self, offset: int) -> datetime:
        return self.feature_start(offset) + timedelta(minutes=self.runtime_min)

    @property
    def format_label(self) -> str:
        return ", ".join(self.formats) if self.formats else "Standard"


@dataclass(frozen=True)
class Itinerary:
    showings: tuple[Showing, ...]
    offset: int

    @property
    def starts(self) -> list[datetime]:
        return [s.feature_start(self.offset) for s in self.showings]

    @property
    def ends(self) -> list[datetime]:
        return [s.feature_end(self.offset) for s in self.showings]

    @property
    def first_listed(self) -> datetime:
        return self.showings[0].listed

    @property
    def finish(self) -> datetime:
        return self.ends[-1]

    @property
    def waits_min(self) -> list[int]:
        """Minutes between the end of one feature and the start of the next."""
        st, en = self.starts, self.ends
        return [int((st[i + 1] - en[i]).total_seconds() // 60) for i in range(len(self.showings) - 1)]

    @property
    def total_wait_min(self) -> int:
        return sum(self.waits_min)

    @property
    def span_min(self) -> int:
        """From the first listed showtime to the end of the last feature."""
        return int((self.finish - self.first_listed).total_seconds() // 60)

    @property
    def movies(self) -> tuple[str, ...]:
        return tuple(s.movie for s in self.showings)


@dataclass
class PlanResult:
    itineraries: list[Itinerary] = field(default_factory=list)
    truncated: bool = False
    eligible_showings: int = 0


def build_itineraries(
    showings: Iterable[Showing],
    *,
    offset: int = DEFAULT_PREVIEW_OFFSET,
    buffer_min: int = 0,
    max_wait_min: Optional[int] = None,
    movies: Optional[Sequence[str]] = None,
    include_sold_out: bool = False,
    include_alist_excluded: bool = False,
    earliest_listed: Optional[datetime] = None,
    latest_end: Optional[datetime] = None,
    limit: int = 5000,
    n_movies: int = 3,
) -> PlanResult:
    """Return every itinerary of ``n_movies`` different movies (1, 2 or 3) that fits.

    Results are sorted by least total waiting, then earliest finish.
    ``limit`` caps how many itineraries are generated, to keep the UI fast;
    ``PlanResult.truncated`` tells you when the cap was hit.
    """
    if n_movies not in (1, 2, 3):
        raise ValueError("n_movies must be 1, 2 or 3")
    wanted = set(movies) if movies is not None else None
    pool = [
        s
        for s in showings
        if (wanted is None or s.movie in wanted)
        and (include_sold_out or not s.sold_out)
        and (include_alist_excluded or not s.alist_excluded)
        and (earliest_listed is None or s.listed >= earliest_listed)
        and (latest_end is None or s.feature_end(offset) <= latest_end)
    ]
    pool.sort(key=lambda s: (s.listed, s.movie))
    starts = [s.feature_start(offset) for s in pool]

    def successors(prev: Showing, used: set[str]):
        earliest = prev.feature_end(offset) + timedelta(minutes=buffer_min)
        i = bisect.bisect_left(starts, earliest)
        for nxt in pool[i:]:
            if max_wait_min is not None:
                wait = (nxt.feature_start(offset) - prev.feature_end(offset)).total_seconds() / 60
                if wait > max_wait_min:
                    break  # pool is sorted by start, later ones only wait longer
            if nxt.movie in used:
                continue
            yield nxt

    result = PlanResult(eligible_showings=len(pool))
    def extend(chain: list[Showing]) -> None:
        if result.truncated:
            return
        if len(chain) == n_movies:
            result.itineraries.append(Itinerary(tuple(chain), offset))
            result.truncated = len(result.itineraries) >= limit
            return
        for nxt in successors(chain[-1], {s.movie for s in chain}):
            extend(chain + [nxt])
            if result.truncated:
                return

    for a in pool:
        extend([a])
        if result.truncated:
            break

    if n_movies == 1:
        result.itineraries.sort(key=lambda it: (it.first_listed, it.movies))  # single movie: by showtime
    else:
        result.itineraries.sort(key=lambda it: (it.total_wait_min, it.finish, it.first_listed))
    return result


def fmt_time(t: datetime) -> str:
    """'6:25 PM' on every OS (no %-I, which fails on Windows)."""
    return t.strftime("%I:%M %p").lstrip("0")
