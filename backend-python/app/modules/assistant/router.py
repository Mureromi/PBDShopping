from __future__ import annotations

from fastapi import APIRouter, Depends
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.ratelimit import rate_limit_dep
from app.core.security import AuthenticatedUser, get_current_user
from app.modules.assistant.schemas import (
    AssistantSessionDetail,
    AssistantSessionSummary,
    AssistantStreamRequest,
)
from app.modules.assistant.service import (
    _get_or_create_session,
    delete_user_session,
    get_user_session_detail,
    list_user_sessions,
    stream_assistant_response,
)

router = APIRouter(prefix="/api/v1/assistant", tags=["assistant-v1"])


@router.post(
    "/stream",
    dependencies=[Depends(rate_limit_dep("assistant", "rate_limit_assistant"))],
)
async def stream_assistant(
    req: AssistantStreamRequest,
    user: AuthenticatedUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> StreamingResponse:
    # Enforce session ownership before streaming headers are committed (returns real HTTP 403).
    state = await _get_or_create_session(db, user=user, session_id=req.session_id)
    generator = stream_assistant_response(
        db,
        user=user,
        message=req.message,
        session_id=state.session_id,
        search_mode=req.search_mode,
        explicit_filters=req.filters,
    )
    return StreamingResponse(
        generator,
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


@router.get("/sessions", response_model=list[AssistantSessionSummary])
async def list_sessions(
    user: AuthenticatedUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[AssistantSessionSummary]:
    return await list_user_sessions(db, user)


@router.get("/sessions/{session_id}", response_model=AssistantSessionDetail)
async def get_session(
    session_id: str,
    user: AuthenticatedUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> AssistantSessionDetail:
    return await get_user_session_detail(db, user=user, session_id=session_id)


@router.delete("/sessions/{session_id}")
async def remove_session(
    session_id: str,
    user: AuthenticatedUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, str]:
    return await delete_user_session(db, user=user, session_id=session_id)
