"""The main path: upload a CV, paste a job, answer a few questions, get a CV."""
import logging
import time
from collections import defaultdict, deque
from concurrent.futures import ThreadPoolExecutor
from typing import List, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, File, HTTPException, Request, Response, UploadFile
from pydantic import BaseModel, Field

from app.ai import get_openai_client
from app.config import SUPPORT_EMAIL
from app.deps import AuthContext, admin_client, clear_auth_cookies, client_ip, get_auth_context
from core.changes import what_changed
from core.exporter import (
    UnfinishedDocument, build_cover_letter_docx, build_cover_letter_pdf, build_docx, build_pdf, content_disposition,
)
from core.llm import check_job, generate_cover_letter, generate_resume, parse_resume
from core.pdf_reader import has_readable_text, read_docx, read_pdf
from core.schemas import ConfirmableItem, CoverLetter, JobCheck, ParsedResume, ResumeData
from services import db, store

router = APIRouter(prefix="/api", tags=["cvs"])
logger = logging.getLogger(__name__)

MAX_FILE_BYTES = 5 * 1024 * 1024
MAX_CV_CHARS = 30_000
MAX_JOB_CHARS = 12_000
MIN_JOB_CHARS = 150
DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"

BUSY = "Something went wrong on our side. Your work is saved. Please try again."


# ---------- Reading a file (no account needed, no AI used) ----------

_recent_reads = defaultdict(deque)


def _limit_reads(ip, per_minute=10):
    """Reading files is open to everyone, so one visitor can't be allowed to flood it."""
    now = time.monotonic()
    if len(_recent_reads) > 5000:
        _recent_reads.clear()
    reads = _recent_reads[ip]
    while reads and now - reads[0] > 60:
        reads.popleft()
    if len(reads) >= per_minute:
        raise HTTPException(status_code=429, detail="That's a lot of files. Please wait a minute and try again.")
    reads.append(now)


@router.post("/read-cv")
def read_cv(request: Request, file: UploadFile = File(...)):
    """Turns a PDF or Word file into text. Nothing is saved."""
    _limit_reads(client_ip(request))
    content = file.file.read(MAX_FILE_BYTES + 1)
    if len(content) > MAX_FILE_BYTES:
        raise HTTPException(status_code=413, detail="That file is bigger than 5 MB. Please choose a smaller one.")

    # Go by what the file really is, because phones often send the wrong name or type.
    if content[:1024].lstrip().startswith(b"%PDF"):
        text = read_pdf(content)
    elif content.startswith(b"PK"):
        text = read_docx(content)
    else:
        raise HTTPException(status_code=400, detail="Please choose a PDF or a Word (.docx) file.")

    if not has_readable_text(text):
        raise HTTPException(
            status_code=400,
            detail="We couldn't read any words in that file. It may be a photo or a scan. "
                   "Try the Word version, or paste your CV as text.",
        )
    return {"text": text[:MAX_CV_CHARS], "file_name": file.filename or "My CV"}


# ---------- The person ----------

def _cv_summary(cv):
    return {"file_name": cv["file_name"] or "My CV", "updated_at": cv["updated_at"]} if cv else None


@router.get("/me")
def me(ctx: AuthContext = Depends(get_auth_context)):
    allowance = db.get_allowance(ctx.supabase, ctx.user.id)
    return {
        "email": ctx.user.email,
        "plan": allowance["plan"],
        "expires_at": allowance["expires_at"],
        "jobs_left": allowance["jobs_left"],
        "cv": _cv_summary(store.get_cv(ctx.supabase, ctx.user.id)),
    }


@router.get("/settings")
def settings():
    return {"support_email": SUPPORT_EMAIL}


@router.delete("/data")
def delete_data(ctx: AuthContext = Depends(get_auth_context)):
    store.delete_everything(ctx.supabase, ctx.user.id)
    return {"ok": True}


