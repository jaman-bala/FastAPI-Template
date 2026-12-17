from app.services.ports import OtpProvider, OtpPurpose, OtpStore, RateLimiter

SEND_COOLDOWN_SECONDS = 60
SENDS_PER_HOUR = 5
MAX_VERIFY_ATTEMPTS = 5


class OtpService:
    """Коды по SMS для любой операции: своя операция = свой OtpPurpose."""

    def __init__(self, provider: OtpProvider, store: OtpStore, limiter: RateLimiter) -> None:
        self._provider = provider
        self._store = store
        self._limiter = limiter

    async def check_send_limits(self, purpose: OtpPurpose, phone: str) -> None:
        """Превышен лимит -> RateLimitedError. Отдельно от send: отправка идёт в фоне,
        а об отказе клиент должен узнать в ответе."""
        # Сначала пауза между отправками: отклонённый ею запрос не тратит часовой лимит
        await self._limiter.hit(f"otp:cooldown:{purpose}:{phone}", 1, SEND_COOLDOWN_SECONDS)
        await self._limiter.hit(f"otp:hourly:{purpose}:{phone}", SENDS_PER_HOUR, 3600)

    async def send(self, purpose: OtpPurpose, phone: str) -> None:
        """Новый код заменяет прежний. Сбой шлюза -> OtpDeliveryError."""
        token = await self._provider.send(phone)
        await self._store.save(purpose, phone, token)

    async def verify(self, purpose: OtpPurpose, phone: str, code: str) -> bool:
        """True один раз на код. Сбой шлюза -> OtpDeliveryError."""
        token = await self._store.take_attempt(purpose, phone, MAX_VERIFY_ATTEMPTS)
        if token is None:
            return False
        if not await self._provider.verify(token, code):
            return False
        # Два параллельных запроса с верным кодом: проходит только один
        return await self._store.consume(purpose, phone, token)
