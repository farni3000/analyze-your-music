from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime
from zoneinfo import ZoneInfo

from .aoty import fetch_aoty_genres, fetch_top_weekly_releases, normalize_album_key
from .analyzer import current_week_window, summarize_tracks, summarize_week
from .config import load_config
from .emailer import send_report_email
from .lastfm import LastFMClient
from .lastfm_web import SyncResult, lastfm_login, parse_since, sync_scrobbles
from .listening_history import (
    artist_listen_count,
    get_artist_listen_counts,
    get_artist_listen_counts_from_store,
)
from .recommender import recommend_albums
from .report import render_email_html, render_markdown, write_report
from .rym import get_rym_ratings
from .scrobble_store import ScrobbleStore


STATE_FILE = ".report_state.json"

METAL_TAG_KEYWORDS = (
    "metal",
    "doom",
    "sludge",
    "stoner",
    "grunge",
    "djent",
    "grindcore",
    "deathcore",
)

ALBUM_TAG_LIMIT = 50
ARTIST_TAG_LIMIT = 20

RYM_SCORE_HIGHLIGHT = 3.6
RYM_SCORE_SUPER = 3.8
RYM_RATINGS_HIGHLIGHT = 1000
RYM_RATINGS_SUPER = 2000


def _merge_tags(*tag_lists: list[str]) -> list[str]:
    merged: list[str] = []
    seen: set[str] = set()
    for tags in tag_lists:
        for tag in tags:
            cleaned = str(tag).strip()
            key = cleaned.lower()
            if not key or key in seen:
                continue
            seen.add(key)
            merged.append(cleaned)
    return merged


def _is_metal_tagged(tags: list[str]) -> bool:
    for tag in tags:
        normalized = str(tag).lower()
        if any(keyword in normalized for keyword in METAL_TAG_KEYWORDS):
            return True
    return False


def _parse_float(value: object) -> float:
    try:
        return float(str(value).strip())
    except (TypeError, ValueError):
        return 0.0


def _parse_int(value: object) -> int:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return 0


def _release_flags(release: dict, artist_listen_counts: dict[str, int]) -> dict[str, bool]:
    artist = str(release.get("artist", "")).strip()
    artist_plays = artist_listen_count(artist_listen_counts, artist)
    user_score = _parse_float(release.get("user_score", ""))
    critic_score = _parse_float(release.get("critic_score", ""))
    user_reviews = _parse_int(release.get("user_review_count", release.get("review_count", 0)))
    critic_reviews = _parse_int(release.get("critic_review_count", 0))
    artist_rule = artist_plays > 10
    user_rule = user_score > 78 and user_reviews > 30
    critic_rule = critic_score > 77 and critic_reviews > 5
    big_reviews_rule = user_reviews > 800
    return {
        "artist_rule": artist_rule,
        "user_rule": user_rule,
        "critic_rule": critic_rule,
        "big_reviews_rule": big_reviews_rule,
    }


def _annotate_and_filter_releases(
    client: LastFMClient | None,
    releases: list[dict],
    artist_listen_counts: dict[str, int],
) -> list[dict]:
    tags_cache: dict[str, tuple[list[str], str]] = {}
    out: list[dict] = []
    for release in releases:
        artist = str(release.get("artist", "")).strip()
        album = str(release.get("album", "")).strip()
        flags = _release_flags(release, artist_listen_counts)
        include = any(flags.values())
        if not include:
            continue

        key = normalize_album_key(artist, album)
        cached = tags_cache.get(key)
        if cached is None:
            album_tags: list[str] = []
            artist_tags: list[str] = []
            if client is not None:
                if artist and album:
                    try:
                        album_tags = client.get_album_tags(artist, album, limit=ALBUM_TAG_LIMIT)
                    except Exception:
                        album_tags = []
                if artist:
                    try:
                        artist_tags = client.get_artist_tags(artist, limit=ARTIST_TAG_LIMIT)
                    except Exception:
                        artist_tags = []
            tags = _merge_tags(album_tags, artist_tags)
            if album_tags and artist_tags:
                source = "album+artist"
            elif album_tags:
                source = "album"
            elif artist_tags:
                source = "artist"
            else:
                source = "none"
            cached = (tags, source)
            tags_cache[key] = cached
        tags, source = cached
        has_metal_tag = _is_metal_tagged(tags)

        row = dict(release)
        row["artist_plays"] = artist_listen_count(artist_listen_counts, artist)
        row["highlight_artist_plays"] = flags["artist_rule"]
        row["highlight_artist_plays_super"] = row["artist_plays"] > 1000
        row["highlight_user_score"] = flags["user_rule"]
        row["highlight_user_reviews"] = flags["big_reviews_rule"]
        row["highlight_critic_score"] = flags["critic_rule"]
        row["highlight_critic_reviews"] = flags["critic_rule"]
        row["is_metal_tagged"] = has_metal_tag
        row["tags"] = tags
        row["tag_source"] = source
        out.append(row)
    return out