@router.delete("/account")
def delete_account(response: Response, ctx: AuthContext = Depends(get_auth_context)):
    """Deletes the account. The database then deletes everything that belonged to it."""
    try:
        admin_client().auth.admin.delete_user(str(ctx.user.id))
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Deleting an account failed: {type(e).__name__}: {e}")
        raise HTTPException(status_code=503, detail="We couldn't delete your account just now. Please try again.")
    clear_auth_cookies(response)
    return {"ok": True}


# ---------- The saved CV ----------

class CvIn(BaseModel):
    text: str
    file_name: str = ""


@router.put("/cv")
def save_cv(body: CvIn, ctx: AuthContext = Depends(get_auth_context)):
    text = body.text.strip()[:MAX_CV_CHARS]
    if not has_readable_text(text):
        raise HTTPException(status_code=400, detail="That CV looks too short. Please add your work and education.")
    store.save_cv(ctx.supabase, ctx.user.id, body.file_name.strip(), text)
    return {"ok": True}


@router.delete("/cv")
def delete_cv(ctx: AuthContext = Depends(get_auth_context)):
    store.delete_cv(ctx.supabase, ctx.user.id)
    return {"ok": True}


# ---------- Jobs ----------

class JobIn(BaseModel):
    job_text: str


class AnswerIn(BaseModel):
    answer: Literal["yes", "little", "no"]
    detail: str = Field(default="", max_length=600)


class AnswersIn(BaseModel):
    answers: List[AnswerIn] = Field(default=[], max_length=10)


class JobEdit(BaseModel):
    resume: ResumeData | None = None
    letter_text: str | None = Field(default=None, max_length=10_000)


def _find_job(ctx, job_id):
    job = store.get_job(ctx.supabase, ctx.user.id, job_id)
    if not job:
        raise HTTPException(status_code=404, detail="We couldn't find that CV. It may have been deleted.")
    return job


def _require_job_left(ctx):
    allowance = db.get_allowance(ctx.supabase, ctx.user.id)
    if allowance["jobs_left"] > 0:
        return allowance
    if allowance["plan"] == "pro":
        detail = "You've used all the jobs in your pass. Get another pass to carry on."
    else:
        detail = "You've used your free job. Get a pass to make a CV for this one."
    raise HTTPException(status_code=402, detail=detail)


def _public_job(job):
    """What the page needs. The advert itself stays on the server."""
    check = job.get("job_check") or {}
    return {
        "id": job["id"], "status": job["status"], "job_title": job["job_title"], "company": job["company"],
        "created_at": job["created_at"],
        "matched": check.get("matched", 0), "wanted": check.get("wanted", 0),
        "place_warning": check.get("place_warning"),
        "questions": [q["question"] for q in check.get("questions", [])],
        "resume": job.get("resume"), "changes": job.get("changes") or [],
        "letter_text": (job.get("letter") or {}).get("full_text"),
    }


@router.get("/jobs")
def list_jobs(ctx: AuthContext = Depends(get_auth_context)):
    return {"jobs": store.list_jobs(ctx.supabase, ctx.user.id)}


@router.get("/jobs/{job_id}")
def get_job(job_id: UUID, ctx: AuthContext = Depends(get_auth_context)):
    return _public_job(_find_job(ctx, job_id))


