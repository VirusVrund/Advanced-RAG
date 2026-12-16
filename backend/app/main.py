import logging

from fastapi import FastAPI

from app.api.auth import router as auth_router
from app.api.conversations import router as conversations_router
from app.api.projects import router as projects_router

app_logger = logging.getLogger("app")
app_logger.setLevel(logging.INFO)
app_logger.propagate = False
if not app_logger.handlers:
    handler = logging.StreamHandler()
    handler.setFormatter(logging.Formatter("%(levelname)s %(name)s: %(message)s"))
    app_logger.addHandler(handler)

app = FastAPI(title="DevContext AI")
app.include_router(auth_router)
app.include_router(projects_router)
app.include_router(conversations_router)


@app.get("/health")
def health_check() -> dict[str, str]:
    return {"status": "ok"}
