import json
import time

from fastapi.testclient import TestClient
from mayflower_engine.games.catan.topology import CORNER_ID

from mayflower_api.evaluators.base import Estimate
from mayflower_api.main import create_app
from mayflower_api.review import candidate_grade, move_grade

FAST = {"budget": 1.0, "candidates": 4}


def post(client, payload, **params):
    body = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
    return client.post("/api/v1/matches", params=params, files={"file": ("rec.json", body, "application/json")})


def snapshot_states(recording):
    snap = next(e for e in recording["events"] if e["decoded"].get("data", {}).get("type") == 4)
    return snap["decoded"]["data"]["payload"]["gameState"]["mapState"]


def test_health(client):
    r = client.get("/api/v1/health")
    assert r.status_code == 200
    assert r.json()["engineCatan"] is True and r.json()["queued"] == 0


def test_match_roundtrip_and_review_contract(client, fake_game):
    recording, moves = fake_game
    r = post(client, recording, **FAST)
    assert r.status_code == 202, r.text
    match = r.json()
    assert match["status"] == "complete" and match["schemaVersion"] == "v1", match.get("error")
    assert match["framesReady"] and match["error"] is None and match["recordingSeat"] == 0
    assert [p["isRecordingPlayer"] for p in match["players"]].count(True) == 1
    assert match["replay"]["issues"] == []

    review = match["review"]
    placements = review["openingReview"]
    assert review["seat"] == 0 and [p["order"] for p in placements] == [1, 2]

    # The chosen corners are the settlements seat 0 really placed in the game.
    played = [m[1] for s, m in moves if s == 0 and m[0] == "settlement"][:2]
    corners = snapshot_states(recording)["tileCornerStates"]
    for p, engine_corner in zip(placements, played):
        cands = p["candidates"]
        chosen = [c for c in cands if c["chosen"]]
        assert len(chosen) == 1 and chosen[0]["cornerId"] == engine_corner
        assert p["chosenVertexId"] == chosen[0]["vertexId"]
        # vertexId is the Colonist corner index: the snapshot entry at that key is the same physical corner.
        for c in cands:
            xyz = corners[str(c["vertexId"])]
            assert CORNER_ID[(xyz["x"], xyz["y"], xyz["z"])] == c["cornerId"]
        assert [c["rank"] for c in cands] == list(range(1, len(cands) + 1))
        probs = [c["winProbability"] for c in cands]
        assert probs == sorted(probs, reverse=True)
        assert cands[0]["grade"] == "best" and cands[0]["deltaEV"] == 0
        assert all(c["winProbabilityLow"] <= c["winProbability"] <= c["winProbabilityHigh"] for c in cands)
        assert p["bestVertexId"] == cands[0]["vertexId"]
        ev = p["evaluation"]
        assert set(ev) == {"winProbability", "deltaEV", "moveGrade", "adviceSummary"}  # the web's EvaluationMetadata

    # Fetched again by its id; there is no endpoint that lists everyone's matches.
    again = client.get(f"/api/v1/matches/{match['id']}")
    assert again.status_code == 200 and again.json() == match
    assert client.get("/api/v1/matches").status_code == 405


