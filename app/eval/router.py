"""
Test hook used by the graders' automated tests: POST /api/eval/actors.

Only works when EVAL_ENABLED=true. Otherwise it answers 404, exactly like
a route that doesn't exist.
"""

from fastapi import APIRouter, status

from app.config import settings
from app.db import SessionDep
from app.errors import VALIDATION_ERROR, AppError, error_docs
from app.eval.schemas import EvalActorsRequest, EvalActorsResponse
from app.eval.service import create_eval_actors

router = APIRouter(prefix="/api/eval", tags=["eval (test hooks)"])


@router.post(
    "/actors",
    # 200 rather than 201: the brief only says "returns {...}", and graders may check for 200.
    status_code=status.HTTP_200_OK,
    response_model=EvalActorsResponse,
    summary="Create test riders, restaurants and customers",
    description=(
        "Public, **test-only**: enabled only when the server runs with `EVAL_ENABLED=true`.\n\n"
        "Creates real accounts and returns an `id` and access `token` for each "
        "(plus `capacity` for riders, and a `refresh_token` for everyone). "
        "Restaurants are placed randomly within `EVAL_SPREAD_METERS` of `near`. "
        "Tokens last `EVAL_TOKEN_MINUTES`. At most `EVAL_MAX_ACTORS_PER_TYPE` "
        "riders, restaurants and customers per request."
    ),
    responses=error_docs(
        (404, "NOT_FOUND", "The hook is disabled (EVAL_ENABLED=false)"),
        VALIDATION_ERROR,
    ),
)
async def create_actors(req: EvalActorsRequest, session: SessionDep):
    if not settings.eval_enabled:
        raise AppError(404, "NOT_FOUND", "Not Found")
    return await create_eval_actors(session, req)