def _attach_aoty_genres(
    releases: list[dict],
    *,
    browser_enabled: bool,
    browser_headless: bool,
    browser_timeout_seconds: int,
    cache_path: str,
) -> str:
    if not releases:
        return "empty"
    try:
        genre_map = fetch_aoty_genres(
            releases,
            browser_enabled=browser_enabled,
            browser_headless=browser_headless,
            browser_timeout_seconds=browser_timeout_seconds,
            cache_path=cache_path,
        )
    except Exception as exc:
        for row in releases:
            row["tags"] = []
            row["tag_source"] = "none"
            row["is_metal_tagged"] = False
        return f"error: {type(exc).__name__}: {exc}"

    matched = 0
    for row in releases:
        url = str(row.get("url", "")).strip()
        genres = genre_map.get(url, [])
        row["tags"] = list(genres)
        row["tag_source"] = "aoty" if genres else "none"
        row["is_metal_tagged"] = _is_metal_tagged(genres)
        if genres:
            matched += 1
    return f"ok ({matched}/{len(releases)} with genres)"


def _scrobble_coverage(store: ScrobbleStore, window) -> str:
    scrobbles = store.between(window.start, window.end)
    if not scrobbles:
        return "0.0/7.0 days"
    start_ts = int(window.start.timestamp())
    end_ts = int(window.end.timestamp())
    first = min(item.uts for item in scrobbles)
    last = max(item.uts for item in scrobbles)
    covered = max(0, min(last, end_ts) - max(first, start_ts))
    total = max(1, end_ts - start_ts)
    return f"{covered / 86400:.1f}/{total / 86400:.1f} days"


def _sync_debug_note(result: SyncResult) -> str:
    note = (
        f"Last.fm sync: {result.status} "
        f"(fetched={result.fetched}, new={result.added}, pages={result.pages})"
    )
    if result.error:
        note += f" | {result.error.splitlines()[-1][:300]}"
    return note


def _attach_rym_ratings(releases: list[dict], lookup: dict[str, dict]) -> None:
    for row in releases:
        key = normalize_album_key(str(row.get("artist", "")), str(row.get("album", "")))
        match = lookup.get(key, {})
        row["rym_score"] = str(match.get("score", "")).strip()
        row["rym_rating_count"] = int(match.get("count", 0) or 0)
        row["rym_url"] = str(match.get("url", "")).strip()
        row["rym_album"] = str(match.get("album", "")).strip()
        row["rym_source"] = str(match.get("source", "")).strip()


def _annotate_rym_highlights(releases: list[dict]) -> None:
    for row in releases:
        score = _parse_float(row.get("rym_score", ""))
        count = _parse_int(row.get("rym_rating_count", 0))
        row["highlight_rym_score"] = score >= RYM_SCORE_HIGHLIGHT
        row["highlight_rym_score_super"] = score >= RYM_SCORE_SUPER
        row["highlight_rym_ratings"] = count >= RYM_RATINGS_HIGHLIGHT
        row["highlight_rym_ratings_super"] = count >= RYM_RATINGS_SUPER


