"""
Rider locations and online status, kept only in Redis.

Riders ping every 5 seconds, so writes are frequent and only the latest
position matters. Nothing is written to Postgres. Two Redis structures:

- riders:geo        GEO set: rider id -> latest position. Answers
                    "which riders are within X meters of this point, nearest first?"
- riders:last_seen  sorted set: rider id -> time of the last ping (unix seconds).

A rider is ONLINE if their last ping is at most RIDER_OFFLINE_SECONDS old.
The nearest-rider search checks last_seen itself, so a silent rider is
excluded at exactly 60 seconds without any background job. remove_offline_riders
also deletes stale riders from both sets so they don't pile up; the worker runs
it every few seconds.

Each ping is also published on the Redis channel rider:<id>:location, so live
tracking streams can forward it to customers without any database lookup.
"""

import json
import time
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

from app.config import settings
from app.redis_client import redis

GEO_KEY = "riders:geo"
LAST_SEEN_KEY = "riders:last_seen"


def location_channel(rider_id: uuid.UUID) -> str:
    """Redis Pub/Sub channel carrying one rider's location pings."""
    return f"rider:{rider_id}:location"


@dataclass
class RiderPosition:
    rider_id: uuid.UUID
    lat: float
    lng: float
    last_seen: datetime


@dataclass
class NearbyRider:
    rider_id: uuid.UUID
    distance_meters: float


async def record_ping(
    rider_id: uuid.UUID, lat: float, lng: float, now: float | None = None
) -> RiderPosition:
    """Stores a rider's position, marks them online and publishes the ping."""
    now = time.time() if now is None else now
    member = str(rider_id)
    position = RiderPosition(rider_id, lat, lng, datetime.fromtimestamp(now, UTC))
    message = json.dumps(
        {"rider_id": member, "lat": lat, "lng": lng, "at": position.last_seen.isoformat()}
    )

    # One round trip; MULTI/EXEC applies all three together.
    async with redis.pipeline(transaction=True) as pipe:
        pipe.geoadd(GEO_KEY, (lng, lat, member))
        pipe.zadd(LAST_SEEN_KEY, {member: now})
        pipe.publish(location_channel(rider_id), message)
        await pipe.execute()
    return position


async def get_rider_position(rider_id: uuid.UUID) -> RiderPosition | None:
    """The rider's last known position, or None if there is none (never pinged,
    or removed after going offline)."""
    member = str(rider_id)
    async with redis.pipeline(transaction=False) as pipe:
        pipe.geopos(GEO_KEY, member)
        pipe.zscore(LAST_SEEN_KEY, member)
        (coords,), seen = await pipe.execute()
    if coords is None or seen is None:
        return None
    lng, lat = coords
    return RiderPosition(rider_id, lat, lng, datetime.fromtimestamp(seen, UTC))


async def find_online_riders_near(
    lat: float, lng: float, radius_meters: float, now: float | None = None
) -> list[NearbyRider]:
    """Online riders within the radius, nearest first."""
    now = time.time() if now is None else now
    found = await redis.geosearch(
        GEO_KEY, longitude=lng, latitude=lat, radius=radius_meters, unit="m",
        sort="ASC", withdist=True,
    )
    if not found:
        return []

    last_seen = await redis.zmscore(LAST_SEEN_KEY, [member for member, _ in found])
    cutoff = now - settings.rider_offline_seconds
    return [
        NearbyRider(uuid.UUID(member), float(distance))
        for (member, distance), seen in zip(found, last_seen, strict=True)
        if seen is not None and seen >= cutoff
    ]


# Finds and removes stale riders in one atomic step, so a rider who pings
# while the cleanup runs can't be removed by mistake. ZREM takes many members
# at once; removing in chunks keeps each call's argument list reasonable.
_REMOVE_OFFLINE = redis.register_script("""
local stale = redis.call('ZRANGEBYSCORE', KEYS[1], '-inf', '(' .. ARGV[1])
for i = 1, #stale, 1000 do
    local chunk = {unpack(stale, i, math.min(i + 999, #stale))}
    redis.call('ZREM', KEYS[1], unpack(chunk))
    redis.call('ZREM', KEYS[2], unpack(chunk))
end
return stale
""")


async def remove_offline_riders(now: float | None = None) -> list[uuid.UUID]:
    """Deletes riders silent for longer than RIDER_OFFLINE_SECONDS. Returns who was removed."""
    now = time.time() if now is None else now
    cutoff = now - settings.rider_offline_seconds
    removed = await _REMOVE_OFFLINE(keys=[LAST_SEEN_KEY, GEO_KEY], args=[repr(cutoff)])
    return [uuid.UUID(member) for member in removed]
