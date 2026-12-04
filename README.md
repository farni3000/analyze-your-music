# Last.fm Weekly Listening Analyzer

This app builds a weekly listening report from Last.fm, includes Album of the Year weekly release highlights, and can add recommendations when the Last.fm API source is enabled.

Since December 2026 Last.fm's read API requires a Pro subscription. The default
data source is therefore the **Last.fm website**, read through a dedicated
logged-in Chrome profile. The old API code is still available via
`LASTFM_DATA_SOURCE=api` if you have Last.fm Pro.

## Runtime

- Language/runtime: Python 3.9+
- Main dependencies: `requests`, `beautifulsoup4`, `selenium`, `undetected-chromedriver`
- Output: markdown report files in `reports/`
- Optional email delivery through Gmail SMTP

## Features

- Weekly summary of your listening period (rolling last 7 days to now)
- Top artists, top albums, top tracks, weekday activity, top taste tags
- Top 8 most-reviewed releases from Album of the Year
- AOTY genre tags for the metal filter (replaces the Last.fm tags)
- Rate Your Music enrichment: adds the RYM average score and rating count per release
- Incremental scrobble sync into a local store, based on the existing long-term
  artist history in `.listening_history.json`
- New-release highlighting when you've listened to that artist at least 3 times
- RYM highlighting: score at least `3.6` (highlight) / `3.8` (super) and at least `1000` (highlight) / `2000` (super) ratings
- Friday scheduler mode with configurable run time (default `19:00`)
- Optional email delivery when a report is generated
- Optional LLM-based recommendations (only with the Last.fm API source)

## Setup

1. Install dependencies:

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

2. Configure environment:

```bash
cp .env.example .env
```

3. Fill `.env`:

```bash
LASTFM_USERNAME=your_lastfm_username
LASTFM_DATA_SOURCE=web
LASTFM_PROFILE_DIR=.lastfm_profile
LASTFM_TIMESTAMP_OFFSET_MINUTES=-60
LASTFM_DISPLAY_TIMEZONE=
SCROBBLE_STORE_PATH=.scrobbles.jsonl
LASTFM_SYNC_STATE_PATH=.lastfm_sync_state.json
LASTFM_SYNC_ENABLED=true
LASTFM_SYNC_LOOKBACK_DAYS=30
LASTFM_SYNC_MAX_PAGES=150
LASTFM_SYNC_TIMEOUT_SECONDS=40
APP_TIMEZONE=Europe/Berlin
OUTPUT_DIR=reports
LOW_HISTORY_THRESHOLD=2
RECOMMENDATION_LIMIT=4
RECOMMENDATIONS_ENABLED=false
FRIDAY_RUN_HOUR=19
FRIDAY_RUN_MINUTE=0
AOTY_BASE_URL=https://www.albumoftheyear.org
AOTY_BROWSER_ENABLED=true
AOTY_BROWSER_HEADLESS=false
AOTY_BROWSER_TIMEOUT_SECONDS=40
AOTY_GENRES_ENABLED=true
AOTY_GENRES_CACHE_PATH=.aoty_genres.json
RYM_ENABLED=true
RYM_BROWSER_TIMEOUT_SECONDS=40
RYM_MAX_ARTIST_LOOKUPS=15
LLM_ENABLED=true
LLM_PROVIDER=ollama
LLM_API_KEY=
LLM_MODEL=gpt-4.1-mini
OLLAMA_BASE_URL=http://localhost:11434
OLLAMA_MODEL=LLaMA3.2:1B
LLM_TIMEOUT_SECONDS=60
LISTENING_HISTORY_PATH=.listening_history.json
LISTENING_HISTORY_REFRESH_DAYS=30
RELEASE_HIGHLIGHT_MIN_ARTIST_LISTENS=3

EMAIL_ENABLED=false
EMAIL_FROM=your_gmail_address@gmail.com
EMAIL_TO=recipient@example.com
SMTP_HOST=smtp.gmail.com
SMTP_PORT=465
SMTP_USERNAME=your_gmail_address@gmail.com
SMTP_PASSWORD=your_gmail_app_password
```

`LASTFM_API_KEY` is only needed when `LASTFM_DATA_SOURCE=api`.

4. Log in to Last.fm once in the dedicated Chrome profile:

```bash
python -m src.main --lastfm-login
```

A Chrome window opens. Log in normally; the window closes automatically once
the login is detected. The profile is stored in `.lastfm_profile/` (gitignored).
Your normal Chrome profile is not touched.

## Run

Both report modes go through the start script:

```bash
./run.sh          # Scheduler-Loop (Freitags-Report)
./run.sh --once   # einen Report jetzt erzeugen
```

Generate one report immediately:

```bash
python -m src.main
```

Run as scheduler loop:

```bash
python -m src.main --schedule
```

Other useful commands:

```bash
python -m src.main --sync                 # only sync Last.fm scrobbles
python -m src.main --sync --backfill-since 2026-11-20
python -m src.main --sync --max-pages 200
python -m src.main --lastfm-login         # log in to the dedicated profile
```

Scheduler behavior:

- Checks every minute by default
- Syncs Last.fm scrobbles at report time
- Generates the report on Fridays at or after `FRIDAY_RUN_HOUR:FRIDAY_RUN_MINUTE`
- Runs only once per ISO week (`.report_state.json`)

