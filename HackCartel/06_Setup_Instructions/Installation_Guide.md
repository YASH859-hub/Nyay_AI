# Nyay Saathi — Installation & Setup Guide

This guide provides the exact, verified steps to install, configure, run, and verify **Nyay Saathi (V9 Architecture — All 7 Extensions E01–E07)** locally and in cloud environments (Azure Container Apps, Azure Static Web Apps, Supabase, and Cloud n8n).

---

## 1. Prerequisites

| Tool | Minimum Version | Purpose |
|---|---|---|
| **Python** | 3.12+ | FastAPI backend, LangGraph 6-agent pipeline (`A01`–`A06`), Pytest suite |
| **Node.js & npm** | Node 20+ / npm 10+ | React + TypeScript + Vite frontend |
| **PostgreSQL** | PostgreSQL 17 with `pgvector` (or **Supabase**) | Primary relational DB, RLS, vector embeddings, LangGraph checkpoints |
| **Git** | 2.40+ | Repository management |
| **Docker** *(Optional)* | 24+ | Containerized builds, local PostgreSQL 17 + n8n compose stack |

---

## 2. Clone Repository

```bash
git clone https://github.com/YASH859-hub/Nyay_AI.git
cd Nyay_AI
```

*(If installing directly from this submission archive, use `01_Source_Code/Backend`, `01_Source_Code/Frontend`, and `01_Source_Code/Database`.)*

---

## 3. Database Setup (PostgreSQL 17 / Supabase)

1. Provision a PostgreSQL 17 database (or Supabase project) with the `pgvector` extension enabled.
2. Apply all SQL migrations in numerical order from `scripts/sql/migrations/` (also copied in `01_Source_Code/Database/sql/migrations/`):
   - `001` through `012`: Core identity, roles, grievance lifecycle, evidence storage, AI audit logs, vector embeddings, and notification outbox.
   - `013_live_policy_schema.sql` (**Extension 01** — Live policy & schema changes)
   - `014_department_coordination.sql` (**Extension 03** — Multi-department task DAG & loop detection)
   - `016_citizen_followups.sql` (**Extension 05** — Silent citizens, reminders & human intervention queue)
   - `018_staff_notification_reads.sql` (Officer/Supervisor notification read-state)
   - `019_admin_governance.sql` (Admin governance, assignments & audit logs)
   - `020_grievance_escalation.sql` (**Extension 07** — Reopening & SLA escalation lifecycle)
3. Seed the baseline V1 reference tables (`department_directory.csv`, `grievance_category_master.csv`, and `mock_grievance_history.csv` from `data/raw/` / `01_Source_Code/Database/seed_data/`).
4. In Supabase Storage, create a private bucket named `grievance-evidence` (for **Extension 04** field evidence verification).

---

## 4. Backend Setup (FastAPI + LangGraph)

### Windows (PowerShell)
```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install --upgrade pip
pip install -r backend\requirements.txt
```

### Linux / macOS
```bash
python3 -m venv .venv
source .venv/bin/activate
pip install --upgrade pip
pip install -r backend/requirements.txt
```

### Configure Backend Environment
Create `backend/.env` using the variables documented in [`Environment_Configuration.md`](./Environment_Configuration.md) (never commit real secrets).

### Start Backend Server
```bash
uvicorn backend.app.main:app --reload --host 0.0.0.0 --port 8000
```

Verify the backend is healthy:
```bash
curl http://localhost:8000/health
# Expected: {"status":"ok","categories":30,"departments":20,"history":800}
```

---

## 5. Frontend Setup (React + Vite + TypeScript)

```bash
cd frontend
npm ci
```

Create `frontend/.env` with:
```env
VITE_API_BASE_URL=http://localhost:8000/api/v1
VITE_SUPABASE_URL=https://<YOUR_SUPABASE_PROJECT_REF>.supabase.co
VITE_SUPABASE_PUBLISHABLE_KEY=<YOUR_SUPABASE_PUBLISHABLE_KEY>
```

### Start Frontend Dev Server
```bash
npm run dev
```
Open `http://localhost:5173` in your browser.

### Production Build Check
```bash
npm run build
```

---

## 6. Running the Automated Test Suite

Run from the repository root with the virtual environment active:
```bash
python -m pytest -q backend/tests
```

Key targeted test suites:
- **LangGraph 6-Agent Pipeline (`A01`–`A06`):** `python -m pytest -q backend/tests/test_langgraph_orchestration.py`
- **Extension 01 (Live Policy):** `python -m pytest -q backend/tests/test_live_policy_unit_and_demo.py`
- **Extension 02 (Prompt Injection & Security):** `python -m scripts.verify_ai_security`
- **Extension 07 (Escalation Policy & Worker):** `python -m pytest -q backend/tests/test_escalation_policy.py backend/tests/test_escalation_monitor_worker.py`

---

## 7. Cloud Deployment Reference (Production Architecture)

| Component | Cloud Service | Notes |
|---|---|---|
| **Backend API** | Azure Container Apps (`backend/Dockerfile`) | Runs Uvicorn on port `8000` with lifespan notification worker (`NOTIFICATION_DISPATCHER_ENABLED=true`) |
| **Frontend SPA** | Azure Static Web Apps | Auto-deployed via GitHub Actions on push to `develop` (`npm ci && npm run build`) |
| **Database, Auth & Storage** | Supabase (PostgreSQL 17 + JWKS Auth + Storage) | Private `grievance-evidence` bucket + migrations `001`–`020` |
| **Notification Orchestrator** | Cloud n8n on Azure Container Apps | Receives signed webhooks (`/webhook/nyay-citizen`, `/webhook/nyay-department`, `/webhook/nyay-supervisor`) and sends custom HTML emails via Resend |
