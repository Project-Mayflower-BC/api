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
uv run uvicorn mayflower_api.main:app --reload --port 8000     # docs at http://127.0.0.1:8000/docs
```

Config (environment variables): `MAYFLOWER_CORS_ORIGINS` (default: Vite dev server on :5173),
`MAYFLOWER_DATA_DIR` (also save reviews as JSON files; default: memory only), `MAYFLOWER_MAX_UPLOAD_MB` (default 50).
`MAYFLOWER_ENGINE_DIR` points the tests at the engine repo if it isn't at `../engine`.

## Endpoints (v1)

| Method | Path | |
| --- | --- | --- |
| GET | `/api/v1/health` | Liveness, version, whether the Catan rules loaded |
| POST | `/api/v1/reviews` | Multipart upload (`file`). Query: `seat`, `budget` (s, default 20), `candidates` (default 8), `seed`. Returns the review. |
| GET | `/api/v1/reviews/{id}` | A finished review |

Errors are `{"code", "message"}`: `invalid_json`, `not_a_collector_export`, `unreadable_recording`, `bad_seat`,
`no_recording_player` (422); `too_large` (413); `busy` (503, one review runs at a time); `not_found` (404).

The full contract is in `docs/openapi.json` (regenerate: `uv run python -m mayflower_api.export_openapi docs/openapi.json`).

From the web app:

```ts
const form = new FormData();
form.append('file', file);                       // the File the user picked
const res = await fetch('http://127.0.0.1:8000/api/v1/reviews?budget=20', { method: 'POST', body: form });
const review = await res.json();                 // review.openingReview[i].candidates[j].vertexId ...
```

## Contract notes for the web

- Field names match `web/src/types/game.ts`: `evaluation` is an `EvaluationMetadata`, each candidate has the
  `CandidatePlacement` fields (`vertexId`, `rank`, `winProbability`, `deltaEV`, `grade`, `isAboutEqual`, `annotation`) plus extras.
- **`vertexId` is the Colonist corner index**, the same id `colonistAdapter.ts` uses for buildings.
- `deltaEV` is win probability minus the best candidate's, so it is **0 or negative**. `ReviewView.tsx` prefixes a literal `+`,
  which would print `+-3.0% EV`. Format the sign there.
- Match a placement to the board by `order` (1 or 2) and `color`; draw candidates with `vertexId`.

## What the baseline evaluator can and can't do

`MonteCarloEvaluator` estimates win chance from random-play rollouts (everyone plays randomly after the placement, trading off).
The engine runs about 8 such rollouts per second per core, so a 20 s review gets roughly 10 rollouts per candidate. That is
**too few to separate candidates**: intervals are wide, and most corners come back "about equal". The review reports this
honestly (it never grades a move down on noise) but isn't yet useful advice. The `OpeningEvaluator` protocol in
`evaluators/base.py` is where a stronger bot plugs in; `build_review(..., evaluator=...)` takes it.

## Prototype shortcuts (and what replaces them)

- Reviews run inside the request. NFR-05 says anything over 100 ms goes through a queue (Redis/Celery per the design doc).
  The response already has `id` and `status`, so moving behind a worker means POST returns 202 + `queued`.
- Reviews are stored in memory (optionally JSON files), not PostgreSQL. The uploaded recording is never stored.
- Only the opening is reviewed. No Dockerfile yet (the path dependency on `../engine` needs a compose build context).