def _enrich_recommendations_with_aoty(
    recommendations: list[dict],
    weekly_releases: list[dict],
) -> list[dict]:
    lookup: dict[str, dict] = {}
    for row in weekly_releases:
        key = normalize_album_key(str(row.get("artist", "")), str(row.get("album", "")))
        if not key or key == "::":
            continue
        current = lookup.get(key)
        if current is None:
            lookup[key] = row
            continue
        current_score = str(current.get("user_score", "")).strip()
        next_score = str(row.get("user_score", "")).strip()
        if (not current_score and next_score) or (
            str(current.get("url", "")).strip() == "" and str(row.get("url", "")).strip() != ""
        ):
            lookup[key] = row

    enriched: list[dict] = []
    for rec in recommendations:
        rec_row = dict(rec)
        key = normalize_album_key(str(rec_row.get("artist", "")), str(rec_row.get("album", "")))
        match = lookup.get(key, {})
        rec_row["aoty_user_score"] = str(match.get("user_score", "")).strip() or "n/a"
        rec_row["aoty_url"] = str(match.get("url", "")).strip()
        enriched.append(rec_row)
    return enriched


def _drop_recommendations_in_release_section(
    recommendations: list[dict],
    weekly_releases: list[dict],
    limit: int,
) -> list[dict]:
    release_keys = {
        normalize_album_key(str(row.get("artist", "")), str(row.get("album", "")))
        for row in weekly_releases
    }
    release_keys.discard("::")

    out: list[dict] = []
    seen: set[str] = set()
    for rec in recommendations:
        key = normalize_album_key(str(rec.get("artist", "")), str(rec.get("album", "")))
        if not key or key == "::":
            continue
        if key in release_keys:
            continue
        if key in seen:
            continue
        seen.add(key)
        out.append(rec)
        if len(out) >= limit:
            break
    return out


