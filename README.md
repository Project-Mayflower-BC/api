# mayflower-api

Prototype HTTP API for Project Mayflower. Upload a Colonist Collector recording, and the engine replays it
through the Catan rules and reviews the player's two setup settlements.

## Layout

This repo expects the engine repo **next to it**, on a branch that has the Catan rules (`catan-rules`, or `main` once merged):

```
mayflower/
  engine/   <- git checkout catan-rules
  api/      <- this repo
```

## Run

```
uv sync
uv run pytest
uv run uvicorn --factory mayflower_api.main:create_app --reload --port 8000     # docs at http://127.0.0.1:8000/docs
```

Config (environment variables): `MAYFLOWER_CORS_ORIGINS` (default: Vite dev server on :5173),
`MAYFLOWER_DATA_DIR` (where saved matches go; default `./data`, empty string = memory only), `MAYFLOWER_MAX_UPLOAD_MB` (default 50),
`MAYFLOWER_INLINE_JOBS=1` (run each job inside the upload request; the tests do this).
`MAYFLOWER_ENGINE_DIR` points the tests at the engine repo if it isn't at `../engine`.

## How it fits together

```
web --POST /matches (file)--> API: cheap checks -> save upload -> queue -> 202 {id, status: "queued"}
web --GET /matches/{id}?after=<revision> (long poll)--> waits on the server until the match changes
worker: engine replay -> frames saved -> [full analysis: opening review + win chances] -> upload deleted
```

Two modes, picked at upload with `?analysis=`:

- `replay`: queued -> replaying -> complete. Board and moves only, about a second.
- `full` (default): queued -> replaying -> reviewing (frames ready) -> complete. Adds the opening review and a
  `winChance` per seat on every frame (the frames file is rewritten, so fetch the frames again on complete).

Polling: `GET /matches/{id}?after=<revision>` holds the request (up to `wait`, default 25 s) until the match's `revision`
goes past the one you have, or the match finishes. A whole full analysis is a handful of requests.

Win chances (`winprob.py`) are a placeholder until the bot evaluates positions: a softmax over public features
(points, production, cards, development cards, knights, road, harbors) with weights fitted on engine self-play by
`uv run --with numpy python scripts/fit_winprob.py`. The fit and its held-out scores are in `winprob_weights.json`.

The engine is the only thing that reads recordings: the web draws the board and frames the API returns.

**Privacy:** there are no accounts yet, so nothing lists matches. A match is reachable only by its random id (its link);
the web keeps the ids of games uploaded from that browser in localStorage. Listing comes back per user with profiles.
The queue (`jobs.py`) is basic and in-process: one worker thread, heavy stages in one worker process.
`JobRunner.submit` is the seam a real broker would replace. After a restart, matches that never started are
re-queued and ones cut off mid-stage are marked `failed` (`interrupted`).

## Endpoints (v1)

| Method | Path | |
| --- | --- | --- |
| GET | `/api/v1/health` | Liveness, version, whether the Catan rules loaded, jobs waiting |
| POST | `/api/v1/matches` | Multipart upload (`file`). Query: `analysis` (`replay` or `full`, default `full`), `seat`, `budget` (s, default 20), `candidates` (default 8), `seed`. Returns **202** and the queued match. |
| GET | `/api/v1/matches/{id}` | Status, `revision`, `queuePosition`, players, board, replay issues, review, error. Long poll with `?after=<revision>`. |
| GET | `/api/v1/matches/{id}/frames` | One frame per engine move (several MB raw, gzipped on the wire). 409 until `framesReady`. |

Upload errors are `{"code", "message"}`: `invalid_json`, `not_a_collector_export`, `unreadable_recording`, `bad_seat`,
`no_recording_player` (422); `too_large` (413). A job that fails later sets `status: "failed"` and
`error: {stage, code, message}` (`stage` is `replay` or `review`; a failed review still has its frames).

The full contract is in `docs/openapi.json` (regenerate: `uv run python -m mayflower_api.export_openapi docs/openapi.json`).

## Contract notes for the web

- **Every board id is Colonist's index:** hex `id` (`tileHexStates`), `vertexId` (`tileCornerStates`), `edgeId`
  (`tileEdgeStates`). The board, frames and review share them, so review candidates draw straight onto a frame.
- Frames are from the recording player's point of view: their `hand` is exact; opponents have `range` (`[low, high]` per
  resource, in the `resources` order) instead.
- Review fields match `web/src/types/game.ts`: `evaluation` is an `EvaluationMetadata`, each candidate has the
  `CandidatePlacement` fields (`vertexId`, `rank`, `winProbability`, `deltaEV`, `grade`, `isAboutEqual`, `annotation`) plus extras.
- `deltaEV` is win probability minus the best candidate's, so it is **0 or negative**. Format the sign; don't prefix `+`.

## What the baseline evaluator can and can't do

`MonteCarloEvaluator` estimates win chance from random-play rollouts (everyone plays randomly after the placement, trading off).
The engine runs about 8 such rollouts per second per core, so a 20 s review gets roughly 10 rollouts per candidate. That is
**too few to separate candidates**: intervals are wide, and most corners come back "about equal". The review reports this
honestly (it never grades a move down on noise) but isn't yet useful advice. The `OpeningEvaluator` protocol in
`evaluators/base.py` is where a stronger bot plugs in; `build_review(..., evaluator=...)` takes it.

## Prototype shortcuts (and what replaces them)

- The queue lives in the API process, one job at a time (not Redis/Celery as in the design doc).
- Matches are JSON files in the data dir, not PostgreSQL. The uploaded recording is deleted once its job finishes.
- Only the opening is reviewed. No Dockerfile yet (the path dependency on `../engine` needs a compose build context).
