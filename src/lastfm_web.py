from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import quote, unquote
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup, Tag

from .config import AppConfig
from .listening_history import history_baseline_timestamp
from .scrobble_store import Scrobble, ScrobbleStore, fallback_scrobble_id

BASE_URL = "https://www.last.fm"

_DATE_FORMATS = (
    "%A %d %b %Y, %I:%M%p",
    "%d %b %Y, %I:%M%p",
    "%A %d %B %Y, %I:%M%p",
    "%d %B %Y, %I:%M%p",
    "%A %d %b %Y, %I:%M:%S%p",
    "%d %b %Y, %I:%M:%S%p",
    "%d %b %Y, %H:%M",
    "%d %B %Y, %H:%M",
)


@dataclass
class SyncResult:
    status: str
    fetched: int = 0
    added: int = 0
    pages: int = 0
    oldest_uts: int | None = None
    newest_uts: int | None = None
    error: str = ""
    final_url: str = ""


@dataclass
class _BrowserResult:
    scrobbles: list[Scrobble]
    status: str
    pages: int = 0
    error: str = ""
    final_url: str = ""


def _parse_timestamp(text: str, display_tz: str, offset_minutes: int) -> int | None:
    cleaned = " ".join((text or "").replace("\xa0", " ").split())
    if not cleaned:
        return None
    cleaned = re.sub(r"(\d+)(st|nd|rd|th)\b", r"\1", cleaned, flags=re.IGNORECASE)
    for fmt in _DATE_FORMATS:
        try:
            parsed = datetime.strptime(cleaned, fmt)
        except ValueError:
            continue
        try:
            tz = ZoneInfo(display_tz) if display_tz else timezone.utc
        except Exception:
            tz = timezone.utc
        localized = parsed.replace(tzinfo=tz) + timedelta(minutes=offset_minutes)
        return int(localized.astimezone(timezone.utc).timestamp())
    return None


def _album_from_row(row: Tag) -> str:
    image = row.select_one("td.chartlist-image img")
    if isinstance(image, Tag):
        alt = str(image.get("alt", "")).strip()
        if alt:
            return alt
    cover = row.select_one("td.chartlist-image a.cover-art")
    if isinstance(cover, Tag):
        href = str(cover.get("href", "")).strip()
        parts = [unquote(part) for part in href.split("/") if part]
        if len(parts) >= 3 and parts[0] == "music":
            album = parts[2].replace("+", " ").strip()
            if album and album != "_":
                return album
    return ""


def parse_library_page(
    html: str,
    *,
    display_tz: str = "",
    offset_minutes: int = 0,
    url: str = "",
) -> list[Scrobble]:
    soup = BeautifulSoup(html, "html.parser")
    scrobbles: list[Scrobble] = []
    for row in soup.select("tr.chartlist-row"):
        classes = row.get("class") or []
        if "chartlist-row--now-scrobbling" in classes:
            continue
        track_link = row.select_one("td.chartlist-name a")
        artist_link = row.select_one("td.chartlist-artist a")
        if not isinstance(track_link, Tag) or not isinstance(artist_link, Tag):
            continue
        track = track_link.get_text(" ", strip=True)
        artist = artist_link.get_text(" ", strip=True)
        if not track or not artist:
            continue

        timestamp_el = row.select_one("td.chartlist-timestamp span[title], td.chartlist-timestamp a")
        raw_timestamp = ""
        if isinstance(timestamp_el, Tag):
            raw_timestamp = str(timestamp_el.get("title", "")).strip()
            if not raw_timestamp:
                raw_timestamp = timestamp_el.get_text(" ", strip=True)
        if not raw_timestamp or "scrobbling now" in raw_timestamp.lower():
            continue
        uts = _parse_timestamp(raw_timestamp, display_tz, offset_minutes)
        if uts is None:
            continue

        album = _album_from_row(row)
        scrobble_id = fallback_scrobble_id(uts, artist, album, track)
        scrobbles.append(
            Scrobble(
                scrobble_id=scrobble_id,
                uts=uts,
                artist=artist,
                album=album,
                track=track,
            )
        )
    return scrobbles


def is_login_page(html: str, url: str = "") -> bool:
    lower = html.lower()
    return (
        "/login" in (url or "").lower()
        or 'name="username_or_email"' in lower
        or "<title>login" in lower
        or "login | last.fm" in lower
    )


