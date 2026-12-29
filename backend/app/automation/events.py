"""Signed, idempotent simulation boundary for n8n. No external sends."""
import hashlib
import hmac
import json
import sqlite3
from pathlib import Path
from datetime import datetime, timezone

from pydantic import BaseModel, ConfigDict, Field
from typing import Literal
from .recipients import Channel, resolve_recipient


class DeliveryEvent(BaseModel):
    model_config = ConfigDict(extra="forbid")
    event_id: str = Field(min_length=1, max_length=100)
    action_key: str = Field(min_length=1, max_length=100)
    delivery_id: str = Field(min_length=1, max_length=100)
    trace_id: str = Field(min_length=1, max_length=100)
    alias: Literal["citizen-demo", "supervisor-demo", "department-demo"]
    locale: Literal["mr", "hi", "en"]
    template: Literal[
        "grievance_registered",
        "grievance_assigned",
        "sla_warning",
        "resolution_proposed",
        "grievance_reopened",
        "citizen_information_requested",
        "citizen_reminder",
        "resolution_confirmation_reminder",
        "citizen_response_received",
        "human_intervention_required",
    ]
    channel: Channel


def signature(body: bytes, timestamp: int, secret: str) -> str:
    if not secret:
        raise ValueError("Signing key required")
    return hmac.new(secret.encode(), str(timestamp).encode() + b"." + body, hashlib.sha256).hexdigest()


def verify(body: bytes, timestamp: int, supplied: str, secret: str, now: int) -> None:
    if abs(now - timestamp) > 300 or not hmac.compare_digest(signature(body, timestamp, secret), supplied):
        raise ValueError("Invalid or expired signature")


def initialize(db: sqlite3.Connection) -> None:
    db.execute("""CREATE TABLE IF NOT EXISTS mock_delivery (
        delivery_id TEXT PRIMARY KEY, payload_hash TEXT NOT NULL,
        status TEXT NOT NULL, attempts INTEGER NOT NULL, updated_at TEXT NOT NULL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS mock_inbox (
        delivery_id TEXT PRIMARY KEY, channel TEXT NOT NULL, message TEXT NOT NULL)""")
    db.commit()


def render_message(event: DeliveryEvent) -> str:
    root = Path(__file__).resolve().parents[3] / "automation" / "n8n" / "templates"
    templates = json.loads((root / (event.locale + ".json")).read_text(encoding="utf-8"))
    return templates[event.template]


def deliver(db: sqlite3.Connection, event: DeliveryEvent, *, fail_sms=False) -> dict:
    """One transaction per delivery. A failed SMS can be retried independently."""
    resolve_recipient(event.alias, event.channel)
    digest = hashlib.sha256(event.model_dump_json().encode()).hexdigest()
    stamp = datetime.now(timezone.utc).isoformat()
    db.execute("BEGIN IMMEDIATE")
    try:
        existing = db.execute("SELECT payload_hash,status,attempts FROM mock_delivery WHERE delivery_id=?",
                              (event.delivery_id,)).fetchone()
        if existing and existing[0] != digest:
            raise ValueError("Delivery ID reused with different payload")
        if existing and existing[1] == "delivered":
            db.commit()
            return {"delivery_id": event.delivery_id, "status": "delivered", "replay": True}
        status = "failed" if fail_sms and event.channel == Channel.SMS else "delivered"
        attempts = existing[2] + 1 if existing else 1
        db.execute("""INSERT INTO mock_delivery VALUES (?,?,?,?,?)
            ON CONFLICT(delivery_id) DO UPDATE SET status=excluded.status,
            attempts=excluded.attempts,updated_at=excluded.updated_at""",
                   (event.delivery_id, digest, status, attempts, stamp))
        if status == "delivered":
            db.execute("INSERT OR IGNORE INTO mock_inbox VALUES (?,?,?)",
                       (event.delivery_id, event.channel.value, render_message(event)))
        db.commit()
        return {"delivery_id": event.delivery_id, "status": status, "replay": False}
    except Exception:
        db.rollback()
        raise
