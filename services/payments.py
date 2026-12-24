import hashlib
import hmac
import json
import logging
import os
import uuid
from datetime import datetime, timedelta, timezone

import requests
from dotenv import load_dotenv

load_dotenv()

logger = logging.getLogger(__name__)

PAYSTACK_BASE_URL = "https://api.paystack.co"
PAYSTACK_TIMEOUT_SECONDS = 20

# Plans users can buy. Prices are in kobo (Paystack's smallest unit: 100 kobo = 1 Naira).
PLANS = {
    "weekly":    {"price_kobo": 150_000, "days": 7,  "label": "7 Days"},
    "monthly":   {"price_kobo": 450_000, "days": 30, "label": "30 Days"},
    "quarterly": {"price_kobo": 990_000, "days": 90, "label": "90 Days"},
}


def _secret_key():
    return os.getenv("PAYSTACK_SECRET_KEY")


def _headers():
    return {
        "Authorization": f"Bearer {_secret_key()}",
        "Content-Type": "application/json",
    }


def _parse_ts(value):
    """Parse a Supabase timestamptz string into a timezone-aware datetime."""
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None


def get_payment(sb, reference):
    """Look up a payment row by its Paystack reference."""
    try:
        response = (
            sb.table("payments")
            .select("*")
            .eq("reference", reference)
            .limit(1)
            .execute()
        )
        return response.data[0] if response.data else None
    except Exception as e:
        logger.error(f"Payment lookup failed: {type(e).__name__}: {e}")
        return None


def initialize_checkout(sb, user_id, user_email, plan_code, callback_url):
    """
    Create a Paystack checkout session for a plan.
    Returns {"success": True, "payment_url": ..., "reference": ...} on success.
    """
    plan = PLANS.get(plan_code)
    if not plan:
        return {"success": False, "error": "Unknown plan"}
    if not _secret_key():
        logger.error("PAYSTACK_SECRET_KEY is not set")
        return {"success": False, "error": "Payments are not configured yet"}

    reference = f"optima-{str(user_id)[:8]}-{uuid.uuid4().hex[:12]}"

    try:
        response = requests.post(
            f"{PAYSTACK_BASE_URL}/transaction/initialize",
            headers=_headers(),
            json={
                "email": user_email,
                "amount": plan["price_kobo"],
                "reference": reference,
                "callback_url": callback_url,
                "metadata": {"plan_code": plan_code, "user_id": str(user_id)},
            },
            timeout=PAYSTACK_TIMEOUT_SECONDS,
        )
        payload = response.json()
    except Exception as e:
        logger.error(f"Paystack initialize failed: {type(e).__name__}: {e}")
        return {"success": False, "error": "Could not reach Paystack. Please try again."}

    if response.status_code != 200 or not payload.get("status"):
        message = payload.get("message", "Paystack rejected the payment request")
        logger.error(f"Paystack initialize error: {message}")
        return {"success": False, "error": message}

    # Record the attempt so we can match the webhook/verify call later.
    try:
        sb.table("payments").insert({
            "user_id": str(user_id),
            "reference": reference,
            "plan_code": plan_code,
            "amount_kobo": plan["price_kobo"],
            "status": "pending",
        }).execute()
    except Exception as e:
        # The checkout URL is still valid; log and continue.
        logger.error(f"Recording pending payment failed: {type(e).__name__}: {e}")

    return {
        "success": True,
        "payment_url": payload["data"]["authorization_url"],
        "reference": reference,
    }


def verify_transaction(reference):
    """Ask Paystack directly whether a transaction succeeded. Returns the transaction data or None."""
    if not _secret_key():
        return None
    try:
        response = requests.get(
            f"{PAYSTACK_BASE_URL}/transaction/verify/{reference}",
            headers=_headers(),
            timeout=PAYSTACK_TIMEOUT_SECONDS,
        )
        payload = response.json()
    except Exception as e:
        logger.error(f"Paystack verify failed: {type(e).__name__}: {e}")
        return None

    if response.status_code != 200 or not payload.get("status"):
        return None
    return payload.get("data")


def _webhook_signing_secret():
    return os.getenv("PAYSTACK_WEBHOOK_SECRET")


def verify_webhook_signature(raw_body, signature):
    """
    Legacy check: Paystack signs webhooks with HMAC-SHA512 of the raw request
    body using your secret key (x-paystack-signature header). Still sent while
    your account has a secret key, but deprecated — prefer verify_signing_secret_signature.
    """
    secret = _secret_key()
    if not secret or not signature:
        return False
    expected = hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha512).hexdigest()
    return hmac.compare_digest(expected, signature)


