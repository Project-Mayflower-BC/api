"""A basic job queue inside the API process.

One worker thread takes match ids off a queue, one at a time, and runs each
heavy stage in a single worker process (the rollouts are CPU-bound; in a
thread they would hold the GIL and make the API slow to answer polls).

    replay mode:   queued -> replaying -> complete
    full analysis: queued -> replaying -> reviewing (frames saved) -> complete (frames get winChance)
                  \\-> failed      \\-> failed (frames still there)

`JobRunner.submit` is the only seam a real broker (Redis/Celery, per the
design doc) would have to replace. With `inline=True` (tests) a job runs
right away in the calling thread, no thread or process involved.
"""

from __future__ import annotations

import json
import logging
import threading
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from pathlib import Path
from typing import Any, Callable

from .review import ReviewError, players, replay_recording, review_opening
from .schemas import BoardInfo, Match, MatchOptions, OpeningReview, PlayerInfo, ReplayInfo, StageError
from .store import MatchStore

log = logging.getLogger("mayflower_api.jobs")


# ---- the stages (top-level functions, so the worker process can import them) ---------------

def _load(upload: str) -> dict:
    return json.loads(Path(upload).read_bytes())


def stage_replay(upload: str, source: str) -> dict[str, Any]:
    """Replay the upload. Returns the match fields as JSON-ready data, and the frames already encoded."""
    from . import match_view
    from .ids import colonist_ids

    recording = _load(upload)
    record, result = replay_recording(recording, source)
    try:
        ids = colonist_ids(recording)
    except (KeyError, ValueError) as e:
        raise ReviewError("unreadable_recording", f"board snapshot unusable: {e}") from e
    frames, info = match_view.frames(result, ids)
    body = {"resources": match_view.RESOURCES, "frames": frames}
    return {
        "recording_seat": record.me,
        "players": [p.model_dump() for p in players(record)],
        "board": match_view.board(record, result, ids).model_dump(),
        "replay": info.model_dump(),
        "frame_count": len(frames),
        "frames_json": json.dumps(body, separators=(",", ":")).encode(),
    }


def stage_review(upload: str, source: str, options: dict) -> dict[str, Any]:
    """Full analysis: the opening review, and a win chance per seat for every frame."""
    from . import match_view

    recording = _load(upload)
    record, result = replay_recording(recording, source)  # about a second; cheaper than shipping engine state across
    o = MatchOptions(**options)
    review = review_opening(recording, record, result, seat=o.seat, budget=o.budget, top_k=o.candidates, seed=o.seed)
    review.win_model = match_view.win_model_info()
    return {"review": review.model_dump(), "win_chances": match_view.win_chances(result)}


# ---- the runner --------------------------------------------------------------------------------

class JobRunner:
    def __init__(self, store: MatchStore, inline: bool = False) -> None:
        self.store = store
        self.inline = inline
        self._pending: list[str] = []
        self._cond = threading.Condition()
        self._thread: threading.Thread | None = None
        self._pool: ProcessPoolExecutor | None = None
        self._stopping = False

    # -- lifecycle

    def start(self) -> None:
        with self._cond:
            if self.inline or (self._thread and self._thread.is_alive()):
                return
            self._stopping = False
            self._thread = threading.Thread(target=self._loop, name="mayflower-jobs", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        with self._cond:
            self._stopping = True
            self._cond.notify_all()
        if self._thread:
            self._thread.join(timeout=5)
        if self._pool:
            self._pool.shutdown(wait=False, cancel_futures=True)
            self._pool = None

    def recover(self) -> None:
        """After a restart: re-queue matches that never started; fail the ones cut off mid-stage."""
        for m in sorted(self.store.all(), key=lambda m: m.created_at):
            if m.status == "queued" and self.store.upload_path(m.id).is_file():
                self.submit(m.id)
            elif m.status in ("queued", "replaying", "reviewing"):
                stage = "review" if m.status == "reviewing" else "replay"
                self.store.update(m.id, status="failed", error=StageError(
                    stage=stage, code="interrupted", message="the server restarted before this match finished; upload it again"))
                self.store.upload_path(m.id).unlink(missing_ok=True)

    # -- queue

    def submit(self, match_id: str) -> None:
        if self.inline:
            self._process(match_id)
            return
        self.start()
        with self._cond:
            self._pending.append(match_id)
            self._cond.notify()

    def position(self, match_id: str) -> int | None:
        with self._cond:
            return self._pending.index(match_id) + 1 if match_id in self._pending else None

    def queued(self) -> int:
        with self._cond:
            return len(self._pending)

    def _loop(self) -> None:
        while True:
            with self._cond:
                while not self._pending and not self._stopping:
                    self._cond.wait()
                if self._stopping:
                    return
                match_id = self._pending[0]
            try:
                self._process(match_id)
            except Exception:
                log.exception("job %s crashed", match_id)
            finally:
                with self._cond:
                    self._pending.remove(match_id)

    def _run(self, fn: Callable[..., Any], *args: Any) -> Any:
        if self.inline:
            return fn(*args)
        if self._pool is None:
            self._pool = ProcessPoolExecutor(max_workers=1)
        try:
            return self._pool.submit(fn, *args).result()
        except BrokenProcessPool:
            self._pool = None  # the worker died (out of memory, killed): start a fresh one next time
            raise

    # -- one job

    def _fail(self, match_id: str, stage: str, exc: Exception) -> None:
        if isinstance(exc, ReviewError):
            code, message = exc.code, exc.message
        else:
            log.error("%s stage failed for %s: %r", stage, match_id, exc)  # no recording contents in the log
            code, message = f"{stage}_failed", "the engine couldn't process this recording"
        self.store.update(match_id, status="failed", error=StageError(stage=stage, code=code, message=message))  # type: ignore[arg-type]

    def _add_win_chances(self, match_id: str, chances: list[list[float]]) -> None:
        data = self.store.get_frames(match_id)
        if data is None:
            raise RuntimeError("frames missing")
        body = json.loads(data)
        if len(chances) != len(body["frames"]):
            raise RuntimeError("win chances don't line up with the frames")
        for frame, wc in zip(body["frames"], chances):
            frame["winChance"] = wc
        self.store.put_frames(match_id, json.dumps(body, separators=(",", ":")).encode())

    def _process(self, match_id: str) -> None:
        m = self.store.get(match_id)
        if m is None or m.status != "queued":
            return
        upload = str(self.store.upload_path(match_id))
        try:
            self.store.update(match_id, status="replaying")
            try:
                out = self._run(stage_replay, upload, m.source)
            except Exception as e:
                self._fail(match_id, "replay", e)
                return
            self.store.put_frames(match_id, out.pop("frames_json"))
            replay_only = m.options.analysis == "replay"
            self.store.update(
                match_id, status="complete" if replay_only else "reviewing", frames_ready=True,
                frame_count=out["frame_count"], recording_seat=out["recording_seat"],
                players=[PlayerInfo(**p) for p in out["players"]], board=BoardInfo(**out["board"]),
                replay=ReplayInfo(**out["replay"]),
            )
            if replay_only:
                return
            try:
                analysis = self._run(stage_review, upload, m.source, m.options.model_dump())
                self._add_win_chances(match_id, analysis["win_chances"])
            except Exception as e:
                self._fail(match_id, "review", e)
                return
            self.store.update(match_id, status="complete", review=OpeningReview(**analysis["review"]))
        finally:
            Path(upload).unlink(missing_ok=True)


def new_match(match_id: str, source: str, options: MatchOptions, created: str) -> Match:
    return Match(id=match_id, status="queued", source=source, created_at=created, updated_at=created, options=options)
