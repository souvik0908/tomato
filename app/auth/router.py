"""
Auth endpoints: register, login, refresh, logout, and "who am I".

Routes only handle HTTP (input/output). All logic lives in app.auth.service.
"""

from fastapi import APIRouter, status

from app.auth import service
from app.auth.dependencies import CurrentUser
from app.auth.schemas import (
    AuthResponse,
    LoginRequest,
    RefreshRequest,
    RegisterRequest,
    TokenPair,
    UserOut,
)
from app.db import SessionDep
from app.errors import AUTH_ERRORS, VALIDATION_ERROR, error_docs

router = APIRouter(prefix="/api/auth", tags=["auth"])


@router.post(
    "/register",
    status_code=status.HTTP_201_CREATED,
    response_model=AuthResponse,
    summary="Register a customer, restaurant or rider",
    description=(
        "Public. Creates an account and logs it in (returns tokens).\n\n"
        "The `role` field decides which extra fields are required:\n"
        "- **customer**: `phone`\n"
        "- **restaurant**: `address`, `lat`, `lng` (the pickup point)\n"
        "- **rider**: `capacity` (orders carried at once, 1 to 5, default 2)\n\n"
        "Admins cannot register; the admin account is created from the server config."
    ),
    responses=error_docs(
        (409, "EMAIL_TAKEN", "An account with this email already exists"),
        VALIDATION_ERROR,
    ),
)
async def register(data: RegisterRequest, session: SessionDep):
    user, tokens = await service.register(session, data)
    return AuthResponse(user=UserOut.model_validate(user), **tokens.model_dump())


@router.post(
    "/login",
    response_model=AuthResponse,
    summary="Log in with email and password",
    description="Public. Returns a short-lived access token and a long-lived refresh token.",
    responses=error_docs(
        (401, "INVALID_CREDENTIALS", "Email or password is incorrect"),
        VALIDATION_ERROR,
    ),
)
async def login(data: LoginRequest, session: SessionDep):
    user, tokens = await service.login(session, data.email, data.password)
    return AuthResponse(user=UserOut.model_validate(user), **tokens.model_dump())


@router.post(
    "/refresh",
    response_model=TokenPair,
    summary="Get new tokens using a refresh token",
    description=(
        "Public. Swaps a refresh token for a new access token and a new refresh token. "
        "The old refresh token stops working (rotation), so always keep the newest one."
    ),
    responses=error_docs(
        (401, "REFRESH_TOKEN_INVALID", "Refresh token is unknown, used, revoked or expired"),
        VALIDATION_ERROR,
    ),
)
async def refresh(data: RefreshRequest, session: SessionDep):
    return await service.refresh(session, data.refresh_token)


@router.post(
    "/logout",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Log out (revoke a refresh token)",
    description=(
        "Public. Revokes the given refresh token. Always succeeds, even if the token "
        "is unknown or already revoked. The current access token stays valid until "
        "it expires (at most a few minutes)."
    ),
    responses=error_docs(VALIDATION_ERROR),
)
async def logout(data: RefreshRequest, session: SessionDep):
    await service.logout(session, data.refresh_token)


@router.get(
    "/me",
    response_model=UserOut,
    summary="Get the logged-in user",
    description="Any role. Returns the account the access token belongs to.",
    responses=error_docs(
        *AUTH_ERRORS,
        (404, "USER_NOT_FOUND", "The account was deleted after the token was issued"),
    ),
)
async def me(user: CurrentUser, session: SessionDep):
    return await service.get_user(session, user.id)
