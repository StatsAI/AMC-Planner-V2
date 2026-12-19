"""AMC A-List Triple Feature Planner — Streamlit app.

Run:  streamlit run app.py
Live data needs an AMC vendor key (AMC_VENDOR_KEY in .streamlit/secrets.toml
or the environment). Without one, the app runs on generated demo data.
"""

from __future__ import annotations

import os
from datetime import date, datetime, time, timedelta

import pandas as pd
import streamlit as st

import scraper_client
from amc_client import AMCAPIError, AMCClient
from data import (Theatre, demo_showings, demo_theatres, geocode_zip, nearby,
                  showing_from_api, showing_from_scrape, theatre_from_api,
                  theatre_from_scrape)

SRC_SCRAPE = "amctheatres.com (scrape)"
SRC_API = "AMC API (key)"
SRC_DEMO = "Demo data"
from planner import (DEFAULT_PREVIEW_OFFSET, Itinerary, PlanResult, Showing,
                     build_itineraries, fmt_time)

st.set_page_config(page_title="AMC A-List Triple Feature Planner", page_icon="🎬", layout="wide")


# ----------------------------------------------------------------- configuration

def configured_key() -> str:
    try:
        key = st.secrets.get("AMC_VENDOR_KEY", "")
    except Exception:  # no secrets.toml
        key = ""
    return key or os.environ.get("AMC_VENDOR_KEY", "")


@st.cache_data(ttl=24 * 3600, show_spinner="Loading AMC theatre list…")
def live_theatres(key: str) -> list[Theatre]:
    return [theatre_from_api(r) for r in AMCClient(key).theatres()]


@st.cache_data(ttl=15 * 60, show_spinner="Loading showtimes…")
def live_showings(key: str, theatre_id: str, day: date) -> list[Showing]:
    recs = AMCClient(key).showtimes(theatre_id, day)
    return [s for s in (showing_from_api(r) for r in recs) if s is not None]


@st.cache_data(ttl=7 * 24 * 3600, show_spinner=False)
def cached_geocode(zip_code: str):
    return geocode_zip(zip_code)


@st.cache_data(ttl=24 * 3600, show_spinner="Searching amctheatres.com for theatres…")
def scraped_theatres(zip_code: str) -> list[Theatre]:
    return [theatre_from_scrape(n) for n in scraper_client.search_theatres(zip_code)]


@st.cache_data(ttl=15 * 60, show_spinner="Reading showtimes from amctheatres.com…")
def scraped_showings(theatre_id: str, day: date) -> list[Showing]:
    market, slug = theatre_id.split("/", 1)
    html = scraper_client.fetch_showtimes_html(market, slug, day)
    rows = scraper_client.parse_showtimes(html)
    return [s for s in (showing_from_scrape(r) for r in rows) if s is not None]


def find_theatres(zip_code: str, radius: float, key: str, source: str) -> tuple[list[Theatre], str]:
    if source == SRC_SCRAPE:
        found = scraped_theatres(zip_code)
        near = [t for t in found if t.distance_mi is None or t.distance_mi <= radius]
        place = f"amctheatres.com search for {zip_code}"
        return near, place
    geo = cached_geocode(zip_code)
    origin = (geo[0], geo[1]) if geo else None
    place = geo[2] if geo else "location not found, matching ZIP only"
    pool = demo_theatres(zip_code, origin) if source == SRC_DEMO else live_theatres(key)
    return nearby(pool, zip_code, radius, origin), place


def get_showings(theatre: Theatre, day: date, key: str, source: str) -> list[Showing]:
    if source == SRC_SCRAPE:
        return scraped_showings(theatre.id, day)
    if source == SRC_DEMO:
        return demo_showings(theatre.id, day)
    return live_showings(key, theatre.id, day)


# ---------------------------------------------------------------------- sidebar

with st.sidebar:
    st.title("🎬 A-List Planner")
    mode = st.radio("Mode", ["Custom", "Auto"], horizontal=True,
                    help="Custom: pick theatre and movies. Auto: just a ZIP and date.")

    st.subheader("Data source")
    key = configured_key()
    entered = st.text_input("AMC vendor key", value="", type="password",
                            help="Leave blank to use AMC_VENDOR_KEY from secrets/env.")
    key = entered.strip() or key
    sources = [SRC_SCRAPE, SRC_API, SRC_DEMO]
    source = st.radio("Showtimes from", sources, index=0,
                      help="Scrape: reads the public amctheatres.com pages (no key needed). "
                           "AMC API: official, needs an activated vendor key. "
                           "Demo: generated, not real.")
    if source == SRC_API and not key:
        st.warning("Enter an AMC vendor key, or pick another source.")
    if source == SRC_SCRAPE:
        st.caption("Reads the public website, so it can break if AMC changes its pages.")
    demo = source == SRC_DEMO

    st.subheader("Timing rules")
    offset = st.number_input("Previews before the movie starts (min)", 0, 45,
                             DEFAULT_PREVIEW_OFFSET, step=5,
                             help="A 6:00 PM showtime is treated as starting at 6:25 PM.")
    buffer_min = st.number_input("Minimum time between movies (min)", 0, 60, 0, step=5,
                                 help="Time to walk between auditoriums, restroom, refills. "
                                      "Measured from the end of one movie to the start of the next "
                                      "movie, after its previews.")
    max_wait = st.slider("Longest wait allowed between movies (min)", 15, 300, 120, step=15)
    include_sold_out = st.checkbox("Include sold-out showtimes", value=False)
    include_excluded = st.checkbox("Include showtimes AMC marks 'Excluded from A-List'", value=False,
                                   help="Only the website scrape can see this label.")
    earliest = st.time_input("Earliest showtime", value=time(9, 0), step=1800)
    latest = st.time_input("Last movie must end by", value=time(23, 59), step=1800)

    st.subheader("Area")
    radius = st.slider("Search radius around ZIP (miles)", 1, 50, 10,
                       help="Theatres inside the ZIP are always included.")


