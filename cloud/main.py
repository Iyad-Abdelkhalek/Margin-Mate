"""Margin Mate cloud API — FastAPI backend (Phase 5, increment 1).

The single source of truth for orders, tracking, and the shared product-name
cache, consumable by the web dashboard and a future mobile app over one REST API.
Interactive OpenAPI docs are served at /docs (Swagger) and /redoc.

Run locally:   uvicorn cloud.main:app --reload
Point at Supabase:  set DATABASE_URL=postgresql+psycopg://... (see cloud/db.py)
"""
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, RedirectResponse

from .db import Base, engine
from .routers import (analytics, expenses, inventory, jobs, listings, orders,
                      preorders, products, reports, research, review, sales,
                      settings, tracking, users, utilities)

Base.metadata.create_all(bind=engine)

app = FastAPI(
    title="Margin Mate API",
    version="0.1.0",
    description=("Cloud backend for Margin Mate — orders, courier tracking, and a "
                 "shared SKU→name cache as one source of truth for web + mobile."),
)
app.add_middleware(
    CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"],
)

app.include_router(orders.router)
app.include_router(tracking.router)
app.include_router(products.router)
app.include_router(listings.router)
app.include_router(jobs.router)
app.include_router(research.router)
app.include_router(inventory.router)
app.include_router(sales.router)
app.include_router(expenses.router)
app.include_router(reports.router)
app.include_router(analytics.router)
app.include_router(preorders.router)
app.include_router(utilities.router)
app.include_router(review.router)
app.include_router(users.router)
app.include_router(settings.router)


@app.get("/health", tags=["meta"])
def health():
    return {"status": "ok", "service": "margin-mate-api", "version": app.version}


@app.get("/health/db", tags=["meta"])
def health_db():
    """Health check that actually touches the database.

    Supabase pauses a free project after 7 days without database activity, and
    plain /health never opens a connection — so pinging that would keep the API
    warm while the database quietly went to sleep underneath it. This runs a
    trivial query, which is what a keep-alive has to do to count.
    """
    from sqlalchemy import text
    from .db import SessionLocal
    db = SessionLocal()
    try:
        db.execute(text("SELECT 1"))
        return {"status": "ok", "database": "reachable"}
    except Exception as e:                      # noqa: BLE001 - reported, not hidden
        return JSONResponse(status_code=503,
                            content={"status": "error", "database": str(e)[:200]})
    finally:
        db.close()


@app.get("/", include_in_schema=False)
def root():
    return RedirectResponse("/docs")
