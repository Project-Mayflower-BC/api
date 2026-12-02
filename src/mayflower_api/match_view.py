"""What the web draws: the board and one frame per engine move, in the web's id space.

The frames come from the engine's viewer (`mayflower_engine.viewer.frames.from_replay`),
which already handles the recording player's perspective: their hand is exact,
opponents' hands are a count plus the range the card tracker allows. This module
only reshapes them: engine hex/corner/edge ids become Colonist indices (ids.py),
the dense per-corner arrays become lists of pieces, and keys become camelCase.
"""

from __future__ import annotations

from typing import Any

from mayflower_engine.games.catan.constants import (
    COLONIST_RESOURCE_NAMES, DESERT, GENERIC, KNIGHT, MONOPOLY, ROAD_BUILDING, YEAR_OF_PLENTY,
)
from mayflower_engine.games.catan.state import CITY, EMPTY
from mayflower_engine.games.catan.topology import CORNER_COORDS, EDGE_CORNERS, corner_point
from mayflower_engine.replay.colonist import GameRecord
from mayflower_engine.replay.replayer import ReplayResult
from mayflower_engine.viewer.frames import from_replay

from .ids import ColonistIds
from . import winprob
from .schemas import BoardInfo, EdgeInfo, HexInfo, PortInfo, ReplayInfo, ReplayIssue, VertexInfo, WinModelInfo

RESOURCES = list(COLONIST_RESOURCE_NAMES)  # the web's names, in the engine's resource order
PORT_TYPES = (*COLONIST_RESOURCE_NAMES, "generic")
DEV_PLAYED_KEYS = {KNIGHT: "knight", ROAD_BUILDING: "roadBuilding", YEAR_OF_PLENTY: "yearOfPlenty", MONOPOLY: "monopoly"}


def board(record: GameRecord, result: ReplayResult, ids: ColonistIds) -> BoardInfo:
    b = record.board
    hexes = []
    for engine_hex, colonist_hex in sorted(ids.hex.items(), key=lambda kv: kv[1]):
        t = b.hex_terrain[engine_hex]
        q, r = ids.hex_coords[colonist_hex]
        hexes.append(HexInfo(id=colonist_hex, q=q, r=r, resource="desert" if t == DESERT else RESOURCES[t],  # type: ignore[arg-type]
                             number=b.hex_number[engine_hex] or None))
    ports = [PortInfo(edge_id=ids.edge[e], type=PORT_TYPES[min(k, GENERIC)], ratio=3 if k >= GENERIC else 2)  # type: ignore[arg-type]
             for e, k in b.ports]
    vertices = []
    for c, coord in enumerate(CORNER_COORDS):
        x, y = corner_point(coord)
        vertices.append(VertexInfo(id=ids.vertex[c], x=round(x, 4), y=round(y, 4)))
    edges = [EdgeInfo(id=ids.edge[e], v1=ids.vertex[a], v2=ids.vertex[b]) for e, (a, b) in enumerate(EDGE_CORNERS)]
    return BoardInfo(hexes=hexes, vertices=sorted(vertices, key=lambda v: v.id), edges=sorted(edges, key=lambda e: e.id),
                     ports=ports, robber_hex_id=ids.hex.get(result.initial.robber))


def _player(seat: int, p: dict, dev_played: list[int]) -> dict[str, Any]:
    return {
        "devPlayed": {key: dev_played[card] for card, key in DEV_PLAYED_KEYS.items()},
        "seat": seat, "cards": p["cards"], "hand": p["hand"], "range": p["range"], "devCards": p["dev"],
        "publicVp": p["public_vp"], "vp": p["vp"], "knights": p["knights"], "roadLength": p["road"],
        "roadsLeft": p["roads_left"], "settlementsLeft": p["settlements_left"], "citiesLeft": p["cities_left"],
    }


def _frame(index: int, f: dict, ids: ColonistIds, dev_played: list[list[int]], chat: list[dict]) -> dict[str, Any]:
    buildings = [
        {"vertexId": ids.vertex[c], "owner": owner, "type": "city" if level == CITY else "settlement"}
        for c, (owner, level) in enumerate(zip(f["corner_owner"], f["corner_level"])) if owner != EMPTY
    ]
    roads = [{"edgeId": ids.edge[e], "owner": owner} for e, owner in enumerate(f["edge_owner"]) if owner != EMPTY]
    return {
        "index": index, "seat": f["seat"], "text": f["text"], "phase": f["phase"], "turn": f["turn"],
        "currentSeat": f["current"], "dice": f["rolled"], "robberHexId": ids.hex.get(f["robber"]),
        "buildings": buildings, "roads": roads, "players": [_player(s, p, dev_played[s]) for s, p in enumerate(f["players"])],
        "longestRoad": f["longest_road"], "largestArmy": f["largest_army"], "bank": f["bank"],
        "events": f["events"], "chat": chat, "winner": f["winner"], "winChance": None,
    }


def _dev_played(result: ReplayResult) -> list[list[list[int]]]:
    """Per frame, per seat, per card type: development cards played so far (public information)."""
    n = len(result.record.names)
    counts = [[0] * 5 for _ in range(n)]
    seen = 0
    out = []
    for state in [result.initial] + [st.state for st in result.steps]:
        log = state.events.all()
        for e in log[seen:]:
            if e[0] == "play_dev":
                counts[e[1]][e[2]] += 1
        seen = len(log)
        out.append([list(c) for c in counts])
    return out


def _chat_by_frame(result: ReplayResult, n_frames: int) -> list[list[dict]]:
    """Players' chat messages. The replay makes each message its own ("say", text) move, so a
    message belongs to the frame that move produced (frame i + 1 for step i)."""
    out: list[list[dict]] = [[] for _ in range(n_frames)]
    for i, st in enumerate(result.steps):
        if st.move and st.move[0] == "say" and i + 1 < n_frames:
            out[i + 1].append({"seat": st.seat, "text": str(st.move[1])})
    return out


def frames(result: ReplayResult, ids: ColonistIds) -> tuple[list[dict[str, Any]], ReplayInfo]:
    """(frames as camelCase dicts, replay info with each issue tied to its frame)."""
    data = from_replay(result)
    played = _dev_played(result)
    chat = _chat_by_frame(result, len(data["frames"]))
    out = [_frame(i, f, ids, played[i], chat[i]) for i, f in enumerate(data["frames"])]
    info = ReplayInfo(
        engine_moves=len(result.steps), winner_seat=result.final.winner,
        issues=[ReplayIssue(severity=i["severity"], text=i["text"], frame=i["frame"]) for i in data["issues"]],
        notes=list(result.record.warnings),
    )
    return out, info


def win_chances(result: ReplayResult) -> list[list[float]]:
    """Per frame, per seat. Uses only public information (see winprob.py)."""
    board = result.record.board
    return [winprob.win_chances(board, f) for f in from_replay(result)["frames"]]


def win_model_info() -> WinModelInfo:
    m = winprob.model()
    fitted, held = m["fittedOn"], m["heldOut"]
    return WinModelInfo(
        name="position-estimate",
        description=(
            f"Estimate from what everyone can see (points, production, cards, development cards, knights, road, "
            f"harbors), fitted on {fitted['games']} engine self-play games. On games it wasn't fitted on, the player it "
            f"favoured went on to win {held['leaderWins'] * 100:.0f}% of the time. A placeholder until the bot evaluates positions."
        ),
    )
