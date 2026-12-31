import pytest
from backend.app.intelligence.resolution.feedback_analyzer import analyze


@pytest.mark.parametrize("text,label", [
    ("not resolved", "dispute"), ("fixed", "confirm"), ("not fixed", "dispute"),
    ("yes, but still broken", "unclear"), ("", "unclear"),
    ("समस्या सुटली नाही", "dispute"), ("समस्या हल नहीं हुई", "dispute"),
    ("not confirmed", "unclear"),
])
def test_labels(text, label):
    assert analyze(text).label == label


def test_explicit_action_wins():
    assert analyze("fixed", "dispute").label == "dispute"
