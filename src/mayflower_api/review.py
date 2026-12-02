"""Build an opening review from a Collector recording.

Pipeline: recording JSON -> engine replay (every move checked by the Catan
rules) -> for each of the recording player's two setup settlements, score the
legal corners with an evaluator -> rank, grade and explain.

The two halves are separate (`replay_recording`, `review_opening`) so the job
runner can save the replay before the slow review starts.
"""

from __future__ import annotations

import time
from typing import Sequence

from mayflower_engine.games.catan import CatanGame
from mayflower_engine.games.catan import state as S
from mayflower_engine.replay.colonist import GameRecord, parse
from mayflower_engine.replay.replayer import ReplayResult, replay

from .evaluators import Estimate, MonteCarloEvaluator, OpeningEvaluator
from .evaluators.heuristic import production, shortlist_score
from .ids import corner_to_vertex_id, seat_colors, snapshot
from .schemas import Candidate, Evaluation, EvaluatorInfo, OpeningReview, PlacementReview, PlayerInfo, Production

GAME = CatanGame()
CLOSE_CALL = 0.03  # a gap smaller than this (win probability) is never worse than "good"
INACCURACY, MISTAKE = 0.05, 0.10


class ReviewError(Exception):
    def __init__(self, code: str, message: str, status: int = 422) -> None:
        super().__init__(message)
        self.code, self.message, self.status = code, message, status

    def __reduce__(self):  # so it survives the trip back from the worker process
        return (ReviewError, (self.code, self.message, self.status))


def _pct(x: float) -> str:
    return f"{x * 100:.0f}%"


def _describe(prod: dict) -> str:
    text = f"{prod['pips']} pips on {', '.join(prod['resources']) or 'nothing'}"
    return text + (f", {prod['port']} harbor" if prod["port"] else "")


def candidate_grade(rank: int, est: Estimate, best: Estimate) -> tuple[str, bool]:
    """(grade, is_about_equal) for one candidate against the best one."""
    if rank == 1:
        return "best", False
    if est.high >= best.low:  # the 95% intervals overlap: not statistically distinguishable
        return "good", True
    return ("good" if best.win_probability - est.win_probability < CLOSE_CALL else "inaccuracy"), False


def move_grade(rank: int, est: Estimate, best: Estimate) -> str:
    """Grade for the settlement the player actually chose."""
    if rank == 1:
        return "best"
    if est.high >= best.low:
        return "good"
    gap = best.win_probability - est.win_probability
    return "good" if gap < CLOSE_CALL else "inaccuracy" if gap < INACCURACY else "mistake" if gap < MISTAKE else "blunder"


def review_placement(
    *, order: int, seat: int, color: str, name: str, state, chosen_corner: int, vertex_of: dict[int, int],
    evaluator: OpeningEvaluator, budget: float, top_k: int,
) -> PlacementReview:
    board = state.board
    legal = [m[1] for m in GAME.legal_moves(state) if m[0] == "settlement"]
    ranked = sorted(legal, key=lambda c: shortlist_score(board, c), reverse=True)
    corners = ranked[:top_k]
    if chosen_corner not in corners:
        corners.append(chosen_corner)
    est = evaluator.evaluate(GAME, state, seat, corners, budget)

    order_ = sorted(corners, key=lambda c: (-est[c].win_probability, -shortlist_score(board, c)))
    best_c = order_[0]
    best = est[best_c]
    candidates: list[Candidate] = []
    for rank, c in enumerate(order_, start=1):
        e, prod = est[c], production(board, c)
        grade, equal = candidate_grade(rank, e, best)
        delta = e.win_probability - best.win_probability
        if rank == 1:
            note = f"Top pick: {_describe(prod)}."
        elif equal:
            note = f"About equal to the top pick: {_describe(prod)}."
        else:
            note = f"{abs(delta) * 100:.1f} points behind the top pick: {_describe(prod)}."
        candidates.append(Candidate(
            vertex_id=vertex_of[c], corner_id=c, rank=rank, win_probability=round(e.win_probability, 4),
            win_probability_low=round(e.low, 4), win_probability_high=round(e.high, 4), rollouts=e.rollouts,
            delta_ev=round(delta, 4), grade=grade, is_about_equal=equal, annotation=note,
            production=Production(**prod), chosen=(c == chosen_corner),
        ))

    chosen = next(c for c in candidates if c.corner_id == chosen_corner)
    ce = est[chosen_corner]
    grade = move_grade(chosen.rank, ce, best)
    n = len(candidates)
    prod = production(board, chosen_corner)
    if chosen.rank == 1:
        advice = (f"Your pick ranked #1 of {n} corners evaluated ({_describe(prod)}). "
                  f"Win chance about {_pct(ce.win_probability)} (range {_pct(ce.low)}-{_pct(ce.high)}).")
    elif grade == "good":
        top_prod = production(board, best_c)
        advice = (f"Close call: your pick ranked #{chosen.rank} of {n}, but its range ({_pct(ce.low)}-{_pct(ce.high)}) "
                  f"overlaps the top pick's, so the simulations can't tell them apart. "
                  f"Top pick: {_describe(top_prod)}; yours: {_describe(prod)}.")
        if top_prod["pips"] - prod["pips"] >= 4:  # a plain fact, not a probability claim
            advice += f" Yours has {top_prod['pips'] - prod['pips']} fewer pips of production."
    else:
        advice = (f"The top pick scored {abs(chosen.delta_ev) * 100:.1f} points higher than yours "
                  f"({_pct(best.win_probability)} vs {_pct(ce.win_probability)}). "
                  f"Top pick: {_describe(production(board, best_c))}; yours: {_describe(prod)}.")
    return PlacementReview(
        order=order, seat=seat, color=color, player_name=name,  # type: ignore[arg-type]
        chosen_vertex_id=vertex_of[chosen_corner], best_vertex_id=vertex_of[best_c],
        evaluation=Evaluation(win_probability=round(ce.win_probability, 4), delta_ev=round(chosen.delta_ev, 4),
                              move_grade=grade, advice_summary=advice),  # type: ignore[arg-type]
        candidates=candidates,
    )


