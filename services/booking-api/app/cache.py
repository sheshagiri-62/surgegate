"""Redis connection and the seat-map cache (blueprint: seat map read from Redis, may lag ~2 s).

Keys
  seatmap:{event}        fresh copy, TTL 1 s. Holds do NOT delete it (1 Dec fix): at a sale start
                         every hold forced a 2,000-seat rebuild, so the map was rebuilt per hold
                         instead of once a second. The 1 s TTL bounds how stale it can be; the
                         hold itself is always checked against PostgreSQL. A new seat map
                         upload still deletes it at once.
  seatmap:{event}:stale  same JSON, TTL 60 s. Served while another request rebuilds
                         (stale-while-revalidate).
  seatmap:{event}:lock   SET NX, 2 s: only ONE request rebuilds from PostgreSQL after a miss.
                         With no stale copy yet, the others wait up to WAIT_FOR_BUILDER for it
                         instead of all querying PostgreSQL (single flight).

Values are returned as the cached JSON bytes, so a hit costs no decode/encode of the
~300 KB map.

Redis is only a cache: if it is down or slow, every call falls back to PostgreSQL.

Connection
  REDIS_URL set (tests, CI): used as is.
  Otherwise (cluster): REDIS_HOST + AUTH token from Secrets Manager (REDIS_AUTH_SECRET_ID),
  read with the pod's IAM role; TLS with certificate verification (rediss://).
"""

from __future__ import annotations

import json
import logging
import os
import time
from collections.abc import Callable
from functools import lru_cache

import redis

log = logging.getLogger(__name__)

FRESH_TTL_SECONDS = 1
STALE_TTL_SECONDS = 60
LOCK_TTL_SECONDS = 2
WAIT_FOR_BUILDER_SECONDS = 1.0
WAIT_STEP_SECONDS = 0.05


@lru_cache(maxsize=1)
def get_redis() -> redis.Redis | None:
    """A shared client, or None when no Redis is configured (cache disabled)."""
    common = {"socket_timeout": 0.5, "socket_connect_timeout": 0.5, "health_check_interval": 30}
    if url := os.getenv("REDIS_URL"):
        return redis.Redis.from_url(url, **common)
    host = os.getenv("REDIS_HOST")
    if not host:
        return None
    import boto3

    sm = boto3.client("secretsmanager", region_name=os.getenv("AWS_REGION", "ap-south-1"))
    token = sm.get_secret_value(SecretId=os.environ["REDIS_AUTH_SECRET_ID"])["SecretString"]
    return redis.Redis(host=host, port=6379, password=token, ssl=True, **common)


def _key(event_id: str) -> str:
    return f"seatmap:{event_id}"


def _encode(data: dict) -> bytes:
    return json.dumps(data, separators=(",", ":")).encode()


def get_seat_map(event_id: str, load: Callable[[], dict | None]) -> tuple[bytes | None, str]:
    """Return (seat map as JSON bytes, source): hit | miss | stale | wait | db (no Redis)."""
    r = get_redis()
    if r is None:
        data = load()
        return (None if data is None else _encode(data)), "db"
    key = _key(event_id)
    try:
        if cached := r.get(key):
            return cached, "hit"
        if not r.set(f"{key}:lock", "1", nx=True, ex=LOCK_TTL_SECONDS):
            if stale := r.get(f"{key}:stale"):
                return stale, "stale"
            # First build in progress and nothing stale yet: wait for it (single flight).
            deadline = time.monotonic() + WAIT_FOR_BUILDER_SECONDS
            while time.monotonic() < deadline:
                time.sleep(WAIT_STEP_SECONDS)
                if cached := r.get(key):
                    return cached, "wait"
    except redis.RedisError as exc:
        log.warning("redis unavailable, reading seat map from PostgreSQL: %s", exc)
        data = load()
        return (None if data is None else _encode(data)), "db"

    data = load()
    if data is None:
        return None, "miss"
    blob = _encode(data)
    try:
        with r.pipeline(transaction=False) as p:
            p.set(key, blob, ex=FRESH_TTL_SECONDS)
            p.set(f"{key}:stale", blob, ex=STALE_TTL_SECONDS)
            p.delete(f"{key}:lock")
            p.execute()
    except redis.RedisError as exc:
        log.warning("could not cache seat map: %s", exc)
    return blob, "miss"


def invalidate_seat_map(event_id: str) -> None:
    """Drop the fresh copy at once: for whole-map changes (a new seat map upload). Holds don't
    call this any more; the 1 s TTL covers them."""
    r = get_redis()
    if r is None:
        return
    try:
        r.delete(_key(event_id))
    except redis.RedisError as exc:
        log.warning("could not invalidate seat map (TTL will expire it): %s", exc)
