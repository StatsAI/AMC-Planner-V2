"""AMC A-List Double/Triple Feature Planner — Streamlit app.

Run:  streamlit run app.py
Live data needs an AMC vendor key (AMC_VENDOR_KEY in .streamlit/secrets.toml
or the environment). It starts on built-in sample showtimes (Dec 19–22, 2026).
"""

from __future__ import annotations

import html as html_lib
import os
import re
from datetime import date, datetime, time, timedelta
from pathlib import Path
from urllib.parse import quote

import pandas as pd
import streamlit as st
import streamlit.components.v1 as components

import boxoffice
import rt_client
import scraper_client
from amc_client import AMCAPIError, AMCClient
from data import (Theatre, geocode_zip, load_sample, nearby,
                  showing_from_api, showing_from_scrape, theatre_from_api,
                  theatre_from_scrape)

SRC_SCRAPE = "amctheatres.com (scrape)"
SRC_API = "AMC API (key)"
SRC_DEMO = "Demo (sample showtimes)"
SRC_UPLOAD = "Saved AMC pages (upload)"
from planner import (DEFAULT_PREVIEW_OFFSET, Itinerary, PlanResult, Showing,
                     build_itineraries, fmt_time)

st.set_page_config(page_title="AMC A-List Feature Planner", page_icon="🎬", layout="wide")


# ----------------------------------------------------------------- configuration

def gemini_key() -> str:
    """Google API key, stored the same way as in the image-search app: st.secrets["openai_api_key"]."""
    try:
        return str(st.secrets.get("openai_api_key", "")).strip()
    except Exception:
        return ""


@st.cache_data(show_spinner=False)
def rt_builtin() -> dict:
    return rt_client.load_builtin()


@st.cache_data(ttl=24 * 3600, show_spinner=False)
def rt_live_lookup(title: str):
    """Scores only (no Gemini) for a title that isn't in rt_data.json."""
    return rt_client.lookup_live(title, "")


@st.cache_data(ttl=24 * 3600, show_spinner=False)
def wiki_reviews(wiki_title: str):
    return boxoffice.wiki_critical_response(wiki_title)


@st.cache_data(ttl=24 * 3600, show_spinner=False)
def rt_gemini_refresh(title: str, url: str, critics, audience, wiki_title):
    # The Google key is read inside, so it never becomes part of the cache key.
    base = rt_client.RTInfo(title=title, url=url, critics=critics, audience=audience)
    # Rotten Tomatoes is asked once; Wikipedia is fetched only if RT gives nothing.
    return rt_client.refresh_with_gemini(
        base, gemini_key(), backup_fn=(lambda: wiki_reviews(wiki_title)) if wiki_title else None)


def rt_info(title: str, summaries: bool = False):
    """RTInfo for an AMC title, or None (scores off, special event, or not found).

    Lists and tables call this with summaries=False: built-in data, plus a quick
    score lookup for new titles. Only the itinerary cards (2-3 movies) ask for
    summaries=True, which calls Gemini. Only the cards of a selected itinerary call this."""
    if not show_rt or rt_client.is_event_title(title):
        return None
    info = rt_builtin().get(rt_client.normalize(title))
    if info is None and rt_live:
        info = rt_live_lookup(title)
    if info is not None and summaries and rt_live and gemini_key() and info.url:
        bo = bo_builtin().get(rt_client.normalize(title))
        wiki = bo.wiki_title if bo else None
        if wiki is None and show_bo:
            live_bo = bo_info(title)
            wiki = live_bo.wiki_title if live_bo else None
        fresh = rt_gemini_refresh(info.title, info.url, info.critics, info.audience, wiki)
        if fresh is not None:
            info = fresh
    return info


@st.cache_data(show_spinner=False)
def bo_builtin() -> dict:
    return boxoffice.load_builtin()


@st.cache_data(ttl=6 * 3600, show_spinner=False)
def bo_live(title: str, year_hint):
    return boxoffice.lookup_live(title, year_hint)


