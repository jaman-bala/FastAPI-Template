import uuid
from dataclasses import dataclass

import structlog

from app.domain.exceptions import AuthenticationError, InvalidCredentialsError
from app.domain.users import User
from app.services.ports import (
    INVALID_TOKEN_MESSAGE,
    PasswordHasher,
    RateLimiter,
    RotationResult,
    SessionStore,
    TokenClaims,
    TokenCodec,
    TokenType,
    UserReader,
)

logger = structlog.get_logger(__name__)

INVALID_CREDENTIALS_MESSAGE = "Invalid credentials"


def login_key(login: str) -> str:
    return f"login:account:{login}"


@dataclass(frozen=True, slots=True)
class TokenPair:
    access_token: str
    refresh_token: str


@dataclass(frozen=True, slots=True)
class Principal:
    user: User
    session_id: str


@dataclass(frozen=True, slots=True)
class LoginLimits:
    per_account: int
    per_ip: int
    window_seconds: int


class AuthService:
    def __init__(
        self,
        users: UserReader,
        sessions: SessionStore,
        tokens: TokenCodec,
        passwords: PasswordHasher,
        limiter: RateLimiter,
        limits: LoginLimits,
    ) -> None:
        self._users = users
        self._sessions = sessions
        self._tokens = tokens
        self._passwords = passwords
        self._limiter = limiter
        self._limits = limits

    async def login(self, login: str, password: str, client_ip: str) -> TokenPair:
        limits = self._limits
        await self._limiter.hit(f"login:ip:{client_ip}", limits.per_ip, limits.window_seconds)
        account_key = login_key(login)
        await self._limiter.hit(account_key, limits.per_account, limits.window_seconds)

        user = await self._users.get_by_login(login)
        verified = await self._passwords.verify(password, user.hashed_password if user else None)
        if user is None or not verified or not user.is_active:
            raise InvalidCredentialsError(INVALID_CREDENTIALS_MESSAGE)

        await self._limiter.reset(account_key)
        session_id = uuid.uuid4().hex
        refresh_jti = uuid.uuid4().hex
        await self._sessions.create(session_id, user.id, refresh_jti)
        return self._issue(user.id, session_id, refresh_jti)

    async def refresh(self, refresh_token: str) -> TokenPair:
        claims = self._tokens.decode(refresh_token, TokenType.REFRESH)
        user = await self._users.get(claims.user_id)
        if user is None or not user.is_active:
            await self._sessions.revoke_all(claims.user_id)
            raise AuthenticationError(INVALID_TOKEN_MESSAGE)

        new_jti = uuid.uuid4().hex
        result = await self._sessions.rotate(claims.session_id, claims.user_id, claims.jti, new_jti)
        if result is RotationResult.REUSED:
            logger.warning(
                "refresh_token_reused", user_id=str(claims.user_id), session_id=claims.session_id
            )
        if result is not RotationResult.OK:
            raise AuthenticationError(INVALID_TOKEN_MESSAGE)
        return self._issue(claims.user_id, claims.session_id, new_jti)

    async def logout(self, refresh_token: str) -> None:
        try:
            claims = self._tokens.decode(refresh_token, TokenType.REFRESH)
        except AuthenticationError:
            return
        await self._sessions.revoke(claims.session_id, claims.user_id)

    async def logout_all(self, principal: Principal) -> None:
        await self._sessions.revoke_all(principal.user.id)

    async def authenticate(self, access_token: str) -> Principal:
        claims = self._tokens.decode(access_token, TokenType.ACCESS)
        if not await self._sessions.exists(claims.session_id):
            raise AuthenticationError(INVALID_TOKEN_MESSAGE)
        user = await self._users.get(claims.user_id)
        if user is None or not user.is_active:
            raise AuthenticationError(INVALID_TOKEN_MESSAGE)
        return Principal(user=user, session_id=claims.session_id)

    def _issue(self, user_id: uuid.UUID, session_id: str, refresh_jti: str) -> TokenPair:
        access = TokenClaims(user_id, session_id, uuid.uuid4().hex, TokenType.ACCESS)
        refresh = TokenClaims(user_id, session_id, refresh_jti, TokenType.REFRESH)
        return TokenPair(
            access_token=self._tokens.encode(access), refresh_token=self._tokens.encode(refresh)
        )