## Last.fm web sync

Last.fm's public library page only shows the latest 50 scrobbles without a
login. With the dedicated logged-in profile the app can paginate and backfill.
The sync writes to `.scrobbles.jsonl`; the existing
`.listening_history.json` remains the long-term baseline, so the artist counts
in the report are baseline + new scrobbles.

The first report automatically backfills from the baseline timestamp in
`.listening_history.json`. The report's `## Debug` section shows the sync
status and how much of the 7-day window is covered. If the window is only
partially covered, run a backfill:

```bash
python -m src.main --sync --backfill-since 2026-11-20
```

Without a logged-in profile only the latest 50 scrobbles are fetched and the
report warns about incomplete coverage.

Roon currently writes scrobbles about one hour in the future. The default
`LASTFM_TIMESTAMP_OFFSET_MINUTES=-60` corrects that. If Roon changes its
behaviour, adjust or remove the offset.

## AOTY tags and the metal filter

The metal / graying filter no longer depends on the Last.fm API. After the
AOTY release list is filtered, the app loads the AOTY album pages of the
remaining releases and reads their JSON-LD `genre` values (for example
`Black Metal`, `Alternative Rock`, `Neo-Psychedelia`). Those genres are used
as tags with `tag_source=aoty`; the existing `METAL_TAG_KEYWORDS` matching is
unchanged. Genres are cached in `.aoty_genres.json` (gitignored).

If an AOTY page has no genre, the release simply has no tags; the report still
works. Set `AOTY_GENRES_ENABLED=false` to skip the extra album-page fetches.

## AOTY browsing notes

Album of the Year is behind a Cloudflare challenge, so the AOTY fetch drives a
real (headed) Chrome via `undetected-chromedriver`. Keep
`AOTY_BROWSER_HEADLESS=false`, otherwise it stays on the challenge.

On Apple Silicon the app selects the `mac-arm64` ChromeDriver, pins it to the
installed Chrome major version, and re-signs the patched driver, so Rosetta is
not required. If AOTY suddenly returns nothing after a macOS or Chrome update,
check the `## Debug` section of the newest report: the browser fallback status
and any driver error are recorded there.

## Rate Your Music notes

The RYM section adds an `RYM Score` and `RYM Ratings` column next to the AOTY
scores. RYM is behind Cloudflare too, and its direct `/release/` pages answer
automation with HTTP 503, so the scores come from pages that do render:

1. the `/new-music/` feed is fetched once and matched by artist + album;
2. for the remaining releases, each artist's discography page (`/artist/<slug>/`)
   is fetched and the album is matched against the per-release average rating.

Both steps reuse the same headed `undetected-chromedriver` browser as AOTY
(`RYM_ENABLED=true` requires `AOTY_BROWSER_ENABLED=true`). Because each artist
lookup is a separate browser launch, enrichment is the slowest part of a run
(roughly 20-70 s per unmatched artist). Cap it with `RYM_MAX_ARTIST_LOOKUPS`
(default `15`); set `RYM_ENABLED=false` to skip it entirely. Releases without a
RYM match are shown as `rym: n/a [0]`.

The RYM cells use the same two highlight levels as the AOTY columns: an orange
highlight (`metric-hit`) from a score of `3.6` and `1000` ratings, a stronger
"super" highlight (`score-hot`) from `3.8` and `2000` ratings. In the markdown
report the levels are marked with `*` (highlight) and `**` (super).

## Recommendations

Album recommendations need the Last.fm API (similar artists and top albums).
They are disabled by default and the section is omitted from the markdown and
HTML report. The code is kept for later:

```bash
LASTFM_DATA_SOURCE=api
RECOMMENDATIONS_ENABLED=true
```

With `LASTFM_DATA_SOURCE=web` and `RECOMMENDATIONS_ENABLED=true`, the report
notes that recommendations are skipped because they require the API.

## Gmail notes

For Gmail SMTP you should use an App Password (not your regular account password). This requires 2-Step Verification enabled on your Google account.

## Copying releases into Roon

Roon has no URL scheme for artist or album pages, so the report cannot deep-link
into Roon. The HTML email keeps each release's artist and album in one cell
(`Artist – Album`); the album title links to the AOTY page.

## LLM notes

- Default setup uses local Ollama (`LLM_PROVIDER=ollama`) and calls `http://localhost:11434/api/chat`.
- The LLM is only used for recommendations. With `RECOMMENDATIONS_ENABLED=false`
  the report does not call it.
- When enabled (API source), the prompt includes this week's listening profile,
  a random sample from your long-term history, and candidate albums from
  Last.fm similarity expansion.
- After LLM selection, albums are filtered out when your album playcount is
  greater than 20.
- You can still switch to OpenAI by setting `LLM_PROVIDER=openai` and adding `LLM_API_KEY`.

## Runtime files

These files are local and gitignored:

- `.scrobbles.jsonl` – incremental synced scrobbles
- `.lastfm_sync_state.json` – last sync status and range
- `.aoty_genres.json` – AOTY genre cache
- `.lastfm_profile/` – dedicated Chrome profile with the Last.fm session
- `.listening_history.json` – long-term artist-count baseline
- `reports/` – generated reports
- `.report_state.json` – scheduler state

The `.lastfm_profile/` directory contains a logged-in Last.fm session. Treat it
like a password and do not commit or share it.
