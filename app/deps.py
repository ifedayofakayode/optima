import logging
from dataclasses import dataclass
from typing import Any

from fastapi import HTTPException, Request, Response

from app.config import IS_PRODUCTION, SUPABASE_ANON_KEY, SUPABASE_SERVICE_ROLE_KEY, SUPABASE_URL
from supabase import create_client as supabase_create_client
from supabase.lib.client_options import SyncClientOptions
from supabase_auth import SyncMemoryStorage, SyncSupportedStorage

logger = logging.getLogger(__name__)

ACCESS_COOKIE = "sb_access_token"
REFRESH_COOKIE = "sb_refresh_token"


@dataclass
class AuthContext:
    user: Any
    supabase: Any


class DictStorage(SyncSupportedStorage):
    def __init__(self, initial=None):
        self.storage = dict(initial or {})

    def get_item(self, key: str):
        return self.storage.get(key)

    def set_item(self, key: str, value: str):
        self.storage[key] = value

    def remove_item(self, key: str):
        self.storage.pop(key, None)


def create_client(storage=None, flow_type=None):
    if not SUPABASE_URL or not SUPABASE_ANON_KEY:
        raise RuntimeError("SUPABASE_URL and SUPABASE_ANON_KEY must be set")

    return supabase_create_client(
        SUPABASE_URL,
        SUPABASE_ANON_KEY,
        options=SyncClientOptions(
            storage=storage or SyncMemoryStorage(),
            auto_refresh_token=False,
            flow_type=flow_type or "pkce",
        ),
    )


def admin_client():
    """The server-only Supabase client. It ignores the "own rows only" rules, so use it only where that's needed."""
    if not SUPABASE_URL or not SUPABASE_SERVICE_ROLE_KEY:
        logger.error("SUPABASE_SERVICE_ROLE_KEY is not set")
        raise HTTPException(status_code=503, detail="This isn't available right now. Please try again later.")
    return supabase_create_client(
        SUPABASE_URL,
        SUPABASE_SERVICE_ROLE_KEY,
        options=SyncClientOptions(storage=SyncMemoryStorage(), auto_refresh_token=False),
    )


def client_ip(request: Request):
    """Real visitor IP. Render and most hosts put it in X-Forwarded-For."""
    forwarded = request.headers.get("x-forwarded-for", "")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else ""


def set_auth_cookies(response: Response, session):
    response.set_cookie(
        ACCESS_COOKIE,
        session.access_token,
        httponly=True,
        secure=IS_PRODUCTION,
        samesite="lax",
        max_age=session.expires_in or 3600,
    )
    response.set_cookie(
        REFRESH_COOKIE,
        session.refresh_token,
        httponly=True,
        secure=IS_PRODUCTION,
        samesite="lax",
        max_age=60 * 60 * 24 * 30,
    )


def clear_auth_cookies(response: Response):
    response.delete_cookie(ACCESS_COOKIE)
    response.delete_cookie(REFRESH_COOKIE)


async def get_auth_context(request: Request, response: Response) -> AuthContext:
    access_token = request.cookies.get(ACCESS_COOKIE)
    refresh_token = request.cookies.get(REFRESH_COOKIE)

    if not access_token or not refresh_token:
        raise HTTPException(status_code=401, detail="Not logged in")

    client = create_client()

    try:
        client.auth.set_session(access_token, refresh_token)
        session = client.auth.get_session()
    except Exception:
        clear_auth_cookies(response)
        raise HTTPException(status_code=401, detail="Session expired")

    if not session or not session.user:
        clear_auth_cookies(response)
        raise HTTPException(status_code=401, detail="Session expired")

    if session.access_token != access_token or session.refresh_token != refresh_token:
        set_auth_cookies(response, session)

    return AuthContext(user=session.user, supabase=client)