def setup_decisions(result: ReplayResult, seat: int) -> list[tuple]:
    """(state before the move, corner chosen) for each setup settlement `seat` placed."""
    out = []
    steps = result.steps
    for i, step in enumerate(steps):
        before = result.initial if i == 0 else steps[i - 1].state
        if before.phase == S.SETUP_SETTLEMENT and step.seat == seat and step.move[0] == "settlement":
            out.append((before, step.move[1]))
    return out


def check_upload(recording: dict, seat: int | None) -> None:
    """Cheap checks done before queueing, so an unusable upload fails at once instead of in the worker."""
    try:
        snap = snapshot(recording)
        play_order = snap["playOrder"]
    except (KeyError, TypeError, ValueError) as e:
        raise ReviewError("unreadable_recording", f"no usable board snapshot: {e}") from e
    if seat is None:
        if snap.get("playerColor") not in play_order:
            raise ReviewError("no_recording_player", "this recording doesn't say which player recorded it; pass ?seat=")
    elif not 0 <= seat < len(play_order):
        raise ReviewError("bad_seat", f"seat must be 0..{len(play_order) - 1}")


def replay_recording(recording: dict, source: str) -> tuple[GameRecord, ReplayResult]:
    """Parse the recording and replay it through the Catan rules."""
    try:
        record: GameRecord = parse(recording, source)
    except Exception as e:  # LoadError and malformed payloads alike
        raise ReviewError("unreadable_recording", f"{type(e).__name__}: {e}") from e
    return record, replay(record)


def players(record: GameRecord) -> list[PlayerInfo]:
    colors = seat_colors(list(record.colors))
    return [PlayerInfo(seat=s, color=colors[s], name=record.names[s],  # type: ignore[arg-type]
                       is_recording_player=(s == record.me)) for s in range(len(record.names))]


def resolve_seat(record: GameRecord, seat: int | None) -> int:
    if seat is None:
        seat = record.me
    if seat is None:
        raise ReviewError("no_recording_player", "this recording doesn't say which player recorded it; pass ?seat=")
    if not 0 <= seat < len(record.names):
        raise ReviewError("bad_seat", f"seat must be 0..{len(record.names) - 1}")
    return seat


def review_opening(
    recording: dict, record: GameRecord, result: ReplayResult, *, seat: int | None = None, budget: float = 20.0,
    top_k: int = 8, seed: int = 0, evaluator: OpeningEvaluator | None = None,
) -> OpeningReview:
    started = time.perf_counter()
    seat = resolve_seat(record, seat)
    try:
        vertex_of = corner_to_vertex_id(recording)
    except (KeyError, ValueError) as e:
        raise ReviewError("unreadable_recording", f"board snapshot unusable: {e}") from e

    evaluator = evaluator or MonteCarloEvaluator(seed=seed)
    decisions = setup_decisions(result, seat)
    notes: list[str] = []
    placements: list[PlacementReview] = []
    if not decisions:
        notes.append("No setup placements by this player were found (capture may have started after setup), so there is no opening review.")
    for order, (before, corner) in enumerate(decisions, start=1):
        placements.append(review_placement(
            order=order, seat=seat, color=seat_colors(list(record.colors))[seat], name=record.names[seat], state=before,
            chosen_corner=corner, vertex_of=vertex_of, evaluator=evaluator, budget=budget / len(decisions), top_k=top_k,
        ))

    return OpeningReview(
        seat=seat,
        evaluator=EvaluatorInfo(name=evaluator.name, description=evaluator.description, budget_seconds=budget,
                                candidates_per_placement=top_k),
        opening_review=placements, notes=notes, elapsed_seconds=round(time.perf_counter() - started, 2),
    )
