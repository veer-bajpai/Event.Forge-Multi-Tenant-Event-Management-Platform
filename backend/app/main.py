import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from .config import settings
from .database import Base, add_missing_columns, engine
from .routers import auth, events, orgs, public


@asynccontextmanager
async def lifespan(app: FastAPI):
    if settings.payment_mode != "demo" and settings.secret_key.startswith("dev-secret"):
        raise RuntimeError("Set SECRET_KEY before running with real payments (PAYMENT_MODE != demo)")
    Base.metadata.create_all(bind=engine)  # use Alembic migrations for production schemas
    added = add_missing_columns()
    if added:
        print(f"[db] added missing columns: {', '.join(added)}")
    yield


app = FastAPI(title="EventForge API", version="1.0.0", lifespan=lifespan,
              description="Multi-tenant event hosting: organizations, RBAC, ticketing, check-in, payments.")

origins = [o.strip() for o in settings.cors_origins.split(",")]
app.add_middleware(CORSMiddleware, allow_origins=origins, allow_methods=["*"], allow_headers=["*"])

@app.middleware("http")
async def security_headers(request: Request, call_next):
    resp = await call_next(request)
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("X-Frame-Options", "DENY")
    resp.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    resp.headers.setdefault("Permissions-Policy", "camera=(self), microphone=(), geolocation=()")
    return resp


app.include_router(auth.router)
app.include_router(orgs.router)
app.include_router(events.router)
app.include_router(public.router)


@app.get("/api/health", tags=["meta"])
def health():
    return {"status": "ok"}


@app.get("/api/config", tags=["meta"])
def public_config():
    """Lets the frontend know which payment integrations are switched on."""
    from .payments import razorpay_enabled
    return {"payment_mode": settings.payment_mode, "razorpay": razorpay_enabled()}


_default = Path(__file__).resolve().parents[2] / "frontend"
FRONTEND_DIR = Path(os.getenv("FRONTEND_DIR", _default))
if FRONTEND_DIR.is_dir():
    app.mount("/", StaticFiles(directory=FRONTEND_DIR, html=True), name="frontend")