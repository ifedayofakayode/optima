from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from app.ai import get_openai_client
from app.deps import AuthContext, get_auth_context
from core.rewriter import rewrite_bullet
from services import db

router = APIRouter(prefix="/api", tags=["rewrite"])


class RewriteRequest(BaseModel):
    bullet: str
    job_context: str = ""


@router.post("/rewrite")
def rewrite(body: RewriteRequest, ctx: AuthContext = Depends(get_auth_context)):
    bullet = body.bullet.strip()
    if len(bullet) < 15:
        raise HTTPException(status_code=400, detail="Please enter a longer bullet point.")

    plan = db.get_plan(ctx.supabase)
    used = 0
    if plan != "pro":
        used = db.count_this_month(ctx.supabase, kind="rewrite")
        if used is None:
            raise HTTPException(status_code=503, detail="We couldn't check your usage right now. Please try again in a moment.")
        if used >= db.FREE_REWRITES_PER_MONTH:
            raise HTTPException(status_code=429, detail="You've used your free rewrites for this month. Paid plans are coming soon.")

    result = rewrite_bullet(get_openai_client(), bullet, body.job_context.strip())
    if result is None:
        raise HTTPException(status_code=502, detail="We couldn't rewrite your bullet. Please try again in a moment.")

    db.record_usage(ctx.supabase, kind="rewrite", user_id=ctx.user.id)
    return {"result": result.model_dump(mode="json")}
