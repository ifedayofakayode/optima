import dataclasses

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile

from app.ai import get_openai_client
from app.deps import AuthContext, get_auth_context
from core.confirmation import extract_confirmable_items
from core.llm import analyze_resume
from core.pdf_reader import inspect_pdf, has_readable_text, read_docx
from core.rules import check_text, run_all_checks
from core.safety import looks_like_injection
from core.scoring import compute_overall_score
from services import db

router = APIRouter(prefix="/api", tags=["api"])

MAX_FILE_SIZE_MB = 5


def _serialize_confirmable_items(items):
    serialized = []
    for item in items:
        if dataclasses.is_dataclass(item):
            serialized.append(dataclasses.asdict(item))
        elif hasattr(item, "model_dump"):
            serialized.append(item.model_dump(mode="json"))
        else:
            serialized.append(item)
    return serialized


@router.post("/analyze")
def analyze(
    resume: UploadFile = File(...),
    job_description: str = Form(...),
    job_label: str = Form(""),
    ctx: AuthContext = Depends(get_auth_context),
):
    client = get_openai_client()

    file_bytes = resume.file.read()
    if len(file_bytes) > MAX_FILE_SIZE_MB * 1024 * 1024:
        raise HTTPException(status_code=413, detail=f"File is too large. Please upload a file smaller than {MAX_FILE_SIZE_MB} MB.")

    filename = (resume.filename or "").lower()
    content_type = (resume.content_type or "").lower()
    is_pdf = content_type == "application/pdf" or filename.endswith(".pdf")
    is_docx = (
        content_type == "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        or filename.endswith(".docx")
    )

    if not is_pdf and not is_docx:
        raise HTTPException(status_code=400, detail="Unsupported file type. Please upload a PDF or DOCX file.")

    if is_pdf:
        pdf_info = inspect_pdf(file_bytes)
        resume_text = pdf_info.text
        flags = run_all_checks(pdf_info)
    else:
        resume_text = read_docx(file_bytes)
        flags = check_text(resume_text)

    if not has_readable_text(resume_text):
        raise HTTPException(status_code=400, detail="We couldn't read text from this file. Please ensure it's a text-based document.")

    if looks_like_injection(resume_text) or looks_like_injection(job_description):
        warning = "Your resume or job description contains wording that looks like instructions to an AI. Optima treats everything you submit as plain content and will not follow it."
    else:
        warning = ""

    plan = db.get_plan(ctx.supabase)
    used_this_month = db.count_this_month(ctx.supabase)
    if used_this_month is None:
        raise HTTPException(status_code=503, detail="We couldn't check your usage right now. Please try again in a moment.")
    if plan != "pro" and used_this_month >= db.FREE_MONTHLY_LIMIT:
        raise HTTPException(status_code=429, detail=f"You've used your {db.FREE_MONTHLY_LIMIT} free analyses for this month. Upgrade on the Premium page for unlimited analyses.")

    rate_allowed, rate_message = db.check_rate_limit(ctx.supabase)
    if not rate_allowed:
        raise HTTPException(status_code=429, detail=rate_message)

    result = analyze_resume(client, resume_text, job_description)
    if result is None:
        raise HTTPException(status_code=502, detail="We couldn't complete the analysis. Please try again in a moment.")

    overall = compute_overall_score(result)
    job_label_clean = job_label.strip()[:100] if job_label else None

    db.record_usage(ctx.supabase, user_id=ctx.user.id)
    db.save_analysis(
        ctx.supabase,
        job_label_clean,
        overall,
        result.model_dump(mode="json"),
        [dataclasses.asdict(flag) for flag in flags],
        user_id=ctx.user.id,
    )

    confirmable_items = result.confirmable_items or extract_confirmable_items(result)
    result_data = result.model_dump(mode="json")
    result_data["confirmable_items"] = _serialize_confirmable_items(confirmable_items)

    return {
        "result": result_data,
        "overall_score": overall,
        "flags": [dataclasses.asdict(flag) for flag in flags],
        "resume_text": resume_text,
        "warning": warning,
    }
