"""Mayflower prototype API.

    uv run uvicorn --factory mayflower_api.main:create_app --port 8000

Interactive docs: http://127.0.0.1:8000/docs

Upload a recording to POST /api/v1/matches: it is checked, queued and answered
with 202 at once. A worker (jobs.py) replays it through the engine, saves the
frames, then reviews the opening. Poll GET /api/v1/matches/{id}; fetch the
frames once `framesReady` is true.
"""

from __future__ import annotations

import json
import logging
import os
import uuid
from contextlib import asynccontextmanager
from typing import Literal

from fastapi import FastAPI, File, Query, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import JSONResponse, Response

from . import __version__
from .jobs import JobRunner, new_match
from .review import ReviewError, check_upload
from .schemas import ErrorBody, Health, Match, MatchFrames, MatchOptions
from .store import MatchStore, now

log = logging.getLogger("mayflower_api")


def _error(status: int, code: str, message: str, **headers: str) -> JSONResponse:
    return JSONResponse(status_code=status, content={"code": code, "message": message}, headers=headers or None)


def create_app(data_dir: str | None = None, max_upload_mb: int | None = None, inline_jobs: bool | None = None) -> FastAPI:
    """`data_dir`: where saved games go (default MAYFLOWER_DATA_DIR, else ./data; "" keeps them in memory only).
    `inline_jobs`: run each job inside the upload request (tests; default MAYFLOWER_INLINE_JOBS)."""
    data_dir = data_dir if data_dir is not None else os.environ.get("MAYFLOWER_DATA_DIR", "data")
    max_bytes = (max_upload_mb or int(os.environ.get("MAYFLOWER_MAX_UPLOAD_MB", "50"))) * 1024 * 1024
    if inline_jobs is None:
        inline_jobs = os.environ.get("MAYFLOWER_INLINE_JOBS", "") == "1"
    origins = [o.strip() for o in os.environ.get("MAYFLOWER_CORS_ORIGINS", "http://localhost:5173,http://127.0.0.1:5173").split(",") if o.strip()]

    store = MatchStore(data_dir or None)
    jobs = JobRunner(store, inline=inline_jobs)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        jobs.recover()
        jobs.start()
        yield
        jobs.stop()

    app = FastAPI(title="Mayflower API", version=__version__, lifespan=lifespan,
                  description="Upload a Colonist Collector recording; the Mayflower engine replays it and reviews the opening.")
    app.add_middleware(GZipMiddleware, minimum_size=1024)
    app.add_middleware(CORSMiddleware, allow_origins=origins, allow_methods=["GET", "POST"], allow_headers=["*"])
    app.state.store, app.state.jobs = store, jobs

    @app.exception_handler(ReviewError)
    async def _review_error(_: Request, exc: ReviewError) -> JSONResponse:
        return _error(exc.status, exc.code, exc.message)

    def live(m: Match) -> Match:
        return m.model_copy(update={"queue_position": jobs.position(m.id)}) if m.status == "queued" else m

    @app.get("/api/v1/health", response_model=Health, response_model_by_alias=True)
    def health() -> Health:
        try:
            from mayflower_engine.games import get_game

            get_game("catan")
            catan = True
        except Exception:
            catan = False
        return Health(status="ok", version=__version__, engine_catan=catan, queued=jobs.queued())

    @app.post(
        "/api/v1/matches", status_code=202, response_model=Match, response_model_by_alias=True,
        responses={413: {"model": ErrorBody}, 422: {"model": ErrorBody}},
        summary="Upload a recording: it is queued for replay and an opening review",
    )
    def create_match(
        file: UploadFile = File(..., description="A Colonist Collector export (.json)"),
        analysis: Literal["replay", "full"] = Query(
            "full", description="replay: board and moves only (about a second). full: also the opening review and win chances."),
        seat: int | None = Query(None, ge=0, le=5, description="Seat to review. Default: the player who recorded the game."),
        budget: float = Query(20.0, ge=0.5, le=120, description="Seconds of rollout time for the whole opening."),
        candidates: int = Query(8, ge=2, le=20, description="Corners evaluated per placement, besides the one played."),
        seed: int = Query(0, description="Seed for the rollouts (same seed, same time budget: similar results)."),
    ) -> Match | JSONResponse:
        raw = file.file.read(max_bytes + 1)
        if len(raw) > max_bytes:
            return _error(413, "too_large", f"upload limit is {max_bytes // 2**20} MB")
        try:
            recording = json.loads(raw)
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise ReviewError("invalid_json", "the file isn't valid JSON")
        if not isinstance(recording, dict) or not str(recording.get("schema", "")).startswith("colonist-session-collector/"):
            raise ReviewError("not_a_collector_export", "expected a Colonist Collector export (schema colonist-session-collector/...)")
        check_upload(recording, seat)

        match_id = uuid.uuid4().hex[:12]
        store.upload_path(match_id).write_bytes(raw)
        m = new_match(match_id, os.path.basename(file.filename or "recording.json"),
                      MatchOptions(analysis=analysis, seat=seat, budget=budget, candidates=candidates, seed=seed), now())
        store.put(m)
        jobs.submit(match_id)
        return live(store.get(match_id) or m)

    # No endpoint lists matches: without accounts a match is private to whoever holds its id (the link).
    # Listing comes back per user once there are profiles.

    @app.get("/api/v1/matches/{match_id}", response_model=Match, response_model_by_alias=True,
             responses={404: {"model": ErrorBody}}, summary="A match's status, board and review. Long-poll it with ?after=<revision>")
    def get_match(
        match_id: str,
        after: int | None = Query(None, ge=0, description="Long poll: answer once the match's revision is past this."),
        wait: float = Query(25, ge=0, le=25, description="Seconds to wait for a change when `after` is given."),
    ) -> Match | JSONResponse:
        m = store.get(match_id)
        if m and after is not None and wait > 0:
            m = store.wait(match_id, after, wait)  # blocks this worker thread only
        return live(m) if m else _error(404, "not_found", "no such match")

    @app.get("/api/v1/matches/{match_id}/frames", response_model=MatchFrames,
             responses={404: {"model": ErrorBody}, 409: {"model": ErrorBody}},
             summary="One frame per engine move, from the recording player's point of view")
    def get_frames(match_id: str) -> Response:
        m = store.get(match_id)
        if m is None:
            return _error(404, "not_found", "no such match")
        data = store.get_frames(match_id) if m.frames_ready else None
        if data is None:
            return _error(409, "frames_not_ready", f"the match is {m.status}; frames come once it has been replayed")
        # Stored pre-encoded (a long game is several MB); only the id is added.
        return Response(content=b'{"id":"' + match_id.encode() + b'",' + data[1:], media_type="application/json")

    return app
