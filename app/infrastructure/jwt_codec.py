import uuid
from datetime import UTC, datetime, timedelta

import jwt

from app.core.config import Settings
from app.domain.exceptions import AuthenticationError
from app.services.ports import INVALID_TOKEN_MESSAGE, TokenClaims, TokenType

ALGORITHM = "HS256"
AUDIENCE = "backend-api"
REQUIRED_CLAIMS = ["sub", "sid", "jti", "type", "iat", "exp", "iss", "aud"]


class JwtTokenCodec:
    def __init__(self, settings: Settings) -> None:
        self._key = settings.JWT_SECRET_KEY.get_secret_value()
        self._issuer = settings.PROJECT_NAME
        self._lifetimes = {
            TokenType.ACCESS: timedelta(minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES),
            TokenType.REFRESH: timedelta(days=settings.REFRESH_TOKEN_EXPIRE_DAYS),
        }

    def encode(self, claims: TokenClaims) -> str:
        now = datetime.now(UTC)
        payload = {
            "sub": str(claims.user_id),
            "sid": claims.session_id,
            "jti": claims.jti,
            "type": claims.type.value,
            "iat": now,
            "exp": now + self._lifetimes[claims.type],
            "iss": self._issuer,
            "aud": AUDIENCE,
        }
        return jwt.encode(payload, self._key, algorithm=ALGORITHM)

    def decode(self, token: str, expected_type: TokenType) -> TokenClaims:
        try:
            payload = jwt.decode(
                token,
                self._key,
                algorithms=[ALGORITHM],
                audience=AUDIENCE,
                issuer=self._issuer,
                options={"require": REQUIRED_CLAIMS},
            )
            subject, session_id, jti = payload["sub"], payload["sid"], payload["jti"]
            if payload["type"] != expected_type.value:
                raise ValueError("unexpected token type")
            if not all(isinstance(value, str) for value in (subject, session_id, jti)):
                raise ValueError("sub, sid and jti must be strings")
            user_id = uuid.UUID(subject)
        except (jwt.PyJWTError, ValueError) as exc:
            raise AuthenticationError(INVALID_TOKEN_MESSAGE) from exc
        return TokenClaims(user_id=user_id, session_id=session_id, jti=jti, type=expected_type)
