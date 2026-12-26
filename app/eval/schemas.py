"""
Request/response shapes for the eval test hook.

The field names here are fixed by the graders' automated tests; do not rename them.
`refresh_token` (everyone) and `menu` (restaurants) are extra fields we add on
top of the required ones.
"""

import uuid

from pydantic import BaseModel, Field

from app.auth.schemas import Longitude
from app.config import settings
from app.money import Money

MAX_ACTORS = settings.eval_max_actors_per_type


class NearPoint(BaseModel):
    # Strictly between the poles: points can't be spread around a pole.
    lat: float = Field(gt=-90, lt=90, description="Latitude in degrees")
    lng: Longitude


class EvalActorsRequest(BaseModel):
    riders: int = Field(0, ge=0, le=MAX_ACTORS)
    restaurants: int = Field(0, ge=0, le=MAX_ACTORS)
    customers: int = Field(0, ge=0, le=MAX_ACTORS)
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


class EvalMenuItem(BaseModel):
    id: uuid.UUID
    name: str
    price: Money


class EvalRestaurant(EvalActor):
    menu: list[EvalMenuItem] = Field(description="Menu seeded for this restaurant")


class EvalActorsResponse(BaseModel):
    riders: list[EvalRider]
    restaurants: list[EvalRestaurant]
    customers: list[EvalActor]
