# Nyay Saathi — Azure Backend Deployment & Change Management Runbook

This guide covers deploying and operating the hardened Nyay Saathi FastAPI backend ([backend/Dockerfile](../backend/Dockerfile)) on **Azure Container Apps (ACA)** + **Azure Container Registry (ACR)** in `centralindia` (closest Azure region to Nanded, Maharashtra), connected to your existing hosted **Supabase PostgreSQL 17 + pgvector + Supabase Storage**.

---

## 1. Architecture Overview

- **Compute**: Azure Container Apps (`ca-nyay-backend`) with automatic HTTPS ingress on container port `8000`.
- **Registry**: Azure Container Registry (`Basic` tier) storing immutable git-SHA tagged images (`nyay-saathi-backend:<git-sha>`).
- **Identity**:
  - Container App uses a **System-Assigned Managed Identity** with `AcrPull` (zero registry passwords).
  - GitHub Actions uses **GitHub OIDC Federated Credentials** (`azure/login@v2`, zero long-lived Azure client secrets).
- **Probes (Built into the Backend)**:
  - **Liveness**: `GET /health` (fast, zero DB dependency).
  - **Readiness**: `GET /api/v1/health/database` (verifies read-only PostgreSQL connectivity).
- **Security Hardening**:
  - Non-root `USER 10001:10001`, read-only `/srv` & `/opt/venv`, `NYAY_IGNORE_ENV_FILE=true` (never loads local `.env`), `--proxy-headers`, `--no-server-header`, graceful `SIGTERM` shutdown (`30s`).
  - Keep `max-replicas 1` and `UVICORN_WORKERS=1` initially while `InMemoryLocationRateLimiter` is process-local. Before scaling beyond 1 replica, enforce provider-wide rate limits at an API gateway/reverse proxy or back `LocationRateLimiterProtocol` with Redis.

---

## 2. Prerequisites

Install Azure CLI (`az`) and verify login:

```powershell
az login
az account show --query "{name:name, id:id, tenantId:tenantId}" -o table
az extension add --name containerapp --upgrade
az provider register --namespace Microsoft.App
az provider register --namespace Microsoft.ContainerRegistry
az provider register --namespace Microsoft.OperationalInsights
```

Choose unique names (ACR names must be globally unique, lowercase alphanumeric only):

```powershell
$LOCATION = "centralindia"
$RG = "rg-nyay-saathi"
$ACR = "nyaysaathiacr01"          # change if already taken globally
$ACA_ENV = "cae-nyay-saathi"
$APP_NAME = "ca-nyay-backend"
$SUBSCRIPTION_ID = az account show --query id -o tsv
$TENANT_ID = az account show --query tenantId -o tsv
```

---

## 3. One-Time Azure Resource Provisioning

```powershell
# 1. Resource Group
az group create --name $RG --location $LOCATION

# 2. Azure Container Registry (Basic tier; admin user stays DISABLED)
az acr create --resource-group $RG --name $ACR --sku Basic --admin-enabled false

# 3. Azure Container Apps Environment (auto-creates Log Analytics workspace)
az containerapp env create `
  --name $ACA_ENV `
  --resource-group $RG `
  --location $LOCATION

# 4. Initial bootstrap build into ACR (from repository root)
$GIT_SHA = git rev-parse HEAD
az acr build `
  --registry $ACR `
  --image "nyay-saathi-backend:$GIT_SHA" `
  --file backend/Dockerfile `
  .

# 5. Create Container App with system-assigned Managed Identity & external HTTPS ingress
az containerapp create `
  --name $APP_NAME `
  --resource-group $RG `
  --environment $ACA_ENV `
  --image "$ACR.azurecr.io/nyay-saathi-backend:$GIT_SHA" `
  --registry-server "$ACR.azurecr.io" `
  --registry-identity system `
  --system-assigned `
  --ingress external `
  --target-port 8000 `
  --transport auto `
  --min-replicas 1 `
  --max-replicas 1 `
  --cpu 0.5 `
  --memory 1.0Gi `
  --env-vars `
    APP_ENV=production `
    NYAY_IGNORE_ENV_FILE=true `
    PORT=8000 `
    UVICORN_WORKERS=1 `
    LLM_PROVIDER=disabled `
    'CORS_ALLOWED_ORIGINS=["https://<haroon-frontend-domain>"]' `
    AI_AUDIT_ENABLED=true `
    LANGFUSE_ENABLED=false `
    NOTIFICATIONS_ENABLED=false `
    EVIDENCE_ENABLED=false `
    LOCATION_ENABLED=false
