from shutil import copytree

import pytest
from fastapi.testclient import TestClient

from backend.app.database.catalog import RAW, load_catalog
from backend.app.main import app, catalog
from backend.app.policies.master_gate import evaluate
from backend.app.schemas.grievance import Preview

client = TestClient(app)
url = "/api/v1/policy/preview"
routine = dict(category_id="C028", confidence=0.95, survival_risk=False)


def test_pack_and_safe_directory():
    assert client.get("/health").json() == dict(status="ok", categories=30, departments=20, history=800)
    directory = client.get("/api/v1/departments").json()
    for row in client.get("/api/v1/categories").json():
        assert row["responsible_department_id"] in directory
    assert all("@" not in value and "WEBHOOK" not in value for value in directory.values())


@pytest.mark.parametrize("change,rule", [
    ({"category_id": "C030"}, "R1_SENSITIVE"),
    ({"category_id": "unknown"}, "R3_UNKNOWN_CATEGORY"),
    ({"confidence": 0.89}, "R3_UNCERTAIN"),
    ({"confidence": None}, "R3_UNCERTAIN"),
    ({"survival_risk": True}, "R2_SURVIVAL"),
    ({"survival_risk": None}, "R3_UNASSESSED_HARDSHIP"),
])
def test_review(change, rule):
    out = client.post(url, json=routine | change).json()
    assert out["decision"] == "HUMAN_REVIEW"
    assert rule in out["rules"] and not out["can_close"]


def test_independent_privacy_and_veto():
    for flag in ["sensitive", "identity_hiding"]:
        policy = catalog.categories["C028"].model_copy(update={flag: True})
        result = evaluate(Preview(**routine), policy)
        assert result["hide_identity"] and result["decision"] == "HUMAN_REVIEW"


def test_routine_is_only_a_candidate():
    out = client.post(url, json=routine).json()
    assert out["department_id"] == "D020"
    assert out["decision"] == "REQUIRES_ACTION_VERIFICATION"
    assert not out["can_close"]


@pytest.mark.parametrize("bad", [{"confidence": 1.01}, {"sensitive": False}, {"survival_risk": "false"}])
def test_invalid_input(bad):
    assert client.post(url, json=routine | bad).status_code == 422


def test_broken_join(tmp_path):
    folder = copytree(RAW, tmp_path / "pack")
    master = folder / "grievance_category_master.csv"
    master.write_text(master.read_text().replace("D020", "UNKNOWN"))
    with pytest.raises(ValueError, match="Missing department"):
        load_catalog(folder)
