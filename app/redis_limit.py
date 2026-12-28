"""Shared Redis request windows and UTC character budgets for server mode."""
from __future__ import annotations

from urllib.parse import quote
from uuid import uuid4

from redis import Redis, RedisError
from redis.backoff import NoBackoff
from redis.retry import Retry

from .rate_limit import RateLimitDecision, RateLimiter
from .usage import CharacterQuotaExceeded, Usage


# Use Redis time for every API replica. Check every limit before charging any window.
_WINDOW = """
local t = redis.call('TIME')
local now = t[1] * 1000 + math.floor(t[2] / 1000)
local window = tonumber(ARGV[1])
local left, blocked_until, reset = math.huge, 0, now + window
for i, key in ipairs(KEYS) do
    local limit = tonumber(ARGV[2 + i])
    redis.call('ZREMRANGEBYSCORE', key, '-inf', now - window)
    local count = redis.call('ZCARD', key)
    left = math.min(left, limit - count - 1)
    if count > 0 then
        -- A downgrade can leave more samples than the new limit.
        local index = math.max(0, count - limit)
        local entry = redis.call('ZRANGE', key, index, index, 'WITHSCORES')
        local expiry = tonumber(entry[2]) + window
        reset = math.min(reset, expiry)
        if count >= limit then
            blocked_until = math.max(blocked_until, expiry)
        end
    end
end
if blocked_until > 0 then
    return {0, 0, math.ceil(blocked_until / 1000), math.ceil((blocked_until - now) / 1000)}
end
for _, key in ipairs(KEYS) do
    redis.call('ZADD', key, now, ARGV[2])
    redis.call('PEXPIRE', key, window)
end
return {1, left, math.ceil(reset / 1000), 0}
"""


class RedisRateLimiter:
    headers = staticmethod(RateLimiter.headers)

    def __init__(self, redis_url: str, ip_rpm: int = 120, window_seconds: int = 60):
        if ip_rpm < 1 or window_seconds < 1:
            raise ValueError("IP rate and window must be positive")
        self.ip_rpm = ip_rpm
        self.window_seconds = window_seconds
        self.client = Redis.from_url(
            redis_url, socket_timeout=2, socket_connect_timeout=2,
            retry=Retry(NoBackoff(), 0),
        )
        self._check = self.client.register_script(_WINDOW)

    def check(self, client_id: str, rpm: int, ip: str | None = None) -> RateLimitDecision:
        # Encode ':' so a client named 'ip:...' never shares the IP namespace.
        keys = ["rl:" + quote(client_id, safe="")]
        limits = [max(1, int(rpm))]
        if ip:
            keys.append("rl:ip:" + ip)
            limits.append(self.ip_rpm)
        try:
            allowed, remaining, reset, retry = self._check(
                keys=keys, args=[self.window_seconds * 1000, uuid4().hex, *limits],
            )
        except RedisError:
            raise OSError("Rate limiter unavailable") from None
        return RateLimitDecision(bool(allowed), remaining, reset, retry)

    def close(self) -> None:
        self.client.close()


# ARGV: charge, month/day limits, month/day expiration, optional month/day usage.
# Initialize a missing period from PostgreSQL only if another instance hasn't
# filled it meanwhile. A rejected request must change neither counter.
_RESERVE = """
local amount = tonumber(ARGV[1])
local counts = {}
for i, key in ipairs(KEYS) do
    local limit = tonumber(ARGV[i + 1])
    local used = redis.call('GET', key) or ARGV[i + 5]
    if not used then return -1 end
    counts[i] = tonumber(used) + amount
    if limit >= 0 and counts[i] > limit then return i end
end
for i, key in ipairs(KEYS) do
    redis.call('SET', key, counts[i], 'EXAT', ARGV[i + 3])
end
return 0
"""

_REFUND = """
for _, key in ipairs(KEYS) do
    local used = redis.call('GET', key)
    if used and tonumber(used) >= tonumber(ARGV[1]) then
        redis.call('DECRBY', key, ARGV[1])
    end
end
"""


class RedisQuota:
    """Reserve both UTC periods before work starts, then refund failed requests."""

    def __init__(self, client: Redis):
        self._reserve = client.register_script(_RESERVE)
        self._refund = client.register_script(_REFUND)

    def reserve(self, client_id: str, usage: Usage, windows, used_chars) -> None:
        prefix = "quota:" + quote(client_id, safe="")
        keys = (f"{prefix}:month:{windows[0][2]:%Y-%m}", f"{prefix}:day:{windows[1][2]:%Y-%m-%d}")
        limits = [limit if limit is not None else -1 for _, limit, _, _ in windows]
        expires = [int(end.timestamp()) for _, _, _, end in windows]
        args = [usage.text_chars, *limits, *expires]
        try:
            result = self._reserve(keys=keys, args=args)
            if result == -1:
                totals = [used_chars(client_id, start.timestamp(), end.timestamp())
                          for _, _, start, end in windows]
                result = self._reserve(keys=keys, args=[*args, *totals])
        except RedisError:
            raise OSError("Character quota unavailable") from None
        if result:
            period, _, _, end = windows[result - 1]
            raise CharacterQuotaExceeded(period, end.timestamp())
        usage.reserved_keys = keys

    def refund(self, usage: Usage) -> None:
        if usage.reserved_keys:
            try:
                self._refund(keys=usage.reserved_keys, args=[usage.text_chars])
            except RedisError:
                raise OSError("Could not refund character quota") from None
            usage.reserved_keys = ()
