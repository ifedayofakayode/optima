import base64
import hashlib
import hmac
import json
import logging
import os
import time
import uuid
from datetime import datetime, timezone
from urllib.parse import quote

import requests
from dotenv import load_dotenv

load_dotenv()

logger = logging.getLogger(__name__)

# Every function here that takes `admin` needs the server-only Supabase client.
# Customers can read their own payments but can never write to them.

PAYSTACK_BASE_URL = "https://api.paystack.co"
PAYSTACK_TIMEOUT_SECONDS = 20

# Plans users can buy. Prices are in kobo (Paystack's smallest unit: 100 kobo = 1 Naira).
PLANS = {
    "weekly":    {"price_kobo": 150_000, "days": 7,  "jobs": 20,  "label": "7 days"},
    "monthly":   {"price_kobo": 450_000, "days": 30, "jobs": 50,  "label": "30 days"},
    "quarterly": {"price_kobo": 990_000, "days": 90, "jobs": 150, "label": "90 days"},
}


# Plans shown for sale. "quarterly" is off sale for launch, but anyone who already paid for it keeps it.
ON_SALE = ("weekly", "monthly")


def _secret_key():
    return os.getenv("PAYSTACK_SECRET_KEY")


def _headers():
    return {
        "Authorization": f"Bearer {_secret_key()}",
        "Content-Type": "application/json",
    }


class PaymentCheckUnavailable(Exception):
    """We couldn't check right now. The payment may be fine, so it should be tried again."""


def get_payment(admin, reference):
    """Look up a payment by its reference. Returns None if there is no such payment."""
    try:
        response = (
            admin.table("payments")
            .select("*")
            .eq("reference", reference)
            .limit(1)
            .execute()
        )
    except Exception as e:
        logger.error(f"Payment lookup failed: {type(e).__name__}: {e}")
        raise PaymentCheckUnavailable from e
    return response.data[0] if response.data else None


def _record_pending(admin, user_id, reference, plan_code, amount, currency):
    """Saves the checkout attempt. Returns False if it couldn't, so nobody is sent to pay for it."""
    try:
        admin.table("payments").insert({
            "user_id": str(user_id),
            "reference": reference,
            "plan_code": plan_code,
            "amount_kobo": amount,  # smallest unit: kobo for NGN, cents for USD
            "currency": currency,
            "status": "pending",
        }).execute()
        return True
    except Exception as e:
        logger.error(f"Recording pending payment failed: {type(e).__name__}: {e}")
        return False


