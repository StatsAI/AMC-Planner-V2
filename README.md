# AMC A-List Double / Triple Feature Planner — v2

A Streamlit app that plans a single movie, a double feature or a triple feature at one AMC theatre. Choose the size under "Movies per itinerary" in the sidebar.

## Modes
- **Custom**: enter a ZIP and date. Check which nearby theatres to consider, pick one from the dropdown, check the movies you're willing to see (at least 3). You get every valid 3-movie plan.
- **Auto**: just a ZIP and date. Every nearby theatre is checked, with a summary (count and best plan per theatre), and you can browse every itinerary for any theatre.

## Timing rules (sidebar)
- A movie starts **25 minutes after its listed showtime** (adjustable). A 6:00 PM show starts at 6:25 PM.
- The next movie's real start must come after the previous movie ends, plus an optional break.
- Each plan has 3 different movies. Plans are sorted by least waiting.
- There are also settings for the longest allowed wait, sold-out showtimes, the earliest showtime and the latest end time.

## Data
- **Demo (sample showtimes)**, the default: real showtimes saved from amctheatres.com for Dec 21–26, 2026: Chicago (5 theatres near 60660: Village Crossing 18, NEWCITY 14, 600 North Michigan 9, Galewood Crossings 14, River East 21) and Philadelphia (2 theatres near 19103: DINE-IN Fashion District 8, Broadstreet 7). Pick a city and a date. Stored pre-parsed in `sample_showtimes.json` (main folder or `sample_data/`).
- **Saved AMC pages (upload)**, the default. In the app, drag the **AMC Showtimes** button to your bookmarks bar once. Then, on any amctheatres.com page, click it, enter a ZIP and date, tick theatres, and it downloads `amc_showtimes_<date>.json`. Drop that file into the app. It runs in your own browser tab (`bookmarklet.js`), one theatre at a time. Pages saved with Ctrl+S (.html) also work.
- **amctheatres.com (scrape)**, the default in v2: needs no key. Theatres come from the JSON search the site's own "Find a Theatre" box uses (`/api/theatres/search?q=<ZIP>`). Showtimes come from each theatre's public showtimes page (`/movie-theatres/<market>/<theatre>/showtimes?date=YYYY-MM-DD`), parsed by `scraper_client.py`. It also picks up AMC's "Excluded from A-List" labels, which are filtered out by default, and "Almost Full" flags. It breaks if AMC changes its page markup, and the site may refuse automated requests. It does not try to get around bot protection.
- **Live**: uses the official AMC API (`api.amctheatres.com`, vendor key in the `X-AMC-Vendor-Key` header). Request a key at https://developers.amctheatres.com, then set `AMC_VENDOR_KEY` in `.streamlit/secrets.toml`, as an env var, or in the sidebar.
- Theatres are matched by ZIP code plus a radius around it (default 10 miles). ZIP-to-location lookup uses `pgeocode`, which downloads a small dataset the first time it runs.

## Run
```bash
pip install -r requirements.txt
streamlit run app.py
pytest tests        # planner unit tests
```

## Rotten Tomatoes scores
Each movie shows its critic score (🍅 Tomatometer) and audience score (🍿 Popcornmeter) in the movie checklist and the itinerary table. Each itinerary card also shows short likes (👍) and dislikes (👎) and links to the Rotten Tomatoes page.
- `rt_data.json` holds scores checked on Dec 19, 2026 for every demo movie, plus short likes/dislikes written in our own words (not Rotten Tomatoes text).
- Other titles are looked up live on rottentomatoes.com (`rt_client.py`). Gemini summarizes the newest critic and audience reviews on Rotten Tomatoes (up to 60 each, read 20 at a time; critic reviews are marked positive or negative). If Rotten Tomatoes rate-limits a later page, the reviews already read are used. If those can't be read, it uses Rotten Tomatoes' consensus blurbs, then the "Critical response" section of the movie's Wikipedia article. The card says which source was used. Review text is only sent to Gemini; it is never shown or stored. Gemini (`gemini-robotics-er-2-preview` via `langchain_google_genai`, same setup as the image-search app) writes 1–2 short likes and dislikes for every movie, demo movies included, from each movie's Rotten Tomatoes page read at runtime. If a page can't be read, the built-in summary is used, and each card says which one you're seeing. Put your Google key in secrets as `openai_api_key = "..."`. If the site refuses the request, scores show as "—".
- Mystery screenings like "AMC Scream Unseen" are skipped. Turn scores off in the sidebar under "Rotten Tomatoes".

## Box office and flop/hit verdict
After you select an itinerary, each card shows the movie's production budget and worldwide gross, with a verdict (`boxoffice.py`):
- **Source:** the film's Wikipedia infobox, read through the free MediaWiki API (no key). Figures for the demo movies as of Dec 20, 2026 are in `boxoffice_data.json`. Live numbers are fetched for the selected cards when Wikipedia is reachable, and are cached for 6 hours.
- **Breakeven ≈ 2.5× budget** worldwide, a common rule of thumb covering marketing and the theatres' share of ticket sales. Verdicts: 💣 flop (< 1×), ⚠️ money-loser (1–2.5×), ✅ hit (2.5–4×), 🚀 big hit (≥ 4×).
- **New releases:** judged on a projected final gross, which is the gross so far times a multiplier for how long the film has been out (2.5× after an opening weekend, shrinking to ~1× after two months). Holiday releases play longer: Christmas-season openings (Dec 10 – Jan 3) use ~3.5× and the Thanksgiving window (Nov 15 – Dec 9) ~2.9×. Projections from the first 10 days are labeled "early estimate".
- **Re-releases** (Elf, Gremlins…) are judged on their original run. A movie with no public budget, no box office yet, or not yet released says so instead of guessing.
