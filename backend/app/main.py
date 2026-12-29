from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy.exc import SQLAlchemyError

from .api.health import router as health_router
from .api.v1.router import router as reference_router
from .api.exception_handlers import (
    database_configuration_handler,
    request_validation_handler,
    resource_not_found_handler,
    service_integrity_handler,
    service_unavailable_handler,
    service_validation_handler,
    sqlalchemy_handler,
    unexpected_error_handler,
)
from .core.config import get_settings
from .core.exceptions import DatabaseConfigurationError
from .database.catalog import load_catalog
from .database.connection import dispose_engine
from .intelligence.observability import shutdown_observability
from .intelligence.orchestration.checkpointer import close_postgres_checkpointer
from .schemas.grievance import Preview
from .policies.master_gate import evaluate
from .services.exceptions import (
    ResourceNotFoundError,
    ServiceDataIntegrityError,
    ServiceUnavailableError,
    ServiceValidationError,
)

catalog = load_catalog()


@asynccontextmanager
async def lifespan(_: FastAPI):
    try:
        yield
    finally:
        shutdown_observability()
        close_postgres_checkpointer()
        dispose_engine()


app = FastAPI(
    title="Nyay Saathi — Grievance Redressal API",
    version="0.6.3",
    description=(
        "Public grievance redressal backend supporting Supabase Auth ES256/JWKS authentication, "
        "citizen profile management, deterministic grievance registration, department assignment and "
        "resolution workflows, citizen confirmation/dispute/reopening, private photographic evidence "
        "uploads and cycle comparisons, AI-assisted intake/copilot orchestration (A01-A06) with "
        "human review and confirmation gates, Sarvam speech-to-draft transcription, and transactional "
        "notification outbox with authenticated n8n delivery callbacks. "
        "Automated grievance submission and closure are disabled."
    ),
    lifespan=lifespan,
)
app.include_router(health_router)
app.include_router(reference_router, prefix="/api/v1")

settings = get_settings()
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_allowed_origins,
    allow_credentials=False,
    allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Content-Type", "Authorization", "Idempotency-Key"],
    expose_headers=["Retry-After"],
)

app.add_exception_handler(RequestValidationError, request_validation_handler)
app.add_exception_handler(ServiceValidationError, service_validation_handler)
app.add_exception_handler(ResourceNotFoundError, resource_not_found_handler)
app.add_exception_handler(ServiceDataIntegrityError, service_integrity_handler)
app.add_exception_handler(ServiceUnavailableError, service_unavailable_handler)
app.add_exception_handler(DatabaseConfigurationError, database_configuration_handler)
app.add_exception_handler(SQLAlchemyError, sqlalchemy_handler)
from .api.exception_handlers import register_auth_exception_handlers

register_auth_exception_handlers(app)
app.add_exception_handler(Exception, unexpected_error_handler)


@app.get("/health")
def health():
    return {"status": "ok", "categories": len(catalog.categories),
            "departments": len(catalog.departments), "history": catalog.history_count}


@app.post("/api/v1/policy/preview")
def preview(draft: Preview):
    return evaluate(draft, catalog.categories.get(draft.category_id))
