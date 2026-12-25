"""Verify signed callback envelopes and apply monotonic local delivery status."""
import json
import sqlite3
from .events import verify


def apply_callback(db: sqlite3.Connection, envelope: dict, secret: str, now: int) -> str:
    try:
        payload = envelope["payload"]
        verify(payload.encode(), int(envelope["timestamp"]), envelope["signature"], secret, now)
        data = json.loads(payload)
        delivery_id, status = data["delivery_id"], data["status"]
        if not isinstance(delivery_id, str) or not delivery_id or status not in ("failed", "delivered"):
            raise ValueError("Invalid callback")
    except (KeyError, TypeError, AttributeError, json.JSONDecodeError) as exc:
        raise ValueError("Invalid callback") from exc
    db.execute("CREATE TABLE IF NOT EXISTS callback_status (delivery_id TEXT PRIMARY KEY, status TEXT NOT NULL)")
    db.execute("""INSERT INTO callback_status VALUES (?,?)
        ON CONFLICT(delivery_id) DO UPDATE SET status=CASE
        WHEN callback_status.status='delivered' THEN 'delivered' ELSE excluded.status END""",
               (delivery_id, status))
    db.commit()
    return db.execute("SELECT status FROM callback_status WHERE delivery_id=?", (delivery_id,)).fetchone()[0]
