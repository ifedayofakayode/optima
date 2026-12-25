"""Saves and loads each person's CV and jobs.

Every function uses the person's own Supabase session, so the database itself
stops anyone reading or changing someone else's data.
"""
import logging
from datetime import datetime, timedelta, timezone

logger = logging.getLogger(__name__)

# If the server restarts while writing a CV, the job can be tried again after this long.
WRITING_TIMEOUT = timedelta(minutes=6)

LIST_FIELDS = "id, status, job_title, company, created_at"


class StorageUnavailable(Exception):
    """The database couldn't be reached or refused the request."""


def _run(query, action):
    try:
        return query.execute().data or []
    except Exception as e:
        logger.error(f"Could not {action}: {type(e).__name__}: {e}")
        raise StorageUnavailable from e


def _now():
    return datetime.now(timezone.utc)


# ---------- The saved CV ----------

def get_cv(sb, user_id):
    rows = _run(sb.table("cvs").select("*").eq("user_id", str(user_id)).limit(1), "load the CV")
    return rows[0] if rows else None


def save_cv(sb, user_id, file_name, raw_text):
    """Saves a CV, replacing the previous one."""
    _run(sb.table("cvs").upsert({
        "user_id": str(user_id), "file_name": file_name[:200], "raw_text": raw_text,
        "parsed": None, "updated_at": _now().isoformat(),
    }), "save the CV")


def update_parsed_cv(sb, user_id, parsed):
    _run(sb.table("cvs").update({"parsed": parsed}).eq("user_id", str(user_id)), "update the CV")


def delete_cv(sb, user_id):
    _run(sb.table("cvs").delete().eq("user_id", str(user_id)), "delete the CV")


# ---------- Jobs ----------

def list_jobs(sb, user_id):
    return _run(
        sb.table("applications").select(LIST_FIELDS).eq("user_id", str(user_id))
        .order("created_at", desc=True).limit(200), "list jobs")


def get_job(sb, user_id, job_id):
    rows = _run(
        sb.table("applications").select("*").eq("user_id", str(user_id)).eq("id", str(job_id)).limit(1),
        "load the job")
    return rows[0] if rows else None


def create_job(sb, user_id, values):
    rows = _run(sb.table("applications").insert({**values, "user_id": str(user_id)}), "save the job")
    if not rows:
        raise StorageUnavailable
    return rows[0]


def update_job(sb, user_id, job_id, values):
    rows = _run(
        sb.table("applications").update({**values, "updated_at": _now().isoformat()})
        .eq("user_id", str(user_id)).eq("id", str(job_id)), "update the job")
    if not rows:
        raise StorageUnavailable
    return rows[0]


def start_writing(sb, user_id, job_id, answers):
    """Marks the job as being written. Returns False if it already is, so two taps can't use two jobs."""
    values = {"status": "writing", "answers": answers, "updated_at": _now().isoformat()}
    rows = _run(
        sb.table("applications").update(values)
        .eq("user_id", str(user_id)).eq("id", str(job_id)).eq("status", "questions"), "start writing")
    if rows:
        return True
    rows = _run(  # a job left behind by a restart
        sb.table("applications").update(values)
        .eq("user_id", str(user_id)).eq("id", str(job_id)).eq("status", "writing")
        .lt("updated_at", (_now() - WRITING_TIMEOUT).isoformat()), "start writing")
    return bool(rows)


def delete_job(sb, user_id, job_id):
    _run(sb.table("applications").delete().eq("user_id", str(user_id)).eq("id", str(job_id)), "delete the job")


def delete_everything(sb, user_id):
    """Deletes the saved CV, every job, and results saved by the earlier version of Optima."""
    for table in ("applications", "cvs", "analyses"):
        _run(sb.table(table).delete().eq("user_id", str(user_id)), f"delete {table}")
