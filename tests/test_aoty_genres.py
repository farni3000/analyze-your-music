from __future__ import annotations

import json

from src import aoty, main
from src.aoty import fetch_aoty_genres, parse_aoty_genres


def _album_html(genres: list[str]) -> str:
    payload = {
        "@context": "http://schema.org",
        "@type": "MusicAlbum",
        "name": "Album",
        "genre": genres,
    }
    return (
        '<html><head><script type="application/ld+json">'
        + json.dumps(payload)
        + "</script></head><body></body></html>"
    )


def test_parse_aoty_genres_reads_music_album_json_ld() -> None:
    html = _album_html(["Black Metal", "Atmospheric Black Metal"])
    assert parse_aoty_genres(html) == ["Black Metal", "Atmospheric Black Metal"]


def test_parse_aoty_genres_supports_string_and_nested_payload() -> None:
    payload = [
        {
            "@type": "MusicAlbum",
            "genre": "Neo-Psychedelia",
        }
    ]
    html = (
        '<html><head><script type="application/ld+json">'
        + json.dumps(payload)
        + "</script></head></html>"
    )
    assert parse_aoty_genres(html) == ["Neo-Psychedelia"]


def test_fetch_aoty_genres_uses_and_writes_cache(tmp_path, monkeypatch) -> None:
    cache_path = tmp_path / "genres.json"
    releases = [
        {"artist": "Mgła", "album": "Traitors", "url": "https://example.com/mgla"},
        {"artist": "Ween", "album": "Shinola", "url": "https://example.com/ween"},
    ]
    calls: list[list[str]] = []

    def fake_fetch(urls, **kwargs):
        calls.append(list(urls))
        return [
            {"url": urls[0], "html": _album_html(["Black Metal"]), "error": ""},
            {"url": urls[1], "html": _album_html(["Alternative Rock"]), "error": ""},
        ]

    monkeypatch.setattr(aoty, "fetch_many_with_browser", fake_fetch)
    result = fetch_aoty_genres(
        releases,
        browser_enabled=True,
        browser_headless=False,
        browser_timeout_seconds=5,
        cache_path=str(cache_path),
    )
    assert result["https://example.com/mgla"] == ["Black Metal"]
    assert result["https://example.com/ween"] == ["Alternative Rock"]
    assert calls == [["https://example.com/mgla", "https://example.com/ween"]]
    assert json.loads(cache_path.read_text(encoding="utf-8"))["https://example.com/mgla"] == [
        "Black Metal"
    ]

    calls.clear()
    cached = fetch_aoty_genres(
        releases,
        browser_enabled=False,
        cache_path=str(cache_path),
    )
    assert cached["https://example.com/mgla"] == ["Black Metal"]
    assert calls == []


def test_attach_aoty_genres_sets_tags_and_metal_flag(monkeypatch) -> None:
    releases = [
        {
            "artist": "Mgła",
            "album": "Traitors",
            "url": "https://example.com/mgla",
        },
        {
            "artist": "Ween",
            "album": "Shinola",
            "url": "https://example.com/ween",
        },
    ]
    monkeypatch.setattr(
        main,
        "fetch_aoty_genres",
        lambda releases, **kwargs: {
            "https://example.com/mgla": ["Black Metal"],
            "https://example.com/ween": ["Alternative Rock", "Neo-Psychedelia"],
        },
    )
    status = main._attach_aoty_genres(
        releases,
        browser_enabled=True,
        browser_headless=False,
        browser_timeout_seconds=5,
        cache_path="",
    )
    assert status == "ok (2/2 with genres)"
    assert releases[0]["tag_source"] == "aoty"
    assert releases[0]["is_metal_tagged"] is True
    assert releases[1]["tag_source"] == "aoty"
    assert releases[1]["is_metal_tagged"] is False