def run_once(max_pages: int | None = None) -> str:
    config = load_config()
    window = current_week_window(config.timezone)
    data_source = config.lastfm_data_source
    client: LastFMClient | None = None
    store: ScrobbleStore | None = None
    sync_result = SyncResult(status="skipped")
    history_stats: dict = {}

    if data_source == "api":
        client = LastFMClient(config.api_key, config.username, config.base_url)
        summary, week_tracks = summarize_week(client, window)
        try:
            artist_listen_counts, _ = get_artist_listen_counts(
                client,
                history_path=config.listening_history_path,
                refresh_days=config.listening_history_refresh_days,
            )
        except Exception:
            artist_listen_counts = {}
    else:
        store = ScrobbleStore(config.scrobble_store_path)
        if config.lastfm_sync_enabled:
            sync_result = sync_scrobbles(config, store, max_pages=max_pages)
        else:
            sync_result = SyncResult(status="disabled")
        week_tracks = [
            item.as_lastfm_track() for item in store.between(window.start, window.end)
        ]
        summary, week_tracks = summarize_tracks(week_tracks, window)
        try:
            artist_listen_counts, history_stats = get_artist_listen_counts_from_store(
                store,
                config.listening_history_path,
            )
        except Exception:
            artist_listen_counts = {}
            history_stats = {}

    aoty_status = "ok"
    try:
        weekly_releases_all = fetch_top_weekly_releases(
            aoty_base_url=config.aoty_base_url,
            limit=200,
            browser_enabled=config.aoty_browser_enabled,
            browser_headless=config.aoty_browser_headless,
            browser_timeout_seconds=config.aoty_browser_timeout_seconds,
        )
        if not weekly_releases_all:
            aoty_status = "empty (blocked or no releases)"
    except Exception as exc:
        weekly_releases_all = []
        aoty_status = f"error: {type(exc).__name__}: {exc}"

    weekly_releases = _annotate_and_filter_releases(
        client=client,
        releases=weekly_releases_all,
        artist_listen_counts=artist_listen_counts,
    )
    aoty_genre_status = "disabled"
    if data_source == "web" and config.aoty_genres_enabled:
        aoty_genre_status = _attach_aoty_genres(
            weekly_releases,
            browser_enabled=config.aoty_browser_enabled,
            browser_headless=config.aoty_browser_headless,
            browser_timeout_seconds=config.aoty_browser_timeout_seconds,
            cache_path=config.aoty_genres_cache_path,
        )

    rym_status = "disabled"
    rym_stats: dict = {}
    if config.rym_enabled:
        rym_requests = [
            (str(row.get("artist", "")), str(row.get("album", ""))) for row in weekly_releases
        ]
        try:
            rym_lookup, rym_stats = get_rym_ratings(
                rym_requests,
                browser_enabled=config.aoty_browser_enabled,
                browser_headless=config.aoty_browser_headless,
                browser_timeout_seconds=config.rym_browser_timeout_seconds,
                max_artist_lookups=config.rym_max_artist_lookups,
            )
            rym_status = str(rym_stats.get("status", "ok"))
        except Exception as exc:
            rym_lookup = {}
            rym_status = f"error: {type(exc).__name__}: {exc}"
        _attach_rym_ratings(weekly_releases, rym_lookup)
        _annotate_rym_highlights(weekly_releases)

    recommendations: list[dict] = []
    recommendations_status = "disabled"
    if config.recommendations_enabled:
        if client is None:
            recommendations_status = "skipped (requires LASTFM_DATA_SOURCE=api)"
        else:
            recommendation_fetch_limit = max(
                config.recommendation_limit * 3,
                config.recommendation_limit + 8,
            )
            recommendations = recommend_albums(
                client,
                week_tracks=week_tracks,
                weekly_releases=[],
                low_history_threshold=config.low_history_threshold,
                limit=recommendation_fetch_limit,
                llm_enabled=config.llm_enabled,
                llm_provider=config.llm_provider,
                llm_api_key=config.llm_api_key,
                llm_model=config.llm_model,
                ollama_base_url=config.ollama_base_url,
                ollama_model=config.ollama_model,
                llm_timeout_seconds=config.llm_timeout_seconds,
            )
            recommendations = _drop_recommendations_in_release_section(
                recommendations,
                weekly_releases=weekly_releases_all,
                limit=config.recommendation_limit,
            )
            recommendations = _enrich_recommendations_with_aoty(
                recommendations,
                weekly_releases_all,
            )
            recommendations_status = f"enabled ({len(recommendations)})"

    release_page_url = "https://rateyourmusic.com/new-music/"
    debug_notes = [
        f"Last.fm data source: {data_source}",
        f"AOTY base URL: {config.aoty_base_url}",
        f"AOTY fetch: {aoty_status}",
        f"AOTY browser fallback: enabled={config.aoty_browser_enabled} headless={config.aoty_browser_headless} timeout={config.aoty_browser_timeout_seconds}s",
        f"AOTY genres: {aoty_genre_status}",
        f"Releases before filtering: {len(weekly_releases_all)}",
        f"RYM fetch: {rym_status}",
        f"RYM enriched rows: {sum(1 for row in weekly_releases if row.get('rym_score'))}"
        f" of {len(weekly_releases)} (new-music items: {rym_stats.get('new_releases', 0)},"
        f" artist lookups: {rym_stats.get('artist_lookups', 0)})",
        f"LLM enabled: {config.llm_enabled} (provider: {config.llm_provider})",
        f"Email enabled: {config.email_enabled}",
    ]
    if recommendations_status.startswith("skipped"):
        debug_notes.append(f"Recommendations: {recommendations_status}")
    if data_source == "web" and store is not None:
        debug_notes.extend(
            [
                _sync_debug_note(sync_result),
                f"Scrobble store: {len(store.load())} scrobbles, coverage {_scrobble_coverage(store, window)}",
                f"History: baseline artists={history_stats.get('baseline_artists', 0)},"
                f" new scrobbles={history_stats.get('new_scrobbles', 0)}",
                f"Last.fm timestamp offset: {config.lastfm_timestamp_offset_minutes} min",
            ]
        )
    content = render_markdown(
        config.username,
        window,
        summary,
        recommendations,
        weekly_releases=weekly_releases,
        artist_listen_counts=artist_listen_counts,
        release_highlight_min_artist_listens=config.release_highlight_min_artist_listens,
        release_page_url=release_page_url,
        debug_notes=debug_notes,
        recommendations_enabled=config.recommendations_enabled,
    )
    html_content = render_email_html(
        config.username,
        window,
        summary,
        recommendations,
        weekly_releases=weekly_releases,
        artist_listen_counts=artist_listen_counts,
        release_highlight_min_artist_listens=config.release_highlight_min_artist_listens,
        release_page_url=release_page_url,
        recommendations_enabled=config.recommendations_enabled,
    )
    path = write_report(config.output_dir, window, content)
    if config.email_enabled:
        send_report_email(
            config,
            report_path=path,
            report_text_body=content,
            report_html_body=html_content,
        )
    return path