@router.post("/jobs")
def create_job(body: JobIn, ctx: AuthContext = Depends(get_auth_context)):
    """Reads the advert and works out what to ask. Doesn't use up a job."""
    job_text = body.job_text.strip()
    if job_text.lower().startswith(("http://", "https://", "www.")) and len(job_text.split()) < 5:
        raise HTTPException(status_code=400, detail="We can't open links yet. Open the advert, copy all the words, and paste them here.")
    if len(job_text) < MIN_JOB_CHARS:
        raise HTTPException(status_code=400, detail="That looks too short. Please paste the whole job advert.")
    job_text = job_text[:MAX_JOB_CHARS]

    cv = store.get_cv(ctx.supabase, ctx.user.id)
    if not cv:
        raise HTTPException(status_code=409, detail="Please add your CV first.")
    allowance = _require_job_left(ctx)
    if db.job_checks_left_today(ctx.supabase, ctx.user.id, allowance["plan"]) <= 0:
        raise HTTPException(status_code=429, detail="You've started a lot of jobs today. Please come back tomorrow.")
    db.record_usage(ctx.supabase, ctx.user.id, "analysis")

    # Read the CV and the advert at the same time, so the person waits half as long.
    ai = get_openai_client()
    with ThreadPoolExecutor(max_workers=2) as pool:
        parsing = None if cv["parsed"] else pool.submit(parse_resume, ai, cv["raw_text"])
        checking = pool.submit(check_job, ai, cv["raw_text"], job_text)
        check = checking.result()
        parsed = ParsedResume.model_validate(cv["parsed"]) if cv["parsed"] else parsing.result()

    if parsed is None or check is None:
        raise HTTPException(status_code=502, detail=BUSY)
    if not cv["parsed"]:
        if not (parsed.jobs or parsed.education or parsed.skills):
            raise HTTPException(status_code=422, detail="We couldn't find any work, education or skills in your CV. Please try another file.")
        store.update_parsed_cv(ctx.supabase, ctx.user.id, parsed.model_dump(mode="json"))

    job = store.create_job(ctx.supabase, ctx.user.id, {
        "job_text": job_text, "job_title": check.job_title[:150], "company": check.company[:150],
        "job_check": {
            "matched": sum(r.found for r in check.requirements), "wanted": len(check.requirements),
            "place_warning": {"places": check.place.places, "quote": check.place.quote} if check.place.limited else None,
            "questions": [q.model_dump() for q in check.questions],
        },
    })
    return _public_job(job)


def _confirmed_items(job, answers):
    """Pairs each question with its answer. Anything unanswered counts as No."""
    items = []
    for i, question in enumerate((job.get("job_check") or {}).get("questions", [])):
        given = answers[i] if i < len(answers) else {"answer": "no", "detail": ""}
        confirmed = given["answer"] in ("yes", "little")
        items.append(ConfirmableItem(
            name=question["name"], jd_source=question["question"], category=question["category"],
            importance=question["importance"], suggestion="",
            response={"yes": "yes", "little": "partially", "no": "no"}[given["answer"]],
            evidence=given["detail"].strip() if confirmed else "", is_confirmed=confirmed,
        ))
    return items


@router.post("/jobs/{job_id}/write")
def write_cv(job_id: UUID, body: AnswersIn, ctx: AuthContext = Depends(get_auth_context)):
    """Writes the CV. This is the step that uses up one job."""
    job = _find_job(ctx, job_id)
    if job["status"] == "ready":
        return _public_job(job)
    cv = store.get_cv(ctx.supabase, ctx.user.id)
    if not cv or not cv["parsed"]:
        raise HTTPException(status_code=409, detail="Your saved CV was deleted. Please add it again.")
    _require_job_left(ctx)

    answers = [a.model_dump() for a in body.answers]
    if not store.start_writing(ctx.supabase, ctx.user.id, job_id, answers):
        return _public_job(_find_job(ctx, job_id))  # already being written; the page will wait for it

    try:
        parsed = ParsedResume.model_validate(cv["parsed"])
        items = _confirmed_items(job, answers)
        resume = generate_resume(get_openai_client(), parsed, job["job_text"], items)
        if resume is None:
            raise HTTPException(status_code=502, detail=BUSY)
        db.record_usage(ctx.supabase, ctx.user.id, "resume_gen")
        job = store.update_job(ctx.supabase, ctx.user.id, job_id, {
            "status": "ready", "resume": resume.model_dump(mode="json"),
            "changes": what_changed(cv["raw_text"], parsed, resume, items),
        })
    except Exception:
        try:
            store.update_job(ctx.supabase, ctx.user.id, job_id, {"status": "questions"})
        except store.StorageUnavailable:
            pass  # it can be tried again after WRITING_TIMEOUT
        raise
    return _public_job(job)


