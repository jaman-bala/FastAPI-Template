import uuid

from redis.asyncio import Redis

from app.services.ports import RotationResult

# ARGV: user_id, jti, ttl, sid, max_sessions, session_prefix
# Сверх лимита удаляются сессии с наименьшим score: rotate пишет туда now + ttl, так что это
# те, что дольше всех не обновлялись. Удаление идёт до ZADD, поэтому новая сессия не станет
# жертвой даже при одинаковых score (вход в ту же секунду). Ключи жертв собираются из
# префикса, как в _REVOKE_ALL
_CREATE = """
local now = tonumber(redis.call('TIME')[1])
local ttl = tonumber(ARGV[3])
local max_sessions = tonumber(ARGV[5])
redis.call('ZREMRANGEBYSCORE', KEYS[2], '-inf', now)
local excess = redis.call('ZCARD', KEYS[2]) - max_sessions + 1
if excess > 0 then
  local victims = redis.call('ZRANGE', KEYS[2], 0, excess - 1)
  for _, sid in ipairs(victims) do
    redis.call('DEL', ARGV[6] .. sid)
    redis.call('ZREM', KEYS[2], sid)
  end
end
redis.call('HSET', KEYS[1], 'user_id', ARGV[1], 'jti', ARGV[2])
redis.call('EXPIRE', KEYS[1], ttl)
redis.call('ZADD', KEYS[2], now + ttl, ARGV[4])
redis.call('EXPIRE', KEYS[2], ttl)
"""

# ARGV: old_jti, new_jti, ttl, sid
_ROTATE = """
local stored = redis.call('HGET', KEYS[1], 'jti')
if not stored then
  return 'missing'
end
-- redis-py повторяет команду, если ответ потерялся по сети. Скрипт к этому моменту уже
-- записал new_jti; без этой проверки повтор выглядел бы как кража и убил бы сессию
if stored == ARGV[2] then
  return 'ok'
end
if stored == ARGV[1] then
  local now = tonumber(redis.call('TIME')[1])
  local ttl = tonumber(ARGV[3])
  redis.call('HSET', KEYS[1], 'jti', ARGV[2])
  redis.call('EXPIRE', KEYS[1], ttl)
  redis.call('ZADD', KEYS[2], now + ttl, ARGV[4])
  redis.call('EXPIRE', KEYS[2], ttl)
  return 'ok'
end
redis.call('DEL', KEYS[1])
redis.call('ZREM', KEYS[2], ARGV[4])
return 'reused'
"""

_REVOKE = """
redis.call('DEL', KEYS[1])
redis.call('ZREM', KEYS[2], ARGV[1])
"""

# Ключи сессий собираются внутри скрипта, а не передаются в KEYS. Для одного Redis это
# нормально, в Redis Cluster так нельзя: ключи могут лежать на разных узлах
_REVOKE_ALL = """
local sids = redis.call('ZRANGE', KEYS[1], 0, -1)
for _, sid in ipairs(sids) do
  redis.call('DEL', ARGV[1] .. sid)
end
redis.call('DEL', KEYS[1])
"""

_SESSION_PREFIX = "session:"


def _session_key(session_id: str) -> str:
    return f"{_SESSION_PREFIX}{session_id}"


def _user_key(user_id: uuid.UUID) -> str:
    return f"user_sessions:{user_id}"


class RedisSessionStore:
    def __init__(self, redis: Redis, ttl_seconds: int, max_sessions: int) -> None:
        self._redis = redis
        self._ttl = ttl_seconds
        self._max_sessions = max_sessions
        self._create = redis.register_script(_CREATE)
        self._rotate = redis.register_script(_ROTATE)
        self._revoke = redis.register_script(_REVOKE)
        self._revoke_all = redis.register_script(_REVOKE_ALL)

    async def create(self, session_id: str, user_id: uuid.UUID, jti: str) -> None:
        await self._create(
            keys=[_session_key(session_id), _user_key(user_id)],
            args=[str(user_id), jti, self._ttl, session_id, self._max_sessions, _SESSION_PREFIX],
        )

    async def exists(self, session_id: str) -> bool:
        return bool(await self._redis.exists(_session_key(session_id)))

    async def rotate(
        self, session_id: str, user_id: uuid.UUID, old_jti: str, new_jti: str
    ) -> RotationResult:
        result = await self._rotate(
            keys=[_session_key(session_id), _user_key(user_id)],
            args=[old_jti, new_jti, self._ttl, session_id],
        )
        return RotationResult(result)

    async def revoke(self, session_id: str, user_id: uuid.UUID) -> None:
        await self._revoke(keys=[_session_key(session_id), _user_key(user_id)], args=[session_id])

    async def revoke_all(self, user_id: uuid.UUID) -> None:
        await self._revoke_all(keys=[_user_key(user_id)], args=[_SESSION_PREFIX])
