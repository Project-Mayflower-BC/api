"""Test fixtures. Real recordings are private, so tests use the engine's own recording generator
(`engine/tests/colonist_fake.py`): engine games written in Colonist's wire format."""

import os
import sys
from pathlib import Path

import pytest

ENGINE = Path(os.environ.get("MAYFLOWER_ENGINE_DIR", Path(__file__).resolve().parents[2] / "engine"))
sys.path.insert(0, str(ENGINE / "tests"))

from colonist_fake import make_recording  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from mayflower_engine.bots import RandomBot  # noqa: E402
from mayflower_engine.games.catan import CatanGame  # noqa: E402
from mayflower_engine.runner import play_game  # noqa: E402
from mayflower_engine.settings import GameSettings  # noqa: E402

from mayflower_api.main import create_app  # noqa: E402

SEED = 7


@pytest.fixture(scope="session")
def fake_game():
    settings = GameSettings(num_players=4, max_trade_offers_per_turn=3)
    result = play_game(CatanGame(), [RandomBot() for _ in range(4)], settings, SEED)
    recording = make_recording(settings, SEED, result.moves, me=0)[0]
    return recording, result.moves


@pytest.fixture()
def client(tmp_path):
    """Jobs run inline: the upload returns once the match is complete."""
    return TestClient(create_app(data_dir=str(tmp_path / "data"), max_upload_mb=20, inline_jobs=True))
