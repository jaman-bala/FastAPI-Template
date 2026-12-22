import uuid

import pytest
from fastapi import FastAPI
from redis.asyncio import Redis

from app.infrastructure.session_store import RedisSessionStore
from app.services.ports import RotationResult

TTL = 1000
MAX_SESSIONS = 3


@pytest.fixture
def redis(app: FastAPI, clean_redis: None) -> Redis:
    client: Redis = app.state.redis
    return client


@pytest.fixture
def store(redis: Redis) -> RedisSessionStore:
    return RedisSessionStore(redis, ttl_seconds=TTL, max_sessions=MAX_SESSIONS)


async def test_create_sets_ttl_and_index(redis: Redis, store: RedisSessionStore) -> None:
    user_id = uuid.uuid4()
    await store.create("s1", user_id, "j1")
    assert await store.exists("s1")
    assert await redis.hgetall("session:s1") == {"user_id": str(user_id), "jti": "j1"}
    assert 0 < await redis.ttl("session:s1") <= TTL
    assert 0 < await redis.ttl(f"user_sessions:{user_id}") <= TTL
    assert await redis.zrange(f"user_sessions:{user_id}", 0, -1) == ["s1"]


async def test_rotate_ok_then_old_jti_is_reuse(store: RedisSessionStore) -> None:
    user_id = uuid.uuid4()
    await store.create("s1", user_id, "j1")
    assert await store.rotate("s1", user_id, "j1", "j2") is RotationResult.OK
    assert await store.rotate("s1", user_id, "j1", "j3") is RotationResult.REUSED
    assert not await store.exists("s1")
    assert await store.rotate("s1", user_id, "j2", "j4") is RotationResult.MISSING


async def test_rotate_unknown_session_is_missing(store: RedisSessionStore) -> None:
    assert await store.rotate("nope", uuid.uuid4(), "j1", "j2") is RotationResult.MISSING


async def test_rotate_retry_with_same_new_jti_is_ok(store: RedisSessionStore) -> None:
    user_id = uuid.uuid4()
    await store.create("s1", user_id, "j1")
    assert await store.rotate("s1", user_id, "j1", "j2") is RotationResult.OK
    # Повтор той же команды после потерянного ответа
    assert await store.rotate("s1", user_id, "j1", "j2") is RotationResult.OK
    assert await store.exists("s1")
    assert await store.rotate("s1", user_id, "j2", "j3") is RotationResult.OK


async def test_rotate_extends_ttl(redis: Redis, store: RedisSessionStore) -> None:
    user_id = uuid.uuid4()
    user_key = f"user_sessions:{user_id}"
    await store.create("s1", user_id, "j1")
    await redis.expire("session:s1", 10)
    await redis.expire(user_key, 10)
    await redis.zadd(user_key, {"s1": 1})
    assert await store.rotate("s1", user_id, "j1", "j2") is RotationResult.OK
    assert await redis.ttl("session:s1") > 10
    assert await redis.ttl(user_key) > 10
    score = await redis.zscore(user_key, "s1")
    assert score is not None and score > 1


async def test_revoke_removes_one_session(redis: Redis, store: RedisSessionStore) -> None:
    user_id = uuid.uuid4()
    await store.create("s1", user_id, "j1")
    await store.create("s2", user_id, "j2")
    await store.revoke("s1", user_id)
    assert not await store.exists("s1")
    assert await store.exists("s2")
    assert await redis.zrange(f"user_sessions:{user_id}", 0, -1) == ["s2"]


async def test_revoke_all_touches_only_this_user(redis: Redis, store: RedisSessionStore) -> None:
    user_id, other_id = uuid.uuid4(), uuid.uuid4()
    await store.create("s1", user_id, "j1")
    await store.create("s2", user_id, "j2")
    await store.create("s3", other_id, "j3")
    await store.revoke_all(user_id)
    assert not await store.exists("s1")
    assert not await store.exists("s2")
    assert await redis.exists(f"user_sessions:{user_id}") == 0
    assert await store.exists("s3")


async def test_create_removes_expired_sids(redis: Redis, store: RedisSessionStore) -> None:
    user_id = uuid.uuid4()
    user_key = f"user_sessions:{user_id}"
    # Сессия, истёкшая давно: её ключа уже нет, осталась только запись в индексе
    await redis.zadd(user_key, {"stale": 1})
    await store.create("s1", user_id, "j1")
    assert await redis.zrange(user_key, 0, -1) == ["s1"]


async def test_create_over_cap_evicts_oldest(redis: Redis, store: RedisSessionStore) -> None:
    user_id = uuid.uuid4()
    user_key = f"user_sessions:{user_id}"
    for index in range(MAX_SESSIONS):
        await store.create(f"s{index}", user_id, "j")
    far = 10**10
    await redis.zadd(user_key, {"s0": far, "s1": far + 1, "s2": far + 2})
    await store.create("new", user_id, "j")
    assert await redis.exists("session:s0") == 0
    assert not await store.exists("s0")
    assert await redis.zscore(user_key, "s0") is None
    assert await redis.zcard(user_key) == MAX_SESSIONS
    assert all([await store.exists(sid) for sid in ("s1", "s2", "new")])


async def test_recently_rotated_session_survives_cap(
    redis: Redis, store: RedisSessionStore
) -> None:
    user_id = uuid.uuid4()
    user_key = f"user_sessions:{user_id}"
    for index in range(MAX_SESSIONS):
        await store.create(f"s{index}", user_id, f"j{index}")
    far = 10**10
    await redis.zadd(user_key, {"s0": far, "s1": far + 1, "s2": far + 2})
    assert await store.rotate("s0", user_id, "j0", "j0-new") is RotationResult.OK
    await redis.zadd(user_key, {"s0": far + 3})
    await store.create("new", user_id, "j")
    assert await store.exists("s0")
    assert not await store.exists("s1")
    assert set(await redis.zrange(user_key, 0, -1)) == {"s0", "s2", "new"}


async def test_new_session_is_not_evicted_when_scores_tie(
    redis: Redis, store: RedisSessionStore
) -> None:
    user_id = uuid.uuid4()
    user_key = f"user_sessions:{user_id}"
    for index in range(MAX_SESSIONS):
        await store.create(f"s{index}", user_id, "j")
    far = 10**10
    await redis.zadd(user_key, {"s0": far, "s1": far, "s2": far})
    await store.create("a-new", user_id, "j")
    assert await store.exists("a-new")
    assert await redis.zscore(user_key, "a-new") is not None
    assert await redis.zcard(user_key) == MAX_SESSIONS


async def test_cap_does_not_touch_other_user(redis: Redis, store: RedisSessionStore) -> None:
    user_id, other_id = uuid.uuid4(), uuid.uuid4()
    for index in range(MAX_SESSIONS):
        await store.create(f"other{index}", other_id, "j")
    for index in range(MAX_SESSIONS + 2):
        await store.create(f"s{index}", user_id, "j")
    assert await redis.zcard(f"user_sessions:{user_id}") == MAX_SESSIONS
    assert await redis.zcard(f"user_sessions:{other_id}") == MAX_SESSIONS
    assert all([await store.exists(f"other{index}") for index in range(MAX_SESSIONS)])
