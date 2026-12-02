"""Fit the win-chance weights (src/mayflower_api/winprob_weights.json) on engine self-play.

    uv run --with numpy python scripts/fit_winprob.py --games 400

Plays random-bot games (4 players, trading on), samples positions along each
game, and fits the softmax weights in winprob.py to who won, with a little L2
so no weight runs away. Holds out a fifth of the games and reports the
held-out log loss and Brier score against the 25%-each baseline, so the file
records how much better than a coin flip it is.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import numpy as np
from mayflower_engine.bots import RandomBot
from mayflower_engine.games.catan import CatanGame
from mayflower_engine.runner import play_game
from mayflower_engine.settings import GameSettings
from mayflower_engine.viewer.frames import from_moves

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from mayflower_api.winprob import FEATURES, WEIGHTS_FILE, features  # noqa: E402

N_PLAYERS = 4


def sample_game(seed: int, every: int) -> tuple[np.ndarray, np.ndarray] | None:
    settings = GameSettings(num_players=N_PLAYERS, max_trade_offers_per_turn=3)
    game = CatanGame()
    result = play_game(game, [RandomBot() for _ in range(N_PLAYERS)], settings, seed)
    if result.winner is None:
        return None
    data = from_moves(settings, seed, result.moves)
    board = game.new_game(settings, seed).board
    xs, ys = [], []
    for k, frame in enumerate(data["frames"]):
        if k % every or frame["phase"].startswith("setup") or frame["winner"] is not None:
            continue
        xs.append([features(board, frame, s) for s in range(N_PLAYERS)])
        ys.append(result.winner)
    return np.array(xs, dtype=float), np.array(ys, dtype=int)


def probs(w: np.ndarray, x: np.ndarray) -> np.ndarray:
    s = x @ w  # (samples, players)
    s -= s.max(axis=1, keepdims=True)
    e = np.exp(s)
    return e / e.sum(axis=1, keepdims=True)


def fit(x: np.ndarray, y: np.ndarray, l2: float, steps: int = 3000, lr: float = 0.05) -> np.ndarray:
    w = np.zeros(x.shape[2])
    onehot = np.eye(N_PLAYERS)[y]
    # Adam on mean cross-entropy + L2.
    m = v = np.zeros_like(w)
    for t in range(1, steps + 1):
        p = probs(w, x)
        grad = np.einsum("np,npf->f", p - onehot, x) / len(y) + l2 * w
        m = 0.9 * m + 0.1 * grad
        v = 0.999 * v + 0.001 * grad * grad
        w = w - lr * (m / (1 - 0.9 ** t)) / (np.sqrt(v / (1 - 0.999 ** t)) + 1e-8)
    return w


def scores(w: np.ndarray, x: np.ndarray, y: np.ndarray) -> dict:
    p = probs(w, x)
    onehot = np.eye(N_PLAYERS)[y]
    return {
        "logLoss": float(-np.log(p[np.arange(len(y)), y] + 1e-12).mean()),
        "brier": float(((p - onehot) ** 2).sum(axis=1).mean()),
        "leaderWins": float((p.argmax(axis=1) == y).mean()),
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--games", type=int, default=400)
    ap.add_argument("--every", type=int, default=6, help="sample every Nth position")
    ap.add_argument("--l2", type=float, default=1e-3)
    ap.add_argument("--seed", type=int, default=1000)
    args = ap.parse_args()

    started = time.perf_counter()
    games = []
    for i in range(args.games):
        g = sample_game(args.seed + i, args.every)
        if g is not None:
            games.append(g)
        if (i + 1) % 50 == 0:
            print(f"  {i + 1}/{args.games} games ({time.perf_counter() - started:.0f}s)", flush=True)
    split = len(games) * 4 // 5
    train_x = np.concatenate([g[0] for g in games[:split]])
    train_y = np.concatenate([g[1] for g in games[:split]])
    test_x = np.concatenate([g[0] for g in games[split:]])
    test_y = np.concatenate([g[1] for g in games[split:]])

    w = fit(train_x, train_y, args.l2)
    held_out = scores(w, test_x, test_y)
    baseline = scores(np.zeros_like(w), test_x, test_y)
    out = {
        "features": list(FEATURES),
        "weights": [round(float(x), 5) for x in w],
        "fittedOn": {"games": len(games), "positions": int(len(train_y) + len(test_y)), "bots": "RandomBot x4, trading on",
                     "seed": args.seed},
        "heldOut": {k: round(v, 4) for k, v in held_out.items()},
        "baseline25": {k: round(v, 4) for k, v in baseline.items()},
    }
    WEIGHTS_FILE.write_text(json.dumps(out, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(out, indent=2))
    print(f"wrote {WEIGHTS_FILE} in {time.perf_counter() - started:.0f}s")


if __name__ == "__main__":
    main()
