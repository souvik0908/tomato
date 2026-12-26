"""
Small geography helpers (distances and points on the map).

Uses a spherical Earth model, which is accurate to well under 1% at city scale.
"""

import math
import random

EARTH_RADIUS_METERS = 6_371_000
METERS_PER_DEGREE_LAT = 111_320
# Redis GEO can't store points closer to the poles than this (a limit of its map projection).
MAX_GEO_LAT = 85.05112878


def distance_meters(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """Straight-line ("as the crow flies") distance between two points (haversine formula)."""
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    d_phi = math.radians(lat2 - lat1)
    d_lambda = math.radians(lng2 - lng1)
    a = math.sin(d_phi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(d_lambda / 2) ** 2
    return 2 * EARTH_RADIUS_METERS * math.asin(math.sqrt(a))


def random_point_near(lat: float, lng: float, max_meters: float) -> tuple[float, float]:
    """A random point at most `max_meters` from (lat, lng), spread evenly over the circle."""
    # At the poles a degree of longitude has zero width, so the math below breaks.
    if abs(lat) >= 90:
        raise ValueError("random_point_near does not work at the poles (|lat| must be < 90)")

    # sqrt() makes points spread evenly over the area instead of bunching at the center.
    distance = max_meters * math.sqrt(random.random())
    angle = random.uniform(0, 2 * math.pi)

    d_lat = distance * math.cos(angle) / METERS_PER_DEGREE_LAT
    d_lng = distance * math.sin(angle) / (METERS_PER_DEGREE_LAT * math.cos(math.radians(lat)))
    # Wrap around the date line so longitude stays within -180..180.
    return lat + d_lat, (lng + d_lng + 180) % 360 - 180