```

*(Note: If `--registry-identity system` fails before role assignment on first create, create with a placeholder public image or assign `AcrPull` first and then `az containerapp update --image ...`:)*

```powershell
$PRINCIPAL_ID = az containerapp show --name $APP_NAME --resource-group $RG --query identity.principalId -o tsv
$ACR_ID = az acr show --name $ACR --resource-group $RG --query id -o tsv
az role assignment create --assignee $PRINCIPAL_ID --role AcrPull --scope $ACR_ID
```

---

## 4. Configure Secrets & Production Environment Variables

Never commit real secrets to Git or bake them into Docker images. Store sensitive values as **Azure Container App Secrets** and reference them via `secretref:...`.

### Required Core Secrets & Env Vars (Matching `backend/app/core/config.py`)

```powershell
# 1. Register Secrets (replace placeholders locally; never commit real values)
az containerapp secret set `
  --name $APP_NAME `
  --resource-group $RG `
  --secrets `
    database-url="<SUPABASE_POOLER_POSTGRESQL_URL_WITH_SSLMODE_REQUIRE>" `
    supabase-publishable-key="<SUPABASE_PUBLISHABLE_KEY>" `
    supabase-secret-key="<SUPABASE_SECRET_KEY>"

# 2. Bind Secrets & Core Non-Secret Config
az containerapp update `
  --name $APP_NAME `
  --resource-group $RG `
  --set-env-vars `
    APP_ENV=production `
    DEBUG=false `
    NYAY_IGNORE_ENV_FILE=true `
    DATABASE_URL=secretref:database-url `
    SUPABASE_URL="https://<your-project-ref>.supabase.co" `
    SUPABASE_JWT_ISSUER="https://<your-project-ref>.supabase.co/auth/v1" `
    SUPABASE_JWKS_URL="https://<your-project-ref>.supabase.co/auth/v1/.well-known/jwks.json" `
    SUPABASE_JWT_AUDIENCE=authenticated `
    SUPABASE_PUBLISHABLE_KEY=secretref:supabase-publishable-key `
    SUPABASE_SECRET_KEY=secretref:supabase-secret-key `
    'CORS_ALLOWED_ORIGINS=["https://<haroon-frontend-domain>"]' `
    AI_AUDIT_ENABLED=true
```

### Optional Feature Toggles (Enable Only When Ready)

| Feature | Secret(s) (`secretref:...`) | Non-Secret Env Vars |
|---|---|---|
| **Evidence Uploads (Supabase Storage)** | `supabase-secret-key` (already set above) | `EVIDENCE_ENABLED=true`, `EVIDENCE_STORAGE_BUCKET=grievance-evidence` |
| **Langfuse Observability** | `langfuse-public-key`, `langfuse-secret-key` | `LANGFUSE_ENABLED=true`, `LANGFUSE_BASE_URL=https://cloud.langfuse.com`, `LANGFUSE_ENVIRONMENT=staging` |
| **Speech Intake (Sarvam)** | `sarvam-api-key` | `SARVAM_API_KEY=secretref:sarvam-api-key` |
| **LLM (Google Gemini — Recommended for Azure)** | `gemini-api-key` | `LLM_PROVIDER=gemini`, `GEMINI_API_KEY=secretref:gemini-api-key`, `GEMINI_MODEL=gemini-2.5-flash`, `GEMINI_THINKING_BUDGET=0`, `GEMINI_TIMEOUT_SECONDS=20` |
| **A03 Historical Embeddings (Hugging Face Inference API — Recommended for Azure)** | `huggingface-api-token` | `EMBEDDING_PROVIDER=huggingface`, `HUGGINGFACE_API_TOKEN=secretref:huggingface-api-token`, `EMBEDDING_MODEL_VERSION=d128750597153bb5987e10b1c3493a34e5a4502a` |
| **LLM (Ollama on private/HTTPS host)** | — | `LLM_PROVIDER=ollama`, `OLLAMA_BASE_URL=https://<ollama-host>`, `OLLAMA_MODEL=qwen3:8b`, `OLLAMA_TIMEOUT_SECONDS=60` |
| **Location Resolution** | `location-geocoding-api-key` (if required) | `LOCATION_ENABLED=true`, `LOCATION_PROVIDER=nominatim`, `LOCATION_GEOCODING_BASE_URL=https://<approved-geocoder>`, `LOCATION_GEOCODING_USER_AGENT="NyaySaathi/1.0 (contact@example.gov.in)"` |
| **Notifications (n8n)** | `n8n-event-secret`, `n8n-callback-secret`, `n8n-webhook-header-value` | `NOTIFICATIONS_ENABLED=true`, `N8N_BASE_URL=https://<n8n-host>` |

---

## 5. Configure Liveness & Readiness Probes

In Azure Portal -> **Container App (`ca-nyay-backend`) -> Containers -> Health probes** (or via YAML export/update):
- **Startup probe**: HTTP GET `/health`, port `8000`, initialDelaySeconds `5`, periodSeconds `5`, failureThreshold `12`
- **Liveness probe**: HTTP GET `/health`, port `8000`, periodSeconds `15`, timeoutSeconds `3`, failureThreshold `3`
- **Readiness probe**: HTTP GET `/api/v1/health/database`, port `8000`, periodSeconds `15`, timeoutSeconds `5`, failureThreshold `3`

---

## 6. Connect GitHub Actions via OIDC (Zero Static Passwords)

Create an Entra ID App Registration scoped strictly to `$RG`:

