"""
Stand-alone FINOS Workspace data backend: only the widget routes of
app/api/routes/workspace.py, so it runs without Redis or Postgres.

Run from the repository root (see docs/finos-workspace-setup.md):
    .venv\\Scripts\\python -m uvicorn app.workspace_backend:app --app-dir apps/api --host 0.0.0.0 --port 5050
"""
from fastapi import FastAPI

from app.api.routes.workspace import router

app = FastAPI(title="Finance Trading App - FINOS Workspace backend")
app.include_router(router)
