"""
Shared Redis client.

Redis holds fast-changing state (rider locations, presence) and carries
realtime messages (pub/sub). One client is shared by the whole app; it
manages its own connection pool internally.
"""

from redis.asyncio import Redis

from app.config import settings

# decode_responses=True returns str instead of bytes, which is easier to work with.
redis = Redis.from_url(settings.redis_url, decode_responses=True)