CONTACT_FIELDS = ("full_name", "email", "phone", "location", "linkedin")


@router.patch("/jobs/{job_id}")
def edit_job(job_id: UUID, body: JobEdit, ctx: AuthContext = Depends(get_auth_context)):
    """Saves what the person typed on their CV or cover letter."""
    job = _find_job(ctx, job_id)
    changes = {}
    if body.resume is not None and job["resume"]:
        resume = body.resume.model_dump(mode="json")
        changes["resume"] = resume
        contact = {f: resume[f] for f in CONTACT_FIELDS if resume[f] != job["resume"].get(f, "")}
        if contact:  # so a corrected phone number is right on the next CV too
            cv = store.get_cv(ctx.supabase, ctx.user.id)
            if cv and cv["parsed"]:
                store.update_parsed_cv(ctx.supabase, ctx.user.id, {**cv["parsed"], **contact})
    if body.letter_text is not None and job["letter"]:
        changes["letter"] = {**job["letter"], "full_text": body.letter_text}
    if changes:
        store.update_job(ctx.supabase, ctx.user.id, job_id, changes)
    return {"ok": True}


@router.delete("/jobs/{job_id}")
def delete_job(job_id: UUID, ctx: AuthContext = Depends(get_auth_context)):
    store.delete_job(ctx.supabase, ctx.user.id, job_id)
    return {"ok": True}


@router.post("/jobs/{job_id}/letter")
def write_letter(job_id: UUID, ctx: AuthContext = Depends(get_auth_context)):
    """Writes the cover letter. It comes with the job, once."""
    job = _find_job(ctx, job_id)
    if job["letter"]:
        return _public_job(job)
    if job["status"] != "ready":
        raise HTTPException(status_code=409, detail="Please finish your CV first.")
    # Letters come free with a job, so nobody should ever need many more letters than jobs.
    if db.count_usage(ctx.supabase, ctx.user.id, "cover_letter_gen") >= \
            db.count_usage(ctx.supabase, ctx.user.id, "resume_gen") + 5:
        raise HTTPException(status_code=429, detail="You've made a lot of cover letters. Please make another CV first.")

    # The finished CV is the source, including anything the person corrected by hand.
    source = ParsedResume.model_validate(job["resume"])
    letter = generate_cover_letter(get_openai_client(), source, job["job_text"], _confirmed_items(job, job["answers"]))
    if letter is None:
        raise HTTPException(status_code=502, detail="We couldn't write a good letter this time. Please try again.")
    db.record_usage(ctx.supabase, ctx.user.id, "cover_letter_gen")
    return _public_job(store.update_job(ctx.supabase, ctx.user.id, job_id, {"letter": letter.model_dump(mode="json")}))


@router.get("/jobs/{job_id}/download/{document}.{extension}")
def download(job_id: UUID, document: Literal["cv", "letter"], extension: Literal["pdf", "docx"],
             ctx: AuthContext = Depends(get_auth_context)):
    job = _find_job(ctx, job_id)
    saved = job["resume"] if document == "cv" else job["letter"]
    if not saved:
        raise HTTPException(status_code=404, detail="That isn't ready yet.")
    name = (job["resume"] or {}).get("full_name", "")
    try:
        if document == "cv":
            data = ResumeData.model_validate(saved)
            content = build_pdf(data) if extension == "pdf" else build_docx(data)
            ending = "CV"
        else:
            data = CoverLetter.model_validate(saved)
            content = build_cover_letter_pdf(data) if extension == "pdf" else build_cover_letter_docx(data)
            ending = "Cover_Letter"
    except UnfinishedDocument as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    return Response(
        content=content,
        media_type="application/pdf" if extension == "pdf" else DOCX_MIME,
        headers={
            "Content-Disposition": content_disposition(f"{name} {job['company']}", ending, extension),
            "Cache-Control": "no-store",
        },
    )
