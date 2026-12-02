"""Where finished reviews live. Prototype: memory, plus JSON files if a data dir is set.

Only the review output is stored, never the uploaded recording (it holds
usernames and reconnect tokens). The review does include player names.
"""

from __future__ import annotations

import json
import re
import threading
from collections import OrderedDict
from pathlib import Path

from .schemas import Review

_ID = re.compile(r"^[0-9a-f]{12}$")


class ReviewStore:
    def __init__(self, data_dir: str | Path | None = None, max_items: int = 100) -> None:
        self._items: OrderedDict[str, Review] = OrderedDict()
        self._lock = threading.Lock()
        self._max = max_items
        self._dir = Path(data_dir) if data_dir else None
        if self._dir:
            self._dir.mkdir(parents=True, exist_ok=True)

    def put(self, review: Review) -> None:
        with self._lock:
            self._items[review.id] = review
            while len(self._items) > self._max:
                self._items.popitem(last=False)
        if self._dir:
            (self._dir / f"{review.id}.json").write_text(review.model_dump_json(by_alias=True), encoding="utf-8")

    def get(self, review_id: str) -> Review | None:
        if not _ID.match(review_id):
            return None
        with self._lock:
            hit = self._items.get(review_id)
        if hit or not self._dir:
            return hit
        path = self._dir / f"{review_id}.json"
        if path.is_file():
            return Review.model_validate(json.loads(path.read_text(encoding="utf-8")))
        return None
