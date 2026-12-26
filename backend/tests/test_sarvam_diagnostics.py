import json

from scripts.test_sarvam import safe_diagnostics


def test_diagnostics_do_not_expose_transcript():
    result = {
        "transcript": "PRIVATE_COMPLAINT_SENTINEL",
        "language": "mr-IN",
        "fallback": None,
    }

    diagnostics = safe_diagnostics(result)

    assert diagnostics["transcript_received"] is True
    assert diagnostics["language"] == "mr-IN"
    assert diagnostics["fallback_used"] is False
    assert "PRIVATE_COMPLAINT_SENTINEL" not in json.dumps(diagnostics)


def test_diagnostics_reject_unexpected_language():
    result = {
        "transcript": None,
        "language": "PRIVATE_VALUE",
        "fallback": "text_or_retry",
    }

    diagnostics = safe_diagnostics(result)

    assert diagnostics["language"] == "unknown"
    assert diagnostics["fallback_used"] is True
    assert "PRIVATE_VALUE" not in json.dumps(diagnostics)
