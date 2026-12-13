from fastapi import FastAPI

from app.api.auth import router as auth_router
from app.api.conversations import router as conversations_router
from app.api.projects import router as projects_router

app = FastAPI(title="DevContext AI")
app.include_router(auth_router)
app.include_router(projects_router)
app.include_router(conversations_router)


@app.get("/health")
def health_check() -> dict[str, str]:
    return {"status": "ok"}
