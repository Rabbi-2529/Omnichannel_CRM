"""Who is online right now, per company (and for root).

Each open browser tab is one connection. A user is online while at least one of their connections has
pinged within PRESENCE_TTL_SECONDS. Stored in Redis as a sorted set per scope:

    presence:co:<company id>   members "<user id>:<connection>"   score = last ping time
    presence:root

A crashed connection simply stops pinging and drops out; `sweep()` (Celery beat, every 30 s) finds
users who went offline that way so their colleagues are told.
"""

import threading
import time
from functools import lru_cache

import redis
from django.conf import settings


def scope_key(company_id: int | None) -> str:
    return f"co:{company_id}" if company_id else "root"


def _uid(member: str) -> int:
    return int(member.split(":", 1)[0])


class RedisPresence:
    prefix = "presence:"

    def __init__(self, url: str, ttl: int):
        self.client = redis.Redis.from_url(url, decode_responses=True)
        self.ttl = ttl

    def _key(self, scope: str) -> str:
        return f"{self.prefix}{scope}"

    def _prune_and_members(self, key: str, now: float) -> list[str]:
        pipe = self.client.pipeline()
        pipe.zremrangebyscore(key, "-inf", now - self.ttl)
        pipe.zrange(key, 0, -1)
        return pipe.execute()[1]

    def touch(self, scope: str, user_id: int, conn: str) -> bool:
        """Mark a connection alive. Returns True if the user was offline before."""
        key, now = self._key(scope), time.time()
        members = self._prune_and_members(key, now)
        was_offline = not any(_uid(m) == user_id for m in members)
        pipe = self.client.pipeline()
        pipe.zadd(key, {f"{user_id}:{conn}": now})
        pipe.expire(key, self.ttl * 10)
        pipe.execute()
        return was_offline

    def leave(self, scope: str, user_id: int, conn: str) -> bool:
        """Remove a connection. Returns True if the user has no connection left (now offline)."""
        key = self._key(scope)
        self.client.zrem(key, f"{user_id}:{conn}")
        members = self._prune_and_members(key, time.time())
        return not any(_uid(m) == user_id for m in members)

    def online_user_ids(self, scope: str) -> set[int]:
        return {_uid(m) for m in self._prune_and_members(self._key(scope), time.time())}

    def sweep(self) -> list[tuple[str, int]]:
        """Drop dead connections. Returns (scope, user id) for users who are now offline."""
        now, offline = time.time(), []
        for key in self.client.scan_iter(match=f"{self.prefix}*", count=200):
            expired = self.client.zrangebyscore(key, "-inf", now - self.ttl)
            if not expired:
                continue
            self.client.zrem(key, *expired)
            still_online = {_uid(m) for m in self.client.zrange(key, 0, -1)}
            scope = key[len(self.prefix) :]
            offline += [(scope, uid) for uid in {_uid(m) for m in expired} - still_online]
        return offline


class MemoryPresence:
    """Same behaviour in process memory, for tests."""

    def __init__(self, ttl: int):
        self.ttl = ttl
        self.data: dict[str, dict[str, float]] = {}
        self.lock = threading.Lock()

    def _prune(self, scope: str, now: float) -> dict[str, float]:
        members = self.data.setdefault(scope, {})
        for member, seen in list(members.items()):
            if seen < now - self.ttl:
                del members[member]
        return members

    def touch(self, scope, user_id, conn):
        with self.lock:
            members = self._prune(scope, time.time())
            was_offline = not any(_uid(m) == user_id for m in members)
            members[f"{user_id}:{conn}"] = time.time()
            return was_offline

    def leave(self, scope, user_id, conn):
        with self.lock:
            members = self._prune(scope, time.time())
            members.pop(f"{user_id}:{conn}", None)
            return not any(_uid(m) == user_id for m in members)

    def online_user_ids(self, scope):
        with self.lock:
            return {_uid(m) for m in self._prune(scope, time.time())}

    def sweep(self):
        offline = []
        with self.lock:
            now = time.time()
            for scope, members in self.data.items():
                expired = {_uid(m) for m, seen in members.items() if seen < now - self.ttl}
                self._prune(scope, now)
                still = {_uid(m) for m in members}
                offline += [(scope, uid) for uid in expired - still]
        return offline


@lru_cache(maxsize=1)
def get_presence():
    ttl = settings.PRESENCE_TTL_SECONDS
    if settings.PRESENCE_BACKEND == "memory":
        return MemoryPresence(ttl)
    return RedisPresence(settings.PRESENCE_REDIS_URL, ttl)