def plan(showings: list[Showing], day: date, movies=None) -> PlanResult:
    latest_end = datetime.combine(day, latest)
    if latest <= time(3, 0):  # "ends by 1 AM" means the next morning
        latest_end += timedelta(days=1)
    if latest == time(23, 59):
        latest_end = datetime.combine(day + timedelta(days=1), time(4, 0))  # effectively no limit
    return build_itineraries(
        showings, offset=offset, buffer_min=buffer_min, max_wait_min=max_wait,
        movies=movies, include_sold_out=include_sold_out,
        include_alist_excluded=include_excluded,
        earliest_listed=datetime.combine(day, earliest), latest_end=latest_end,
    )


# --------------------------------------------------------------------- rendering

def itinerary_table(itins: list[Itinerary]) -> pd.DataFrame:
    rows = []
    for i, it in enumerate(itins, 1):
        row = {"#": i}
        for n, (s, start, end) in enumerate(zip(it.showings, it.starts, it.ends), 1):
            fmt = f" [{s.format_label}]" if s.formats else ""
            row[f"Movie {n}"] = f"{s.movie}{fmt}"
            row[f"Time {n}"] = f"{fmt_time(s.listed)} → starts {fmt_time(start)}, ends {fmt_time(end)}"
        row["Arrive by"] = fmt_time(it.first_listed)
        row["Done at"] = fmt_time(it.finish)
        row["Total wait (min)"] = it.total_wait_min
        row["Day length"] = f"{it.span_min // 60}h {it.span_min % 60:02d}m"
        rows.append(row)
    return pd.DataFrame(rows)


def itinerary_detail(it: Itinerary, theatre: Theatre):
    st.markdown(f"**Your triple feature at {theatre.name}**")
    cols = st.columns(3)
    for n, (col, s, start, end) in enumerate(zip(cols, it.showings, it.starts, it.ends), 1):
        with col, st.container(border=True):
            st.markdown(f"**{n}. {s.movie}**")
            st.caption(" · ".join(x for x in [s.rating, s.format_label, f"{s.runtime_min} min"
                                              + (" (estimated)" if s.runtime_estimated else "")] if x))
            st.write(f"🎟️ Showtime **{fmt_time(s.listed)}**")
            st.write(f"▶️ Movie starts ~{fmt_time(start)}")
            st.write(f"🏁 Ends ~{fmt_time(end)}")
            if s.almost_full:
                st.write("⚠️ Almost full")
            if s.alist_excluded:
                st.write("🚫 AMC marks this showtime as excluded from A-List")
            if n < 3:
                st.write(f"⏳ {it.waits_min[n - 1]} min until the next movie starts")
            if s.purchase_url:
                st.link_button("Reserve on AMC", s.purchase_url)
    st.caption("Reserve each showtime with A-List in the AMC app or on amctheatres.com.")


def show_results(result: PlanResult, theatre: Theatre, key_prefix: str, day: date):
    if not result.itineraries:
        st.warning("No 3-movie itinerary fits these movies and timing rules. "
                   "Try selecting more movies, a longer wait limit, or a shorter break between movies.")
        return
    n = len(result.itineraries)
    st.success(f"{n:,}{'+' if result.truncated else ''} possible itineraries, "
               "sorted by least time waiting between movies.")
    df = itinerary_table(result.itineraries)
    event = st.dataframe(df, hide_index=True, width="stretch",
                         on_select="rerun", selection_mode="single-row",
                         key=f"{key_prefix}-table", height=min(420, 38 + 35 * len(df)))
    rows = event.selection.rows if event and event.selection else []
    chosen = result.itineraries[rows[0]] if rows else result.itineraries[0]
    if not rows:
        st.caption("Showing the top itinerary. Click a row to see another.")
    itinerary_detail(chosen, theatre)
    st.download_button("Download itineraries (CSV)", df.to_csv(index=False).encode(),
                       file_name=f"amc_itineraries_{theatre.id}_{day.isoformat()}.csv",
                       mime="text/csv", key=f"{key_prefix}-csv")


# -------------------------------------------------------------------------- main

