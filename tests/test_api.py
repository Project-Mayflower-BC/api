import json

from mayflower_engine.games.catan.topology import CORNER_ID

from mayflower_api.evaluators.base import Estimate
from mayflower_api.review import candidate_grade, move_grade

FAST = {"budget": 1.0, "candidates": 4}


def post(client, payload, **params):
    body = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
    return client.post("/api/v1/reviews", params=params, files={"file": ("rec.json", body, "application/json")})


def test_health(client):
    r = client.get("/api/v1/health")
    assert r.status_code == 200
    assert r.json()["engineCatan"] is True


def test_review_roundtrip_and_contract(client, fake_game):
    recording, moves = fake_game
    r = post(client, recording, **FAST)
    assert r.status_code == 200, r.text
    review = r.json()
    assert review["status"] == "complete" and review["schemaVersion"] == "v1"
    assert [p["isRecordingPlayer"] for p in review["players"]].count(True) == 1
    assert review["replay"]["issues"] == []

    placements = review["openingReview"]
    assert [p["order"] for p in placements] == [1, 2]

    # The chosen corners are the settlements seat 0 really placed in the game.
    played = [m[1] for s, m in moves if s == 0 and m[0] == "settlement"][:2]
    snapshot = next(e for e in recording["events"] if e["decoded"].get("data", {}).get("type") == 4)
    corners = snapshot["decoded"]["data"]["payload"]["gameState"]["mapState"]["tileCornerStates"]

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

    # The review can be fetched again.
    again = client.get(f"/api/v1/reviews/{review['id']}")
    assert again.status_code == 200 and again.json() == review


def test_other_seat(client, fake_game):
    recording, _ = fake_game
    r = post(client, recording, seat=1, **FAST)
    assert r.status_code == 200
    assert {p["seat"] for p in r.json()["openingReview"]} == {1}


def test_bad_inputs(client, fake_game):
    recording, _ = fake_game
    assert post(client, b"not json").json()["code"] == "invalid_json"
    assert post(client, {"schema": "something-else"}).json()["code"] == "not_a_collector_export"
    assert post(client, [1, 2]).json()["code"] == "not_a_collector_export"
    r = post(client, {"schema": "colonist-session-collector/v1", "events": []})
    assert r.status_code == 422 and r.json()["code"] == "unreadable_recording"
    r = post(client, recording, seat=5, **FAST)
    assert r.status_code == 422 and r.json()["code"] == "bad_seat"
    assert client.post("/api/v1/reviews", params={"budget": 0}, files={"file": ("r.json", b"{}")}).status_code == 422


def test_unknown_review(client):
    assert client.get("/api/v1/reviews/000000000000").status_code == 404
    assert client.get("/api/v1/reviews/../etc").status_code in (404, 405)


def test_upload_limit(tmp_path, fake_game):
    from fastapi.testclient import TestClient

    from mayflower_api.main import create_app

    small = TestClient(create_app(max_upload_mb=1))
    r = post(small, b"x" * (2 * 1024 * 1024))
    assert r.status_code == 413 and r.json()["code"] == "too_large"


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
