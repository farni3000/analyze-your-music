from __future__ import annotations

from datetime import datetime, timezone

from src.scrobble_store import Scrobble, ScrobbleStore, fallback_scrobble_id


def test_scrobble_store_dedupes_and_filters(tmp_path) -> None:
    path = tmp_path / "scrobbles.jsonl"
    store = ScrobbleStore(str(path))
    first = Scrobble(
        scrobble_id="id-1",
        uts=1_796_400_000,
        artist="Soak",
        album="decembers",
        track="subaru",
    )
    duplicate = Scrobble(
        scrobble_id="id-1",
        uts=1_796_400_001,
        artist="Soak",
        album="decembers",
        track="subaru",
    )
    second = Scrobble(
        scrobble_id="id-2",
        uts=1_796_500_000,
        artist="Ween",
        album="Shinola, Vol. 2",
        track="Ocean Man",
    )
    assert store.add_many([first, duplicate, second]) == 2
    assert store.add_many([first, second]) == 0

    reloaded = ScrobbleStore(str(path))
    assert len(reloaded.load()) == 2
    assert reloaded.newest().scrobble_id == "id-2"
    assert reloaded.oldest().scrobble_id == "id-1"
    start = datetime.fromtimestamp(1_796_450_000, tz=timezone.utc)
    end = datetime.fromtimestamp(1_796_550_000, tz=timezone.utc)
    assert [item.scrobble_id for item in reloaded.between(start, end)] == ["id-2"]
    assert reloaded.artist_counts() == {"soak": 1, "ween": 1}


def test_scrobble_store_skips_malformed_lines(tmp_path) -> None:
    path = tmp_path / "scrobbles.jsonl"
    path.write_text(
        '{"id": "a", "uts": 1, "artist": "A", "album": "", "track": "T"}\n'
        "not-json\n"
        '{"id": "b", "uts": 0, "artist": "B", "track": "T"}\n'
        '{"id": "c", "uts": 2, "artist": "C", "album": "", "track": "T"}\n',
        encoding="utf-8",
    )
    store = ScrobbleStore(str(path))
    assert [item.scrobble_id for item in store.load()] == ["a", "c"]


def test_scrobble_fallback_id_is_stable() -> None:
    first = fallback_scrobble_id(123, "Artist", "Album", "Track")
    second = fallback_scrobble_id(123, "Artist", "Album", "Track")
    assert first == second
    assert Scrobble.from_dict(
        {"uts": 123, "artist": "Artist", "album": "Album", "track": "Track"}
    ).scrobble_id == first
