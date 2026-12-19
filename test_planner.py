import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from planner import Showing, build_itineraries, fmt_time  # noqa: E402


def s(movie, hh, mm, runtime, sid=None, sold_out=False):
    return Showing(showtime_id=sid or f"{movie}-{hh}{mm}", movie=movie,
                   listed=datetime(2026, 12, 19, hh, mm), runtime_min=runtime, sold_out=sold_out)


def test_offset_applied_to_start_and_end():
    x = s("A", 18, 0, 100)
    assert fmt_time(x.feature_start(25)) == "6:25 PM"
    assert fmt_time(x.feature_end(25)) == "8:05 PM"


def test_simple_triple():
    shows = [s("A", 12, 0, 90),   # 12:25–1:55
             s("B", 13, 30, 90),  # 1:55–3:25  (exact fit)
             s("C", 15, 0, 90)]   # 3:25–4:55
    res = build_itineraries(shows)
    assert len(res.itineraries) == 1
    it = res.itineraries[0]
    assert it.movies == ("A", "B", "C")
    assert it.waits_min == [0, 0]


def test_overlap_rejected_and_buffer_respected():
    shows = [s("A", 12, 0, 90), s("B", 13, 30, 90), s("C", 15, 0, 90)]
    assert build_itineraries(shows, buffer_min=5).itineraries == []
    assert build_itineraries([s("A", 12, 0, 91), s("B", 13, 30, 90), s("C", 15, 0, 90)]).itineraries == []


def test_distinct_movies_and_sold_out():
    shows = [s("A", 12, 0, 90), s("A", 13, 30, 90, sid="a2"), s("B", 15, 0, 90)]
    assert build_itineraries(shows).itineraries == []
    shows = [s("A", 12, 0, 90), s("B", 13, 30, 90, sold_out=True), s("C", 15, 0, 90)]
    assert build_itineraries(shows).itineraries == []
    assert len(build_itineraries(shows, include_sold_out=True).itineraries) == 1


def test_movie_filter_and_max_wait_and_sorting():
    shows = [s("A", 12, 0, 90), s("B", 13, 30, 90), s("B", 14, 30, 90, sid="b2"),
             s("C", 16, 0, 90), s("D", 15, 0, 90)]
    res = build_itineraries(shows)
    waits = [it.total_wait_min for it in res.itineraries]
    assert waits == sorted(waits)
    assert all("D" not in it.movies for it in build_itineraries(shows, movies=["A", "B", "C"]).itineraries)
    assert all(max(it.waits_min) <= 30 for it in build_itineraries(shows, max_wait_min=30).itineraries)


def test_limit_truncates():
    shows = [s(m, h, 0, 30) for m in "ABCDEF" for h in range(10, 22)]
    res = build_itineraries(shows, limit=50)
    assert res.truncated and len(res.itineraries) == 50


def test_double_feature():
    shows = [s("A", 12, 0, 90), s("B", 13, 30, 90), s("C", 15, 0, 90)]
    res = build_itineraries(shows, n_movies=2)
    assert sorted(it.movies for it in res.itineraries) == [("A", "B"), ("A", "C"), ("B", "C")]
    assert all(len(it.waits_min) == 1 for it in res.itineraries)
    assert len(build_itineraries(shows, n_movies=3).itineraries) == 1
