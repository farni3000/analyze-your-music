from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

from src.analyzer import WeeklySummary, WeeklyWindow
from src.report import render_email_html, render_markdown


def _window() -> WeeklyWindow:
    tz = ZoneInfo("UTC")
    return WeeklyWindow(
        start=datetime(2026, 12, 1, 12, 0, tzinfo=tz),
        end=datetime(2026, 12, 4, 12, 0, tzinfo=tz),
    )


def _summary() -> WeeklySummary:
    return WeeklySummary(
        total_scrobbles=10,
        unique_artists=2,
        unique_tracks=3,
        top_albums=[("Album A", 5)],
        top_artists=[("Artist A", 5)],
        top_tracks=[("Track A", 3)],
        day_breakdown=[("Mon", 5)],
    )


def test_markdown_omits_recommendations_when_disabled() -> None:
    content = render_markdown(
        "user",
        _window(),
        _summary(),
        recommendations=[],
        weekly_releases=[],
        recommendations_enabled=False,
    )
    assert "## Album Recommendations" not in content
    assert "- Recommendations: disabled" in content


def test_email_omits_recommendations_section_when_disabled() -> None:
    content = render_email_html(
        "user",
        _window(),
        _summary(),
        [],
        [],
        recommendations_enabled=False,
    )
    assert "Album Recommendations" not in content
    assert "New releases page" in content


def test_markdown_keeps_recommendations_when_enabled() -> None:
    content = render_markdown(
        "user",
        _window(),
        _summary(),
        recommendations=[{"artist": "Artist", "album": "Album", "source": "heuristic"}],
        weekly_releases=[],
        recommendations_enabled=True,
    )
    assert "## Album Recommendations" in content
    assert "Artist - Album (source: heuristic)" in content
