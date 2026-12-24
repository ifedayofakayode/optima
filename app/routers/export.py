from fastapi import APIRouter, Depends, Form, HTTPException, Response

from app.deps import AuthContext, get_auth_context
from core.exporter import (
    UnfinishedDocument, build_cover_letter_docx, build_docx, build_pdf, content_disposition,
)
from core.schemas import CoverLetter, ResumeData

router = APIRouter(prefix="/api", tags=["export"])

DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


def _resume_response(data: ResumeData, format: str) -> Response:
    if format not in {"docx", "pdf"}:
        raise HTTPException(status_code=400, detail="Format must be docx or pdf")

    try:
        content = build_pdf(data) if format == "pdf" else build_docx(data)
    except UnfinishedDocument as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    media_type = "application/pdf" if format == "pdf" else DOCX_MIME

    return Response(
        content=content,
        media_type=media_type,
        headers={"Content-Disposition": content_disposition(data.full_name, "Resume", format)},
    )


def _cover_letter_response(data: CoverLetter) -> Response:
    try:
        content = build_cover_letter_docx(data)
    except UnfinishedDocument as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    return Response(
        content=content,
        media_type=DOCX_MIME,
        headers={"Content-Disposition": content_disposition(data.company_name, "Cover_Letter", "docx")},
    )


@router.post("/export/resume")
def export_resume(data: ResumeData, format: str = "docx", ctx: AuthContext = Depends(get_auth_context)):
    return _resume_response(data, format)


@router.post("/export/resume/form")
def export_resume_form(format: str = "docx", data: str = Form(...), ctx: AuthContext = Depends(get_auth_context)):
    try:
        resume_data = ResumeData.model_validate_json(data)
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid resume data")
    return _resume_response(resume_data, format)


@router.post("/export/cover-letter")
def export_cover_letter(data: CoverLetter, ctx: AuthContext = Depends(get_auth_context)):
    return _cover_letter_response(data)


@router.post("/export/cover-letter/form")
def export_cover_letter_form(data: str = Form(...), ctx: AuthContext = Depends(get_auth_context)):
    try:
        cover_letter = CoverLetter.model_validate_json(data)
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid cover letter data")
    return _cover_letter_response(cover_letter)