def bo_info(title: str):
    """Box office for an AMC title: live Wikipedia numbers when reachable, else the built-in copy."""
    if not show_bo or rt_client.is_event_title(title):
        return None
    norm = rt_client.normalize(title)
    base = bo_builtin().get(norm)
    year = base.released.year if base and base.released else None
    if year is None:
        rt = rt_builtin().get(norm)
        m = re.search(r"\((\d{4})\)", rt.title) if rt else None
        year = int(m.group(1)) if m else None
    fresh = bo_live(rt_client.normalize(title) if base is None else (base.wiki_title or title), year) \
        if rt_live else None
    return fresh or base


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
    pool = live_theatres(key)
    return nearby(pool, zip_code, radius, origin), place


BOOKMARKLET_JS = Path(__file__).with_name("bookmarklet.js")


def bookmarklet_url() -> str:
    """bookmarklet.js as a javascript: URL (comments and indentation stripped)."""
    src = BOOKMARKLET_JS.read_text(encoding="utf-8")
    lines = [ln.strip() for ln in src.splitlines() if ln.strip() and not ln.strip().startswith("//")]
    return "javascript:" + quote(" ".join(lines), safe="(){}[];,.:=!&|?<>+-*/'\"$_ ")


def bookmarklet_link_html() -> str:
    href = html_lib.escape(bookmarklet_url(), quote=True)
    return (f'<a href="{href}" onclick="alert(\'Drag this button to your bookmarks bar, '
            f'then click it while on amctheatres.com.\');return false;" '
            'style="display:inline-block;padding:8px 16px;border-radius:999px;background:#e21836;'
            'color:#fff;font:600 14px system-ui,sans-serif;text-decoration:none;cursor:grab">'
            '🎬 AMC Showtimes</a>')


UPLOADED: dict[str, list[Showing]] = {}


_HERE = Path(__file__).resolve().parent
# Look in sample_data/ first, then next to app.py (GitHub's web uploader flattens folders).
SAMPLE_FILE = next((p for p in (_HERE / "sample_data" / "sample_showtimes.json",
                                _HERE / "sample_showtimes.json") if p.exists()),
                   _HERE / "sample_data" / "sample_showtimes.json")


SAMPLE_FORMAT = 2  # bump when load_sample's output changes, so old cached results are never reused


@st.cache_data(show_spinner=False)
def _sample_pages(path: str, modified: float, size: int, fmt: int):
    # path, modification time, size and format are the cache key: a new demo file means a fresh load
    return load_sample(path)


def sample_pages():
    st_ = SAMPLE_FILE.stat()
    pages = _sample_pages(str(SAMPLE_FILE), st_.st_mtime, st_.st_size, SAMPLE_FORMAT)
    # Accept either shape: (region, name, day, shows, extra) or the older (name, day, shows, extra)
    return [p if len(p) == 5 else ("Demo",) + tuple(p) for p in pages]


@st.cache_data(show_spinner="Reading saved page…")
def parse_uploaded_page(html: str) -> tuple[str, list[Showing], date | None]:
    rows = scraper_client.parse_showtimes(html)
    shows = [s for s in (showing_from_scrape(r) for r in rows) if s is not None]
    return scraper_client.page_theatre_name(html), shows, scraper_client.business_day(rows)


def get_showings(theatre: Theatre, day: date, key: str, source: str) -> list[Showing]:
    if source in (SRC_UPLOAD, SRC_DEMO):
        return UPLOADED.get(theatre.id, [])
    if source == SRC_SCRAPE:
        return scraped_showings(theatre.id, day)
    return live_showings(key, theatre.id, day)