def already_ran_this_week(tz_name: str) -> bool:
    if not os.path.exists(STATE_FILE):
        return False
    with open(STATE_FILE, "r", encoding="utf-8") as f:
        state = json.load(f)
    last_run = state.get("last_run", "")
    if not last_run:
        return False

    tz = ZoneInfo(tz_name)
    now = datetime.now(tz)
    last = datetime.fromisoformat(last_run).astimezone(tz)
    return now.isocalendar()[:2] == last.isocalendar()[:2]


def mark_ran() -> None:
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump({"last_run": datetime.now().isoformat()}, f)


def run_scheduler(check_interval_seconds: int = 60) -> None:
    config = load_config()
    tz = ZoneInfo(config.timezone)
    while True:
        now = datetime.now(tz)
        at_or_after_target = (now.hour, now.minute) >= (config.friday_run_hour, config.friday_run_minute)
        if now.weekday() == 4 and at_or_after_target and not already_ran_this_week(config.timezone):
            try:
                path = run_once()
                mark_ran()
                print(f"Generated weekly report: {path}")
            except Exception as exc:
                print(f"Scheduled run failed: {exc}", file=sys.stderr)
        time.sleep(check_interval_seconds)


def _run_sync(since: str, max_pages: int) -> int:
    config = load_config()
    store = ScrobbleStore(config.scrobble_store_path)
    since_ts = parse_since(since) if since else None
    result = sync_scrobbles(
        config,
        store,
        since_ts=since_ts,
        max_pages=max_pages or None,
    )
    print(
        f"Last.fm sync: {result.status} "
        f"(fetched={result.fetched}, new={result.added}, pages={result.pages})"
    )
    if result.error:
        print(result.error, file=sys.stderr)
    if result.status in {"login_required", "blocked"}:
        print(
            "Bitte einmal `python -m src.main --lastfm-login` ausführen "
            "und im geöffneten Chrome-Fenster einloggen.",
            file=sys.stderr,
        )
    return 0 if result.status in {"ok", "empty", "max_pages"} else 1


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Weekly Last.fm summary, release highlights and optional recommendations."
    )
    parser.add_argument(
        "--schedule",
        action="store_true",
        help="Run as a loop and generate one report every Friday.",
    )
    parser.add_argument(
        "--check-interval-seconds",
        type=int,
        default=60,
        help="Used with --schedule. Number of seconds between checks.",
    )
    parser.add_argument(
        "--sync",
        action="store_true",
        help="Only sync Last.fm scrobbles, do not generate a report.",
    )
    parser.add_argument(
        "--backfill-since",
        default="",
        help="Used with --sync. ISO date/time or Unix timestamp to backfill from.",
    )
    parser.add_argument(
        "--max-pages",
        type=int,
        default=0,
        help="Override the maximum number of Last.fm library pages per run.",
    )
    parser.add_argument(
        "--lastfm-login",
        action="store_true",
        help="Open the dedicated Chrome profile and log in to Last.fm once.",
    )
    args = parser.parse_args()
    if args.max_pages < 0:
        parser.error("--max-pages must be zero or greater.")

    try:
        if args.lastfm_login:
            config = load_config()
            if not lastfm_login(config.lastfm_profile_dir, config.username):
                sys.exit(1)
            return

        if args.sync:
            sys.exit(_run_sync(args.backfill_since, args.max_pages))

        if args.schedule:
            run_scheduler(check_interval_seconds=args.check_interval_seconds)
            return

        path = run_once(max_pages=args.max_pages or None)
        print(f"Generated report: {path}")
    except Exception as exc:
        print(f"Run failed: {exc}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
