"""Request/response shapes for rider location pings."""

import uuid
from datetime import datetime
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

from app.auth.schemas import Longitude
from app.geo import MAX_GEO_LAT

# Redis GEO can't store points beyond about ±85.05° latitude.
GeoLatitude = Annotated[
    float, Field(ge=-MAX_GEO_LAT, le=MAX_GEO_LAT, description="Latitude in degrees")
]


class LocationPing(BaseModel):
    # Clients may send extra fields (heading, speed, timestamp...). They're ignored.
    model_config = ConfigDict(
        extra="ignore", json_schema_extra={"examples": [{"lat": 22.5726, "lng": 88.3639}]}
    )

    lat: GeoLatitude
    lng: Longitude


class RiderLocationOut(BaseModel):
    rider_id: uuid.UUID
    lat: float
    lng: float
    online: bool = Field(description="Always true right after a ping")
    last_seen: datetime