def initialize_checkout(admin, user_id, user_email, plan_code, callback_url):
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
    if not _record_pending(admin, user_id, reference, plan_code, plan["price_kobo"], "NGN"):
        return {"success": False, "error": "We couldn't start your payment. You have not been charged. Please try again."}

    try:
        response = requests.post(
            f"{PAYSTACK_BASE_URL}/transaction/initialize",
            headers=_headers(),
            json={
                "email": user_email,
                "amount": plan["price_kobo"],
                "currency": "NGN",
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

    return {
        "success": True,
        "payment_url": payload["data"]["authorization_url"],
        "reference": reference,
    }


def verify_transaction(reference):
    """
    Ask Paystack directly about a transaction. Returns its data, or None if Paystack doesn't know it.
    Raises PaymentCheckUnavailable if Paystack can't answer right now.
    """
    if not _secret_key():
        logger.error("PAYSTACK_SECRET_KEY is not set")
        raise PaymentCheckUnavailable
    try:
        response = requests.get(
            f"{PAYSTACK_BASE_URL}/transaction/verify/{quote(reference, safe='')}",
            headers=_headers(),
            timeout=PAYSTACK_TIMEOUT_SECONDS,
        )
        payload = response.json()
    except Exception as e:
        logger.error(f"Paystack verify failed: {type(e).__name__}: {e}")
        raise PaymentCheckUnavailable from e

    if response.status_code in (400, 404):
        return None
    if response.status_code != 200 or not payload.get("status"):
        logger.error(f"Paystack verify returned {response.status_code}")
        raise PaymentCheckUnavailable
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


def _activate(admin, payment):
    """
    Marks the payment as used and extends the plan, in one database step.
    Safe to call many times: each payment only ever counts once.
    """
    plan = PLANS.get(payment["plan_code"])
    if not plan:
        logger.error(f"Payment {payment['reference']} has unknown plan '{payment['plan_code']}'")
        return {"success": False, "error": "We couldn't match this payment to a plan. Please contact support."}
    try:
        response = admin.rpc("activate_payment", {
            "p_reference": payment["reference"], "p_days": plan["days"],
        }).execute()
        row = response.data[0]
    except Exception as e:
        logger.error(f"Activating {payment['reference']} failed: {type(e).__name__}: {e}")
        raise PaymentCheckUnavailable from e

    if row["outcome"] not in ("activated", "already_active"):
        logger.error(f"Activating {payment['reference']} returned '{row['outcome']}'")
        return {"success": False, "error": "We couldn't find this payment. Please contact support."}
    return {
        "success": True,
        "already_active": row["outcome"] == "already_active",
        "expires_at": row["new_expiry"],
        "plan_code": payment["plan_code"],
        "reference": payment["reference"],
    }


def _find_payment(admin, reference, expected_user_id):
    """Returns (payment, None), or (None, error result). expected_user_id is the logged-in customer, if any."""
    payment = get_payment(admin, reference)
    if not payment:
        logger.warning(f"No payment record for reference {reference}")
        return None, {"success": False, "error": "We couldn't find this payment. If you were charged, please contact support."}
    if expected_user_id and str(payment.get("user_id")) != str(expected_user_id):
        logger.warning(f"Payment {reference} was opened from a different account")
        return None, {"success": False, "error": "This payment belongs to a different account."}
    return payment, None


def confirm_payment(admin, reference, expected_user_id=None):
    """
    The one way a Paystack payment becomes a plan. Used by the return page and the webhook.
    Our own record says who pays and how much; Paystack says whether it was paid.
    Raises PaymentCheckUnavailable if it should be tried again.
    """
    payment, error = _find_payment(admin, reference, expected_user_id)
    if error:
        return error

    if payment["status"] != "success":
        txn = verify_transaction(reference)
        if not txn:
            return {"success": False, "error": "We couldn't verify this payment with Paystack."}
        if txn.get("status") != "success":
            return {"success": False, "error": "This payment was not completed."}
        paid = (txn.get("amount"), txn.get("currency"))
        expected = (payment["amount_kobo"], payment["currency"])
        if paid != expected:
            logger.error(f"Amount mismatch for {reference}: got {paid}, expected {expected}")
            return {"success": False, "error": "Payment amount did not match the plan. Please contact support."}

    return _activate(admin, payment)


# ---------------------------------------------------------------------------
# Polar.sh — international payments (USD)
# ---------------------------------------------------------------------------

POLAR_API_BASE = "https://api.polar.sh/v1"
POLAR_TIMEOUT_SECONDS = 20
POLAR_WEBHOOK_TOLERANCE_SECONDS = 300

# Product IDs come from the Polar dashboard (Products → each product → ID).
# Prices in USD. days must match the Paystack plans so both grant the same access.
POLAR_PLANS = {
    "weekly":    {"product_id_env": "POLAR_PRODUCT_WEEKLY",    "days": 7,  "label": "7 days",  "price_usd": 5},
    "monthly":   {"product_id_env": "POLAR_PRODUCT_MONTHLY",   "days": 30, "label": "30 days", "price_usd": 12},
    "quarterly": {"product_id_env": "POLAR_PRODUCT_QUARTERLY", "days": 90, "label": "90 days", "price_usd": 24},
}


def _polar_token():
    return os.getenv("POLAR_ACCESS_TOKEN")


def polar_is_ready():
    """Dollar prices are only offered once every Polar setting is in place."""
    return bool(_polar_token() and all(os.getenv(POLAR_PLANS[code]["product_id_env"]) for code in ON_SALE))


def _polar_headers():
    return {
        "Authorization": f"Bearer {_polar_token()}",
        "Content-Type": "application/json",
    }


def _polar_product_id(plan_code):
    plan = POLAR_PLANS.get(plan_code)
    if not plan:
        return None, None
    return os.getenv(plan["product_id_env"]), plan


def initialize_polar_checkout(admin, user_id, user_email, plan_code, success_url):
    """
    Create a Polar checkout session for international users.
    Returns {"success": True, "payment_url": ..., "reference": "polar-<checkout_id>"}.
    """
    product_id, plan = _polar_product_id(plan_code)
    if not plan:
        return {"success": False, "error": "Unknown plan"}
    if not product_id:
        logger.error(f"Polar product ID for '{plan_code}' is not configured")
        return {"success": False, "error": "This plan is not available right now"}
    if not _polar_token():
        logger.error("POLAR_ACCESS_TOKEN is not set")
        return {"success": False, "error": "International payments are not configured yet"}

    try:
        response = requests.post(
            f"{POLAR_API_BASE}/checkouts/",
            headers=_polar_headers(),
            json={
                "products": [product_id],
                "success_url": success_url,
                "customer_email": user_email,
                "metadata": {"plan_code": plan_code, "user_id": str(user_id), "app": "optima"},
            },
            timeout=POLAR_TIMEOUT_SECONDS,
        )
        payload = response.json()
    except Exception as e:
        logger.error(f"Polar checkout failed: {type(e).__name__}: {e}")
        return {"success": False, "error": "Could not reach Polar. Please try again."}

    if response.status_code not in (200, 201) or not payload.get("url"):
        message = payload.get("detail") or payload.get("error") or "Polar rejected the checkout"
        logger.error(f"Polar checkout error: {message}")
        return {"success": False, "error": "Could not start payment"}

    checkout_id = payload.get("id")
    if not checkout_id:
        return {"success": False, "error": "Polar returned an unexpected response"}

    reference = f"polar-{checkout_id}"
    if not _record_pending(admin, user_id, reference, plan_code, int(plan["price_usd"] * 100), "USD"):
        return {"success": False, "error": "We couldn't start your payment. You have not been charged. Please try again."}

    return {"success": True, "payment_url": payload["url"], "reference": reference}


def get_polar_checkout(checkout_id):
    """
    Fetch a Polar checkout. Returns it, or None if Polar doesn't know it.
    Raises PaymentCheckUnavailable if Polar can't answer right now.
    """
    if not _polar_token():
        logger.error("POLAR_ACCESS_TOKEN is not set")
        raise PaymentCheckUnavailable
    try:
        response = requests.get(
            f"{POLAR_API_BASE}/checkouts/{quote(checkout_id, safe='')}",
            headers=_polar_headers(),
            timeout=POLAR_TIMEOUT_SECONDS,
        )
        payload = response.json()
    except Exception as e:
        logger.error(f"Polar checkout lookup failed: {type(e).__name__}: {e}")
        raise PaymentCheckUnavailable from e
    if response.status_code in (404, 422):
        return None
    if response.status_code != 200:
        logger.error(f"Polar checkout lookup returned {response.status_code}")
        raise PaymentCheckUnavailable
    return payload


def confirm_polar_payment(admin, reference, expected_user_id=None):
    """
    The one way a Polar payment becomes a plan. reference looks like "polar-<checkout_id>".
    The price isn't compared, because Polar may add tax or apply a discount code you created.
    Raises PaymentCheckUnavailable if it should be tried again.
    """
    payment, error = _find_payment(admin, reference, expected_user_id)
    if error:
        return error

    if payment["status"] != "success":
        checkout = get_polar_checkout(reference[len("polar-"):])
        if not checkout:
            return {"success": False, "error": "We couldn't verify this payment with Polar."}
        if checkout.get("status") != "succeeded":
            return {"success": False, "error": "This payment was not completed."}

    return _activate(admin, payment)


def verify_polar_webhook_signature(raw_body, webhook_id, timestamp, signature_header):
    """
    Polar uses the Standard Webhooks spec:
      webhook-id, webhook-timestamp, webhook-signature: "v1,<base64 sig>" (may repeat)
    Signed content: "{webhook_id}.{timestamp}.{raw body}"
    Key: the whsec_ secret with prefix removed, base64-decoded.
    Algorithm: HMAC-SHA256, base64-encoded.
    """
    secret = os.getenv("POLAR_WEBHOOK_SECRET")
    if not secret or not webhook_id or not timestamp or not signature_header:
        return False

    try:
        if abs(time.time() - int(timestamp)) > POLAR_WEBHOOK_TOLERANCE_SECONDS:
            return False
    except ValueError:
        return False

    key_material = secret[len("whsec_"):] if secret.startswith("whsec_") else secret
    try:
        key = base64.b64decode(key_material)
    except Exception:
        key = key_material.encode("utf-8")

    signed_content = f"{webhook_id}.{timestamp}.".encode("utf-8") + raw_body

    expected = base64.b64encode(
        hmac.new(key, signed_content, hashlib.sha256).digest()
    ).decode("utf-8")

    # Header can contain several space-separated "v1,<sig>" entries
    for part in signature_header.split(" "):
        if "," not in part:
            continue
        version, signature = part.split(",", 1)
        if version == "v1" and hmac.compare_digest(expected, signature):
            return True
    return False
