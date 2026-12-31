<div align="center">

# 🛡️ NYAY SAATHI (न्याय साथी)
### AI-Assisted, Policy-Authoritative District Grievance Redressal Platform
**HackFusion 4.0 · Team HackCartel · Nanded District Administration (V9 Architecture)**

[![Live App](https://img.shields.io/badge/Live%20Application-Azure%20Static%20Web%20Apps-0078D4?style=for-the-badge&logo=microsoftazure&logoColor=white)](https://happy-tree-0f5a36500.6.azurestaticapps.net/)
[![Backend API](https://img.shields.io/badge/Backend%20API-Azure%20Container%20Apps-00897B?style=for-the-badge&logo=fastapi&logoColor=white)](https://ca-nyay-backend.lemonmoss-9485ccc0.centralindia.azurecontainerapps.io/health)
[![AI Traces](https://img.shields.io/badge/AI%20Traceability-Langfuse%20Cloud-6D28D9?style=for-the-badge)](https://cloud.langfuse.com/project/cmy7l3rf3064mad0hsu9w6e2h/traces)
[![Extensions](https://img.shields.io/badge/HackFusion%204.0-7%2F7%20Extensions%20Live-2E7D32?style=for-the-badge)](#all-77-hackfusion-40-extensions-e01e07)

![Python](https://img.shields.io/badge/Python-3.12+-3776AB?style=flat-square&logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-0.168-009688?style=flat-square&logo=fastapi&logoColor=white)
![LangGraph](https://img.shields.io/badge/LangGraph-6%20Agents%20(A01--A06)-1C3C3C?style=flat-square)
![React](https://img.shields.io/badge/React%20%2B%20TypeScript-Vite-61DAFB?style=flat-square&logo=react&logoColor=black)
![PostgreSQL](https://img.shields.io/badge/PostgreSQL%2017-Supabase%20%2B%20pgvector-336791?style=flat-square&logo=postgresql&logoColor=white)
![n8n](https://img.shields.io/badge/Notifications-Cloud%20n8n%20%2B%20Resend-EA4B71?style=flat-square&logo=n8n&logoColor=white)

<br/>

<a href="https://happy-tree-0f5a36500.6.azurestaticapps.net/">
  <img src="docs/assets/nyay_saathi_landing.jpg" alt="Nyay Saathi — Nanded District Administration Portal" width="100%" />
</a>

<br/>

**🚀 [Launch Live Application](https://happy-tree-0f5a36500.6.azurestaticapps.net/)** &nbsp;|&nbsp;
**🔍 [AI Traceability (Langfuse)](https://cloud.langfuse.com/project/cmy7l3rf3064mad0hsu9w6e2h/traces)** &nbsp;|&nbsp;
**📦 [Submission Package (`HackCartel/`)](./HackCartel/)** &nbsp;|&nbsp;
**⚙️ [Installation Guide](./HackCartel/06_Setup_Instructions/Installation_Guide.md)** &nbsp;|&nbsp;
**🔐 [Environment Config](./HackCartel/06_Setup_Instructions/Environment_Configuration.md)** &nbsp;|&nbsp;
**🧪 [Test Cases (E01–E07)](./HackCartel/04_Test_Cases/Test_Cases.md)**

</div>

---

## 🌐 Live Deployment Links

| Service | Live URL | Platform |
|---|---|---|
| **Web Application (Citizen · Officer · Supervisor · Admin)** | https://happy-tree-0f5a36500.6.azurestaticapps.net/ | Azure Static Web Apps |
| **Backend API Health Check** | https://ca-nyay-backend.lemonmoss-9485ccc0.centralindia.azurecontainerapps.io/health | Azure Container Apps |
| **Admin Governance & Extensions Portal** | https://happy-tree-0f5a36500.6.azurestaticapps.net/admin/dashboard | Azure Static Web Apps |
| **AI Observability & Agent Traceability** | https://cloud.langfuse.com/project/cmy7l3rf3064mad0hsu9w6e2h/traces | Langfuse Cloud |

---

## 🏗️ System Architecture (V9)

Nyay Saathi separates **deterministic policy governance** from **AI advisory intelligence** — ensuring that LLMs assist citizens and officers in English, Marathi, and Hindi without ever overriding district rules, auto-rejecting complaints, or auto-closing sensitive cases.

```mermaid
flowchart LR
    subgraph Portals["Role-Based Portals (React + TypeScript + Vite)"]
        C["Citizen Portal<br/>Voice/Chat Intake & Tracking"]
        O["Officer Portal<br/>Queue, Evidence & Copilot"]
        S["Supervisor Portal<br/>Oversight & Escalations"]
        A["Admin Portal<br/>Live Policy, Tasks & Hotspots"]
    end

    subgraph Backend["FastAPI Backend (Azure Container Apps)"]
        AUTH["Supabase JWKS Auth<br/>& Role-Scoped RBAC"]
        POL["Deterministic Live Policy Engine<br/>V1 → V2 → V3 → V4 (E01)"]
        LG["6-Agent LangGraph Pipeline<br/>A01 Intake → A02 Safety → A03 RAG<br/>A04 Cluster → A05 SLA → A06 Resolution"]
        COORD["E03 Task DAG & Loop Stop<br/>E04 Evidence · E05 Followups<br/>E06 Hotspots · E07 Escalations"]
        OUTBOX["Transactional Outbox Worker"]
    end

    subgraph Data["Data & AI Services"]
        PG["Supabase PostgreSQL 17<br/>+ pgvector + Private Storage"]
        AI["Gemini 2.5 Flash<br/>HuggingFace Multilingual E5<br/>Sarvam Voice AI"]
        N8N["Cloud n8n + Resend<br/>Signed Webhook Notifications"]
    end

    Portals --> AUTH --> POL
    POL --> LG --> AI
    POL --> COORD --> PG
    LG --> PG
    COORD --> OUTBOX --> N8N
```

---

## ✅ All 7/7 HackFusion 4.0 Extensions (E01–E07)

| Ext | Capability | Highlights | Live Admin / App View |
|---|---|---|---|
| **E01** | **Live Policy & Schema Changes** | Upload `HackFusion_Policy_Updates.zip` (`V2 → V3 → V4`) with Validate → Preview Impact → Atomic Activate (zero restart, zero code change, strict `invalid_V3` rejection, idempotent replay, `policy_cases.csv` never imported) | `/admin/policies` |
| **E02** | **Adversarial Inputs & Prompt Injection** | Treats complaint text & retrieved history as untrusted data; preserves the genuine grievance while blocking privilege escalation / unauthorized closure and logging redacted evidence summaries | `/admin/ai-monitoring` |
| **E03** | **Department Dependencies & Hand-Off Loops** | Linked multi-department task DAGs (parallel vs. blocked prerequisites), blocks premature grievance closure, detects `A → B → A` ping-pong transfer loops, locks transfers & escalates to Senior Officer (`D020`) | `/admin/tasks` |
| **E04** | **Field Verification & Anti-Spoofing** | Before/after photo comparison, EXIF/timestamp checks, perceptual duplicate detection, and mandatory human-reviewer routing for suspicious or uncertain evidence | `/admin/evidence` |
| **E05** | **Silent Citizens & Poor Connectivity** | Draft resume, idempotent submission retry (single tracking ID on reconnect), scheduled reminders, and Human Intervention Queue — **silence never counts as acceptance** | `/admin/followups` |
| **E06** | **Recurring Hotspots & Root Causes** | Groups same-area/same-day reports into single-episode bursts (preserving individual Tracking IDs & dispute rights) while flagging multi-episode recurring failures with officer-reviewed preventive inspection proposals | `/admin/hotspots` |
| **E07** | **Reopening & Escalating Missed Deadlines** | Citizen dispute reopens the same grievance under one Tracking ID; missed SLA escalates Duty Officer → Supervisor → Senior Officer → Human Intervention while preserving original age, evidence & deadlines | `/admin/escalations` |

---

## 🤖 6-Agent LangGraph Intelligence Pipeline (`A01`–`A06`)

| Agent | Responsibility | Safety & Governance |
|---|---|---|
| **A01 — Intake** | Multilingual extraction (EN / MR / HI), category & taluka normalization, dynamic V2–V4 required-field checks | Explicit citizen confirmation required before submission |
| **A02 — Policy & Safety** | Reads authoritative PostgreSQL policy master, detects sensitive/protected categories & prompt injection | Short-circuits sensitive cases; never auto-closes or leaks identity |
| **A03 — Precedent RAG** | Hybrid semantic retrieval over 800 historical Nanded district records (`pgvector` + `multilingual-e5-base`) | Internal `HIST-*` refs stripped from citizen projections |
| **A04 — Incident Clustering** | Links related same-area reports into episodes without merging citizen identities | Preserves individual Tracking IDs & dispute rights |
| **A05 — Triage & SLA** | Computes SLA risk, priority band, and escalation urgency from active policy master | Deterministic deadlines counted from original submission date |
| **A06 — Resolution Synthesis** | Generates grounded, multilingual, step-by-step resolution & citizen guidance with deterministic fallback | Advisory only (`can_close=False`); officer & citizen stay in control |

---

## 📂 Submission Package & Repository Structure

```text
HackCartel/
├── 01_Source_Code/
│   ├── Frontend/                     # React + TypeScript + Vite SPA
│   ├── Backend/                      # FastAPI + LangGraph + Policy Engine
│   ├── Database/                     # SQL Migrations 001–020, Rollbacks, Verifications & Seed Data
│   └── Other_Files/                  # Docker Compose, pytest.ini, AGENTS.md, n8n workflows, scripts
├── 02_Documentation/
│   ├── README.md                     # Project documentation
│   ├── Project_Overview.pdf          # (Placeholder ready for final PDF)
│   └── Architecture_Diagram.png      # (Placeholder ready for final diagram)
├── 03_Demo/
│   └── Screenshots/                  # Landing page screenshot + demo captures
├── 04_Test_Cases/
│   ├── Test_Cases.md                 # Complete E01–E07 presentation test cases
│   └── Sample_Test_Data/             # Synthetic non-sensitive JSON test payloads
├── 05_Presentation/
│   └── Project_Presentation.pptx     # (Placeholder ready for final deck)
└── 06_Setup_Instructions/
    ├── Installation_Guide.md         # Step-by-step local & cloud setup
    ├── Requirements.txt              # Pinned Python 3.12+ dependencies
    └── Environment_Configuration.md  # Complete Backend, Frontend & n8n env reference (placeholders only)
```

---

## ⚡ Quick Start (Local Development)

Full details are in [`HackCartel/06_Setup_Instructions/Installation_Guide.md`](./HackCartel/06_Setup_Instructions/Installation_Guide.md).

```bash
# 1. Backend (Python 3.12+)
python -m venv .venv
# Windows: .\.venv\Scripts\Activate.ps1  |  Linux/macOS: source .venv/bin/activate
pip install -r backend/requirements.txt
uvicorn backend.app.main:app --reload --port 8000

# 2. Frontend (Node.js 20+)
cd frontend
npm ci
npm run dev

# 3. Run Automated Verification Suite (from repo root)
python -m pytest -q backend/tests
```

---

## 🔒 V9 Constitutional Safety Principles

- **Deterministic Policy Authority:** Routing, SLA deadlines, required fields, and escalation timers are always read from the active PostgreSQL master — never invented by an LLM.
- **Zero Auto-Rejection & Zero Auto-Closure of Sensitive Cases:** Every citizen complaint is preserved; sensitive/protected cases mask identity in UI, logs, and traces.
- **Explicit Human Confirmation:** Citizens explicitly confirm submissions; officers and human reviewers control final closures, preventive inspections, and dispute reviews.
- **Redacted Audit Trail:** All `AI_SYSTEM` actions are logged with redacted evidence summaries and zero PII or credential exposure.
