"""Mayflower prototype API.

    uv run uvicorn mayflower_api.main:app --reload --port 8000

Interactive docs: http://127.0.0.1:8000/docs

Prototype shortcut: a review runs inside the request (about `budget` seconds).
The design doc (NFR-05) requires anything over 100 ms to go through a job
queue. The response already carries `status` and an `id`, and GET
/api/v1/reviews/{id} exists, so moving the same code behind a worker only
changes POST to return 202 + "queued".
"""

from __future__ import annotations

import json
import logging
import os
import threading

from fastapi import FastAPI, File, Query, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from . import __version__
from .review import ReviewError, build_review
from .schemas import ErrorBody, Health, Review
from .store import ReviewStore

log = logging.getLogger("mayflower_api")


def create_app(data_dir: str | None = None, max_upload_mb: int | None = None) -> FastAPI:
    data_dir = data_dir if data_dir is not None else os.environ.get("MAYFLOWER_DATA_DIR")
    max_bytes = (max_upload_mb or int(os.environ.get("MAYFLOWER_MAX_UPLOAD_MB", "50"))) * 1024 * 1024
    origins = [o.strip() for o in os.environ.get("MAYFLOWER_CORS_ORIGINS", "http://localhost:5173,http://127.0.0.1:5173").split(",") if o.strip()]

    app = FastAPI(title="Mayflower API", version=__version__,
                  description="Upload a Colonist Collector recording; get an opening review from the Mayflower engine.")
    app.add_middleware(CORSMiddleware, allow_origins=origins, allow_methods=["GET", "POST"], allow_headers=["*"])
    store = ReviewStore(data_dir)
    busy = threading.BoundedSemaphore(1)  # rollouts are CPU-bound: one review at a time

    @app.exception_handler(ReviewError)
    async def _review_error(_: Request, exc: ReviewError) -> JSONResponse:
        return JSONResponse(status_code=exc.status, content={"code": exc.code, "message": exc.message})

    @app.get("/api/v1/health", response_model=Health, response_model_by_alias=True)
    def health() -> Health:
        try:
            from mayflower_engine.games import get_game

            get_game("catan")
            catan = True
        except Exception:
            catan = False
        return Health(status="ok", version=__version__, engine_catan=catan)

    @app.post(
        "/api/v1/reviews", response_model=Review,
        responses={413: {"model": ErrorBody}, 422: {"model": ErrorBody}, 503: {"model": ErrorBody}},
        summary="Review the opening of an uploaded recording",
    )
    def create_review(
        file: UploadFile = File(..., description="A Colonist Collector export (.json)"),
        seat: int | None = Query(None, ge=0, le=5, description="Seat to review. Default: the player who recorded the game."),
        budget: float = Query(20.0, ge=0.5, le=120, description="Seconds of rollout time for the whole opening."),
        candidates: int = Query(8, ge=2, le=20, description="Corners evaluated per placement, besides the one played."),
        seed: int = Query(0, description="Seed for the rollouts (same seed, same time budget: similar results)."),
    ) -> Review | JSONResponse:
        raw = file.file.read(max_bytes + 1)
        if len(raw) > max_bytes:
            return JSONResponse(status_code=413, content={"code": "too_large", "message": f"upload limit is {max_bytes // 2**20} MB"})
        try:
            recording = json.loads(raw)
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise ReviewError("invalid_json", "the file isn't valid JSON")
        if not isinstance(recording, dict) or not str(recording.get("schema", "")).startswith("colonist-session-collector/"):
            raise ReviewError("not_a_collector_export", "expected a Colonist Collector export (schema colonist-session-collector/...)")
        if not busy.acquire(blocking=False):
            return JSONResponse(status_code=503, headers={"Retry-After": "30"},
                                content={"code": "busy", "message": "another review is running; retry shortly"})
        try:
            review = build_review(recording, os.path.basename(file.filename or "recording.json"),
                                  seat=seat, budget=budget, top_k=candidates, seed=seed)
        except ReviewError:
            raise
        except Exception:
            log.exception("review failed")  # the traceback never includes recording contents beyond engine messages
            return JSONResponse(status_code=500, content={"code": "review_failed", "message": "the engine couldn't process this recording"})
        finally:
            busy.release()
        store.put(review)
        return review

    @app.get("/api/v1/reviews/{review_id}", response_model=Review, responses={404: {"model": ErrorBody}},
             summary="Fetch a finished review")
    def get_review(review_id: str) -> Review | JSONResponse:
        review = store.get(review_id)
        if review is None:
            return JSONResponse(status_code=404, content={"code": "not_found", "message": "no such review"})
        return review

    return app


app = create_app()
