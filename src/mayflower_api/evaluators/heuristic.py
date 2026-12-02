"""Cheap production heuristics: used to shortlist corners and to explain them."""

from __future__ import annotations

from mayflower_engine.games.catan.board import Board
from mayflower_engine.games.catan.constants import DESERT
from mayflower_engine.games.catan.topology import CORNER_HEXES

WEB_RESOURCES = ("brick", "wood", "sheep", "wheat", "ore")  # engine order, web/Colonist names
GENERIC_PORT = 5


def pips(number: int) -> int:
    """Dots under a dice number: 6 for 6 and 8 down to 1 for 2 and 12; 0 for no number."""
    return 0 if not number else 6 - abs(7 - number)


def production(board: Board, corner: int) -> dict:
    total = 0
    resources: set[str] = set()
    for h in CORNER_HEXES[corner]:
        t = board.hex_terrain[h]
        if t == DESERT:
            continue
        total += pips(board.hex_number[h])
        resources.add(WEB_RESOURCES[t])
    port = board.corner_port[corner]
    label = None if port < 0 else ("3:1" if port == GENERIC_PORT else f"{WEB_RESOURCES[port]} 2:1")
    return {"pips": total, "resources": sorted(resources), "port": label}


def shortlist_score(board: Board, corner: int) -> float:
    """Production plus a bonus for variety and for a harbor. Only used to pick who gets rollouts."""
    p = production(board, corner)
    return p["pips"] + 1.5 * len(p["resources"]) + (1.0 if p["port"] else 0.0)
