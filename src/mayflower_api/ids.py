"""Id mapping between the engine and the web client."""

from __future__ import annotations

from mayflower_engine.games.catan.topology import CORNER_ID
from mayflower_engine.replay.colonist import game_messages

COLONIST_COLOR_NAMES = {1: "red", 2: "blue", 3: "orange", 4: "white", 10: "white"}
FALLBACK_COLORS = ("red", "blue", "orange", "white")


def corner_to_vertex_id(recording: dict) -> dict[int, int]:
    """Engine corner id -> Colonist corner index, from the recording's board snapshot.

    The web client names a vertex by the Colonist corner index (the key in
    `tileCornerStates`); the engine names it by its own id. Both describe the
    same (x, y, z) corner, so the snapshot is the translation table.
    """
    for msg in game_messages(recording):
        if msg.get("type") == 4:
            ms = msg["payload"]["gameState"]["mapState"]
            return {CORNER_ID[(c["x"], c["y"], c["z"])]: int(k) for k, c in ms["tileCornerStates"].items()}
    raise ValueError("no board snapshot in the recording")


def color_name(colonist_color: int, seat: int) -> str:
    return COLONIST_COLOR_NAMES.get(colonist_color) or FALLBACK_COLORS[seat % 4]