def is_blocked_page(html: str) -> bool:
    lower = html.lower()
    return any(
        marker in lower
        for marker in (
            "client challenge",
            "/_fs-ch-",
            "rate limited",
            "temporarily unavailable",
        )
    )


def _opt_int(value: str) -> int | None:
    value = (value or "").strip()
    return int(value) if value else None


def _has_next_page(html: str, page: int) -> bool:
    soup = BeautifulSoup(html, "html.parser")
    next_page = page + 1
    for link in soup.select("a[href]"):
        href = str(link.get("href", ""))
        if re.search(rf"(?:\?|&)page={next_page}(?:&|$)", href):
            return True
        classes = [str(value) for value in (link.get("class") or [])]
        if any("pagination-next" in value for value in classes):
            return True
        if link.get_text(" ", strip=True).lower() == "next" and "page=" in href:
            return True
    return False


def _build_page_url(
    username: str,
    page: int,
    from_ts: int | None,
    to_ts: int | None,
) -> str:
    params: list[str] = []
    if from_ts is not None:
        params.append(f"from={from_ts}")
    if to_ts is not None:
        params.append(f"to={to_ts}")
    if page > 1:
        params.append(f"page={page}")
    query = "&".join(params)
    base = f"{BASE_URL}/user/{quote(username, safe='')}/library"
    return f"{base}?{query}" if query else base


def _load_page(driver: Any, url: str, timeout_seconds: int) -> tuple[str, str]:
    try:
        driver.get(url)
    except Exception:
        return "", url
    deadline = time.time() + timeout_seconds
    html = ""
    while time.time() < deadline:
        time.sleep(0.6)
        try:
            html = driver.page_source or ""
            final_url = str(driver.current_url)
        except Exception:
            html = ""
            final_url = url
        lower = html.lower()
        if "chartlist-row" in lower:
            break
        if is_login_page(html, final_url):
            break
        if "rate limited" in lower or "temporarily unavailable" in lower:
            break
    return html, str(driver.current_url)


def _write_jsonl(path: str, payload: dict[str, Any]) -> None:
    with open(path, "a", encoding="utf-8") as file:
        file.write(json.dumps(payload, ensure_ascii=False) + "\n")
        file.flush()
        os.fsync(file.fileno())


def _sync_worker(
    username: str,
    output_path: str,
    profile_dir: str,
    display_tz: str,
    offset_minutes: int,
    from_ts: int | None,
    to_ts: int | None,
    stop_uts: int | None,
    max_pages: int,
    timeout_seconds: int,
) -> None:
    import traceback

    from .browser_fetch import (
        _detect_chrome_major,
        _kill_orphan_chrome,
        _prepare_chromedriver,
    )

    status = "error"
    error_text = ""
    pages_fetched = 0
    final_url = ""
    driver = None

    _prepare_chromedriver()
    version_main = _detect_chrome_major()

    import undetected_chromedriver as uc

    options = uc.ChromeOptions()
    options.add_argument("--no-first-run")
    options.add_argument("--disable-extensions")
    options.add_argument("--lang=en-US")

    if profile_dir:
        profile_dir = os.path.abspath(profile_dir)
        os.makedirs(profile_dir, mode=0o700, exist_ok=True)
        try:
            os.chmod(profile_dir, 0o700)
        except OSError:
            pass

    try:
        driver = uc.Chrome(
            options=options,
            headless=False,
            use_subprocess=False,
            user_data_dir=profile_dir,
            version_main=version_main,
        )
        try:
            driver.set_page_load_timeout(timeout_seconds)
        except Exception:
            pass
        try:
            driver.execute_cdp_cmd(
                "Emulation.setTimezoneOverride",
                {"timezoneId": display_tz or "UTC"},
            )
        except Exception:
            pass

        page = 1
        range_mode = from_ts is not None or to_ts is not None
        while True:
            if page > max_pages:
                status = "max_pages"
                break
            url = _build_page_url(
                username,
                page,
                from_ts if range_mode else None,
                to_ts if range_mode else None,
            )
            html, final_url = _load_page(driver, url, timeout_seconds)

            if page == 1 and range_mode and (is_login_page(html, final_url) or is_blocked_page(html)):
                range_mode = False
                url = _build_page_url(username, 1, None, None)
                html, final_url = _load_page(driver, url, timeout_seconds)

            if is_login_page(html, final_url):
                status = "login_required"
                break
            if is_blocked_page(html):
                status = "blocked"
                error_text = f"Blocked page at {final_url}"
                break

            page_scrobbles = parse_library_page(
                html,
                display_tz=display_tz,
                offset_minutes=offset_minutes,
                url=final_url,
            )
            if from_ts is not None:
                page_scrobbles = [item for item in page_scrobbles if item.uts >= from_ts]
            if not page_scrobbles:
                status = "empty" if page == 1 else "ok"
                break

            for scrobble in page_scrobbles:
                payload = scrobble.to_dict()
                payload["type"] = "scrobble"
                _write_jsonl(output_path, payload)
            pages_fetched += 1

            oldest_uts = min(item.uts for item in page_scrobbles)
            if stop_uts is not None and oldest_uts <= stop_uts:
                status = "ok"
                break
            if page >= max_pages:
                status = "max_pages"
                break

            if not _has_next_page(html, page):
                status = "ok"
                break
            page += 1
    except Exception:
        error_text = traceback.format_exc()
        status = "error"
    finally:
        try:
            _write_jsonl(
                output_path,
                {
                    "type": "status",
                    "status": status,
                    "pages": pages_fetched,
                    "error": error_text.strip()[-2000:],
                    "final_url": final_url,
                },
            )
        except Exception:
            pass
        try:
            if driver is not None:
                driver.quit()
        except Exception:
            pass
        _kill_orphan_chrome(f"user-data-dir={profile_dir}" if profile_dir else "")
        try:
            sys.stdout.flush()
            sys.stderr.flush()
        except Exception:
            pass
        os._exit(0)


