"""
Request/response shapes for the eval test hook.

The field names here are fixed by the graders' automated tests; do not rename them.
`refresh_token` is an extra field we add on top of the required ones.
"""

import uuid

from pydantic import BaseModel, Field

from app.auth.schemas import Latitude, Longitude

MAX_ACTORS_PER_TYPE = 1000


class NearPoint(BaseModel):
    lat: Latitude
    lng: Longitude


class EvalActorsRequest(BaseModel):
    riders: int = Field(0, ge=0, le=MAX_ACTORS_PER_TYPE)
    restaurants: int = Field(0, ge=0, le=MAX_ACTORS_PER_TYPE)
    customers: int = Field(0, ge=0, le=MAX_ACTORS_PER_TYPE)
    near: NearPoint = Field(description="Actors are placed randomly around this point")
    rider_capacity: int = Field(2, ge=1, le=5, description="Capacity given to every rider")

    model_config = {
        "json_schema_extra": {
            "example": {
                "riders": 3,
                "restaurants": 1,
                "customers": 2,
                "near": {"lat": 22.5726, "lng": 88.3639},
                "rider_capacity": 2,
            }
        }
    }


class EvalActor(BaseModel):
    id: uuid.UUID
    token: str = Field(description="Access token, valid for EVAL_TOKEN_MINUTES")
    refresh_token: str


class EvalRider(EvalActor):
    capacity: int


class EvalActorsResponse(BaseModel):
    riders: list[EvalRider]
    restaurants: list[EvalActor]
    customers: list[EvalActor]
