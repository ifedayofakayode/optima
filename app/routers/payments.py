import json
import logging
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel

from app.config import APP_URL
from app.deps import AuthContext, admin_client, client_ip, get_auth_context
from services import geo, payments as payments_service

router = APIRouter(prefix="/api/payments", tags=["payments"])
logger = logging.getLogger(__name__)


class InitializeRequest(BaseModel):
    plan_code: str
    currency: Literal["NGN", "USD"] = "NGN"


def _plans(currency):
    source = payments_service.PLANS if currency == "NGN" else payments_service.POLAR_PLANS
    return [
        {
            "code": code,
            "label": source[code]["label"],
            "jobs": payments_service.PLANS[code]["jobs"],
            "price": source[code]["price_kobo"] / 100 if currency == "NGN" else source[code]["price_usd"],
        }
        for code in payments_service.ON_SALE
    ]


@router.get("/plans")
def list_plans(request: Request):
    """Public: prices in each currency we can take, and which one to show first."""
    prices = {"NGN": _plans("NGN")}
    first = "NGN"
    if payments_service.polar_is_ready():
        prices["USD"] = _plans("USD")
        if geo.region_for_ip(client_ip(request)) != "africa":
            first = "USD"
    return {"prices": prices, "first": first}


@router.post("/initialize")
def initialize(body: InitializeRequest, ctx: AuthContext = Depends(get_auth_context)):
    """Start a checkout in the currency the person chose. Returns the URL to redirect to."""
    if body.plan_code not in payments_service.ON_SALE:
        raise HTTPException(status_code=400, detail="That pass isn't on sale.")
    admin = admin_client()

    if body.currency == "NGN":
        result = payments_service.initialize_checkout(
            admin, ctx.user.id, ctx.user.email, body.plan_code,
            callback_url=f"{APP_URL}/payment/callback",
        )
    elif payments_service.polar_is_ready():
        result = payments_service.initialize_polar_checkout(
            admin, ctx.user.id, ctx.user.email, body.plan_code,
            success_url=f"{APP_URL}/payment/callback?reference=polar-{{CHECKOUT_ID}}",
        )
    else:
        raise HTTPException(status_code=400, detail="We can't take dollars yet. Please choose naira.")

    if not result.get("success"):
        raise HTTPException(status_code=502, detail=result.get("error", "Could not start payment"))
    return result


def _confirm(admin, reference, expected_user_id=None):
    """Checks a payment with whichever provider took it."""
    if reference.startswith("polar-"):
        return payments_service.confirm_polar_payment(admin, reference, expected_user_id)
    return payments_service.confirm_payment(admin, reference, expected_user_id)


@router.get("/verify")
def verify(reference: str, ctx: AuthContext = Depends(get_auth_context)):
    """
    Called when the user lands back on our site after paying.
    Re-checks the payment with the provider and activates the plan if it really succeeded.
    """
    if not reference:
        raise HTTPException(status_code=400, detail="Missing payment reference")

    try:
        result = _confirm(admin_client(), reference, expected_user_id=ctx.user.id)
    except payments_service.PaymentCheckUnavailable:
        raise HTTPException(
            status_code=503,
            detail="We couldn't check your payment just now. If you paid, your plan will start automatically. "
                   "Wait a minute, then refresh this page. You don't need to pay again.",
        )

    if not result.get("success"):
        raise HTTPException(status_code=400, detail=result.get("error", "Payment verification failed"))
    return result


@router.post("/webhook")
async def webhook(request: Request):
    """
    Paystack calls this endpoint server-to-server when a payment event happens.
    No login cookies here — security comes from the signature check.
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

    await run_in_threadpool(_activate_from_webhook, reference)
    return {"received": True}


@router.post("/polar-webhook")
async def polar_webhook(request: Request):
    """
    Polar.sh calls this endpoint when checkout/order events happen.
    Verified with the Standard Webhooks signature (POLAR_WEBHOOK_SECRET).
    """
    raw_body = await request.body()

    valid = payments_service.verify_polar_webhook_signature(
        raw_body,
        webhook_id=request.headers.get("webhook-id", ""),
        timestamp=request.headers.get("webhook-timestamp", ""),
        signature_header=request.headers.get("webhook-signature", ""),
    )
    if not valid:
        logger.warning("Rejected Polar webhook with invalid signature")
        raise HTTPException(status_code=400, detail="Invalid signature")

    try:
        event = json.loads(raw_body)
    except json.JSONDecodeError:
        raise HTTPException(status_code=400, detail="Invalid payload")

    event_type = event.get("type")
    data = event.get("data") or {}

    checkout_id = None
    if event_type == "checkout.updated" and data.get("status") == "succeeded":
        checkout_id = data.get("id")
    elif event_type == "order.paid":
        # Order objects reference their checkout session
        checkout_id = data.get("checkout_id")

    if not checkout_id:
        return {"received": True}

    await run_in_threadpool(_activate_from_webhook, f"polar-{checkout_id}")
    return {"received": True}


def _activate_from_webhook(reference):
    """
    A webhook only tells us to go and look: the payment is still checked with the provider.
    An error reply (503) asks the provider to send the message again later.
    """
    try:
        result = _confirm(admin_client(), reference)
    except payments_service.PaymentCheckUnavailable:
        raise HTTPException(status_code=503, detail="Try again later")
    if not result.get("success"):
        logger.error(f"Webhook for {reference} did not start a plan: {result.get('error')}")
