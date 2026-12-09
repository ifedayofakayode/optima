from fastapi import APIRouter, Depends, HTTPException

from app.deps import AuthContext, get_auth_context
from services import db

router = APIRouter(prefix="/api", tags=["history"])


@router.get("/history")
def history(ctx: AuthContext = Depends(get_auth_context)):
    return {"analyses": db.list_analyses(ctx.supabase)}


@router.delete("/history")
def delete_history(ctx: AuthContext = Depends(get_auth_context)):
    if db.delete_my_history(ctx.supabase):
        return {"ok": True}
    raise HTTPException(status_code=500, detail="Something went wrong. Please try again.")
