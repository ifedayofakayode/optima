import json
import logging

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel
from supabase import create_client as supabase_create_client
from supabase.lib.client_options import SyncClientOptions
from supabase_auth import SyncMemoryStorage

from app.config import APP_URL, SUPABASE_SERVICE_ROLE_KEY, SUPABASE_URL
from app.deps import AuthContext, get_auth_context
from services import payments as payments_service

router = APIRouter(prefix="/api/payments", tags=["payments"])
logger = logging.getLogger(__name__)


class InitializeRequest(BaseModel):
    plan_code: str


def _admin_client():
    """A Supabase client that bypasses row-level security. Only for webhooks."""
    if not SUPABASE_URL or not SUPABASE_SERVICE_ROLE_KEY:
        return None
    return supabase_create_client(
        SUPABASE_URL,
        SUPABASE_SERVICE_ROLE_KEY,
        options=SyncClientOptions(storage=SyncMemoryStorage(), auto_refresh_token=False),
    )


@router.get("/plans")
def list_plans():
    """Public: the plans for sale, so the frontend can render pricing cards."""
    return {
        "plans": [
            {
                "code": code,
                "label": plan["label"],
                "days": plan["days"],
                "price_naira": plan["price_kobo"] / 100,
            }
            for code, plan in payments_service.PLANS.items()
        ]
    }


@router.post("/initialize")
def initialize(body: InitializeRequest, ctx: AuthContext = Depends(get_auth_context)):
    """Start a Paystack checkout. Returns the URL to redirect the user to."""
    if body.plan_code not in payments_service.PLANS:
        raise HTTPException(status_code=400, detail="Unknown plan")

    result = payments_service.initialize_checkout(
        ctx.supabase,
        ctx.user.id,
        ctx.user.email,
        body.plan_code,
        callback_url=f"{APP_URL}/payment/callback",
    )
    if not result.get("success"):
        raise HTTPException(status_code=502, detail=result.get("error", "Could not start payment"))
    return result


@router.get("/verify")
def verify(reference: str, ctx: AuthContext = Depends(get_auth_context)):
    """
    Called when the user lands back on our site after paying.
    Re-checks the payment with Paystack and activates the plan if it really succeeded.
    """
    if not reference:
        raise HTTPException(status_code=400, detail="Missing payment reference")

    result = payments_service.confirm_payment(ctx.supabase, reference, expected_user_id=ctx.user.id)
    if not result.get("success"):
        raise HTTPException(status_code=400, detail=result.get("error", "Payment verification failed"))
    return result


@router.post("/webhook")
async def webhook(request: Request):
    """
    Paystack calls this endpoint server-to-server when a payment event happens.
    No login cookies here — security comes from the HMAC signature check.
    """
    raw_body = await request.body()

    # Paystack is migrating to a dedicated webhook signing secret (Paystack-Signature
    # header). Prefer it when present; fall back to the legacy x-paystack-signature.
    new_signature = request.headers.get("paystack-signature", "")
    if new_signature:
        valid = payments_service.verify_signing_secret_signature(raw_body, new_signature)
    else:
        legacy_signature = request.headers.get("x-paystack-signature", "")
        valid = payments_service.verify_webhook_signature(raw_body, legacy_signature)

    if not valid:
        logger.warning("Rejected Paystack webhook with invalid signature")
        raise HTTPException(status_code=400, detail="Invalid signature")

    try:
        event = json.loads(raw_body)
    except json.JSONDecodeError:
        raise HTTPException(status_code=400, detail="Invalid payload")

    if event.get("event") != "charge.success":
        return {"received": True}

    reference = (event.get("data") or {}).get("reference")
    if not reference:
        return {"received": True}

    admin = _admin_client()
    if admin is None:
        logger.error("SUPABASE_SERVICE_ROLE_KEY is not set; cannot process Paystack webhook")
        raise HTTPException(status_code=503, detail="Webhook is not configured")

    payment = payments_service.get_payment(admin, reference)
    if not payment:
        logger.warning(f"Webhook for unknown reference: {reference}")
        return {"received": True}

    if payment.get("status") == "success":
        return {"received": True}

    result = payments_service.activate_plan(
        admin, payment["user_id"], payment["plan_code"], reference
    )
    if not result.get("success"):
        logger.error(f"Webhook activation failed for {reference}: {result.get('error')}")
        raise HTTPException(status_code=500, detail="Activation failed")

    return {"received": True}
