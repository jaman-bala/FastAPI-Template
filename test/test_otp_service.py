"""OtpService с настоящим Redis и фиктивным провайдером."""

import asyncio
import uuid
from enum import StrEnum

import pytest
from fastapi import FastAPI
from redis.asyncio import Redis

from app.domain.exceptions import RateLimitedError
from app.infrastructure.otp_store import RedisOtpStore
from app.infrastructure.rate_limiter import RedisRateLimiter
from app.services.otp_service import MAX_VERIFY_ATTEMPTS, SENDS_PER_HOUR, OtpService
from app.services.ports import OtpPurpose

PHONE = "+996700000501"
PURPOSE = OtpPurpose.PASSWORD_RESET


class FakeProvider:
    """Каждая отправка даёт новый код; проверка может «думать», чтобы запросы пересекались."""

    def __init__(self) -> None:
        self.codes: dict[str, str] = {}
        self.last_code = ""
        self.verify_calls = 0
        self.verify_delay = 0.0

    async def send(self, phone: str) -> str:
        token = uuid.uuid4().hex
        self.last_code = f"{len(self.codes) + 100000}"
        self.codes[token] = self.last_code
        return token

    async def verify(self, token: str, code: str) -> bool:
        self.verify_calls += 1
        await asyncio.sleep(self.verify_delay)
        return self.codes.get(token) == code


@pytest.fixture
def redis(app: FastAPI, clean_redis: None) -> Redis:
    client: Redis = app.state.redis
    return client


@pytest.fixture
def provider() -> FakeProvider:
    return FakeProvider()


@pytest.fixture
def service(redis: Redis, provider: FakeProvider) -> OtpService:
    return OtpService(provider, RedisOtpStore(redis, ttl_seconds=300), RedisRateLimiter(redis))


async def test_correct_code_works_once(service: OtpService, provider: FakeProvider) -> None:
    await service.send(PURPOSE, PHONE)
    assert await service.verify(PURPOSE, PHONE, provider.last_code)
    assert not await service.verify(PURPOSE, PHONE, provider.last_code)


async def test_store_has_ttl(service: OtpService, redis: Redis) -> None:
    await service.send(PURPOSE, PHONE)
    assert 0 < await redis.ttl(f"otp:{PURPOSE}:{PHONE}") <= 300


async def test_wrong_code_and_no_code(service: OtpService, provider: FakeProvider) -> None:
    assert not await service.verify(PURPOSE, PHONE, "000000")
    # Без отправки провайдер не спрашиваем
    assert provider.verify_calls == 0
    await service.send(PURPOSE, PHONE)
    assert not await service.verify(PURPOSE, PHONE, "000000")
    assert await service.verify(PURPOSE, PHONE, provider.last_code)


async def test_attempts_exhausted_then_correct_code_fails(
    service: OtpService, provider: FakeProvider, redis: Redis
) -> None:
    await service.send(PURPOSE, PHONE)
    for _ in range(MAX_VERIFY_ATTEMPTS):
        assert not await service.verify(PURPOSE, PHONE, "000000")
    assert not await service.verify(PURPOSE, PHONE, provider.last_code)
    assert provider.verify_calls == MAX_VERIFY_ATTEMPTS
    assert await redis.exists(f"otp:{PURPOSE}:{PHONE}") == 0


async def test_parallel_attempts_do_not_exceed_limit(
    service: OtpService, provider: FakeProvider
) -> None:
    await service.send(PURPOSE, PHONE)
    provider.verify_delay = 0.05
    results = await asyncio.gather(*(service.verify(PURPOSE, PHONE, "000000") for _ in range(20)))
    assert not any(results)
    assert provider.verify_calls == MAX_VERIFY_ATTEMPTS


async def test_parallel_correct_codes_single_winner(
    service: OtpService, provider: FakeProvider
) -> None:
    await service.send(PURPOSE, PHONE)
    provider.verify_delay = 0.05
    results = await asyncio.gather(
        *(service.verify(PURPOSE, PHONE, provider.last_code) for _ in range(MAX_VERIFY_ATTEMPTS))
    )
    assert results.count(True) == 1


class OtherPurpose(StrEnum):
    CONFIRM_PAYMENT = "confirm_payment"


async def test_purposes_are_isolated(service: OtpService, provider: FakeProvider) -> None:
    # В шаблоне одна цель; своя цель проекта ведёт себя как этот член другого перечисления
    other: OtpPurpose = OtherPurpose.CONFIRM_PAYMENT  # type: ignore[assignment]
    await service.send(PURPOSE, PHONE)
    code = provider.last_code
    assert not await service.verify(other, PHONE, code)
    assert await service.verify(PURPOSE, PHONE, code)


async def test_new_send_replaces_old_code(service: OtpService, provider: FakeProvider) -> None:
    await service.send(PURPOSE, PHONE)
    old = provider.last_code
    for _ in range(MAX_VERIFY_ATTEMPTS - 1):
        assert not await service.verify(PURPOSE, PHONE, "000000")
    await service.send(PURPOSE, PHONE)
    assert not await service.verify(PURPOSE, PHONE, old)
    # Счётчик попыток тоже новый: после одной неудачи с новым кодом попытки ещё есть
    assert await service.verify(PURPOSE, PHONE, provider.last_code)


async def test_cooldown_does_not_spend_hourly_quota(service: OtpService, redis: Redis) -> None:
    await service.check_send_limits(PURPOSE, PHONE)
    for _ in range(3):
        with pytest.raises(RateLimitedError) as exc_info:
            await service.check_send_limits(PURPOSE, PHONE)
        assert 1 <= exc_info.value.retry_after <= 60
    assert await redis.get(f"ratelimit:otp:hourly:{PURPOSE}:{PHONE}") == "1"


async def test_hourly_limit(service: OtpService, redis: Redis) -> None:
    cooldown_key = f"ratelimit:otp:cooldown:{PURPOSE}:{PHONE}"
    for _ in range(SENDS_PER_HOUR):
        await service.check_send_limits(PURPOSE, PHONE)
        # Минута прошла
        await redis.delete(cooldown_key)
    with pytest.raises(RateLimitedError) as exc_info:
        await service.check_send_limits(PURPOSE, PHONE)
    assert 60 < exc_info.value.retry_after <= 3600
    # Другой номер не задет
    await service.check_send_limits(PURPOSE, "+996700000502")
