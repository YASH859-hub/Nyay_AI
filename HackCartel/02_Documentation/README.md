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
  <img src="../03_Demo/Screenshots/nyay_saathi_landing.jpg" alt="Nyay Saathi — Nanded District Administration Portal" width="100%" />
</a>

<br/>

**🚀 [Launch Live Application](https://happy-tree-0f5a36500.6.azurestaticapps.net/)** &nbsp;|&nbsp;
**🔍 [AI Traceability (Langfuse)](https://cloud.langfuse.com/project/cmy7l3rf3064mad0hsu9w6e2h/traces)** &nbsp;|&nbsp;
**⚙️ [Installation Guide](../06_Setup_Instructions/Installation_Guide.md)** &nbsp;|&nbsp;
**🔐 [Environment Config](../06_Setup_Instructions/Environment_Configuration.md)** &nbsp;|&nbsp;
**🧪 [Test Cases (E01–E07)](../04_Test_Cases/Test_Cases.md)**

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

| Ext | Capability | Live View |
|---|---|---|
| **E01** | **Live Policy & Schema Changes** (`V2 → V3 → V4`, Validate → Preview → Atomic Activate, zero restart, strict `invalid_V3` rejection) | `/admin/policies` |
| **E02** | **Adversarial Inputs & Prompt Injection** (data/instruction separation, redacted audit logs, zero unauthorized privilege escalation) | `/admin/ai-monitoring` |
| **E03** | **Department Dependencies & Hand-Off Loops** (linked task DAGs, parallel vs. blocked tasks, `A → B → A` loop lock + senior escalation) | `/admin/tasks` |
| **E04** | **Field Verification & Anti-Spoofing** (before/after comparison, duplicate/EXIF detection, human-reviewer routing) | `/admin/evidence` |
| **E05** | **Silent Citizens & Poor Connectivity** (draft resume, idempotent retry, reminders, silence never counts as acceptance) | `/admin/followups` |
| **E06** | **Recurring Hotspots & Root Causes** (single-episode bursts vs. recurring multi-episode hotspots, officer-reviewed preventive proposals) | `/admin/hotspots` |
| **E07** | **Reopening & Escalating Missed Deadlines** (dispute reopen under one ID, Officer → Supervisor → Senior Officer → Human Intervention) | `/admin/escalations` |

---

## ⚡ Setup & Verification

See [`../06_Setup_Instructions/Installation_Guide.md`](../06_Setup_Instructions/Installation_Guide.md) and [`../06_Setup_Instructions/Environment_Configuration.md`](../06_Setup_Instructions/Environment_Configuration.md) for full setup instructions and all environment variable placeholders.
