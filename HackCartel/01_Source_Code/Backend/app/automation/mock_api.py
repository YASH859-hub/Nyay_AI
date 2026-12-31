"""Optional local n8n simulation service. Run separately with uvicorn."""
import json
import os
import sqlite3
import time
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from pydantic import ValidationError
from .events import DeliveryEvent, deliver, initialize, signature, verify

app = FastAPI(title="Internal notification simulator", docs_url=None, redoc_url=None)


@app.post("/internal/n8n/{route}")
async def receive(route: str, request: Request):
    secret = os.environ.get("N8N_EVENT_SECRET", "")
    callback_secret = os.environ.get("N8N_CALLBACK_SECRET", "")
    if not secret or not callback_secret:
        raise HTTPException(503, "Simulator is not configured")
    body = await request.body()
    if len(body) > 8192:
        raise HTTPException(413, "Event too large")
    try:
        timestamp = int(request.headers.get("x-event-timestamp", ""))
        verify(body, timestamp, request.headers.get("x-event-signature", ""), secret, int(time.time()))
    except (ValueError, TypeError):
        raise HTTPException(401, "Invalid event authentication")
    try:
        event = DeliveryEvent.model_validate_json(body)
        expected = {"citizen": "citizen-demo", "supervisor": "supervisor-demo",
                    "department": "department-demo"}
        if expected.get(route) != event.alias:
            raise ValueError("Route mismatch")
        path = Path(os.environ.get("N8N_SIMULATOR_DB", "work/notification-simulator.sqlite"))
        path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(path, timeout=5) as db:
            initialize(db)
            result = deliver(db, event, fail_sms=os.environ.get("SIMULATE_SMS_FAILURE") == "1")
    except (ValueError, ValidationError):
        raise HTTPException(422, "Invalid or conflicting event")
    # The shared dispatcher verifies and persists this signed callback.
    payload = json.dumps(result, sort_keys=True, separators=(",", ":"))
    stamp = int(time.time())
    return {"payload": payload, "timestamp": stamp,
            "signature": signature(payload.encode(), stamp, callback_secret)}
