"""Baseline opening evaluator: random-play rollouts, as many as the budget allows.

For each candidate corner: sample a full state consistent with what the seat
knows, place the settlement, finish the game with random play, and record
whether the seat won. The average over rollouts is the win-chance estimate.

Honest limits (shown to the user in `EvaluatorInfo.description`):
- Everyone, including the player's own later moves, plays randomly in the
  rollouts, so the numbers measure how good a position is, not how a strong
  player would do from it.
- Trading is switched off in rollouts to make them about 4x faster.
- With a ~20 s budget each candidate gets only a few dozen rollouts, so
  estimates are noisy. The review reports a 95% interval and calls moves whose
  intervals overlap the best one "about equal" instead of grading them.
"""

from __future__ import annotations

import dataclasses
import math
import random
import time
from typing import Any, Sequence

from .base import Estimate

MAX_ROLLOUT_MOVES = 5000


def wilson(wins: float, n: int, z: float = 1.96) -> tuple[float, float]:
    """95% Wilson score interval for a win rate."""
    if n == 0:
        return 0.0, 1.0
    p = wins / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return max(0.0, centre - half), min(1.0, centre + half)


class MonteCarloEvaluator:
    name = "random-rollout"

    def __init__(self, seed: int = 0, trading_in_rollouts: bool = False) -> None:
        self.seed = seed
        self.trading_in_rollouts = trading_in_rollouts
        self.description = (
            "Win chance from random-play rollouts (all players, including you, play randomly after the "
            "placement; trading off). Noisy: moves whose intervals overlap the best are called about equal."
        )

    def evaluate(self, game: Any, state: Any, seat: int, corners: Sequence[int], budget_seconds: float) -> dict[int, Estimate]:
        rng = random.Random(f"{self.seed}:{seat}:{state.turn}:{len(state.events.all())}")
        view = game.view_for(state, seat)
        wins = {c: 0.0 for c in corners}
        runs = {c: 0 for c in corners}
        deadline = time.perf_counter() + budget_seconds
        n_players = state.settings.num_players
        stop = False
        while not stop:
            for c in corners:  # round-robin, so a deadline cut leaves a fair comparison
                if time.perf_counter() > deadline and all(runs.values()):
                    stop = True
                    break
                wins[c] += self._rollout(game, view, seat, c, rng, n_players)
                runs[c] += 1
        out = {}
        for c in corners:
            lo, hi = wilson(wins[c], runs[c])
            out[c] = Estimate(wins[c] / runs[c], lo, hi, runs[c])
        return out

    def _rollout(self, game: Any, view: Any, seat: int, corner: int, rng: random.Random, n_players: int) -> float:
        s = game.determinize(view, rng)
        if not self.trading_in_rollouts:
            s.settings = dataclasses.replace(s.settings, max_trade_offers_per_turn=0)
        s = game.apply(s, ("settlement", corner))
        for _ in range(MAX_ROLLOUT_MOVES):
            if game.is_terminal(s):
                return game.returns(s)[seat]
            s = game.apply(s, rng.choice(game.legal_moves(s)))
        return 1.0 / n_players  # hit the move cap with no winner: count as an even share
