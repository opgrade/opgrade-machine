import io
import json
import zipfile

import pytest
import yaml
from fastapi.testclient import TestClient

from helpers import create_client, create_order, login
from opgrade.api import create_app
from opgrade.config import DEFAULT_RULES_PATH, Settings
from opgrade.data.models import Calibration, Card, GradingSession, Measurement, Subgrade
from opgrade.grading import load_rules
from opgrade.hardware.sim import SimCardSpec
from opgrade.learning import fit_steps
from opgrade.learning.analysis import agreement

STEPS = [{"max_score": 0, "grade": 10}, {"max_score": 1, "grade": 9}, {"max_score": 3, "grade": 8},
         {"max_score": 6, "grade": 7}]


def test_agreement_and_bias():
    a = agreement([(9, 9), (8, 9), (7, 9), (10, 10)])
    assert a == {"n": 4, "exact": 0.5, "within_1": 0.75, "bias": 0.75}  # humans grade higher


def test_fit_steps_follows_more_lenient_humans():
    # Humans still give 9 up to 4 points and 8 up to 8 points: the machine was too severe.
    pairs = [(0, 10)] * 5 + [(2, 9), (4, 9)] * 5 + [(6, 8), (8, 8)] * 5 + [(12, 7)] * 5
    steps = fit_steps(pairs, STEPS)
    assert steps == [{"max_score": 0.0, "grade": 10}, {"max_score": 4.0, "grade": 9},
                     {"max_score": 8.0, "grade": 8}, {"max_score": 12.0, "grade": 7}]


def test_fit_steps_is_monotonic_with_noisy_humans():
    pairs = [(0, 10), (1, 8), (2, 10), (3, 9), (5, 7), (6, 9), (9, 7)]
    steps = fit_steps(pairs, STEPS)
    thresholds = [s["max_score"] for s in steps]
    assert thresholds == sorted(thresholds) and [s["grade"] for s in steps] == [10, 9, 8, 7]


# -- through the API --------------------------------------------------------------------------


@pytest.fixture
def ctx(tmp_path):
    app = create_app(Settings(simulation=True, data_dir=tmp_path))
    with TestClient(app) as api:
        login(api)
        yield api, app, tmp_path


def new_card(api, **fields):
    c = create_client(api)
    o = create_order(api, c["id"])
    ptype = next(t["id"] for t in api.get("/api/card-types").json() if t["code"] == "pokemon")
    r = api.post("/api/cards", json={"client_id": c["id"], "order_id": o["id"], "card_type_id": ptype,
                                     "name": "Mew", **fields})
    return r


def fake_history(app, card_id: int, n: int, human_corners: float, corner_points: float, reference=None):
    """`n` completed, real, calibrated sessions (as if graded on the built machine)."""
    with app.state.session_factory() as db:
        cal = Calibration(machine_id="T", board={}, image_width=1, image_height=1, camera_matrix=[], dist_coeffs=[],
                          rms_px=0.3, views=15, px_per_mm=29, scale_variation=0.5)
        db.add(cal)
        db.flush()
        if reference:
            card = db.get(Card, card_id)
            card.reference_company, card.reference_grade = reference
        for i in range(n):
            gs = GradingSession(card_id=card_id, machine_id="T", state="completed", simulated=False,
                                rules_version="2026.10-3", calibration_id=cal.id, final_grade=int(human_corners))
            gs.measurements += [Measurement(side="front", name="corners_wear_score", value=corner_points, unit="points"),
                                Measurement(side="back", name="corners_wear_score", value=0, unit="points"),
                                Measurement(side=None, name="corners_suggested_grade", value=8, unit="grade")]
            gs.subgrades += [Subgrade(criterion="corners", value=human_corners, source="operator"),
                             Subgrade(criterion="centering", value=9, source="auto")]
            db.add(gs)
        db.commit()


def test_reference_grade_needs_company_and_grade(ctx):
    api, _, _ = ctx
    assert new_card(api, reference_grade=9).status_code == 422
    card = new_card(api, reference_company="PSA", reference_grade=9, reference_cert="12345678").json()
    assert (card["reference_company"], card["reference_grade"]) == ("PSA", 9)