def clock_label(minutes: int) -> str:
    """Minutes after midnight -> '9:30 PM'; past midnight shows '(next day)'."""
    t = (datetime.combine(date.today(), time(0, 0)) + timedelta(minutes=minutes))
    label = fmt_time(t)
    return label + " (next day)" if minutes >= 24 * 60 else label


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
    sources = [SRC_DEMO, SRC_UPLOAD, SRC_API, SRC_SCRAPE]
    source = st.radio("Showtimes from", sources, index=0,
                      help="Demo: real showtimes saved from amctheatres.com for 3 Chicago theatres, Dec 19–22, 2026. "
                           "Upload: showtimes pages you saved from amctheatres.com in your browser. "
                           "Scrape: the app fetches amctheatres.com itself (may be blocked). "
                           "AMC API: official, needs an activated vendor key. "
                           "")
    if source == SRC_API and not key:
        st.warning("Enter an AMC vendor key, or pick another source.")
    if source == SRC_SCRAPE:
        st.caption("Reads the public website, so it can break if AMC changes its pages.")
    demo = source == SRC_DEMO

    st.subheader("Itinerary")
    n_movies = st.radio("Movies per itinerary", [1, 2, 3], index=2, horizontal=True,
                        format_func=lambda n: {1: "1 (single movie)", 2: "2 (double feature)",
                                               3: "3 (triple feature)"}[n])
    FEATURE = {1: "movie", 2: "double feature", 3: "triple feature"}[n_movies]

    st.subheader("Timing rules")
    offset = st.number_input("Previews before the movie starts (min)", 0, 45,
                             DEFAULT_PREVIEW_OFFSET, step=5,
                             help="A 6:00 PM showtime is treated as starting at 6:25 PM.")
    buffer_min = st.number_input("Minimum time between movies (min)", 0, 60, 15, step=5,
                                 help="Time to walk between auditoriums, restroom, refills. "
                                      "Measured from the end of one movie to the start of the next "
                                      "movie, after its previews.")
    max_wait = st.slider("Longest wait allowed between movies (min)", 15, 300, 30, step=15)
    include_sold_out = st.checkbox("Include sold-out showtimes", value=False)
    include_excluded = st.checkbox("Include showtimes AMC marks 'Excluded from A-List'", value=True,
                                   help="Only the website scrape can see this label.")
    # Times are minutes after midnight of the chosen day; values past 1440 are after midnight.
    earliest_opts = list(range(6 * 60, 24 * 60, 30))            # 6:00 AM – 11:30 PM
    earliest_min = st.selectbox("Earliest showtime", earliest_opts,
                                index=earliest_opts.index(9 * 60), format_func=clock_label)
    latest_opts = [None] + list(range(12 * 60, 28 * 60 + 1, 30))  # 12:00 PM – 4:00 AM
    latest_min = st.selectbox("Last movie must end by", latest_opts, index=0,
                              format_func=lambda m: "No limit" if m is None else clock_label(m))

    st.subheader("Rotten Tomatoes")
    show_rt = st.checkbox("Show critic 🍅 and audience 🍿 scores", value=True)
    rt_live = st.checkbox("Live lookups (fresh scores + Gemini summaries)", value=True, disabled=not show_rt,
                          help="Reads rottentomatoes.com. With openai_api_key (your Google key) in secrets, "
                               "Gemini writes the likes/dislikes for every movie, demo movies included; "
                               "if a page can't be read, the built-in summary is used.")
    if show_rt and rt_live:
        st.caption(f"Review summaries: Gemini · {rt_client.GEMINI_MODEL} (built-in as fallback)" if gemini_key()
                   else "Review summaries: built-in. Add your Google key as openai_api_key in secrets "
                        "to have Gemini write them.")

    show_bo = st.checkbox("Show box office and flop/hit verdict", value=True,
                          help="Budget and worldwide gross from Wikipedia. Breakeven is about 2.5x the budget; "
                               "movies still in theatres are judged on a projected final gross.")

    st.subheader("Area")
    radius = st.slider("Search radius around ZIP (miles)", 1, 50, 10,
                       help="Theatres inside the ZIP are always included.")