st.title("AMC A-List Triple Feature Planner")
st.caption(f"Builds 3-movie days at one theatre. Movies are assumed to start {offset} minutes "
           "after the listed showtime." + ("  •  **DEMO DATA**" if demo else ""))

c1, c2 = st.columns([1, 1])
zip_code = c1.text_input("ZIP code", value="60660", max_chars=5).strip()
day = c2.date_input("Date", value=date.today(), min_value=date.today(),
                    max_value=date.today() + timedelta(days=60))

if not (zip_code.isdigit() and len(zip_code) == 5):
    st.info("Enter a 5-digit ZIP code to begin.")
    st.stop()

try:
    theatres, place = find_theatres(zip_code, radius, key, source)
except (AMCAPIError, scraper_client.ScrapeError) as e:
    st.error(str(e))
    st.stop()
except Exception as e:
    st.error(f"Couldn't reach AMC: {e}")
    st.stop()

if not theatres:
    st.warning(f"No AMC theatres found within {radius} miles of {zip_code} ({place}). "
               "Try a bigger radius in the sidebar.")
    st.stop()

st.caption(f"{len(theatres)} AMC theatre(s) near {zip_code} ({place}).")

# ---------------------------------------------------------------- custom mode
if mode == "Custom":
    st.subheader("1 · Theatres to consider")
    checked: list[Theatre] = []
    tcols = st.columns(2)
    for i, t in enumerate(theatres):
        with tcols[i % 2]:
            sub = ", ".join(x for x in [t.address, t.city, t.state] if x)
            if st.checkbox(t.label, value=True, key=f"th-{t.id}", help=sub or None):
                checked.append(t)
    if not checked:
        st.info("Check at least one theatre.")
        st.stop()

    st.subheader("2 · Theatre")
    theatre = st.selectbox("Theatre for your triple feature", checked,
                           format_func=lambda t: t.label, key="theatre-select")

    try:
        showings = get_showings(theatre, day, key, source)
    except Exception as e:
        st.error(f"Couldn't load showtimes: {e}")
        st.stop()
    if not showings:
        st.warning(f"No showtimes listed at {theatre.name} on {day:%a %b %d}.")
        st.stop()

    st.subheader("3 · Movies playing " + day.strftime("%a %b %d").replace(" 0", " "))
    by_movie: dict[str, list[Showing]] = {}
    for s in showings:
        by_movie.setdefault(s.movie, []).append(s)
    titles = sorted(by_movie)
    mkey = lambda m: f"mv-{theatre.id}-{day.isoformat()}-{m}"

    b1, b2, _ = st.columns([1, 1, 6])
    if b1.button("Select all"):
        for m in titles:
            st.session_state[mkey(m)] = True
    if b2.button("Clear"):
        for m in titles:
            st.session_state[mkey(m)] = False

    selected: list[str] = []
    mcols = st.columns(3)
    for i, m in enumerate(titles):
        shows = sorted(by_movie[m], key=lambda s: s.listed)
        rt = shows[0].runtime_min
        times = ", ".join(fmt_time(s.listed) for s in shows)
        with mcols[i % 3]:
            if st.checkbox(f"{m} ({rt} min, {len(shows)} shows)", value=True, key=mkey(m),
                           help=f"Showtimes: {times}"):
                selected.append(m)

    st.subheader("4 · Itineraries")
    if len(selected) < 3:
        st.info("Select at least 3 movies.")
        st.stop()
    show_results(plan(showings, day, selected), theatre, f"custom-{theatre.id}", day)

# ------------------------------------------------------------------ auto mode
else:
    st.subheader(f"All triple features on {day:%A, %B %d}".replace(" 0", " "))
    summaries, results = [], {}
    progress = st.progress(0.0, text="Checking theatres…")
    for i, t in enumerate(theatres):
        try:
            res = plan(get_showings(t, day, key, source), day)
        except Exception as e:
            res = PlanResult()
            st.toast(f"Skipped {t.name}: {e}")
        results[t.id] = res
        best = res.itineraries[0] if res.itineraries else None
        summaries.append({
            "Theatre": t.name,
            "Miles": round(t.distance_mi, 1) if t.distance_mi is not None else None,
            "Itineraries": f"{len(res.itineraries):,}{'+' if res.truncated else ''}",
            "Best plan": " → ".join(best.movies) if best else "—",
            "Best plan time": f"{fmt_time(best.first_listed)}–{fmt_time(best.finish)}" if best else "—",
            "Best plan wait (min)": best.total_wait_min if best else None,
        })
        progress.progress((i + 1) / len(theatres), text=f"Checked {t.name}")
    progress.empty()

    st.dataframe(pd.DataFrame(summaries), hide_index=True, width="stretch")

    with_plans = [t for t in theatres if results[t.id].itineraries]
    if not with_plans:
        st.warning("No theatre nearby has a 3-movie itinerary that fits on this date.")
        st.stop()
    theatre = st.selectbox("See every itinerary for", with_plans,
                           format_func=lambda t: f"{t.label} · {len(results[t.id].itineraries):,} itineraries",
                           key="auto-theatre")
    show_results(results[theatre.id], theatre, f"auto-{theatre.id}", day)
