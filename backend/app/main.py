from contextlib import asynccontextmanager

from fastapi import FastAPI

from .api.health import router as health_router
from .database.catalog import load_catalog
from .database.connection import dispose_engine
from .schemas.grievance import Preview
from .policies.master_gate import evaluate

catalog = load_catalog()


@asynccontextmanager
async def lifespan(_: FastAPI):
    try:
        yield
    finally:
        dispose_engine()


app = FastAPI(
    title="Nyay Saathi • Synthetic policy lab",
    version="0.1.0",
    description="Local preview only. No writes, inference or outbound messages.",
    lifespan=lifespan,
)
app.include_router(health_router)


@app.get("/health")
def health():
    return {"status": "ok", "categories": len(catalog.categories),
            "departments": len(catalog.departments), "history": catalog.history_count}


@app.get("/api/v1/categories")
def categories():
    return list(catalog.categories.values())


@app.get("/api/v1/departments")
def departments():
    return catalog.departments


@app.post("/api/v1/policy/preview")
def preview(draft: Preview):
    return evaluate(draft, catalog.categories.get(draft.category_id))
