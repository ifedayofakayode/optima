from typing import List

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from app.ai import get_openai_client
from app.deps import AuthContext, get_auth_context
from core.llm import generate_cover_letter, generate_resume, parse_resume
from core.schemas import ConfirmableItem, ParsedResume
from services import db

router = APIRouter(prefix="/api", tags=["generation"])


def _check_generation_allowance(ctx, kind, feature_name):
    """Free users get FREE_GENERATIONS_PER_MONTH of each feature per month; pro is unlimited."""
    plan = db.get_plan(ctx.supabase)
    if plan == "pro":
        return
    used = db.count_this_month(ctx.supabase, kind=kind)
    if used is None:
        raise HTTPException(status_code=503, detail="We couldn't check your usage right now. Please try again in a moment.")
    if used >= db.FREE_GENERATIONS_PER_MONTH:
        raise HTTPException(
            status_code=429,
            detail=f"You've used your free {feature_name} for this month. Upgrade on the Premium page for unlimited access.",
        )


class ConfirmableItemIn(BaseModel):
    name: str
    jd_source: str = ""
    category: str = "domain"
    importance: str = "medium"
    suggestion: str = ""
    response: str = "unanswered"
    evidence: str = ""
    is_confirmed: bool = False


class ParseResumeRequest(BaseModel):
    resume_text: str


class GenerateResumeRequest(BaseModel):
    parsed_resume: ParsedResume
    job_description: str
    confirmed_items: List[ConfirmableItemIn] = []


class CoverLetterRequest(BaseModel):
    parsed_resume: ParsedResume
    job_description: str
    confirmed_items: List[ConfirmableItemIn] = []
    tone: str = "professional"
    hiring_manager: str = ""
    why_company: str = ""


def _to_confirmable_item(item: ConfirmableItemIn) -> ConfirmableItem:
    return ConfirmableItem(
        name=item.name,
        jd_source=item.jd_source,
        category=item.category,
        importance=item.importance,
        suggestion=item.suggestion,
        response=item.response,
        evidence=item.evidence,
        is_confirmed=item.is_confirmed,
    )


@router.post("/parse-resume")
def parse_resume_endpoint(body: ParseResumeRequest, ctx: AuthContext = Depends(get_auth_context)):
    if not body.resume_text.strip():
        raise HTTPException(status_code=400, detail="Resume text is required")

    result = parse_resume(get_openai_client(), body.resume_text)
    if result is None:
        raise HTTPException(status_code=502, detail="We couldn't parse your resume. Please try again.")
    return {"parsed_resume": result.model_dump(mode="json")}


@router.post("/generate-resume")
def generate_resume_endpoint(body: GenerateResumeRequest, ctx: AuthContext = Depends(get_auth_context)):
    _check_generation_allowance(ctx, "resume_gen", "tailored resume")
    confirmed_items = [_to_confirmable_item(item) for item in body.confirmed_items]
    result = generate_resume(get_openai_client(), body.parsed_resume, body.job_description, confirmed_items)
    if result is None:
        raise HTTPException(status_code=502, detail="We couldn't generate your resume. Please try again.")
    db.record_usage(ctx.supabase, kind="resume_gen", user_id=ctx.user.id)
    return {"resume": result.model_dump(mode="json")}


@router.post("/generate-cover-letter")
def generate_cover_letter_endpoint(body: CoverLetterRequest, ctx: AuthContext = Depends(get_auth_context)):
    _check_generation_allowance(ctx, "cover_letter_gen", "cover letter")
    confirmed_items = [_to_confirmable_item(item) for item in body.confirmed_items]
    result = generate_cover_letter(
        get_openai_client(),
        body.parsed_resume,
        body.job_description,
        confirmed_items,
        body.tone,
        body.hiring_manager,
        body.why_company,
    )
    if result is None:
        raise HTTPException(status_code=502, detail="We couldn't generate your cover letter. Please try again.")
    db.record_usage(ctx.supabase, kind="cover_letter_gen", user_id=ctx.user.id)
    return {"cover_letter": result.model_dump(mode="json")}