def test_simulated_and_test_sessions_are_not_learned(ctx):
    api, app, _ = ctx
    card = new_card(api).json()
    app.state.hardware.camera.table.place(SimCardSpec())
    sid = api.post("/api/sessions", json={"card_id": card["id"]}).json()["id"]
    api.post(f"/api/sessions/{sid}/capture"); api.post("/api/sim/flip"); api.post(f"/api/sessions/{sid}/capture")
    api.post(f"/api/sessions/{sid}/analyze")
    done = api.post(f"/api/sessions/{sid}/review",
                    json={"corners": 9, "edges": 9, "surface": 9, "training_excluded": True}).json()
    assert done["training_excluded"] is True
    report = api.get("/api/learning").json()
    assert report["examples"] == 0 and report["excluded"]["simulated"] == 1


def test_learning_report_apply_and_export(ctx):
    api, app, tmp_path = ctx
    card = new_card(api).json()
    # Humans keep 9 for corners at 3 points where the packaged scale proposes 8.
    fake_history(app, card["id"], 25, human_corners=9, corner_points=3, reference=("PSA", 9))
    report = api.get("/api/learning").json()
    corners = report["criteria"]["corners"]
    assert report["examples"] == 25 and corners["recorded"]["bias"] == 1.0
    assert corners["current"]["exact"] == 0.0 and corners["proposal"]["agreement"]["exact"] == 1.0
    assert report["reference"] == {"n": 25, "exact": 1.0, "within_1": 1.0, "bias": 0.0}
    assert report["proposed_version"].endswith("-L25")

    stale = api.post("/api/learning/apply", json={"expected_version": "old"})
    assert stale.status_code == 409
    applied = api.post("/api/learning/apply", json={"expected_version": "2026.10-3"}).json()
    assert applied["previous_version"] == "2026.10-3"
    assert api.get("/api/status").json()["rules_version"] == applied["rules_version"]
    saved = yaml.safe_load((tmp_path / "rules" / "grading_rules.yaml").read_text(encoding="utf-8"))
    assert {"max_score": 3.0, "grade": 9} in saved["corners_suggestion"]["steps"]
    assert (tmp_path / "rules" / "history" / "2026.10-3.yaml").exists()
    assert load_rules(DEFAULT_RULES_PATH).version == "2026.10-3"  # packaged rules untouched

    export = api.get("/api/learning/dataset.zip")
    assert export.status_code == 200
    zf = zipfile.ZipFile(io.BytesIO(export.content))
    labels = [json.loads(line) for line in zf.read("labels.jsonl").decode().splitlines()]
    assert len(labels) == 25 and labels[0]["reference"] == {"company": "PSA", "grade": 9.0}
    text = zf.read("labels.jsonl").decode()
    assert "Tremblay" not in text and "marie@" not in text  # no client data (Loi 25)
    actions = [e["action"] for e in api.get("/api/audit").json()]
    assert "rules_updated" in actions and "dataset_exported" in actions


def test_learned_rules_survive_a_restart(ctx):
    api, app, tmp_path = ctx
    fake_history(app, new_card(api).json()["id"], 25, human_corners=9, corner_points=3)
    version = api.post("/api/learning/apply", json={"expected_version": "2026.10-3"}).json()["rules_version"]
    restarted = create_app(Settings(simulation=True, data_dir=tmp_path))
    with TestClient(restarted) as api2:
        assert api2.get("/api/status").json()["rules_version"] == version


def test_learning_is_admin_only(ctx):
    api, _, _ = ctx
    api.post("/api/auth/logout")
    login(api, role="operator")
    assert api.get("/api/learning").status_code == 403
    assert api.get("/api/learning/dataset.zip").status_code == 403


def test_fit_steps_never_tightens_grades_without_evidence():
    # Only 9s seen at 3 points: nothing says where 8 or 7 end, keep their thresholds.
    steps = fit_steps([(3, 9)] * 25, STEPS)
    assert steps == [{"max_score": 0, "grade": 10}, {"max_score": 3.0, "grade": 9},
                     {"max_score": 3, "grade": 8}, {"max_score": 6, "grade": 7}]