def plan(showings: list[Showing], day: date, movies=None) -> PlanResult:
    start_of_day = datetime.combine(day, time(0, 0))
    latest_end = None if latest_min is None else start_of_day + timedelta(minutes=latest_min)
    return build_itineraries(
        showings, offset=offset, buffer_min=buffer_min, max_wait_min=max_wait, n_movies=n_movies,
        movies=movies, include_sold_out=include_sold_out,
        include_alist_excluded=include_excluded,
        earliest_listed=start_of_day + timedelta(minutes=earliest_min), latest_end=latest_end,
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
        if len(it.showings) > 1:
            row["Total wait (min)"] = it.total_wait_min
            row["Day length"] = f"{it.span_min // 60}h {it.span_min % 60:02d}m"
        rows.append(row)
    return pd.DataFrame(rows)


def itinerary_detail(it: Itinerary, theatre: Theatre, show_reviews: bool = True):
    st.markdown(f"**Your {FEATURE} at {theatre.name}**")
    cols = st.columns(len(it.showings))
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
            if n < len(it.showings):
                st.write(f"⏳ {it.waits_min[n - 1]} min until the next movie starts")
            info = None
            if show_reviews:
                with st.spinner("Getting reviews…"):
                    info = rt_info(s.movie, summaries=True)
            if info:
                st.markdown(f"**{info.badge}**  " + (f"[Rotten Tomatoes]({info.url})" if info.url else ""))
                if info.likes:
                    st.markdown("👍 " + "; ".join(info.likes))
                if info.dislikes:
                    st.markdown("👎 " + "; ".join(info.dislikes))
                elif info.likes:
                    st.markdown("👎 No common complaints in the reviews")
                if info.likes or info.dislikes:
                    st.caption(f"Summary by {info.summary_by}" if info.summary_by.startswith("Gemini")
                               else "Built-in summary")
                else:
                    st.caption("👍👎 No review summary yet: Rotten Tomatoes hasn't published one "
                               "and no other reviews were found.")
            if show_reviews and show_bo:
                with st.spinner("Checking box office…"):
                    bo = bo_info(s.movie)
                if bo is not None:
                    v = boxoffice.assess(bo)
                    nums = " · ".join(x for x in [
                        f"Budget {boxoffice.money(bo.budget)}" if bo.budget else None,
                        f"Worldwide {boxoffice.money(bo.gross)}" if bo.gross else None] if x)
                    link = f" · [Wikipedia]({bo.url})" if bo.url else ""
                    if nums:
                        st.markdown(f"💰 {nums}{link}")
                    st.markdown(f"{v.emoji} **{v.label}**" + (f" ({v.note})" if v.note else ""))
                    st.caption(v.detail)
            if s.purchase_url:
                st.link_button("Reserve on AMC", s.purchase_url)
    st.caption("Reserve each showtime with A-List in the AMC app or on amctheatres.com.")


def show_results(result: PlanResult, theatre: Theatre, key_prefix: str, day: date):
    if not result.itineraries:
        st.warning(f"No {n_movies}-movie itinerary fits these movies and timing rules. "
                   "Try selecting more movies, a longer wait limit, or a shorter break between movies.")
        return
    n = len(result.itineraries)
    st.success(f"{n:,}{'+' if result.truncated else ''} possible itineraries, "
               + ("sorted by showtime." if n_movies == 1 else "sorted by least time waiting between movies."))
    df = itinerary_table(result.itineraries)
    event = st.dataframe(df, hide_index=True, width="stretch",
                         on_select="rerun", selection_mode="single-row",
                         key=f"{key_prefix}-table", height=min(420, 38 + 35 * len(df)))
    rows = event.selection.rows if event and event.selection else []
    only_one = len(result.itineraries) == 1
    selected = bool(rows) or only_one   # a single itinerary counts as selected
    chosen = result.itineraries[rows[0]] if rows else result.itineraries[0]
    if not selected:
        st.caption("Showing the top itinerary. Click a row to select it and see Rotten Tomatoes "
                   "scores and reviews for each movie.")
    itinerary_detail(chosen, theatre, show_reviews=selected)
    st.download_button("Download itineraries (CSV)", df.to_csv(index=False).encode(),
                       file_name=f"amc_itineraries_{theatre.id}_{day.isoformat()}.csv",
                       mime="text/csv", key=f"{key_prefix}-csv")


# -------------------------------------------------------------------------- main

st.title(f"AMC A-List {FEATURE.title()} Planner")
st.caption(("Finds every showing that fits your timing rules." if n_movies == 1 else f"Builds {n_movies}-movie days at one theatre.") + f" Movies are assumed to start {offset} minutes "
           "after the listed showtime.")

if source == SRC_DEMO:
    st.info("**Demo:** real showtimes saved from amctheatres.com for Chicago (5 theatres near 60660) and "
            "Philadelphia (2 theatres near 19103), Dec 21–26, 2026. Pick a city and date below. To plan other "
            "days or theatres, choose **Saved AMC pages (upload)** in the sidebar.")

if source == SRC_UPLOAD:
    with st.expander("Get showtimes automatically (one-click bookmark)", expanded=True):
        st.markdown(
            "**One-time setup:** drag this button to your browser's bookmarks bar "
            "(show the bar with Ctrl+Shift+B / Cmd+Shift+B):"
        )
        if hasattr(st, "iframe"):  # Streamlit 1.5x+; our own static HTML, not user input
            st.iframe(bookmarklet_link_html(), height=56)
        else:
            components.html(bookmarklet_link_html(), height=56)
        st.markdown(
            "**Each time:**\n"
            "1. Open any page on **amctheatres.com** and click the **AMC Showtimes** bookmark.\n"
            "2. Enter your ZIP and date, click **Find theatres**, tick the theatres, and click "
            "**Get showtimes & download file**.\n"
            "3. Drop the downloaded `amc_showtimes_<date>.json` below.\n\n"
            "It runs in your own browser tab, fetching one theatre at a time."
        )
        with st.popover("Can't drag the button?"):
            st.markdown("Create a new bookmark, name it **AMC Showtimes**, and paste this as its URL. "
                        "Or paste `bookmarklet.js` into the browser console on amctheatres.com.")
            st.code(bookmarklet_url(), language=None, wrap_lines=True)
        st.caption("Pages you saved yourself with Ctrl+S (.html) also work.")
    files = st.file_uploader("Showtimes file from the bookmark (.json) or saved pages (.html)",
                             type=["json", "html", "htm"], accept_multiple_files=True)
    if not files:
        st.stop()

if source in (SRC_UPLOAD, SRC_DEMO):
    # (theatre name, date) -> entry; a later file replaces an earlier copy of the same page
    loaded: dict[tuple[str, date], dict] = {}
    problems: list[str] = []

    def add_page(name: str, html: str, label: str, extra: dict | None = None):
        _, shows, page_day = parse_uploaded_page(html)
        if not shows or page_day is None:
            problems.append(label)
            return
        extra = extra or {}
        name = extra.get("name") or name
        loaded[(name, page_day)] = {"name": name, "shows": shows, "day": page_day, "extra": extra,
                                    "label": label}

    if source == SRC_DEMO:
        if not SAMPLE_FILE.exists():
            st.error("The demo data file is missing: `sample_showtimes.json`. "
                     "Upload it to your repo next to app.py (or in a sample_data folder) and redeploy, "
                     "or choose **Saved AMC pages (upload)** in the sidebar.")
            st.stop()
        pages = sample_pages()
        regions = list(dict.fromkeys(p[0] for p in pages))
        region = st.selectbox("City", regions, key="demo-region") if len(regions) > 1 else regions[0]
        for reg, name, page_day, shows, extra in pages:
            if reg == region:
                loaded[(name, page_day)] = {"name": name, "shows": shows, "day": page_day, "extra": extra,
                                            "label": name}
        files = []

    for f in files:
        text = f.getvalue().decode("utf-8", "ignore")
        if f.name.lower().endswith(".json"):
            try:
                _, entries = scraper_client.load_bundle(text)
            except Exception as e:
                st.error(f"{f.name}: {e}")
                continue
            for e in entries:
                label = e.get("name") or e.get("slug") or "theatre"
                if e.get("error"):
                    problems.append(f"{label} ({e['error']})")
                else:
                    add_page(label, e.get("html", ""), label, e)
        else:
            add_page(scraper_client.page_theatre_name(text), text, f.name)

    if problems:
        st.warning("No showtimes found for: " + ", ".join(dict.fromkeys(problems)) +
                   ". The theatre may be closed or have nothing on that date.")
    if not loaded:
        st.stop()

    all_days = sorted({e["day"] for e in loaded.values()})
    nice = lambda d: d.strftime("%a, %b %d").replace(" 0", " ")
    if len(all_days) > 1:
        counts = {d: sum(1 for e in loaded.values() if e["day"] == d) for d in all_days}
        day = st.selectbox("Date", all_days, format_func=lambda d: f"{nice(d)} · {counts[d]} theatre(s)",
                           help="Your files cover more than one date. Pick the day to plan.")
    else:
        day = all_days[0]

    theatres = []
    for e in sorted((e for e in loaded.values() if e["day"] == day),
                    key=lambda e: (e["extra"].get("distance") is None, e["extra"].get("distance") or 0, e["name"])):
        x = e["extra"]
        t = Theatre(id=f"upload-{len(UPLOADED)}", name=e["name"], address=x.get("address") or e["label"],
                    city="", state="", postal_code=str(x.get("postalCode") or "")[:5],
                    lat=x.get("latitude"), lon=x.get("longitude"), distance_mi=x.get("distance"))
        UPLOADED[t.id] = e["shows"]
        theatres.append(t)

    st.caption(("Sample data" if source == SRC_DEMO else f"{len(files)} file(s)") + f" · {len(loaded)} theatre page(s) across {len(all_days)} date(s) · "
               f"planning {len(theatres)} theatre(s) on {day:%A, %B %d}.".replace(" 0", " "))
else:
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
    theatre = st.selectbox(f"Theatre for your {FEATURE}", checked,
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
    if len(selected) < n_movies:
        st.info(f"Select at least {n_movies} movie{'s' if n_movies > 1 else ''}.")
        st.stop()
    show_results(plan(showings, day, selected), theatre, f"custom-{theatre.id}", day)

# ------------------------------------------------------------------ auto mode
else:
    st.subheader(f"All {FEATURE}s on {day:%A, %B %d}".replace(" 0", " "))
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
            ("Showings" if n_movies == 1 else "Itineraries"):
                f"{len(res.itineraries):,}{'+' if res.truncated else ''}",
            **({"Movies": len({it.movies[0] for it in res.itineraries}),
                "First showing": (f"{best.movies[0]} at {fmt_time(best.first_listed)}" if best else "—")}
               if n_movies == 1 else
               {"Best plan": " → ".join(best.movies) if best else "—",
                "Best plan time": f"{fmt_time(best.first_listed)}–{fmt_time(best.finish)}" if best else "—",
                "Best plan wait (min)": best.total_wait_min if best else None}),
        })
        progress.progress((i + 1) / len(theatres), text=f"Checked {t.name}")
    progress.empty()

    st.dataframe(pd.DataFrame(summaries), hide_index=True, width="stretch")

    with_plans = [t for t in theatres if results[t.id].itineraries]
    if not with_plans:
        st.warning(f"No theatre nearby has a {n_movies}-movie itinerary that fits on this date.")
        st.stop()
    theatre = st.selectbox("See every itinerary for", with_plans,
                           format_func=lambda t: f"{t.label} · {len(results[t.id].itineraries):,} itineraries",
                           key="auto-theatre")
    show_results(results[theatre.id], theatre, f"auto-{theatre.id}", day)
