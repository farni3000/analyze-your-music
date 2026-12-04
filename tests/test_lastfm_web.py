from __future__ import annotations

import json
from datetime import datetime, timezone

from src.lastfm_web import (
    _build_page_url,
    _read_worker_output,
    is_blocked_page,
    is_login_page,
    parse_library_page,
    parse_since,
)
from src.scrobble_store import fallback_scrobble_id

LIBRARY_HTML = """
<html><head><title>user’s Library | Last.fm</title></head><body>
<table class="chartlist">
<tr class="chartlist-row" data-edit-scrobble-id="scrobble-1">
  <td class="chartlist-image">
    <a class="cover-art" href="/music/Soak/decembers"><img alt="decembers" /></a>
  </td>
  <td class="chartlist-name"><a href="/music/Soak/_/subaru">subaru</a></td>
  <td class="chartlist-artist"><a href="/music/Soak">Soak</a></td>
  <td class="chartlist-timestamp"><span title="Friday 4 Dec 2026, 10:16pm">59 minutes from now</span></td>
</tr>
<tr class="chartlist-row chartlist-row--now-scrobbling">
  <td class="chartlist-name"><a href="/music/Soak/_/current">current</a></td>
  <td class="chartlist-artist"><a href="/music/Soak">Soak</a></td>
  <td class="chartlist-timestamp"><span>scrobbling now</span></td>
</tr>
<tr class="chartlist-row" data-edit-scrobble-id="scrobble-2">
  <td class="chartlist-image">
    <a class="cover-art" href="/music/Ween/Shinola+Vol+2"></a>
  </td>
  <td class="chartlist-name"><a href="/music/Ween/_/Ocean+Man">Ocean Man</a></td>
  <td class="chartlist-artist"><a href="/music/Ween">Ween</a></td>
  <td class="chartlist-timestamp"><span title="Thursday 3 Dec 2026, 9:06pm">3 Dec 9:06pm</span></td>
</tr>
</table>
</body></html>
"""


def test_parse_library_page_reads_rows_and_skips_now_playing() -> None:
    rows = parse_library_page(
        LIBRARY_HTML,
        display_tz="Europe/Berlin",
        offset_minutes=-60,
    )
    assert len(rows) == 2
    first = rows[0]
    assert first.scrobble_id == fallback_scrobble_id(
        first.uts, first.artist, first.album, first.track
    )
    assert first.artist == "Soak"
    assert first.album == "decembers"
    assert first.track == "subaru"
    assert datetime.fromtimestamp(first.uts, tz=timezone.utc).isoformat() == "2026-12-04T20:16:00+00:00"
    second = rows[1]
    assert second.album == "Shinola Vol 2"
    assert datetime.fromtimestamp(second.uts, tz=timezone.utc).isoformat() == "2026-12-03T19:06:00+00:00"


def test_parse_library_page_respects_offset_and_timezone() -> None:
    rows = parse_library_page(
        LIBRARY_HTML,
        display_tz="UTC",
        offset_minutes=0,
    )
    assert datetime.fromtimestamp(rows[0].uts, tz=timezone.utc).isoformat() == "2026-12-04T22:16:00+00:00"


def test_login_and_blocked_detection() -> None:
    assert is_login_page("<html><title>Login | Last.fm</title></html>")
    assert is_login_page("", "https://www.last.fm/login?next=/user/x/library")
    assert not is_login_page(LIBRARY_HTML, "https://www.last.fm/user/x/library")
    assert is_blocked_page("<html><title>Last.fm - Rate Limited</title></html>")
    assert is_blocked_page("<script src='/_fs-ch-123/script.js'></script>")
    assert not is_blocked_page(LIBRARY_HTML)


def test_build_page_url() -> None:
    assert _build_page_url("user name", 1, None, None) == (
        "https://www.last.fm/user/user%20name/library"
    )
    assert _build_page_url("user", 2, 10, 20) == (
        "https://www.last.fm/user/user/library?from=10&to=20&page=2"
    )


def test_parse_since_accepts_iso_and_timestamp() -> None:
    assert parse_since("2026-11-20") == int(
        datetime(2026, 11, 20, tzinfo=timezone.utc).timestamp()
    )
    assert parse_since("1796400000") == 1796400000


def test_read_worker_output_reads_scrobbles_and_status(tmp_path) -> None:
    path = tmp_path / "out.jsonl"
    path.write_text(
        json.dumps(
            {
                "type": "scrobble",
                "id": "id-1",
                "uts": 1796400000,
                "artist": "Soak",
                "album": "decembers",
                "track": "subaru",
            }
        )
        + "\n"
        + json.dumps(
            {
                "type": "status",
                "status": "ok",
                "pages": 2,
                "error": "",
                "final_url": "https://www.last.fm/user/x/library",
            }
        )
        + "\n",
        encoding="utf-8",
    )
    result = _read_worker_output(str(path))
    assert result.status == "ok"
    assert result.pages == 2
    assert [item.scrobble_id for item in result.scrobbles] == ["id-1"]
