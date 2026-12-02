"""Id mapping between the engine and the web client.

The web client names hexes, corners and edges by Colonist's own indices (the
keys of `tileHexStates`, `tileCornerStates` and `tileEdgeStates` in the
recording's board snapshot). The engine uses its own ids. Both describe the
same (x, y[, z]) positions, so the snapshot is the translation table.
"""

from __future__ import annotations

from dataclasses import dataclass

from mayflower_engine.games.catan.topology import CORNER_ID, EDGE_ID, HEX_ID
from mayflower_engine.replay.colonist import game_messages

# Colonist colour codes. 5 is black (players call code-5 seats "black" in recorded chat).
COLONIST_COLOR_NAMES = {1: "red", 2: "blue", 3: "orange", 4: "white", 5: "black", 10: "white"}
FALLBACK_COLORS = ("red", "blue", "orange", "white", "black")


def snapshot(recording: dict) -> dict:
    """The payload of the first full game snapshot (message type 4)."""
    for msg in game_messages(recording):
        if msg.get("type") == 4 and isinstance(msg.get("payload"), dict):
            return msg["payload"]
    raise ValueError("no board snapshot in the recording")


@dataclass(frozen=True)
class ColonistIds:
    """Engine id -> Colonist index, for each kind of board position."""

    hex: dict[int, int]
    vertex: dict[int, int]
    edge: dict[int, int]
    hex_coords: dict[int, tuple[int, int]]  # Colonist hex index -> its (x, y) in Colonist's grid


def colonist_ids(recording: dict) -> ColonistIds:
    ms = snapshot(recording)["gameState"]["mapState"]
    hexes = {int(k): (h["x"], h["y"]) for k, h in ms["tileHexStates"].items()}
    return ColonistIds(
        hex={HEX_ID[xy]: k for k, xy in hexes.items()},
        vertex={CORNER_ID[(c["x"], c["y"], c["z"])]: int(k) for k, c in ms["tileCornerStates"].items()},
        edge={EDGE_ID[(e["x"], e["y"], e["z"])]: int(k) for k, e in ms["tileEdgeStates"].items()},
        hex_coords=hexes,
    )


def corner_to_vertex_id(recording: dict) -> dict[int, int]:
    """Engine corner id -> Colonist corner index."""
    return colonist_ids(recording).vertex


def seat_colors(colonist_colors: list[int]) -> list[str]:
    """A distinct display colour per seat. Colonist colours we draw keep their colour; a colour we
    don't have (Colonist has more than four), or a second seat mapping to the same one, gets the
    first colour nobody is using, so two players never look alike."""
    out: list[str | None] = []
    used: set[str] = set()
    for c in colonist_colors:
        name = COLONIST_COLOR_NAMES.get(c)
        if name in used:
            name = None
        out.append(name)
        if name:
            used.add(name)
    for s, name in enumerate(out):
        if name is None:
            free = [c for c in FALLBACK_COLORS if c not in used]
            out[s] = free[0] if free else FALLBACK_COLORS[s % len(FALLBACK_COLORS)]
            used.add(out[s])  # type: ignore[arg-type]
    return out  # type: ignore[return-value]
