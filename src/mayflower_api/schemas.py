"""The API contract (v1).

Field names are camelCase on the wire and match the web client's types in
`web/src/types/game.ts` (`EvaluationMetadata`, `CandidatePlacement`,
`MoveGrade`) so the Review view can use them without translation.

`vertexId` is the **Colonist corner index** (the key in the recording's
`tileCornerStates`). It is the same id the web's `colonistAdapter` uses for
buildings, so a candidate can be drawn on the board directly.
`cornerId` is the engine's own corner id, kept for debugging.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field
from pydantic.alias_generators import to_camel

MoveGrade = Literal["best", "good", "inaccuracy", "mistake", "blunder"]
PlayerColor = Literal["red", "blue", "orange", "white"]


class Model(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)


class Production(Model):
    pips: int
    resources: list[str]
    port: str | None = None


class Candidate(Model):
    vertex_id: int
    corner_id: int
    rank: int
    win_probability: float
    win_probability_low: float
    win_probability_high: float
    rollouts: int
    # Alias is explicit: to_camel would give "deltaEv", but the web's types say "deltaEV".
    delta_ev: float = Field(alias="deltaEV")  # win probability minus the best candidate's (0 for the best)
    grade: Literal["best", "good", "inaccuracy"]
    is_about_equal: bool
    annotation: str
    production: Production
    chosen: bool = False


class Evaluation(Model):
    """Same shape as the web's `EvaluationMetadata`."""

    win_probability: float
    delta_ev: float = Field(alias="deltaEV")  # chosen minus best (<= 0)
    move_grade: MoveGrade
    advice_summary: str


class PlacementReview(Model):
    order: int  # 1 = first settlement of the setup, 2 = second
    seat: int
    color: PlayerColor
    player_name: str
    chosen_vertex_id: int
    best_vertex_id: int
    evaluation: Evaluation
    candidates: list[Candidate]


class PlayerInfo(Model):
    seat: int
    color: PlayerColor
    name: str
    is_recording_player: bool


class ReplayIssue(Model):
    severity: str
    text: str


class ReplayInfo(Model):
    engine_moves: int
    winner_seat: int | None
    issues: list[ReplayIssue]
    notes: list[str]


class EvaluatorInfo(Model):
    name: str
    description: str
    budget_seconds: float
    candidates_per_placement: int


class Review(Model):
    id: str
    status: Literal["complete"]  # later: "queued" | "running" | "failed" once jobs move to a worker
    schema_version: Literal["v1"] = "v1"
    source: str
    created_at: str
    evaluator: EvaluatorInfo
    players: list[PlayerInfo]
    replay: ReplayInfo
    opening_review: list[PlacementReview]
    elapsed_seconds: float


class Health(Model):
    status: Literal["ok"]
    version: str
    engine_catan: bool


class ErrorBody(Model):
    code: str
    message: str
