"""
FastAPI dependencies for protecting endpoints.

Usage in a route:
    user: CurrentUser                                              # any logged-in user
    user: Annotated[TokenUser, Depends(require_roles(Role.RIDER))] # riders only

The user is read from the access token alone (no database query), which
keeps every authenticated request fast.
"""

from typing import Annotated

from fastapi import Depends, Query
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.auth.models import Role
from app.auth.security import TokenUser, decode_access_token
from app.errors import AppError

# auto_error=False: we raise our own 401 in the standard error format.
# This also adds the "Authorize" button to /docs.
_bearer = HTTPBearer(auto_error=False, description="Access token from login/register")


async def get_current_user(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> TokenUser:
    if credentials is None:
        raise AppError(401, "AUTH_REQUIRED", "Missing 'Authorization: Bearer <token>' header")
    return decode_access_token(credentials.credentials)


CurrentUser = Annotated[TokenUser, Depends(get_current_user)]


async def get_stream_user(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
    token: Annotated[
        str | None,
        Query(description="Access token, for clients that can't send headers (EventSource)"),
    ] = None,
) -> TokenUser:
    """Like CurrentUser, but also accepts the token as ?token=. Only for streaming
    endpoints: a browser's EventSource can't set the Authorization header.
    The header wins if both are sent."""
    if credentials is not None:
        return decode_access_token(credentials.credentials)
    if token:
        return decode_access_token(token)
    raise AppError(
        401, "AUTH_REQUIRED", "Send 'Authorization: Bearer <token>' or '?token=<token>'"
    )


StreamUser = Annotated[TokenUser, Depends(get_stream_user)]


def require_roles(*roles: Role):
    """Builds a dependency that only lets the given roles through."""
    allowed = {role.value for role in roles}

    async def check_role(user: CurrentUser) -> TokenUser:
        if user.role not in allowed:
            raise AppError(
                403,
                "FORBIDDEN",
                "You don't have permission to do this",
                {"required_roles": sorted(allowed), "your_role": user.role},
            )
        return user

    return check_role
