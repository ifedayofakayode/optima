import logging
import re

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import RedirectResponse
from httpx import QueryParams
from pydantic import BaseModel
from supabase_auth.helpers import generate_pkce_challenge, generate_pkce_verifier

from app.config import APP_URL, IS_PRODUCTION
from app.deps import AuthContext, DictStorage, clear_auth_cookies, create_client, get_auth_context, set_auth_cookies

router = APIRouter(prefix="/auth", tags=["auth"])
logger = logging.getLogger(__name__)

MIN_PASSWORD_LENGTH = 8
OAUTH_CODE_VERIFIER_COOKIE = "sb_oauth_code_verifier"
OAUTH_CODE_VERIFIER_KEY = "supabase.auth.token-code-verifier"
MAGIC_LINK_VERIFIER_COOKIE = "sb_magic_link_verifier"


def _app_base_url(request: Request) -> str:
    if IS_PRODUCTION:
        return APP_URL
    return str(request.base_url).rstrip("/")


class Credentials(BaseModel):
    email: str
    password: str


class MagicLinkRequest(BaseModel):
    email: str


class MagicLinkVerifyRequest(BaseModel):
    email: str
    token: str
    type: str = "email"


def _is_valid_email(email: str) -> bool:
    return re.match(r"^[\w.+-]+@[\w\.-]+\.\w+$", email) is not None


def _validate_signup(email: str, password: str):
    if not _is_valid_email(email):
        return False, "Please enter a valid email address."
    if len(password) < MIN_PASSWORD_LENGTH:
        return False, f"Your password must be at least {MIN_PASSWORD_LENGTH} characters."
    if not re.search(r"[A-Z]", password):
        return False, "Your password must contain at least one uppercase letter."
    if not re.search(r"[a-z]", password):
        return False, "Your password must contain at least one lowercase letter."
    if not re.search(r"\d", password):
        return False, "Your password must contain at least one number."
    return True, ""


@router.post("/signup")
def signup(body: Credentials, request: Request, response: Response):
    ok, message = _validate_signup(body.email.strip(), body.password)
    if not ok:
        raise HTTPException(status_code=400, detail=message)

    base_url = _app_base_url(request)
    client = create_client()
    try:
        result = client.auth.sign_up({
            "email": body.email.strip(),
            "password": body.password,
            "options": {"email_redirect_to": f"{base_url}/auth/callback"},
        })
    except Exception as exc:
        logger.warning("Signup failed for %s: %s", body.email, exc)
        detail = getattr(exc, "message", None) or str(exc) or ""
        if not detail:
            detail = "We couldn't create your account. Check your email address and try again."
        raise HTTPException(status_code=400, detail=detail)

    if result.session:
        set_auth_cookies(response, result.session)
        return {"ok": True, "message": "Account created. You are logged in."}

    return {"ok": True, "message": "Account created. Check your email, click the confirmation link, then log in."}


@router.post("/login")
def login(body: Credentials, response: Response):
    if not _is_valid_email(body.email.strip()):
        raise HTTPException(status_code=400, detail="Please enter a valid email address.")

    client = create_client()
    try:
        result = client.auth.sign_in_with_password({
            "email": body.email.strip(),
            "password": body.password,
        })
    except Exception:
        raise HTTPException(status_code=401, detail="Incorrect email or password, or your email isn't confirmed yet.")

    if not result.session:
        raise HTTPException(status_code=401, detail="Login failed")

    set_auth_cookies(response, result.session)
    return {"ok": True, "message": "Logged in"}


@router.get("/google")
def google_auth(request: Request):
    storage = DictStorage()
    client = create_client(storage=storage, flow_type="pkce")
    base_url = _app_base_url(request)

    try:
        oauth = client.auth.sign_in_with_oauth({
            "provider": "google",
            "options": {"redirect_to": f"{base_url}/auth/callback"},
        })
    except Exception:
        raise HTTPException(status_code=502, detail="We couldn't start Google sign-in. Please try again.")

    redirect = RedirectResponse(url=oauth.url)
    verifier = storage.get_item(OAUTH_CODE_VERIFIER_KEY)
    if verifier:
        redirect.set_cookie(
            OAUTH_CODE_VERIFIER_COOKIE,
            verifier,
            httponly=True,
            secure=IS_PRODUCTION,
            samesite="lax",
            max_age=600,
        )
    return redirect