def verify_signing_secret_signature(raw_body, header_value):
    """
    New-style check for the `Paystack-Signature` header:
        Paystack-Signature: t=<unix seconds>,v1=<key id>:<hex signature>

    The signature is HMAC-SHA512 of "t" + "." + raw body, keyed by your webhook
    signing secret (whsec_...). Events can carry several v1 values — one match is enough.
    """
    secret = _webhook_signing_secret()
    if not secret or not header_value:
        return False

    timestamp = None
    signatures = []
    for chunk in header_value.split(","):
        if "=" not in chunk:
            continue
        key, value = chunk.split("=", 1)
        key, value = key.strip(), value.strip()
        if key == "t":
            timestamp = value
        elif key == "v1":
            # v1 looks like "whk_xxx:abcdef..." — signature is after the first colon
            if ":" in value:
                signatures.append(value.split(":", 1)[1])

    if not timestamp or not signatures:
        return False

    # Reject events signed more than 5 minutes from now (replay protection)
    try:
        if abs(datetime.now(timezone.utc).timestamp() - int(timestamp)) > 300:
            return False
    except ValueError:
        return False

    expected_input = timestamp.encode("utf-8") + b"." + raw_body
    for candidate in signatures:
        expected = hmac.new(secret.encode("utf-8"), expected_input, hashlib.sha512).hexdigest()
        if hmac.compare_digest(expected, candidate):
            return True
    return False


def activate_plan(sb, user_id, plan_code, reference):
    """
    Upgrade the user's profile to 'pro' for the plan's duration.
    Safe to call twice: if the payment is already marked success, it's a no-op.
    If the user already has time left, the new plan extends from the current expiry.
    """
    plan = PLANS.get(plan_code)
    if not plan:
        return {"success": False, "error": "Unknown plan"}

    payment = get_payment(sb, reference)
    if payment and payment.get("status") == "success":
        return {"success": True, "already_active": True}

    # profiles tables key the user differently across setups ("id" or "user_id").
    # Read the current expiry from whichever column finds a row.
    current_expiry = None
    matched_column = None
    for column in ("id", "user_id"):
        try:
            profile = (
                sb.table("profiles")
                .select("plan_expires_at")
                .eq(column, str(user_id))
                .limit(1)
                .execute()
            )
            if profile.data:
                matched_column = column
                current_expiry = _parse_ts(profile.data[0].get("plan_expires_at"))
                break
        except Exception:
            continue

    if matched_column is None:
        logger.error(f"Could not find a profile row for user {user_id}")
        return {"success": False, "error": "Could not find your account profile."}

    now = datetime.now(timezone.utc)
    base = current_expiry if (current_expiry and current_expiry > now) else now
    new_expiry = base + timedelta(days=plan["days"])

    # Update, then re-read to confirm it actually changed — Supabase returns
    # success even when RLS silently blocks an UPDATE from touching any rows.
    profile_updated = False
    for column in dict.fromkeys([matched_column, "id", "user_id"]):
        try:
            sb.table("profiles").update({
                "plan": "pro",
                "plan_expires_at": new_expiry.isoformat(),
            }).eq(column, str(user_id)).execute()

            check = (
                sb.table("profiles")
                .select("plan")
                .eq(column, str(user_id))
                .limit(1)
                .execute()
            )
            if check.data and check.data[0].get("plan") == "pro":
                profile_updated = True
                break
        except Exception as e:
            logger.error(f"Profile update via '{column}' failed: {type(e).__name__}: {e}")

    if not profile_updated:
        logger.error(f"Profile update did not stick for user {user_id} — check profiles RLS UPDATE policy")
        return {"success": False, "error": "Payment received, but we couldn't activate your plan. Please contact support."}

    try:
        sb.table("payments").update({"status": "success"}).eq("reference", reference).execute()
    except Exception as e:
        logger.error(f"Marking payment success failed: {type(e).__name__}: {e}")

    return {"success": True, "expires_at": new_expiry.isoformat()}


def confirm_payment(sb, reference, expected_user_id=None):
    """
    Full check used by the browser callback: verify with Paystack, check the
    amount and plan match, then activate. Returns a result dict.
    """
    txn = verify_transaction(reference)
    if not txn:
        return {"success": False, "error": "We couldn't verify this payment with Paystack."}
    if txn.get("status") != "success":
        return {"success": False, "error": "This payment was not completed."}

    metadata = txn.get("metadata") or {}
    payment = get_payment(sb, reference)

    plan_code = (payment or {}).get("plan_code") or metadata.get("plan_code")
    plan = PLANS.get(plan_code)
    if not plan:
        return {"success": False, "error": "We couldn't match this payment to a plan."}

    if txn.get("amount") != plan["price_kobo"]:
        logger.error(f"Amount mismatch for {reference}: got {txn.get('amount')}, expected {plan['price_kobo']}")
        return {"success": False, "error": "Payment amount did not match the plan."}

    meta_user = metadata.get("user_id")
    if expected_user_id and meta_user and meta_user != str(expected_user_id):
        return {"success": False, "error": "This payment belongs to a different account."}

    user_id = expected_user_id or meta_user or (payment or {}).get("user_id")
    if not user_id:
        return {"success": False, "error": "We couldn't determine which account this payment is for."}

    result = activate_plan(sb, user_id, plan_code, reference)
    if result.get("success"):
        result["plan_code"] = plan_code
        result["reference"] = reference
    return result
