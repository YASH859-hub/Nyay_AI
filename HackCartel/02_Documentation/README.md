# Nyay Saathi

District grievance assistant for HackFusion. This first milestone is a local, read-only policy preview using the three supplied synthetic CSVs. No external account, GPU or API key is needed.

## Run from the repository root

With Docker Compose v2:

    docker compose up --build

Alternatively use Python 3.12 and uv:

    uv venv --python 3.12
    uv pip install -r backend/requirements.txt
    uv run --no-project python -m pytest -q backend/tests
    uv run --no-project python -m uvicorn backend.app.main:app --reload

Open http://127.0.0.1:8000/docs and use Try it out. Stop the server with Ctrl+C. Run docker compose down after using Compose.

| Endpoint | What to check |
|---|---|
| GET /health | 30 categories, 20 departments and 800 historical rows in the supplied pack |
| GET /api/v1/categories | Master flags, SLA and default assignee |
| GET /api/v1/departments | Directory IDs and names only |
| POST /api/v1/policy/preview | Candidate or human review with rule IDs. No ticket is created. |

Try this synthetic request:

    {"category_id":"C028","confidence":0.95,"survival_risk":false}

Expect D020 and REQUIRES_ACTION_VERIFICATION. Change C028 to C030 for protected review. Set survival_risk to true for critical priority. Omit confidence to see the uncertainty veto.

## Limits

The API has no authentication. Keep it local and use synthetic inputs only. Confidence and hardship are supplied test values. Never reuse them as trusted evidence for a write. The provisional threshold is a planning assumption. The loader checks keys, category policy fields, department references and synthetic contact markers. It does not validate every history field or infer intent.

Only the API container and foundation tests exist today. The frontend, Supabase migrations, AI workflows, retrieval, action execution, speech, notifications and public observability are upcoming. Empty paths reserve module ownership. The 13 foundation checks are separate from V9's 50 acceptance cases.

See [nine-day plan](docs/plan.md), [contributing](CONTRIBUTING.md) and [agent instructions](AGENTS.md). Keep the organizer's synthetic pack private until redistribution rights are confirmed. Preserve pre-event history and check participation rules before submission.