@router.get("/callback")
def oauth_callback(
    request: Request,
    code: str | None = None,
    error: str | None = None,
    error_description: str | None = None,
):
    if error:
        detail = error_description or error
        raise HTTPException(status_code=400, detail=detail)
    if not code:
        raise HTTPException(status_code=400, detail="Missing authorization code")

    verifier = request.cookies.get(OAUTH_CODE_VERIFIER_COOKIE)
    storage = DictStorage({OAUTH_CODE_VERIFIER_KEY: verifier}) if verifier else DictStorage()
    client = create_client(storage=storage, flow_type="pkce")

    try:
        result = client.auth.exchange_code_for_session({
            "auth_code": code,
            "code_verifier": verifier or "",
        })
    except Exception as e:
        logger.exception("Google OAuth code exchange failed")
        raise HTTPException(status_code=401, detail="Google sign-in failed. Please try again.")

    if not result.session:
        logger.error("Google OAuth exchange returned no session")
        raise HTTPException(status_code=401, detail="Google sign-in failed. Please try again.")

    redirect = RedirectResponse(url=_app_base_url(request) + "/", status_code=303)
    set_auth_cookies(redirect, result.session)
    redirect.delete_cookie(OAUTH_CODE_VERIFIER_COOKIE)
    return redirect


@router.post("/magic-link")
def send_magic_link(body: MagicLinkRequest, request: Request, response: Response):
    if not _is_valid_email(body.email.strip()):
        raise HTTPException(status_code=400, detail="Please enter a valid email address.")

    base_url = _app_base_url(request)
    client = create_client()
    verifier = generate_pkce_verifier()
    challenge = generate_pkce_challenge(verifier)
    try:
        client.auth._request(
            "POST",
            "otp",
            query=QueryParams({
                "code_challenge": challenge,
                "code_challenge_method": "s256",
            }),
            redirect_to=f"{base_url}/auth/magic-link/callback",
            body={
                "email": body.email.strip(),
                "create_user": True,
                "gotrue_meta_security": {"captcha_token": None},
            },
        )
    except Exception as exc:
        logger.warning("Magic link send failed for %s: %s", body.email, exc)
        raise HTTPException(status_code=400, detail="We couldn't send the magic link. Check your email address and try again.")

    response.set_cookie(
        MAGIC_LINK_VERIFIER_COOKIE,
        verifier,
        httponly=True,
        secure=IS_PRODUCTION,
        samesite="lax",
        max_age=60 * 60,
    )
    return {"ok": True, "message": "Check your email! We sent you a magic link to log in."}


@router.post("/magic-link/verify")
def verify_magic_link(body: MagicLinkVerifyRequest, response: Response):
    if not _is_valid_email(body.email.strip()):
        raise HTTPException(status_code=400, detail="Please enter a valid email address.")
    if not body.token.strip():
        raise HTTPException(status_code=400, detail="Enter the code from your email.")

    client = create_client()
    try:
        result = client.auth.verify_otp({
            "email": body.email.strip(),
            "token": body.token.strip(),
            "type": body.type,
        })
    except Exception:
        raise HTTPException(status_code=401, detail="That code didn't work. Check it and try again.")

    if not result.session:
        raise HTTPException(status_code=401, detail="That code didn't work. Check it and try again.")

    set_auth_cookies(response, result.session)
    return {"ok": True, "message": "Logged in"}


@router.get("/magic-link/callback")
def magic_link_callback(
    request: Request,
    code: str | None = None,
    token_hash: str | None = None,
    type: str | None = None,
    error: str | None = None,
):
    if error:
        raise HTTPException(status_code=400, detail=error)

    verifier = request.cookies.get(MAGIC_LINK_VERIFIER_COOKIE)
    client = create_client()
    try:
        if code:
            result = client.auth.exchange_code_for_session({
                "auth_code": code,
                "code_verifier": verifier or "",
            })
        elif token_hash and type:
            result = client.auth.verify_otp({
                "token_hash": token_hash,
                "type": type,
            })
        else:
            logger.warning("Magic link callback missing token. Query params: %s", dict(request.query_params))
            raise HTTPException(status_code=400, detail="Missing magic link token")
    except HTTPException:
        raise
    except Exception:
        logger.exception("Magic link callback failed")
        raise HTTPException(status_code=401, detail="Magic link login failed. Please try again.")

    if not result.session:
        logger.error("Magic link callback returned no session")
        raise HTTPException(status_code=401, detail="Magic link login failed. Please try again.")

    redirect = RedirectResponse(url=_app_base_url(request) + "/", status_code=303)
    set_auth_cookies(redirect, result.session)
    redirect.delete_cookie(MAGIC_LINK_VERIFIER_COOKIE)
    return redirect


@router.post("/logout")
def logout(ctx: AuthContext = Depends(get_auth_context), response: Response = Response()):
    try:
        ctx.supabase.auth.sign_out()
    finally:
        clear_auth_cookies(response)
    return {"ok": True}


@router.get("/me")
def me(ctx: AuthContext = Depends(get_auth_context)):
    return {
        "id": ctx.user.id,
        "email": ctx.user.email,
    }
