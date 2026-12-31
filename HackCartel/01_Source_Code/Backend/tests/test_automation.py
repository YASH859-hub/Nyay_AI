import sqlite3
import pytest
from backend.app.automation.events import DeliveryEvent, deliver, initialize, signature, verify


def event(channel, id):
    return DeliveryEvent(event_id="evt", action_key="act", delivery_id=id, trace_id="trace",
                         alias="citizen-demo", locale="mr", template="grievance_assigned", channel=channel)


def test_signed_fresh_and_replay():
    body = b'{"test":1}'
    sig = signature(body, 1000, "test-secret")
    verify(body, 1000, sig, "test-secret", 1100)
    with pytest.raises(ValueError):
        verify(body, 1000, sig, "test-secret", 1400)
    with pytest.raises(ValueError):
        verify(body + b"x", 1000, sig, "test-secret", 1000)


def test_sms_retry_is_independent():
    with sqlite3.connect(":memory:") as db:
        initialize(db)
        email, sms, whatsapp = event("email", "e"), event("sms", "s"), event("whatsapp", "w")
        assert deliver(db, email)["status"] == "delivered"
        assert deliver(db, sms, fail_sms=True)["status"] == "failed"
        assert deliver(db, whatsapp)["status"] == "delivered"
        assert deliver(db, sms)["status"] == "delivered"
        assert deliver(db, email)["replay"]
        assert dict(db.execute("SELECT delivery_id,attempts FROM mock_delivery")) == {"e": 1, "s": 2, "w": 1}
        with pytest.raises(ValueError):
            deliver(db, event("sms", "e"))


def test_callback_replay_and_out_of_order():
    import json
    from backend.app.automation.callbacks import apply_callback

    def envelope(status):
        payload = json.dumps({"delivery_id": "s", "status": status})
        return {"payload": payload, "timestamp": 1000, "signature": signature(payload.encode(), 1000, "key")}

    with sqlite3.connect(":memory:") as db:
        assert apply_callback(db, envelope("failed"), "key", 1000) == "failed"
        assert apply_callback(db, envelope("delivered"), "key", 1000) == "delivered"
        assert apply_callback(db, envelope("delivered"), "key", 1000) == "delivered"
        assert apply_callback(db, envelope("failed"), "key", 1000) == "delivered"
        with pytest.raises(ValueError):
            apply_callback(db, envelope("delivered"), "wrong", 1000)


def test_simulator_auth_and_localized_inbox(tmp_path, monkeypatch):
    import json
    import time
    from fastapi.testclient import TestClient
    from backend.app.automation.mock_api import app
    monkeypatch.setenv("N8N_EVENT_SECRET", "test-event")
    monkeypatch.setenv("N8N_CALLBACK_SECRET", "test-callback")
    monkeypatch.setenv("N8N_SIMULATOR_DB", str(tmp_path / "inbox.sqlite"))
    body = event("email", "e").model_dump_json().encode()
    stamp = int(time.time())
    headers = {"x-event-timestamp": str(stamp),
               "x-event-signature": signature(body, stamp, "test-event"),
               "content-type": "application/json"}
    with TestClient(app) as client:
        assert client.post("/internal/n8n/citizen", content=body).status_code == 401
        assert client.post("/internal/n8n/supervisor", content=body, headers=headers).status_code == 422
        response = client.post("/internal/n8n/citizen", content=body, headers=headers)
        assert response.status_code == 200
        envelope = response.json()
        verify(envelope["payload"].encode(), envelope["timestamp"], envelope["signature"],
               "test-callback", stamp)
        assert json.loads(envelope["payload"])["status"] == "delivered"
        assert client.post("/internal/n8n/citizen", content=body, headers=headers).status_code == 200
    with sqlite3.connect(tmp_path / "inbox.sqlite") as db:
        rows = db.execute("SELECT message FROM mock_inbox").fetchall()
        assert len(rows) == 1 and "तक्रार" in rows[0][0]
