from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.routers import analysis, auth, export, generation, history, rewrite

STATIC_DIR = Path(__file__).parent / "static"

app = FastAPI(title="Optima API")

app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

for router in [auth.router, analysis.router, history.router, rewrite.router, generation.router, export.router]:
    app.include_router(router)


@app.get("/")
def root():
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/health")
def health():
    return {"status": "ok"}
