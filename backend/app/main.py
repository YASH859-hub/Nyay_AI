from fastapi import FastAPI
from .database.catalog import load_catalog
from .schemas.grievance import Preview
from .policies.master_gate import evaluate

catalog = load_catalog()
app = FastAPI(title="Nyay Saathi • Synthetic policy lab", version="0.1.0",
              description="Local preview only. No writes, inference or outbound messages.")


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
