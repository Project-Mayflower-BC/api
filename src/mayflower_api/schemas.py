"""The API contract (v1).

Field names are camelCase on the wire and match the web client's types in
`web/src/types/game.ts` (`EvaluationMetadata`, `CandidatePlacement`,
`MoveGrade`) so the Review view can use them without translation.

Board positions use **Colonist's indices** throughout: `vertexId` is the key in
the recording's `tileCornerStates`, `edgeId` in `tileEdgeStates`, hex `id` in
`tileHexStates` (see ids.py). Reviews, frames and the board all share them, so a
candidate can be drawn on a frame's board directly. `cornerId` is the engine's
own corner id, kept for debugging.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field
from pydantic.alias_generators import to_camel

MoveGrade = Literal["best", "good", "inaccuracy", "mistake", "blunder"]
PlayerColor = Literal["red", "blue", "orange", "white", "black"]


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
    frame: int | None = None  # the first frame the issue applies to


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


class WinModelInfo(Model):
    name: str
    description: str


class OpeningReview(Model):
    seat: int
    evaluator: EvaluatorInfo
    opening_review: list[PlacementReview]
    notes: list[str]
    elapsed_seconds: float
    win_model: WinModelInfo | None = None  # what produced the frames' winChance (full analysis only)


# ---- matches -------------------------------------------------------------------------------

MatchStatus = Literal["queued", "replaying", "reviewing", "complete", "failed"]
ResourceType = Literal["brick", "wood", "sheep", "wheat", "ore", "desert"]
PortType = Literal["brick", "wood", "sheep", "wheat", "ore", "generic"]


AnalysisMode = Literal["replay", "full"]


class MatchOptions(Model):
    analysis: AnalysisMode = "full"  # replay: board and moves only; full: also the opening review and win chances
    seat: int | None = None
    budget: float = 20.0
    candidates: int = 8
    seed: int = 0


class StageError(Model):
    stage: Literal["replay", "review"]
    code: str
    message: str


class HexInfo(Model):
    id: int  # Colonist hex index
    q: int  # Colonist grid x
    r: int  # Colonist grid y
    resource: ResourceType
    number: int | None


class PortInfo(Model):
    edge_id: int  # Colonist edge index
    type: PortType
    ratio: Literal[2, 3]


class VertexInfo(Model):
    id: int  # Colonist corner index
    x: float  # position for unit-radius pointy-top hexes centred on (0, 0); hex (q, r) sits at
    y: float  # x = sqrt(3) * (q + r / 2), y = 1.5 * r, so multiply by the drawn hex radius


class EdgeInfo(Model):
    id: int  # Colonist edge index
    v1: int  # Colonist corner indices of its two ends
    v2: int


class BoardInfo(Model):
    hexes: list[HexInfo]
    vertices: list[VertexInfo]
    edges: list[EdgeInfo]
    ports: list[PortInfo]
    robber_hex_id: int | None


class Match(Model):
    """A recording uploaded for replay and review. Poll it until `status` is complete or failed.

    replay mode:   queued -> replaying -> complete
    full analysis: queued -> replaying -> reviewing (frames ready) -> complete (frames now carry winChance)
    Any stage can end in failed. `revision` goes up on every change: pass it back as ?after= to wait for the next one.
    """

    id: str
    revision: int = 0
    status: MatchStatus
    schema_version: Literal["v1"] = "v1"
    source: str
    created_at: str
    updated_at: str
    options: MatchOptions
    queue_position: int | None = None  # 1 = next to run; only while queued
    frames_ready: bool = False
    frame_count: int = 0
    recording_seat: int | None = None
    players: list[PlayerInfo] = []
    board: BoardInfo | None = None
    replay: ReplayInfo | None = None
    review: OpeningReview | None = None
    error: StageError | None = None


class DevPlayed(Model):
    knight: int
    road_building: int
    year_of_plenty: int
    monopoly: int


class FramePlayer(Model):
    seat: int
    dev_played: DevPlayed  # development cards played so far, by type (public)
    cards: int
    hand: list[int] | None  # per resource, in MatchFrames.resources order; only for the recording player
    range: list[list[int]] | None  # [low, high] per resource for opponents, from the card tracker
    dev_cards: int
    public_vp: int
    vp: int | None
    knights: int
    road_length: int
    roads_left: int
    settlements_left: int
    cities_left: int


class FrameBuilding(Model):
    vertex_id: int
    owner: int  # seat
    type: Literal["settlement", "city"]


class FrameRoad(Model):
    edge_id: int
    owner: int


class FrameEvent(Model):
    kind: str
    text: str


class ChatLine(Model):
    seat: int | None
    text: str  # as typed: render as text, never as HTML


class Frame(Model):
    """The game after `index` engine moves (frame 0 is the starting board)."""

    index: int
    seat: int | None
    text: str
    phase: str
    turn: int
    current_seat: int | None
    dice: list[int] | None
    robber_hex_id: int | None
    buildings: list[FrameBuilding]
    roads: list[FrameRoad]
    players: list[FramePlayer]
    longest_road: int | None
    largest_army: int | None
    bank: list[int] | None
    events: list[FrameEvent]
    chat: list[ChatLine]  # players' messages sent after this move
    winner: int | None
    win_chance: list[float] | None = None  # per seat, sums to 1; only after a full analysis


class MatchFrames(Model):
    id: str
    resources: list[str]
    frames: list[Frame]


class Health(Model):
    status: Literal["ok"]
    version: str
    engine_catan: bool
    queued: int


class ErrorBody(Model):
    code: str
    message: str