def test_board_and_frames_use_colonist_ids(client, fake_game):
    recording, moves = fake_game
    match = post(client, recording, **FAST).json()
    ms = snapshot_states(recording)

    board = match["board"]
    assert sorted(h["id"] for h in board["hexes"]) == sorted(int(k) for k in ms["tileHexStates"])
    for h in board["hexes"]:
        tile = ms["tileHexStates"][str(h["id"])]
        assert (h["q"], h["r"]) == (tile["x"], tile["y"])
        assert (h["number"] is None) == (h["resource"] == "desert")
    assert len(board["ports"]) == 9 and all(str(p["edgeId"]) in ms["tileEdgeStates"] for p in board["ports"])
    assert {p["ratio"] for p in board["ports"]} == {2, 3}

    # Geometry: hex q/r and vertex x/y share one projection, so every hex's 6 corners sit at distance 1 from its centre.
    assert len(board["vertices"]) == 54 and len(board["edges"]) == 72
    pos = {v["id"]: (v["x"], v["y"]) for v in board["vertices"]}
    for h in board["hexes"]:
        cx, cy = 3 ** 0.5 * (h["q"] + h["r"] / 2), 1.5 * h["r"]
        assert sum(abs(((x - cx) ** 2 + (y - cy) ** 2) ** 0.5 - 1) < 1e-3 for x, y in pos.values()) == 6
    for e in board["edges"]:
        (ax, ay), (bx, by) = pos[e["v1"]], pos[e["v2"]]
        assert abs(((ax - bx) ** 2 + (ay - by) ** 2) ** 0.5 - 1) < 1e-3  # unit hexes: sides are length 1

    r = client.get(f"/api/v1/matches/{match['id']}/frames")
    assert r.status_code == 200
    data = r.json()
    assert data["id"] == match["id"] and data["resources"] == ["brick", "wood", "sheep", "wheat", "ore"]
    frames = data["frames"]
    assert len(frames) == match["frameCount"] == match["replay"]["engineMoves"] + 1
    assert [f["index"] for f in frames] == list(range(len(frames)))
    assert frames[0]["buildings"] == [] and frames[0]["roads"] == []
    assert frames[0]["robberHexId"] == board["robberHexId"]

    # Seat 0's first building is at the vertex the review says they chose.
    first = next(f for f in frames if any(b["owner"] == 0 for b in f["buildings"]))
    chosen = match["review"]["openingReview"][0]["chosenVertexId"]
    assert first["buildings"] == [{"vertexId": chosen, "owner": 0, "type": "settlement"}] and first["seat"] == 0
    assert all(str(b["vertexId"]) in ms["tileCornerStates"] for b in frames[-1]["buildings"])
    assert all(str(r["edgeId"]) in ms["tileEdgeStates"] for r in frames[-1]["roads"])

    # Perspective: the recording player's hand is exact, opponents' are ranges.
    last = frames[-1]["players"]
    assert last[0]["hand"] is not None and last[0]["range"] is None
    assert all(p["hand"] is None and p["range"] is not None for p in last[1:])


