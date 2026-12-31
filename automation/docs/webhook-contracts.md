# Local notification contract

The dispatcher supplies a UTF-8 JSON event with event_id, action_key, delivery_id, trace_id, alias, locale, template and channel. Each channel has its own stable delivery ID. Only citizen-demo, supervisor-demo and department-demo are accepted. The directory is never used as a destination.

Sign the exact event bytes with HMAC-SHA256 over `timestamp + "." + body`. Send the n8n webhook a JSON envelope with payload (the original JSON string), timestamp (Unix seconds) and signature (hex). Configure header authentication on each webhook after import. The simulator checks the signature, five-minute freshness and route/alias agreement.

The simulator returns a callback envelope signed with a separate key. The receiving backend must verify the signature and freshness, check that the delivery ID belongs to an authorized outbox action, and persist status idempotently. Delivered status cannot regress. The included SQLite helper is for local tests only. The shared production callback and outbox remain integration work for Yash.

Workflow HTTP destinations are fixed internal service names. Adjust service names during Compose integration. The exported workflows are inactive and contain no credentials. Do not enable execution logging with sensitive payloads.
