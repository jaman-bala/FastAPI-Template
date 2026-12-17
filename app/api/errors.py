import re
from collections.abc import Mapping
from http import HTTPStatus

import structlog
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import TimeoutError as RedisTimeoutError
from sqlalchemy.exc import InterfaceError, OperationalError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.domain.exceptions import (
    AlreadyExistsError,
    AppError,
    AuthenticationError,
    FileTooLargeError,
    InvalidImageError,
    InvalidOtpError,
    LoginRequiredError,
    NotFoundError,
    OtpDeliveryError,
    PermissionDeniedError,
    RateLimitedError,
    StorageUnavailableError,
    UploadTimeoutError,
    WeakPasswordError,
)
from app.schemas.errors import ErrorResponse, ValidationErrorItem, ValidationErrorResponse

logger = structlog.get_logger(__name__)

STATUS_BY_ERROR: dict[type[AppError], int] = {
    NotFoundError: 404,
    AlreadyExistsError: 409,
    AuthenticationError: 401,
    PermissionDeniedError: 403,
    RateLimitedError: 429,
    WeakPasswordError: 422,
    LoginRequiredError: 422,
    InvalidOtpError: 400,
    OtpDeliveryError: 503,
    FileTooLargeError: 413,
    InvalidImageError: 422,
    UploadTimeoutError: 408,
    StorageUnavailableError: 503,
    AppError: 400,
}

UNAVAILABLE_ERRORS: tuple[type[Exception], ...] = (
    RedisConnectionError,
    RedisTimeoutError,
    OperationalError,
    InterfaceError,
    PoolTimeoutError,
    ConnectionError,
    TimeoutError,
)


def _status_for(exc: AppError) -> int:
    for cls in type(exc).__mro__:
        if cls in STATUS_BY_ERROR:
            return STATUS_BY_ERROR[cls]
    return 400


def error_response(
    status_code: int,
    detail: str,
    code: str,
    request_id: str | None,
    headers: Mapping[str, str] | None = None,
) -> JSONResponse:
    """Тело ошибки строится только из ErrorResponse: ответ и документация не расходятся."""
    body = ErrorResponse(detail=detail, code=code, request_id=request_id)
    return JSONResponse(status_code=status_code, content=body.model_dump(), headers=headers)


def _request_id(request: Request) -> str | None:
    request_id: str | None = getattr(request.state, "request_id", None)
    return request_id


def _http_code(status_code: int) -> str:
    try:
        phrase = HTTPStatus(status_code).phrase
    except ValueError:
        return "http_error"
    return re.sub(r"[^a-z0-9]+", "_", phrase.lower()).strip("_")


def _validation_message(message: str) -> str:
    return message.removeprefix("Value error, ")


def register_exception_handlers(app: FastAPI) -> None:
    @app.exception_handler(AppError)
    async def app_error_handler(request: Request, exc: AppError) -> JSONResponse:
        headers: dict[str, str] = {}
        if isinstance(exc, AuthenticationError):
            headers["WWW-Authenticate"] = "Bearer"
        elif isinstance(exc, RateLimitedError):
            headers["Retry-After"] = str(exc.retry_after)
        return error_response(
            _status_for(exc), exc.message, exc.code, _request_id(request), headers
        )

    @app.exception_handler(StarletteHTTPException)
    async def http_error_handler(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        return error_response(
            exc.status_code,
            str(exc.detail),
            _http_code(exc.status_code),
            _request_id(request),
            exc.headers,
        )

    @app.exception_handler(RequestValidationError)
    async def validation_error_handler(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        body = ValidationErrorResponse(
            detail="Validation error",
            code="validation_error",
            request_id=_request_id(request),
            errors=[
                ValidationErrorItem(
                    loc=list(error["loc"]),
                    msg=_validation_message(error["msg"]),
                    type=error["type"],
                )
                for error in exc.errors()
            ],
        )
        return JSONResponse(status_code=422, content=body.model_dump())

    async def unavailable_handler(request: Request, exc: Exception) -> JSONResponse:
        logger.error("dependency_unavailable", error=type(exc).__name__)
        return error_response(
            503, "Service temporarily unavailable", "service_unavailable", _request_id(request)
        )

    for error_type in UNAVAILABLE_ERRORS:
        app.add_exception_handler(error_type, unavailable_handler)
