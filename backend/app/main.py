import logging
import os
from threading import Thread
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.api.auth import router as auth_router
from app.api.conversations import router as conversations_router
from app.api.projects import router as projects_router
from app.services.project_lifecycle import ProjectBusyError

app_logger = logging.getLogger("app")
app_logger.setLevel(logging.INFO)
app_logger.propagate = False
if not app_logger.handlers:
    handler = logging.StreamHandler()
    handler.setFormatter(logging.Formatter("%(levelname)s %(name)s: %(message)s"))
    app_logger.addHandler(handler)

from app.api.updates import router as updates_router
from app.ingestion.revision_update import recover_updates
from app.ingestion.initial_recovery import recover_initial_jobs


@asynccontextmanager
async def lifespan(app):
    # Finish the sweep before this worker can accept and queue new initial jobs.
    recover_initial_jobs()
    Thread(target=recover_updates, name="recover-index-updates", daemon=True).start()
    yield


app = FastAPI(title="DevContext AI", lifespan=lifespan)
app.include_router(updates_router)
origins = os.getenv("CORS_ALLOWED_ORIGINS", "http://localhost:5173,http://127.0.0.1:5173")
app.add_middleware(
    CORSMiddleware,
    allow_origins=[origin.strip() for origin in origins.split(",") if origin.strip()],
    allow_methods=["GET", "POST", "DELETE"],
    allow_headers=["Authorization", "Content-Type"],
)
app.include_router(auth_router)
app.include_router(projects_router)
app.include_router(conversations_router)


@app.exception_handler(ProjectBusyError)
async def project_busy(_request, error: ProjectBusyError):
    return JSONResponse(status_code=409, content={"detail": str(error)})


@app.get("/health")
def health_check() -> dict[str, str]:
    return {"status": "ok"}
