from __future__ import annotations

import hashlib
import json
import os
from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Iterable

from .listening_history import normalize_artist_name


@dataclass(frozen=True)
class Scrobble:
    scrobble_id: str
    uts: int
    artist: str
    album: str
    track: str

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> Scrobble | None:
        if not isinstance(payload, dict):
            return None
        try:
            uts = int(payload.get("uts", payload.get("timestamp", 0)))
        except (TypeError, ValueError):
            return None
        artist = str(payload.get("artist", "")).strip()
        track = str(payload.get("track", "")).strip()
        album = str(payload.get("album", "")).strip()
        if uts <= 0 or not artist or not track:
            return None
        scrobble_id = str(payload.get("id", payload.get("scrobble_id", ""))).strip()
        if not scrobble_id:
            scrobble_id = fallback_scrobble_id(uts, artist, album, track)
        return cls(
            scrobble_id=scrobble_id,
            uts=uts,
            artist=artist,
            album=album,
            track=track,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.scrobble_id,
            "uts": self.uts,
            "artist": self.artist,
            "album": self.album,
            "track": self.track,
        }

    def key(self) -> tuple[int, str, str, str]:
        return (
            self.uts,
            self.artist.strip().lower(),
            self.album.strip().lower(),
            self.track.strip().lower(),
        )

    def as_lastfm_track(self) -> dict[str, Any]:
        return {
            "artist": {"name": self.artist},
            "name": self.track,
            "album": {"#text": self.album},
            "date": {"uts": str(self.uts)},
        }


def fallback_scrobble_id(uts: int, artist: str, album: str, track: str) -> str:
    raw = f"{uts}|{artist.strip().lower()}|{album.strip().lower()}|{track.strip().lower()}"
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()


class ScrobbleStore:
    def __init__(self, path: str):
        self.path = path
        self._loaded = False
        self._scrobbles: list[Scrobble] = []
        self._ids: set[str] = set()
        self._keys: set[tuple[int, str, str, str]] = set()

    def _remember(self, scrobble: Scrobble) -> bool:
        if scrobble.scrobble_id in self._ids:
            return False
        key = scrobble.key()
        if key in self._keys:
            return False
        self._ids.add(scrobble.scrobble_id)
        self._keys.add(key)
        self._scrobbles.append(scrobble)
        return True

    def load(self, force: bool = False) -> list[Scrobble]:
        if self._loaded and not force:
            return list(self._scrobbles)
        self._scrobbles = []
        self._ids = set()
        self._keys = set()
        if os.path.exists(self.path):
            try:
                with open(self.path, "r", encoding="utf-8") as file:
                    for line in file:
                        line = line.strip()
                        if not line:
                            continue
                        try:
                            payload = json.loads(line)
                        except json.JSONDecodeError:
                            continue
                        scrobble = Scrobble.from_dict(payload)
                        if scrobble is not None:
                            self._remember(scrobble)
            except OSError:
                pass
        self._loaded = True
        return list(self._scrobbles)

    def add_many(self, scrobbles: Iterable[Scrobble]) -> int:
        self.load()
        new_scrobbles: list[Scrobble] = []
        for scrobble in scrobbles:
            if self._remember(scrobble):
                new_scrobbles.append(scrobble)
        if not new_scrobbles:
            return 0

        output_dir = os.path.dirname(self.path)
        if output_dir:
            os.makedirs(output_dir, exist_ok=True)
        with open(self.path, "a", encoding="utf-8") as file:
            for scrobble in new_scrobbles:
                file.write(json.dumps(scrobble.to_dict(), ensure_ascii=False) + "\n")
            file.flush()
            os.fsync(file.fileno())
        return len(new_scrobbles)

    def newest(self) -> Scrobble | None:
        scrobbles = self.load()
        return max(scrobbles, key=lambda item: item.uts, default=None)

    def oldest(self) -> Scrobble | None:
        scrobbles = self.load()
        return min(scrobbles, key=lambda item: item.uts, default=None)

    def between(self, start: datetime, end: datetime) -> list[Scrobble]:
        start_ts = int(start.timestamp())
        end_ts = int(end.timestamp())
        return [item for item in self.load() if start_ts <= item.uts <= end_ts]

    def artist_counts(self) -> dict[str, int]:
        counts: Counter[str] = Counter()
        for scrobble in self.load():
            key = normalize_artist_name(scrobble.artist)
            if key:
                counts[key] += 1
        return dict(counts)