def _login_worker(profile_dir: str, username: str, output_path: str) -> None:
    from .browser_fetch import (
        _detect_chrome_major,
        _kill_orphan_chrome,
        _prepare_chromedriver,
    )

    driver = None
    logged_in = False
    title = ""
    final_url = ""
    _prepare_chromedriver()
    version_main = _detect_chrome_major()

    import undetected_chromedriver as uc

    options = uc.ChromeOptions()
    options.add_argument("--no-first-run")
    options.add_argument("--disable-extensions")
    options.add_argument("--lang=en-US")

    if profile_dir:
        profile_dir = os.path.abspath(profile_dir)
        os.makedirs(profile_dir, mode=0o700, exist_ok=True)
        try:
            os.chmod(profile_dir, 0o700)
        except OSError:
            pass

    try:
        driver = uc.Chrome(
            options=options,
            headless=False,
            use_subprocess=False,
            user_data_dir=profile_dir,
            version_main=version_main,
        )
        try:
            driver.set_page_load_timeout(60)
        except Exception:
            pass
        driver.get(f"{BASE_URL}/login")
        print(
            "Bitte im geöffneten Chrome-Fenster bei Last.fm einloggen. "
            "Das Fenster schließt sich automatisch, sobald der Login erkannt wurde.",
            flush=True,
        )
        login_deadline = time.time() + 300
        while time.time() < login_deadline:
            time.sleep(2)
            try:
                page_html = driver.page_source or ""
                final_url = str(driver.current_url)
                title = str(driver.title)
            except Exception:
                break
            if "/logout" in page_html.lower() or "log out" in page_html.lower():
                break

        print("Prüfe Last.fm-Login ...", flush=True)
        driver.get(f"{BASE_URL}/user/{quote(username, safe='')}/library?page=2")
        deadline = time.time() + 40
        html = ""
        while time.time() < deadline:
            time.sleep(0.8)
            try:
                html = driver.page_source or ""
                final_url = str(driver.current_url)
                title = str(driver.title)
            except Exception:
                html = ""
                final_url = ""
                title = ""
            if "chartlist-row" in html.lower() or is_login_page(html, final_url):
                break
        logged_in = "chartlist-row" in html.lower() and not is_login_page(html, final_url)
    except Exception as exc:
        print(f"Login-Browser Fehler: {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)
    finally:
        try:
            with open(output_path, "w", encoding="utf-8") as file:
                json.dump(
                    {
                        "logged_in": logged_in,
                        "title": title,
                        "url": final_url,
                    },
                    file,
                )
        except Exception:
            pass
        try:
            if driver is not None:
                driver.quit()
        except Exception:
            pass
        _kill_orphan_chrome(f"user-data-dir={profile_dir}" if profile_dir else "")
        try:
            sys.stdout.flush()
            sys.stderr.flush()
        except Exception:
            pass
        os._exit(0)


def _read_worker_output(path: str) -> _BrowserResult:
    scrobbles: list[Scrobble] = []
    status = "partial"
    pages = 0
    error = ""
    final_url = ""
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8") as file:
            for line in file:
                line = line.strip()
                if not line:
                    continue
                try:
                    payload = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if payload.get("type") == "scrobble":
                    scrobble = Scrobble.from_dict(payload)
                    if scrobble is not None:
                        scrobbles.append(scrobble)
                elif payload.get("type") == "status":
                    status = str(payload.get("status", "partial"))
                    pages = int(payload.get("pages", 0) or 0)
                    error = str(payload.get("error", ""))
                    final_url = str(payload.get("final_url", ""))
    return _BrowserResult(
        scrobbles=scrobbles,
        status=status,
        pages=pages,
        error=error,
        final_url=final_url,
    )


def _fetch_with_browser(
    *,
    username: str,
    profile_dir: str,
    display_tz: str,
    offset_minutes: int,
    from_ts: int | None,
    to_ts: int | None,
    stop_uts: int | None,
    max_pages: int,
    timeout_seconds: int,
) -> _BrowserResult:
    with tempfile.TemporaryDirectory() as temp_dir:
        output_path = os.path.join(temp_dir, "scrobbles.jsonl")
        command = [
            sys.executable,
            "-m",
            "src.lastfm_web",
            "sync",
            username,
            output_path,
            profile_dir,
            display_tz,
            str(offset_minutes),
            "" if from_ts is None else str(from_ts),
            "" if to_ts is None else str(to_ts),
            "" if stop_uts is None else str(stop_uts),
            str(max_pages),
            str(timeout_seconds),
        ]
        timeout = max(300, max_pages * 12 + 90)
        completed = None
        try:
            completed = subprocess.run(
                command,
                timeout=timeout,
                check=False,
                close_fds=False,
                capture_output=True,
                text=True,
            )
        except subprocess.TimeoutExpired:
            completed = None
        except Exception as exc:
            return _BrowserResult(
                scrobbles=[],
                status="error",
                error=f"subprocess failed: {type(exc).__name__}: {exc}",
            )
        if completed is not None and completed.returncode != 0:
            tail = (completed.stderr or "").strip()[-1200:]
            error = f"worker exited with {completed.returncode}: {tail}"
        else:
            error = ""
        result = _read_worker_output(output_path)
        if error and not result.error:
            result.error = error
        if completed is None and result.status == "partial":
            result.status = "timeout"
            result.error = result.error or "browser worker timed out"
        return result


def _write_sync_state(path: str, payload: dict[str, Any]) -> None:
    if not path:
        return
    output_dir = os.path.dirname(path)
    if output_dir:
        os.makedirs(output_dir, exist_ok=True)
    temp_path = path + ".tmp"
    with open(temp_path, "w", encoding="utf-8") as file:
        json.dump(payload, file, indent=2, ensure_ascii=False)
    os.replace(temp_path, path)


def read_sync_state(path: str) -> dict[str, Any]:
    if not path or not os.path.exists(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as file:
            payload = json.load(file)
    except (OSError, json.JSONDecodeError):
        return {}
    return payload if isinstance(payload, dict) else {}


def parse_since(value: str) -> int | None:
    value = (value or "").strip()
    if not value:
        return None
    if value.isdigit():
        return int(value)
    if value.endswith("Z"):
        value = value[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as exc:
        raise ValueError("--backfill-since must be an ISO date/time or a Unix timestamp.") from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return int(parsed.timestamp())


def sync_scrobbles(
    config: AppConfig,
    store: ScrobbleStore,
    *,
    since_ts: int | None = None,
    max_pages: int | None = None,
) -> SyncResult:
    now_ts = int(datetime.now(timezone.utc).timestamp())
    store_newest = store.newest()
    baseline_ts = history_baseline_timestamp(config.listening_history_path)

    if since_ts is not None:
        from_ts = since_ts
    elif store_newest is not None:
        from_ts = store_newest.uts - 2 * 3600
    elif baseline_ts is not None:
        from_ts = baseline_ts + 1
    else:
        from_ts = now_ts - config.lastfm_sync_lookback_days * 86400
    from_ts = max(0, min(from_ts, now_ts))
    to_ts = now_ts
    page_limit = max_pages if max_pages is not None else config.lastfm_sync_max_pages
    display_tz = config.lastfm_display_timezone or config.timezone

    try:
        browser_result = _fetch_with_browser(
            username=config.username,
            profile_dir=config.lastfm_profile_dir,
            display_tz=display_tz,
            offset_minutes=config.lastfm_timestamp_offset_minutes,
            from_ts=from_ts,
            to_ts=to_ts,
            stop_uts=from_ts,
            max_pages=page_limit,
            timeout_seconds=config.lastfm_sync_timeout_seconds,
        )
    except Exception as exc:
        browser_result = _BrowserResult(
            scrobbles=[],
            status="error",
            error=f"{type(exc).__name__}: {exc}",
        )

    try:
        added = store.add_many(browser_result.scrobbles)
    except OSError as exc:
        return SyncResult(
            status="error",
            error=f"Could not write scrobble store: {type(exc).__name__}: {exc}",
        )
    fetched = browser_result.scrobbles
    oldest_uts = min((item.uts for item in fetched), default=None)
    newest_uts = max((item.uts for item in fetched), default=None)

    result = SyncResult(
        status=browser_result.status,
        fetched=len(fetched),
        added=added,
        pages=browser_result.pages,
        oldest_uts=oldest_uts,
        newest_uts=newest_uts,
        error=browser_result.error,
        final_url=browser_result.final_url,
    )
    _write_sync_state(
        config.lastfm_sync_state_path,
        {
            "last_sync_at": datetime.now(timezone.utc).isoformat(),
            "status": result.status,
            "fetched": result.fetched,
            "added": result.added,
            "pages": result.pages,
            "from_ts": from_ts,
            "to_ts": to_ts,
            "oldest_uts": result.oldest_uts,
            "newest_uts": result.newest_uts,
            "error": result.error,
            "final_url": result.final_url,
        },
    )
    return result


def lastfm_login(profile_dir: str, username: str) -> bool:
    with tempfile.TemporaryDirectory() as temp_dir:
        status_path = os.path.join(temp_dir, "login.json")
        command = [
            sys.executable,
            "-m",
            "src.lastfm_web",
            "login",
            profile_dir,
            username,
            status_path,
        ]
        try:
            subprocess.run(command, check=False, close_fds=False, timeout=360)
        except KeyboardInterrupt:
            return False
        except subprocess.TimeoutExpired:
            print(
                "Last.fm-Login wurde nicht innerhalb von 6 Minuten erkannt.",
                file=sys.stderr,
            )
            return False
        if not os.path.exists(status_path):
            return False
        try:
            with open(status_path, "r", encoding="utf-8") as file:
                payload = json.load(file)
        except (OSError, json.JSONDecodeError):
            return False
        logged_in = bool(payload.get("logged_in"))
        if logged_in:
            print("Last.fm-Login erkannt.")
        else:
            print(
                "Last.fm-Login nicht erkannt. Bitte erneut --lastfm-login ausführen "
                "und im geöffneten Fenster einloggen.",
                file=sys.stderr,
            )
        return logged_in


if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else ""
    if mode == "sync":
        _sync_worker(
            username=sys.argv[2],
            output_path=sys.argv[3],
            profile_dir=sys.argv[4],
            display_tz=sys.argv[5],
            offset_minutes=int(sys.argv[6]),
            from_ts=_opt_int(sys.argv[7]),
            to_ts=_opt_int(sys.argv[8]),
            stop_uts=_opt_int(sys.argv[9]),
            max_pages=int(sys.argv[10]),
            timeout_seconds=int(sys.argv[11]),
        )
    elif mode == "login":
        _login_worker(
            profile_dir=sys.argv[2],
            username=sys.argv[3],
            output_path=sys.argv[4],
        )
    else:
        print("Usage: python -m src.lastfm_web sync|login ...", file=sys.stderr)
        sys.exit(2)