def test_frames_carry_chat_and_dev_cards_played(client, fake_game):
    from colonist_fake import make_recording
    from mayflower_engine.settings import GameSettings

    _, moves = fake_game
    settings = GameSettings(num_players=4, max_trade_offers_per_turn=3)
    recording = make_recording(settings, 7, moves, me=0, chats={40: (1, "gg <b>wp</b> &amp; good luck")})[0]
    match = post(client, recording, analysis="replay").json()
    frames = client.get(f"/api/v1/matches/{match['id']}/frames").json()["frames"]

    chats = [(f["index"], c) for f in frames for c in f["chat"]]
    assert len(chats) == 1
    k, line = chats[0]
    assert line["seat"] == 1 and "gg" in line["text"] and "&amp;" not in line["text"]  # decoded, kept as plain text
    assert 0 < k < len(frames) - 1

    # Dev cards played are counted per type; knights played match the knight count.
    for f in (frames[len(frames) // 2], frames[-1]):
        for p in f["players"]:
            assert set(p["devPlayed"]) == {"knight", "roadBuilding", "yearOfPlenty", "monopoly"}
            assert p["devPlayed"]["knight"] == p["knights"]
    assert sum(sum(p["devPlayed"].values()) for p in frames[-1]["players"]) > 0
    assert all(sum(p["devPlayed"].values()) == 0 for p in frames[0]["players"])


def test_full_analysis_adds_win_chances(client, fake_game):
    recording, _ = fake_game
    match = post(client, recording, **FAST).json()
    assert match["options"]["analysis"] == "full"
    assert match["review"]["winModel"]["name"] == "position-estimate"
    frames = client.get(f"/api/v1/matches/{match['id']}/frames").json()["frames"]
    for f in frames:
        assert len(f["winChance"]) == 4 and abs(sum(f["winChance"]) - 1) < 1e-3
    assert frames[0]["winChance"] == [0.25] * 4  # an empty board: nobody is ahead
    winner = match["replay"]["winnerSeat"]
    assert frames[-1]["winChance"] == [1.0 if s == winner else 0.0 for s in range(4)]


def test_replay_only(client, fake_game):
    recording, _ = fake_game
    match = post(client, recording, analysis="replay").json()
    assert match["status"] == "complete" and match["framesReady"] and match["review"] is None
    frames = client.get(f"/api/v1/matches/{match['id']}/frames").json()["frames"]
    assert all(f["winChance"] is None for f in frames)
    assert post(client, recording, analysis="everything").status_code == 422


def test_long_poll(client, fake_game):
    recording, _ = fake_game
    match = post(client, recording, analysis="replay").json()
    assert match["revision"] >= 2  # replaying, then complete
    # A finished match answers at once, whatever revision is asked for.
    started = time.monotonic()
    again = client.get(f"/api/v1/matches/{match['id']}", params={"after": match["revision"], "wait": 5}).json()
    assert again["revision"] == match["revision"] and time.monotonic() - started < 2


def test_long_poll_waits_for_a_change(tmp_path):
    from mayflower_api.jobs import new_match
    from mayflower_api.schemas import MatchOptions
    from mayflower_api.store import MatchStore, now

    store = MatchStore(tmp_path)
    store.put(new_match("0" * 12, "r.json", MatchOptions(), now()))
    started = time.monotonic()
    assert store.wait("0" * 12, after=0, timeout=0.3).revision == 0  # nothing changed: answers at the timeout
    assert time.monotonic() - started >= 0.25

    import threading
    threading.Timer(0.2, lambda: store.update("0" * 12, status="replaying")).start()
    m = store.wait("0" * 12, after=0, timeout=5)
    assert m.revision == 1 and m.status == "replaying" and time.monotonic() - started < 3


def test_saved_matches_survive_a_restart(tmp_path, fake_game):
    recording, _ = fake_game
    data = str(tmp_path / "data")
    first = TestClient(create_app(data_dir=data, inline_jobs=True))
    match = post(first, recording, **FAST).json()
    assert not list((tmp_path / "data" / "uploads").iterdir())  # the raw recording is never kept

    second = TestClient(create_app(data_dir=data, inline_jobs=True))
    assert second.get(f"/api/v1/matches/{match['id']}").json() == match
    assert second.get(f"/api/v1/matches/{match['id']}/frames").status_code == 200


def test_other_seat(client, fake_game):
    recording, _ = fake_game
    r = post(client, recording, seat=1, **FAST)
    assert r.status_code == 202
    assert {p["seat"] for p in r.json()["review"]["openingReview"]} == {1}


def test_bad_inputs(client, fake_game):
    recording, _ = fake_game
    assert post(client, b"not json").json()["code"] == "invalid_json"
    assert post(client, {"schema": "something-else"}).json()["code"] == "not_a_collector_export"
    assert post(client, [1, 2]).json()["code"] == "not_a_collector_export"
    r = post(client, {"schema": "colonist-session-collector/v1", "events": []})
    assert r.status_code == 422 and r.json()["code"] == "unreadable_recording"
    r = post(client, recording, seat=5, **FAST)
    assert r.status_code == 422 and r.json()["code"] == "bad_seat"
    assert client.post("/api/v1/matches", params={"budget": 0}, files={"file": ("r.json", b"{}")}).status_code == 422
    assert client.app.state.store.all() == []  # nothing was queued


def test_failed_stage_is_reported(client, fake_game, monkeypatch):
    from mayflower_api import jobs

    def boom(*_):
        raise RuntimeError("engine bug")

    monkeypatch.setattr(jobs, "stage_review", boom)
    recording, _ = fake_game
    match = post(client, recording, **FAST).json()
    assert match["status"] == "failed" and match["framesReady"]  # the board is still viewable
    assert match["error"] == {"stage": "review", "code": "review_failed",
                              "message": "the engine couldn't process this recording"}


def test_unknown_match(client):
    assert client.get("/api/v1/matches/000000000000").status_code == 404
    assert client.get("/api/v1/matches/000000000000/frames").status_code == 404
    assert client.get("/api/v1/matches/../etc").status_code in (404, 405)


def test_upload_limit():
    small = TestClient(create_app(data_dir="", max_upload_mb=1, inline_jobs=True))
    r = post(small, b"x" * (2 * 1024 * 1024))
    assert r.status_code == 413 and r.json()["code"] == "too_large"


def test_recover_after_restart(tmp_path):
    from mayflower_api.jobs import JobRunner, new_match
    from mayflower_api.schemas import MatchOptions
    from mayflower_api.store import MatchStore, now

    store = MatchStore(tmp_path)
    for i, status in enumerate(["queued", "replaying", "reviewing"]):
        store.put(new_match(f"{i:012x}", "r.json", MatchOptions(), now()).model_copy(update={"status": status}))
    JobRunner(store).recover()  # nothing to re-queue: no upload files exist
    assert [(m.status, m.error.stage, m.error.code) for m in sorted(store.all(), key=lambda m: m.id)] == [
        ("failed", "replay", "interrupted"), ("failed", "replay", "interrupted"), ("failed", "review", "interrupted")]


def test_background_queue(tmp_path, fake_game):
    """The real path: 202 while queued, the worker process finishes it, polling sees it complete."""
    recording, _ = fake_game
    with TestClient(create_app(data_dir=str(tmp_path / "data"), inline_jobs=False)) as c:
        r = post(c, recording, **FAST)
        assert r.status_code == 202 and r.json()["status"] in ("queued", "replaying")
        match_id = r.json()["id"]
        deadline = time.monotonic() + 120
        while (m := c.get(f"/api/v1/matches/{match_id}").json())["status"] not in ("complete", "failed"):
            assert time.monotonic() < deadline, m["status"]
            time.sleep(0.2)
        assert m["status"] == "complete", m["error"]
        assert c.get(f"/api/v1/matches/{match_id}/frames").status_code == 200


def est(p, lo, hi):
    return Estimate(p, lo, hi, 30)


def test_grading_never_blames_noise():
    best = est(0.30, 0.20, 0.42)
    overlapping = est(0.22, 0.13, 0.34)
    assert candidate_grade(2, overlapping, best) == ("good", True)
    assert move_grade(2, overlapping, best) == "good"


def test_grading_thresholds_when_clearly_worse():
    best = est(0.40, 0.36, 0.44)
    assert move_grade(1, best, best) == "best"
    # Gap bands (win probability): < 3 points good, 3-5 inaccuracy, 5-10 mistake, 10+ blunder.
    # The interval must also clear the best one's, or the move is only "about equal".
    assert move_grade(2, est(0.355, 0.350, 0.359), best) == "inaccuracy"
    assert move_grade(2, est(0.33, 0.30, 0.35), best) == "mistake"
    assert move_grade(2, est(0.20, 0.17, 0.23), best) == "blunder"
    assert candidate_grade(2, est(0.20, 0.17, 0.23), best) == ("inaccuracy", False)


def test_seat_colors_are_distinct():
    from mayflower_api.ids import seat_colors

    assert seat_colors([1, 2, 3, 4]) == ["red", "blue", "orange", "white"]
    assert seat_colors([1, 2, 5, 3]) == ["red", "blue", "black", "orange"]
    # Unknown Colonist colours (and two codes for white) never repeat a colour in use.
    assert seat_colors([1, 2, 3, 7]) == ["red", "blue", "orange", "white"]
    assert seat_colors([4, 10, 9, 1]) == ["white", "blue", "orange", "red"]
    assert len(set(seat_colors([8, 9, 5, 6]))) == 4
