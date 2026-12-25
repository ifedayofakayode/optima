import hashlib
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.exception_handlers import http_exception_handler
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException

from app.routers import auth, cvs, payments
from services.store import StorageUnavailable

STATIC_DIR = Path(__file__).parent / "static"

app = FastAPI(title="Optima")

app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

for router in [auth.router, cvs.router, payments.router]:
    app.include_router(router)


@app.exception_handler(StorageUnavailable)
def storage_unavailable(request: Request, exc: StorageUnavailable):
    return JSONResponse(status_code=503, content={"detail": "We couldn't reach our database just now. Please try again in a moment."})


@app.exception_handler(HTTPException)
async def friendly_errors(request: Request, exc: HTTPException):
    # A failed Google or email-link sign-in should land on the sign-in screen, not on a page of code.
    if request.url.path in ("/auth/google", "/auth/callback", "/auth/magic-link/callback"):
        return RedirectResponse("/?signin=failed", status_code=303)
    return await http_exception_handler(request, exc)


def _page():
    """The page, with a version on each file so phones never run old code after an update."""
    html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    for name in ("style.css", "app.js"):
        version = hashlib.sha256((STATIC_DIR / name).read_bytes()).hexdigest()[:10]
        html = html.replace(f"/static/{name}", f"/static/{name}?v={version}")
    return HTMLResponse(html, headers={"Cache-Control": "no-cache"})


@app.get("/")
def root():
    return _page()


@app.get("/payment/callback")
def payment_callback():
    # Paystack and Polar send people back here after paying. The page reads ?reference= and checks it.
    return _page()


@app.get("/health")
def health():
    return {"status": "ok"}
