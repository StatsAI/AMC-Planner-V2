"""Parser tests against a small synthetic page that mirrors amctheatres.com's
showtimes markup (invented titles and IDs)."""

import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from data import showing_from_scrape, theatre_from_scrape  # noqa: E402
from scraper_client import parse_showtimes  # noqa: E402

PAGE = """<!DOCTYPE html><html><body>
<div hidden id="S:1">
<section id="star-harbor-111" aria-label="Showtimes for Star Harbor">
 <header><h1><a href="/movies/star-harbor-111">Star Harbor</a></h1>
  <ul id="star-harbor-111-details"><li><span><span>2 HR 5 MIN</span></span></li>
   <li><span aria-label="MPAA Rating: PG13" role="group">PG13</span></li></ul></header>
 <div role="group"><ul>
  <li role="listitem" aria-label="IMAX with Laser at AMC Showtimes">
   <div><h3 id="star-harbor-111-x-imax-0"><div><span>IMAX with Laser at AMC</span><span>: </span><span>FEEL IT</span></div></h3></div>
   <ul id="star-harbor-111-x-imax-0-attributes"><li>Reserved Seating</li></ul>
   <ul aria-label="Showtime Group Results">
    <li><div role="group"><a id="9001" href="/showtimes/9001"><time dateTime="2026-12-20T18:00:00.000Z">12:00<!-- -->pm</time> <span>Almost Full</span></a></div></li>
    <template id="P:7"></template>
   </ul></li>
  <li role="listitem" aria-label="Digital Showtimes">
   <div><h3 id="star-harbor-111-x-digital-1"><div><span>Digital</span></div></h3></div>
   <ul id="star-harbor-111-x-digital-1-attributes"><li>Reserved Seating</li></ul>
   <ul aria-label="Showtime Group Results">
    <li><div role="group"><button type="button" disabled=""><time dateTime="2026-12-20T20:00:00.000Z">2:00<!-- -->pm</time> <span>Sold Out</span></button><div id="9003-details" aria-hidden="true"></div></div></li>
   </ul></li>
 </ul></div>
</section>
<section id="quiet-fields-222" aria-label="Showtimes for Quiet Fields">
 <header><ul id="quiet-fields-222-details"><li><span><span>1 HR 38 MIN</span></span></li></ul></header>
 <div role="group"><ul>
  <li role="listitem" aria-label="Fan Event Showtimes">
   <div><h3><div><span>Fan Event</span></div></h3></div>
   <ul id="quiet-fields-222-x-fan-0-attributes"><li>Excluded from A-List</li></ul>
   <ul aria-label="Showtime Group Results">
    <li><div role="group"><a id="9004" href="/showtimes/9004"><time dateTime="2026-12-21T07:15:00.000Z">1:15<!-- -->am</time></a></div></li>
   </ul></li>
 </ul></div>
</section>
<section id="private-theatre-rental-1" aria-label="Showtimes for Private Theatre Rental">
 <div role="group"><ul><li role="listitem"><ul aria-label="Showtime Group Results">
  <li><div role="group"><a id="9005" href="/showtimes/9005"><time dateTime="2026-12-20T16:00:00.000Z">10:00<!-- -->am</time></a></div></li>
 </ul></li></ul></div>
</section>
</div>
<div hidden id="S:7"><li><div role="group"><a id="9002" href="/showtimes/9002"><time dateTime="2026-12-21T01:30:00.000Z">7:30<!-- -->pm</time></a></div></li></div>
<script>self.__next_f.push([1,"e7:{\\"slug\\":\\"amc-test-9\\",\\"utcOffset\\":\\"-06:00\\"}"])</script>
</body></html>"""


def rows():
    return {r["id"]: r for r in parse_showtimes(PAGE)}


def test_all_showtimes_found_including_streamed_chunk():
    assert set(rows()) == {"9001", "9002", "9003", "9004", "9005"}


def test_fields():
    r = rows()
    assert r["9001"]["movie"] == "Star Harbor"
    assert r["9001"]["runtime"] == 125 and r["9001"]["rating"] == "PG13"
    assert r["9001"]["format"] == "IMAX with Laser at AMC"
    assert r["9001"]["almost_full"] and not r["9001"]["sold_out"]
    assert r["9003"]["sold_out"]  # disabled button, id taken from the -details div
    assert r["9004"]["alist_excluded"] and r["9004"]["runtime"] == 98
    assert r["9001"]["url"] == "https://www.amctheatres.com/showtimes/9001"


def test_utc_converted_to_local_time_including_after_midnight():
    r = rows()
    assert r["9001"]["local"] == datetime(2026, 12, 20, 12, 0)
    assert r["9002"]["local"] == datetime(2026, 12, 20, 19, 30)
    assert r["9004"]["local"] == datetime(2026, 12, 21, 1, 15)


def test_local_time_falls_back_to_button_label_without_offset():
    page = PAGE.replace("utcOffset", "somethingElse")
    r = {x["id"]: x for x in parse_showtimes(page)}
    assert r["9002"]["local"] == datetime(2026, 12, 20, 19, 30)


def test_adapters():
    shows = [showing_from_scrape(r) for r in parse_showtimes(PAGE)]
    shows = [s for s in shows if s]
    assert "Private Theatre Rental" not in {s.movie for s in shows}
    by_id = {s.showtime_id: s for s in shows}
    assert by_id["9001"].formats == ("IMAX with Laser at AMC",)
    assert by_id["9003"].formats == ()  # "Digital" is standard
    t = theatre_from_scrape({"marketSlug": "chicago", "slug": "amc-test-9", "longName": "AMC Test 9",
                             "distance": 3.2, "postalCode": "60611-0000", "latitude": 41.9, "longitude": -87.6})
    assert t.id == "chicago/amc-test-9" and t.postal_code == "60611" and t.distance_mi == 3.2


def test_saved_page_helpers():
    from scraper_client import business_day, page_theatre_name
    page = PAGE.replace("<body>", "<head><title>AMC Test 9 Showtimes</title></head><body>", 1)
    assert page_theatre_name(page) == "AMC Test 9"
    assert business_day(parse_showtimes(PAGE)).isoformat() == "2026-12-20"


def test_bundle():
    import json
    from scraper_client import load_bundle
    day, ts = load_bundle(json.dumps({"kind": "amc-alist-showtimes", "version": 1, "date": "2026-12-20",
                                      "theatres": [{"name": "AMC Test 9", "slug": "amc-test-9",
                                                    "marketSlug": "chicago", "html": PAGE}]}))
    assert day == "2026-12-20" and len(parse_showtimes(ts[0]["html"])) == 5


def test_builtin_sample_loads_and_plans():
    from data import load_sample
    from planner import build_itineraries
    pages = load_sample(Path(__file__).resolve().parents[1] / "sample_data" / "sample_showtimes.json")
    assert len(pages) == 12 and len({p[1] for p in pages}) == 4
    name, day, shows, extra = pages[0]
    assert shows and extra["distance"] is not None
    assert build_itineraries(shows, n_movies=3, buffer_min=15, max_wait_min=30).itineraries
