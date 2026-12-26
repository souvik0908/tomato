"""
Request and response shapes for the auth endpoints.

Registration has one schema per role, picked by the "role" field, so each
role only sends (and is validated on) the fields it needs.
"""

import uuid
from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator

# ---------- Requests ----------

Latitude = Annotated[float, Field(ge=-90, le=90, description="Latitude in degrees")]
Longitude = Annotated[float, Field(ge=-180, le=180, description="Longitude in degrees")]
Phone = Annotated[str, Field(min_length=6, max_length=30, pattern=r"^\+?[0-9 \-]+$")]


class RegisterBase(BaseModel):
    email: EmailStr
    password: str = Field(min_length=8, max_length=128)
    name: str = Field(min_length=1, max_length=200)
    phone: Phone | None = None

    @field_validator("email")
    @classmethod
    def lowercase_email(cls, email: str) -> str:
        return email.lower()


class CustomerRegister(RegisterBase):
    role: Literal["customer"]
    phone: Phone


class RestaurantRegister(RegisterBase):
    role: Literal["restaurant"]
    address: str = Field(min_length=1, max_length=500)
    lat: Latitude
    lng: Longitude


class RiderRegister(RegisterBase):
    role: Literal["rider"]
    capacity: int = Field(
        default=2, ge=1, le=5, description="How many orders the rider can carry at once"
    )


# Admins can't register themselves; "admin" is not an accepted role here.
RegisterRequest = Annotated[
    CustomerRegister | RestaurantRegister | RiderRegister, Field(discriminator="role")
]


class LoginRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=128)

    @field_validator("email")
    @classmethod
    def lowercase_email(cls, email: str) -> str:
        return email.lower()


class RefreshRequest(BaseModel):
    refresh_token: str = Field(min_length=1, max_length=200)


# ---------- Responses ----------

class RestaurantOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    address: str
    lat: float
    lng: float


class RiderOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    capacity: int


class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    email: str
    role: str
    name: str
    phone: str | None
    created_at: datetime
    restaurant: RestaurantOut | None = Field(None, description="Only for restaurants")
    rider: RiderOut | None = Field(None, description="Only for riders")


class TokenPair(BaseModel):
    access_token: str = Field(description="Send as `Authorization: Bearer <access_token>`")
    refresh_token: str = Field(description="Use with POST /api/auth/refresh to get new tokens")
    token_type: Literal["bearer"] = "bearer"
    expires_in: int = Field(description="Access token lifetime in seconds")


class AuthResponse(TokenPair):
    user: UserOut
