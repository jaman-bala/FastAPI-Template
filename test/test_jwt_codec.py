import base64
import json
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import jwt
import pytest
from conftest import BASE_ENV, make_settings

from app.domain.exceptions import AuthenticationError
from app.infrastructure.jwt_codec import AUDIENCE, REQUIRED_CLAIMS, JwtTokenCodec
from app.services.ports import TokenClaims, TokenType

SETTINGS = make_settings()
SECRET = BASE_ENV["JWT_SECRET_KEY"]
CODEC = JwtTokenCodec(SETTINGS)


def _payload(**overrides: Any) -> dict[str, Any]:
    now = datetime.now(UTC)
    payload: dict[str, Any] = {
        "sub": str(uuid.uuid4()),
        "sid": uuid.uuid4().hex,
        "jti": uuid.uuid4().hex,
        "type": "access",
        "iat": now,
        "exp": now + timedelta(hours=1),
        "iss": SETTINGS.PROJECT_NAME,
        "aud": AUDIENCE,
    }
    payload.update(overrides)
    return payload


def _sign(payload: dict[str, Any], key: str = SECRET, algorithm: str = "HS256") -> str:
    return jwt.encode(payload, key, algorithm=algorithm)


def _b64(data: dict[str, Any]) -> str:
    raw = json.dumps(data, default=str).encode()
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def test_roundtrip() -> None:
    claims = TokenClaims(uuid.uuid4(), "sid", "jti", TokenType.REFRESH)
    assert CODEC.decode(CODEC.encode(claims), TokenType.REFRESH) == claims


def test_payload_has_no_role_or_permissions() -> None:
    token = CODEC.encode(TokenClaims(uuid.uuid4(), "sid", "jti", TokenType.ACCESS))
    payload = jwt.decode(token, options={"verify_signature": False})
    assert set(payload) == set(REQUIRED_CLAIMS)


def test_well_formed_token_accepted() -> None:
    payload = _payload()
    claims = CODEC.decode(_sign(payload), TokenType.ACCESS)
    assert str(claims.user_id) == payload["sub"]


def _none_alg_token() -> str:
    payload = _payload(iat=0, exp=int(datetime.now(UTC).timestamp()) + 3600)
    return f"{_b64({'alg': 'none', 'typ': 'JWT'})}.{_b64(payload)}."


@pytest.mark.parametrize(
    "token",
    [
        pytest.param(_sign(_payload(exp=datetime.now(UTC) - timedelta(seconds=1))), id="expired"),
        pytest.param(_sign(_payload(aud="other-api")), id="wrong-aud"),
        pytest.param(_sign(_payload(iss="Other Project")), id="wrong-iss"),
        pytest.param(_sign(_payload(), key="another-secret-key-at-least-32-chars"), id="wrong-key"),
        pytest.param(_none_alg_token(), id="alg-none"),
        pytest.param(_sign(_payload(), algorithm="HS512"), id="hs512-same-key"),
        pytest.param(_sign(_payload(sub="not-a-uuid")), id="sub-not-uuid"),
        pytest.param(_sign(_payload(sub=123)), id="sub-not-string"),
        pytest.param(_sign(_payload(sid=123)), id="sid-not-string"),
        pytest.param(_sign(_payload(jti=["x"])), id="jti-not-string"),
        pytest.param(_sign(_payload(type="refresh")), id="wrong-type"),
        pytest.param("garbage", id="garbage"),
        pytest.param("", id="empty"),
        pytest.param("a.b.c", id="three-garbage-parts"),
    ],
)
def test_invalid_tokens_rejected(token: str) -> None:
    with pytest.raises(AuthenticationError, match="Invalid or expired token"):
        CODEC.decode(token, TokenType.ACCESS)


@pytest.mark.parametrize("claim", REQUIRED_CLAIMS)
def test_each_required_claim(claim: str) -> None:
    payload = _payload()
    del payload[claim]
    with pytest.raises(AuthenticationError):
        CODEC.decode(_sign(payload), TokenType.ACCESS)
