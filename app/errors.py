"""
One consistent error format for the whole API.

Every error response looks like this:

    {
      "error": {
        "code": "ORDER_NOT_FOUND",      # stable, machine-readable
        "message": "Order not found",   # human-readable
        "details": {...}                # optional extra info (or null)
      }
    }

Application code raises AppError. The handlers below also convert FastAPI's
own errors (validation errors, unknown routes, crashes) into the same shape.
"""

import logging
from collections import defaultdict

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from starlette.exceptions import HTTPException as StarletteHTTPException

logger = logging.getLogger(__name__)


class ErrorBody(BaseModel):
    code: str
    message: str
    details: dict | None = None


class ErrorResponse(BaseModel):
    """The shape of every error response (used for the OpenAPI docs)."""

    error: ErrorBody


def error_docs(*errors: tuple[int, str, str]) -> dict:
    """Builds the `responses=` docs for a route from (status, code, when) tuples.

    Example:
        @router.post("/login", responses=error_docs(
            (401, "INVALID_CREDENTIALS", "Email or password is incorrect"),
        ))
    """
    by_status: dict[int, list[str]] = defaultdict(list)
    for status, code, when in errors:
        by_status[status].append(f"`{code}`: {when}")

    return {
        status: {"model": ErrorResponse, "description": "<br>".join(lines)}
        for status, lines in by_status.items()
    }


# Errors shared by every endpoint that needs a logged-in user.
AUTH_ERRORS = (
    (401, "AUTH_REQUIRED", "No access token was sent"),
    (401, "TOKEN_INVALID", "The access token is malformed or has a bad signature"),
    (401, "TOKEN_EXPIRED", "The access token has expired (use /api/auth/refresh)"),
)
FORBIDDEN_ERROR = (403, "FORBIDDEN", "Your role is not allowed to do this")
VALIDATION_ERROR = (422, "VALIDATION_ERROR", "The request body, query or path is invalid")


class AppError(Exception):
    """Raise this from anywhere in the app to return a clean error response."""

    def __init__(self, status_code: int, code: str, message: str, details: dict | None = None):
        self.status_code = status_code
        self.code = code
        self.message = message
        self.details = details


def error_response(status_code: int, code: str, message: str, details=None) -> JSONResponse:
    body = {"error": {"code": code, "message": message, "details": details}}
    return JSONResponse(status_code=status_code, content=body)


# Default codes for plain HTTP errors raised by FastAPI/Starlette itself.
HTTP_STATUS_CODES = {
    400: "BAD_REQUEST",
    401: "UNAUTHORIZED",
    403: "FORBIDDEN",
    404: "NOT_FOUND",
    405: "METHOD_NOT_ALLOWED",
    409: "CONFLICT",
    429: "RATE_LIMITED",
}


def register_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(AppError)
    async def handle_app_error(request: Request, exc: AppError):
        return error_response(exc.status_code, exc.code, exc.message, exc.details)

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(request: Request, exc: RequestValidationError):
        # Keep only the useful parts of each Pydantic error: where and what.
        problems = [
            {"field": ".".join(str(part) for part in err["loc"]), "message": err["msg"]}
            for err in exc.errors()
        ]
        return error_response(422, "VALIDATION_ERROR", "Request is invalid", {"errors": problems})

    @app.exception_handler(StarletteHTTPException)
    async def handle_http_error(request: Request, exc: StarletteHTTPException):
        code = HTTP_STATUS_CODES.get(exc.status_code, "HTTP_ERROR")
        return error_response(exc.status_code, code, str(exc.detail))

    @app.exception_handler(Exception)
    async def handle_unexpected_error(request: Request, exc: Exception):
        # Log the real error for us, but never leak internals to the client.
        logger.exception("Unhandled error on %s %s", request.method, request.url.path)
        return error_response(500, "INTERNAL_ERROR", "Something went wrong")
