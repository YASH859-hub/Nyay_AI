from backend.app.intelligence.prediction.predict import fit, estimate
from scripts.evaluate_prediction import metrics, evaluate
from scripts.validate_datasets import RAW


def test_sparse_fallback():
    model = fit([("A", True), ("A", False), ("B", True)])
    assert estimate("A", model)["source"] == "all_categories"
    assert estimate("unknown", {})["late_fraction"] is None


def test_metrics_and_time_split():
    assert metrics([(True, True), (False, True)])["missed_breaches"] == 1
    result = evaluate(RAW / "mock_grievance_history.csv")
    assert result["completed"] == 496
    assert result["training"] > 0 and result["holdout"] > 0
    assert result["experimental"]
