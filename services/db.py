"""How many jobs each person may still do."""
import logging
from datetime import datetime, timedelta, timezone

from services.payments import PLANS
from services.store import StorageUnavailable

logger = logging.getLogger(__name__)

FREE_JOBS = 1               # once per account
JOBS_WITHOUT_PAYMENT = 50   # for people you upgrade by hand in Supabase
MAX_JOB_CHECKS_PER_DAY = {"free": 10, "pro": 60}  # stops one person running up your AI bill


def _parse_ts(value):
    """Parse a Supabase timestamptz string into a timezone-aware datetime."""
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None


def count_usage(sb, user_id, kind, since=None):
    try:
        query = sb.table("usage").select("id", count="exact").eq("user_id", str(user_id)).eq("kind", kind)
        if since:
            query = query.gte("created_at", since.isoformat())
        return query.execute().count or 0
    except Exception as e:
        logger.error(f"Usage check failed: {type(e).__name__}: {e}")
        raise StorageUnavailable from e


def record_usage(sb, user_id, kind):
    """Adds one use. Raises if it can't, so nothing is given away uncounted."""
    try:
        sb.table("usage").insert({"kind": kind, "user_id": str(user_id)}).execute()
    except Exception as e:
        logger.error(f"Recording usage failed: {type(e).__name__}: {e}")
        raise StorageUnavailable from e


def get_plan_status(sb):
    """Returns {'plan': 'free'|'pro', 'expires_at': iso-string|None} for the current user."""
    try:
        rows = sb.table("profiles").select("plan, plan_expires_at").limit(1).execute().data
    except Exception as e:
        logger.error(f"Plan check failed: {type(e).__name__}: {e}")
        raise StorageUnavailable from e
    if rows and rows[0].get("plan") == "pro":
        expires = _parse_ts(rows[0].get("plan_expires_at"))
        if expires and expires > datetime.now(timezone.utc):
            return {"plan": "pro", "expires_at": rows[0]["plan_expires_at"]}
    return {"plan": "free", "expires_at": None}


def get_allowance(sb, user_id):
    """
    What the person can still do. Each pass adds its jobs to the total, so buying
    another pass early never loses unused ones. Passes only work until they expire.
    """
    status = get_plan_status(sb)
    used = count_usage(sb, user_id, "resume_gen")
    total = FREE_JOBS
    if status["plan"] == "pro":
        try:
            rows = sb.table("payments").select("plan_code").eq("user_id", str(user_id)) \
                .eq("status", "success").execute().data or []
        except Exception as e:
            logger.error(f"Payment check failed: {type(e).__name__}: {e}")
            raise StorageUnavailable from e
        paid = sum(PLANS[row["plan_code"]]["jobs"] for row in rows if row["plan_code"] in PLANS)
        total += paid or JOBS_WITHOUT_PAYMENT
    return {**status, "jobs_left": max(0, total - used)}


def job_checks_left_today(sb, user_id, plan):
    since = datetime.now(timezone.utc) - timedelta(days=1)
    return MAX_JOB_CHECKS_PER_DAY[plan] - count_usage(sb, user_id, "analysis", since)