```powershell
$APP_REG = az ad app create --display-name "github-nyay-saathi-deploy" --query "{appId:appId, id:id}" -o json | ConvertFrom-Json
az ad sp create --id $APP_REG.appId

$RG_ID = az group show --name $RG --query id -o tsv
$ACR_ID = az acr show --name $ACR --resource-group $RG --query id -o tsv

az role assignment create --assignee $APP_REG.appId --role "AcrPush" --scope $ACR_ID
az role assignment create --assignee $APP_REG.appId --role "Contributor" --scope $RG_ID

# Trust GitHub Environment "staging" on YASH859-hub/Nyay_AI
az ad app federated-credential create --id $APP_REG.id --parameters (@{
  name        = "github-nyay-staging"
  issuer      = "https://token.actions.githubusercontent.com"
  subject     = "repo:YASH859-hub/Nyay_AI:environment:staging"
  description = "GitHub Actions OIDC deploy to Azure staging"
  audiences   = @("api://AzureADTokenExchange")
} | ConvertTo-Json)
```

In **GitHub -> Repository Settings -> Environments -> `staging`**:
- Add **Secrets**:
  - `AZURE_CLIENT_ID` = `$APP_REG.appId`
  - `AZURE_TENANT_ID` = `$TENANT_ID`
  - `AZURE_SUBSCRIPTION_ID` = `$SUBSCRIPTION_ID`
- Add **Variables** (in the `staging` Environment):
  - `AZURE_RESOURCE_GROUP` = `rg-nyay-saathi`
  - `AZURE_ACR_NAME` = `nyaysaathiacr01`
  - `AZURE_CONTAINER_APP_NAME` = `ca-nyay-backend`
- *(Optional auto-deploy on `develop` push)* Add a **Repository-level Variable** (Settings -> Secrets and variables -> Actions -> Variables — must be Repository-level so GitHub Actions job-level `if:` can evaluate it):
  - `AZURE_DEPLOY_ENABLED` = `true` *(leave unset/false to deploy only via manual `workflow_dispatch`)*

---

## 7. Post-Deployment Smoke Verification

```powershell
$FQDN = az containerapp show --name $APP_NAME --resource-group $RG --query properties.configuration.ingress.fqdn -o tsv
$BASE = "https://$FQDN"

curl.exe -sf "$BASE/health"
curl.exe -sf "$BASE/api/v1/health/database"
curl.exe -sf "$BASE/api/v1/talukas"

# Stream live container logs (sanitized; never logs coordinates or credentials)
az containerapp logs show --name $APP_NAME --resource-group $RG --follow
```

---

## 8. Managing Future Changes & Instant Rollback

### Code Updates
1. Work on `dev/yash` -> PR -> merge to `develop` after all CI workflows pass.
2. Trigger **Actions -> Deploy Backend to Azure Container Apps -> Run workflow** (or auto-deploy when `AZURE_DEPLOY_ENABLED=true`).
3. GitHub Actions builds `nyay-saathi-backend:<new-sha>`, runs the read-only container smoke test, pushes to ACR, deploys a new revision, and verifies `/health` + `/api/v1/health/database`.

### Database Migrations (Expand-First Rule)
- Never execute SQL migrations automatically inside container startup.
- For any new migration (`013_*.sql`): verify in PostgreSQL 17 CI -> apply once manually in Supabase SQL Editor -> then deploy the new code revision.

### Updating Secrets or Env Vars (Zero Code Rebuild)
```powershell
# Example: add Haroon's updated frontend HTTPS origin without rebuilding the Docker image
az containerapp update `
  --name $APP_NAME `
  --resource-group $RG `
  --set-env-vars 'CORS_ALLOWED_ORIGINS=["https://nyay-saathi.vercel.app"]'
```

### 10-Second Rollback to Previous Revision
```powershell
# List recent revisions
az containerapp revision list --name $APP_NAME --resource-group $RG -o table

# Shift 100% traffic immediately back to a prior healthy revision
az containerapp ingress traffic set `
  --name $APP_NAME `
  --resource-group $RG `
  --revision-weight "<previous-healthy-revision-name>=100"
```

---

## 9. Optional: Background Worker Scheduled Jobs (Same Image)

Because [backend/Dockerfile](../backend/Dockerfile) includes `scripts/run_notification_dispatcher.py`, `scripts/run_sla_monitor.py`, and `scripts/run_escalation_monitor.py`, you can run scheduled workers in Azure Container Apps Jobs using the **exact same ACR image**. The E07 worker requires migration 020 (`020_grievance_escalation.sql`) to be applied first; it acquires a singleton database advisory lock and creates inbox-only intents with no external delivery rows.

```powershell
# Example: SLA monitor every 15 minutes
az containerapp job create `
  --name job-nyay-sla-monitor `
  --resource-group $RG `
  --environment $ACA_ENV `
  --trigger-type Schedule `
  --cron-expression "*/15 * * * *" `
  --image "$ACR.azurecr.io/nyay-saathi-backend:$GIT_SHA" `
  --registry-server "$ACR.azurecr.io" `
  --registry-identity system `
  --command "python" `
  --args "-m" "scripts.run_sla_monitor" "--once" `
  --cpu 0.25 --memory 0.5Gi
```
