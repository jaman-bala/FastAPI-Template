from functools import lru_cache
from typing import Literal, Self

from pydantic import Field, PositiveInt, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import URL


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=True,
        extra="ignore",
        hide_input_in_errors=True,
    )

    PROJECT_NAME: str = Field(default="Backend Template", description="Название проекта")
    PROJECT_VERSION: str = Field(default="1.0.0", description="Версия проекта")
    # Без значения по умолчанию: забытый MODE не должен открыть документацию в PROD
    MODE: Literal["PROD", "DEV", "test"] = Field(description="Режим работы")

    POSTGRES_HOST: str = Field(description="Хост базы данных")
    POSTGRES_PORT: int = Field(ge=1, le=65535, description="Порт базы данных")
    POSTGRES_USER: str = Field(description="Пользователь базы данных")
    POSTGRES_PASSWORD: SecretStr = Field(description="Пароль базы данных")
    POSTGRES_DB: str = Field(description="Название базы данных")
    DB_POOL_SIZE: PositiveInt = Field(default=10, description="Размер пула соединений")
    DB_MAX_OVERFLOW: int = Field(default=10, ge=0, description="Соединения сверх пула")
    DB_STATEMENT_TIMEOUT_SECONDS: PositiveInt = Field(
        default=30, description="Предел времени одного SQL-запроса, с"
    )

    REDIS_HOST: str = Field(description="Хост Redis")
    REDIS_PORT: int = Field(ge=1, le=65535, description="Порт Redis")
    REDIS_PASSWORD: SecretStr = Field(description="Пароль Redis")

    JWT_SECRET_KEY: SecretStr = Field(description="Секретный ключ для JWT")
    ACCESS_TOKEN_EXPIRE_MINUTES: PositiveInt = Field(description="Время жизни access token, мин")
    REFRESH_TOKEN_EXPIRE_DAYS: PositiveInt = Field(description="Время жизни refresh token, дни")
    MAX_SESSIONS_PER_USER: PositiveInt = Field(
        default=10, description="Сессий на одного пользователя"
    )

    LOGIN_MAX_ATTEMPTS_PER_ACCOUNT: PositiveInt = Field(
        default=10, description="Попыток входа на один телефон или email за окно"
    )
    LOGIN_MAX_ATTEMPTS_PER_IP: PositiveInt = Field(
        default=50, description="Попыток входа с одного IP за окно"
    )
    LOGIN_WINDOW_SECONDS: PositiveInt = Field(default=900, description="Окно лимита входа, с")

    CORS_ORIGINS: list[str] = Field(
        default=["http://localhost:5173", "http://localhost:8080"],
        description="Разрешенные CORS origins",
    )
    MAX_REQUEST_BODY_KB: PositiveInt = Field(
        default=1024,
        description="Максимальный размер тела запроса, KB (кроме загрузки файлов)",
    )

    FILE_STORAGE: Literal["none", "s3"] = Field(
        default="none", description="Хранилище файлов: none (выключено), s3 (SeaweedFS)"
    )
    MAX_FILE_SIZE_MB: PositiveInt = Field(default=5, description="Максимальный размер файла, MB")

    # SeaweedFS через S3-совместимый API (weed s3, порт 8333 по умолчанию)
    SEAWEEDFS_S3_ENDPOINT: str = Field(
        default="http://localhost:8333", description="SeaweedFS S3 endpoint"
    )
    SEAWEEDFS_ACCESS_KEY: str | None = Field(default=None, description="SeaweedFS S3 access key")
    SEAWEEDFS_SECRET_KEY: SecretStr | None = Field(
        default=None, description="SeaweedFS S3 secret key"
    )
    SEAWEEDFS_REGION: str = Field(default="us-east-1", description="Регион для подписи S3-запросов")
    SEAWEEDFS_BUCKET_NAME: str = Field(default="avatars", description="SeaweedFS bucket name")
    SEAWEEDFS_PUBLIC_URL: str = Field(
        default="http://localhost:8333", description="Публичный URL SeaweedFS"
    )
    AVATAR_URL_TTL_SECONDS: PositiveInt = Field(
        default=3600, description="Срок жизни ссылки на аватар, с"
    )

    OTP_PROVIDER: Literal["none", "console", "nikita"] = Field(
        default="none", description="OTP по SMS: none (выключен), console (код в лог), nikita"
    )
    NIKITA_API_KEY: SecretStr | None = Field(default=None, description="API-ключ smspro.nikita.kg")
    NIKITA_BASE_URL: str = Field(default="https://smspro.nikita.kg", description="Адрес API Никиты")
    OTP_TTL_MINUTES: PositiveInt = Field(
        default=5, description="Срок жизни кода, мин; равен сроку в кабинете Никиты"
    )

    @field_validator("JWT_SECRET_KEY")
    @classmethod
    def validate_jwt_secret(cls, v: SecretStr) -> SecretStr:
        if len(v.get_secret_value()) < 32:
            raise ValueError("JWT_SECRET_KEY must be at least 32 characters long")
        return v

    @field_validator("NIKITA_API_KEY", "SEAWEEDFS_SECRET_KEY")
    @classmethod
    def blank_key_is_missing(cls, v: SecretStr | None) -> SecretStr | None:
        if v is None or not v.get_secret_value().strip():
            return None
        return v

    @field_validator("SEAWEEDFS_ACCESS_KEY")
    @classmethod
    def blank_access_key_is_missing(cls, v: str | None) -> str | None:
        if v is None or not v.strip():
            return None
        return v

    @model_validator(mode="after")
    def validate_otp(self) -> Self:
        if self.OTP_PROVIDER == "nikita" and self.NIKITA_API_KEY is None:
            raise ValueError("NIKITA_API_KEY is required when OTP_PROVIDER=nikita")
        if self.MODE != "PROD":
            return self
        if self.OTP_PROVIDER == "console":
            raise ValueError("OTP_PROVIDER=console is not allowed in PROD")
        # Ключ уходит в заголовке каждого запроса
        if self.OTP_PROVIDER == "nikita" and not self.NIKITA_BASE_URL.startswith("https://"):
            raise ValueError("NIKITA_BASE_URL must use https in PROD")
        return self

    @model_validator(mode="after")
    def validate_file_storage(self) -> Self:
        if self.FILE_STORAGE == "none":
            return self
        missing = [
            name
            for name, value in (
                ("SEAWEEDFS_ACCESS_KEY", self.SEAWEEDFS_ACCESS_KEY),
                ("SEAWEEDFS_SECRET_KEY", self.SEAWEEDFS_SECRET_KEY),
            )
            if value is None
        ]
        if missing:
            raise ValueError(f"{', '.join(missing)} required when FILE_STORAGE=s3")
        return self

    @model_validator(mode="after")
    def validate_prod(self) -> Self:
        if self.MODE != "PROD":
            return self
        if "*" in self.CORS_ORIGINS:
            raise ValueError("CORS_ORIGINS must not contain '*' in PROD")
        secrets = {
            "POSTGRES_PASSWORD": self.POSTGRES_PASSWORD.get_secret_value(),
            "REDIS_PASSWORD": self.REDIS_PASSWORD.get_secret_value(),
            "JWT_SECRET_KEY": self.JWT_SECRET_KEY.get_secret_value(),
        }
        if self.FILE_STORAGE == "s3" and self.SEAWEEDFS_ACCESS_KEY and self.SEAWEEDFS_SECRET_KEY:
            secrets["SEAWEEDFS_ACCESS_KEY"] = self.SEAWEEDFS_ACCESS_KEY
            secrets["SEAWEEDFS_SECRET_KEY"] = self.SEAWEEDFS_SECRET_KEY.get_secret_value()
        weak = [
            name
            for name, value in secrets.items()
            if value.startswith("change-me") or value == "seaweedfs"
        ]
        if weak:
            raise ValueError(f"Example secrets are not allowed in PROD: {', '.join(weak)}")
        return self

    @property
    def DB_URL(self) -> URL:
        return URL.create(
            drivername="postgresql+asyncpg",
            username=self.POSTGRES_USER,
            password=self.POSTGRES_PASSWORD.get_secret_value(),
            host=self.POSTGRES_HOST,
            port=self.POSTGRES_PORT,
            database=self.POSTGRES_DB,
        )


@lru_cache
def get_settings() -> Settings:
    return Settings()
