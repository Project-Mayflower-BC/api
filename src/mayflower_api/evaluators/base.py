"""The evaluator interface: the seam where the team's real bot plugs in.

An evaluator scores candidate setup settlements for one seat. The review
builder shortlists corners, hands them over, and turns the estimates into
ranks, grades and advice. Swap `MonteCarloEvaluator` for a stronger bot by
implementing `evaluate` and passing it to `build_review`.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol, Sequence


@dataclass(frozen=True)
class Estimate:
    win_probability: float
    low: float  # 95% interval
    high: float
    rollouts: int


class OpeningEvaluator(Protocol):
    name: str
    description: str

    def evaluate(self, game: Any, state: Any, seat: int, corners: Sequence[int], budget_seconds: float) -> dict[int, Estimate]:
        """Estimate `seat`'s chance to win after settling on each corner, from `state`
        (a setup_settlement decision for `seat`). Must stay near `budget_seconds`."""
        ...
