"""Where matches live: memory, plus JSON files when a data dir is set (saved games).

Layout of a data dir:
    matches/<id>.json          the Match (status, board, review, ...), small enough to poll
    matches/<id>.frames.json   the replay frames, served as-is by GET /matches/{id}/frames
    uploads/<id>.json          the uploaded recording, only until its job finishes

The uploaded recording is never kept: it holds usernames and a reconnect token.
Only what the engine derived from it is stored (that does include player names).
"""

from __future__ import annotations

import os
import re
import tempfile
import threading
from collections import OrderedDict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .schemas import Match

_ID = re.compile(r"^[0-9a-f]{12}$")
MEMORY_FRAMES = 20  # frame sets kept in memory when there is no data dir (each can be a few MB)


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def valid_id(match_id: str) -> bool:
    return bool(_ID.match(match_id))


def _write(path: Path, data: bytes) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)


class MatchStore:
    def __init__(self, data_dir: str | Path | None = None) -> None:
        self._lock = threading.Condition()
        self._matches: dict[str, Match] = {}
        self._frames: OrderedDict[str, bytes] = OrderedDict()
        self._dir = Path(data_dir) / "matches" if data_dir else None
        self.upload_dir = Path(data_dir) / "uploads" if data_dir else Path(tempfile.mkdtemp(prefix="mayflower-uploads-"))
        self.upload_dir.mkdir(parents=True, exist_ok=True)
        if self._dir:
            self._dir.mkdir(parents=True, exist_ok=True)
            for p in self._dir.glob("*.json"):
                if p.name.endswith(".frames.json"):
                    continue
                m = Match.model_validate_json(p.read_bytes())
                self._matches[m.id] = m

    def _save(self, m: Match) -> None:
        if self._dir:
            _write(self._dir / f"{m.id}.json", m.model_dump_json(by_alias=True).encode())

    def put(self, m: Match) -> None:
        with self._lock:
            self._matches[m.id] = m
            self._save(m)

    def get(self, match_id: str) -> Match | None:
        if not valid_id(match_id):
            return None
        with self._lock:
            return self._matches.get(match_id)

    def update(self, match_id: str, **fields: Any) -> Match:
        """Change some fields (by their Python names) and stamp updated_at."""
        with self._lock:
            old = self._matches[match_id]
            m = old.model_copy(update={**fields, "updated_at": now(), "revision": old.revision + 1})
            self._matches[match_id] = m
            self._save(m)
            self._lock.notify_all()
            return m

    def wait(self, match_id: str, after: int, timeout: float) -> Match | None:
        """The match once its revision is past `after`, a finished match, or the match as it is at the timeout."""
        with self._lock:
            self._lock.wait_for(
                lambda: (m := self._matches.get(match_id)) is None or m.revision > after
                or m.status in ("complete", "failed"),
                timeout=timeout,
            )
            return self._matches.get(match_id)

    def all(self) -> list[Match]:
        """Newest first."""
        with self._lock:
            return sorted(self._matches.values(), key=lambda m: m.created_at, reverse=True)

    def put_frames(self, match_id: str, data: bytes) -> None:
        with self._lock:
            if self._dir:
                _write(self._dir / f"{match_id}.frames.json", data)
                return
            self._frames[match_id] = data
            while len(self._frames) > MEMORY_FRAMES:
                self._frames.popitem(last=False)

    def get_frames(self, match_id: str) -> bytes | None:
        if not valid_id(match_id):
            return None
        with self._lock:
            if not self._dir:
                return self._frames.get(match_id)
        path = self._dir / f"{match_id}.frames.json"
        return path.read_bytes() if path.is_file() else None

    def upload_path(self, match_id: str) -> Path:
        return self.upload_dir / f"{match_id}.json"
