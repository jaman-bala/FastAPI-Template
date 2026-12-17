from typing import Any

import pytest
from conftest import BASE_ENV, make_settings
from pydantic import ValidationError
from sqlalchemy import make_url

from app.core.config import Settings

PROD_SAFE = {
    "MODE": "PROD",
    "POSTGRES_PASSWORD": "prod-postgres-password",
    "REDIS_PASSWORD": "prod-redis-password",
    "JWT_SECRET_KEY": "prod-jwt-secret-key-with-enough-length-0123",
}
S3_SAFE = {
    "FILE_STORAGE": "s3",
    "SEAWEEDFS_ACCESS_KEY": "prod-access-key",
    "SEAWEEDFS_SECRET_KEY": "prod-secret-key",
}


def test_prod_with_proper_values_is_accepted() -> None:
    assert make_settings(**PROD_SAFE).MODE == "PROD"
    assert make_settings(**PROD_SAFE, **S3_SAFE).FILE_STORAGE == "s3"


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("POSTGRES_PASSWORD", "change-me-postgres-password"),
        ("REDIS_PASSWORD", "change-me-redis-password"),
        ("JWT_SECRET_KEY", "change-me-jwt-secret-at-least-32-characters-long"),
        ("SEAWEEDFS_ACCESS_KEY", "seaweedfs"),
        ("SEAWEEDFS_SECRET_KEY", "seaweedfs"),
    ],
)
def test_prod_rejects_example_secret_without_leaking_it(name: str, value: str) -> None:
    with pytest.raises(ValidationError) as exc_info:
        make_settings(**{**PROD_SAFE, **S3_SAFE, name: value})
    message = str(exc_info.value)
    assert name in message
    assert value not in message


def test_dev_accepts_example_secrets() -> None:
    settings = make_settings(MODE="DEV", POSTGRES_PASSWORD="change-me-postgres-password")
    assert settings.MODE == "DEV"


def test_prod_rejects_wildcard_cors() -> None:
    with pytest.raises(ValidationError, match="CORS_ORIGINS"):
        make_settings(**PROD_SAFE, CORS_ORIGINS=["*"])


def test_short_jwt_secret_is_not_echoed() -> None:
    secret = "short-secret-value"
    with pytest.raises(ValidationError) as exc_info:
        make_settings(JWT_SECRET_KEY=secret)
    assert secret not in str(exc_info.value)


def test_db_url_with_special_characters() -> None:
    password = "p@ss/w:rd#?%"
    settings = make_settings(POSTGRES_PASSWORD=password)
    rendered = settings.DB_URL.render_as_string(hide_password=False)
    parsed = make_url(rendered)
    assert parsed.password == password
    assert parsed.host == BASE_ENV["POSTGRES_HOST"]
    assert parsed.database == BASE_ENV["POSTGRES_DB"]


def test_missing_mode_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MODE", raising=False)
    values: dict[str, Any] = {key: value for key, value in BASE_ENV.items() if key != "MODE"}
    with pytest.raises(ValidationError, match="MODE"):
        Settings(_env_file=None, **values)


NIKITA_KEY = "nikita-secret-api-key-123"


def test_otp_is_off_by_default() -> None:
    settings = make_settings()
    assert settings.OTP_PROVIDER == "none"
    assert settings.NIKITA_API_KEY is None


@pytest.mark.parametrize("key", [None, "", "   "])
def test_nikita_requires_key(key: str | None) -> None:
    values = {"OTP_PROVIDER": "nikita"}
    if key is not None:
        values["NIKITA_API_KEY"] = key
    with pytest.raises(ValidationError, match="NIKITA_API_KEY"):
        make_settings(**values)


def test_nikita_with_key_and_http_url_is_accepted_outside_prod() -> None:
    settings = make_settings(
        OTP_PROVIDER="nikita", NIKITA_API_KEY=NIKITA_KEY, NIKITA_BASE_URL="http://127.0.0.1:9"
    )
    assert settings.NIKITA_API_KEY is not None
    assert settings.NIKITA_API_KEY.get_secret_value() == NIKITA_KEY


def test_prod_rejects_console_otp() -> None:
    with pytest.raises(ValidationError, match="OTP_PROVIDER=console"):
        make_settings(**PROD_SAFE, OTP_PROVIDER="console")


def test_prod_rejects_http_nikita_url_without_leaking_key() -> None:
    with pytest.raises(ValidationError) as exc_info:
        make_settings(
            **PROD_SAFE,
            OTP_PROVIDER="nikita",
            NIKITA_API_KEY=NIKITA_KEY,
            NIKITA_BASE_URL="http://smspro.nikita.kg",
        )
    message = str(exc_info.value)
    assert "NIKITA_BASE_URL" in message
    assert NIKITA_KEY not in message


def test_prod_accepts_nikita_over_https() -> None:
    settings = make_settings(**PROD_SAFE, OTP_PROVIDER="nikita", NIKITA_API_KEY=NIKITA_KEY)
    assert settings.OTP_PROVIDER == "nikita"


def test_file_storage_is_off_by_default_and_needs_no_keys() -> None:
    settings = make_settings()
    assert settings.FILE_STORAGE == "none"
    assert settings.SEAWEEDFS_ACCESS_KEY is None
    assert settings.SEAWEEDFS_SECRET_KEY is None


@pytest.mark.parametrize("value", [None, "", "   "])
def test_s3_requires_both_keys(value: str | None) -> None:
    values: dict[str, str] = {"FILE_STORAGE": "s3"}
    if value is not None:
        values["SEAWEEDFS_ACCESS_KEY"] = value
        values["SEAWEEDFS_SECRET_KEY"] = value
    with pytest.raises(ValidationError) as exc_info:
        make_settings(**values)
    message = str(exc_info.value)
    assert "SEAWEEDFS_ACCESS_KEY" in message
    assert "SEAWEEDFS_SECRET_KEY" in message


def test_s3_names_only_the_missing_key() -> None:
    with pytest.raises(ValidationError) as exc_info:
        make_settings(FILE_STORAGE="s3", SEAWEEDFS_ACCESS_KEY="access-key")
    message = str(exc_info.value)
    assert "SEAWEEDFS_SECRET_KEY" in message
    assert "SEAWEEDFS_ACCESS_KEY" not in message


def test_prod_without_file_storage_ignores_example_storage_keys() -> None:
    settings = make_settings(
        **PROD_SAFE, SEAWEEDFS_ACCESS_KEY="seaweedfs", SEAWEEDFS_SECRET_KEY="seaweedfs"
    )
    assert settings.FILE_STORAGE == "none"
