"""Win chance for every player at every move: a fast position evaluator.

Simulating each position would take minutes per game, so this scores what
anyone at the table can see (points, production, cards in hand, development
cards, knights, road length, harbors) and turns the scores into chances with a
softmax: P(seat i wins) = exp(w . f_i) / sum_j exp(w . f_j).

The weights are fitted, not guessed: scripts/fit_winprob.py plays engine
self-play games and fits w to who actually won (winprob_weights.json records
how many games and how well it scored). Self-play bots aren't people, so treat
the result as an estimate; a stronger bot or a model trained on real games
replaces it behind the same `win_chances` function.

Only public information is used, so the bar never leaks an opponent's hidden
victory-point cards, and every seat is scored the same way.
"""

from __future__ import annotations

import json
import math
from functools import lru_cache
from pathlib import Path
from typing import Any, Sequence

from mayflower_engine.games.catan.constants import DESERT
from mayflower_engine.games.catan.state import CITY
from mayflower_engine.games.catan.topology import CORNER_HEXES

FEATURES = ("vp", "vp_squared", "production", "variety", "cards", "dev_cards", "knights", "road", "harbors")
WEIGHTS_FILE = Path(__file__).with_name("winprob_weights.json")


def _pips(number: int) -> int:
    return 0 if not number else 6 - abs(7 - number)


def features(board: Any, frame: dict, seat: int) -> list[float]:
    """Public features of `seat` in an engine frame (mayflower_engine.viewer.frames format)."""
    p = frame["players"][seat]
    production = 0
    resources: set[int] = set()
    harbors: set[int] = set()
    for c, owner in enumerate(frame["corner_owner"]):
        if owner != seat:
            continue
        mult = 2 if frame["corner_level"][c] == CITY else 1
        for h in CORNER_HEXES[c]:
            t = board.hex_terrain[h]
            if t == DESERT:
                continue
            resources.add(t)
            if h != frame["robber"]:
                production += mult * _pips(board.hex_number[h])
        if board.corner_port[c] >= 0:
            harbors.add(board.corner_port[c])
    vp = p["public_vp"]
    return [vp, vp * vp / 10.0, production / 10.0, len(resources), min(p["cards"], 12) / 4.0,
            p["dev"], p["knights"], p["road"] / 4.0, len(harbors)]


@lru_cache(maxsize=1)
def model() -> dict:
    data = json.loads(WEIGHTS_FILE.read_text(encoding="utf-8"))
    if tuple(data["features"]) != FEATURES:
        raise ValueError(f"{WEIGHTS_FILE.name} was fitted for other features; re-run scripts/fit_winprob.py")
    return data


def softmax(scores: Sequence[float]) -> list[float]:
    top = max(scores)
    exps = [math.exp(s - top) for s in scores]
    total = sum(exps)
    return [e / total for e in exps]


def win_chances(board: Any, frame: dict, weights: Sequence[float] | None = None) -> list[float]:
    """One chance per seat, summing to 1. A finished game gives the winner 1."""
    n = len(frame["players"])
    if frame.get("winner") is not None:
        return [1.0 if s == frame["winner"] else 0.0 for s in range(n)]
    w = weights if weights is not None else model()["weights"]
    scores = [sum(wi * fi for wi, fi in zip(w, features(board, frame, s))) for s in range(n)]
    return [round(p, 4) for p in softmax(scores)]
