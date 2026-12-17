import asyncio
import time

import structlog

from app.domain.exceptions import InvalidOtpError
from app.domain.password_policy import ensure_password_allowed
from app.services.auth_service import LoginLimits, login_key
from app.services.otp_service import OtpService
from app.services.ports import (
    OtpPurpose,
    PasswordHasher,
    RateLimiter,
    SessionStore,
    UserRepository,
)

logger = structlog.get_logger(__name__)

INVALID_OTP_MESSAGE = "Invalid or expired code"
# Не меньше задержки шлюза при проверке кода: см. confirm
MIN_FAILED_CONFIRM_SECONDS = 1.0


class PasswordResetService:
    """Сброс забытого пароля кодом из SMS."""

    def __init__(
        self,
        users: UserRepository,
        otp: OtpService,
        sessions: SessionStore,
        passwords: PasswordHasher,
        limiter: RateLimiter,
        limits: LoginLimits,
    ) -> None:
        self._users = users
        self._otp = otp
        self._sessions = sessions
        self._passwords = passwords
        self._limiter = limiter
        self._limits = limits

    async def request(self, phone: str, client_ip: str) -> bool:
        """True: номер есть и активен, код нужно отправить (send_code, в фоне).
        Лимиты одни и те же для любых номеров: по отказу нельзя узнать, есть ли номер в базе."""
        await self._hit_ip_limit(client_ip)
        await self._otp.check_send_limits(OtpPurpose.PASSWORD_RESET, phone)
        user = await self._users.get_by_phone(phone)
        return user is not None and user.is_active

    async def send_code(self, phone: str) -> None:
        """Без БД: выполняется в фоне, после того как сессия запроса закрыта."""
        await self._otp.send(OtpPurpose.PASSWORD_RESET, phone)

    async def confirm(self, phone: str, code: str, new_password: str, client_ip: str) -> None:
        started = time.monotonic()
        try:
            await self._confirm(phone, code, new_password, client_ip)
        except Exception:
            # Код проверяет шлюз, только если он отправлялся, то есть номер есть в базе.
            # Без выравнивания время ответа выдало бы зарегистрированные номера
            elapsed = time.monotonic() - started
            await asyncio.sleep(max(MIN_FAILED_CONFIRM_SECONDS - elapsed, 0))
            raise

    async def _confirm(self, phone: str, code: str, new_password: str, client_ip: str) -> None:
        await self._hit_ip_limit(client_ip)
        # До проверки кода: слабый пароль не должен сжигать код из SMS
        ensure_password_allowed(new_password, phone, None)
        # До запросов в БД: пока ждём шлюз, соединение из пула не занято
        if not await self._otp.verify(OtpPurpose.PASSWORD_RESET, phone, code):
            raise InvalidOtpError(INVALID_OTP_MESSAGE)

        found = await self._users.get_by_phone(phone)
        user = await self._users.get_for_update(found.id) if found else None
        # Телефон сверяется по заблокированной строке: админ мог сменить его параллельно
        if user is None or not user.is_active or user.phone != phone:
            raise InvalidOtpError(INVALID_OTP_MESSAGE)
        ensure_password_allowed(new_password, phone, user.email)
        user.hashed_password = await self._passwords.hash(new_password)
        await self._users.save(user)
        await self._sessions.revoke_all(user.id)
        # Иначе пользователь, упёршийся в лимит попыток входа, не вошёл бы и с новым паролем
        for login in (phone, user.email):
            if login is not None:
                await self._limiter.reset(login_key(login))
        logger.info("user_password_reset", user_id=str(user.id))

    async def _hit_ip_limit(self, client_ip: str) -> None:
        limits = self._limits
        await self._limiter.hit(
            f"password_reset:ip:{client_ip}", limits.per_ip, limits.window_seconds
        )
