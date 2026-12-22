class AppError(Exception):
    """Базовая ошибка приложения. HTTP-код назначает слой API по типу исключения."""

    code = "app_error"

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class NotFoundError(AppError):
    code = "not_found"


class AlreadyExistsError(AppError):
    code = "already_exists"


class AuthenticationError(AppError):
    code = "authentication_failed"


class InvalidCredentialsError(AuthenticationError):
    code = "invalid_credentials"


class PermissionDeniedError(AppError):
    code = "permission_denied"


class RateLimitedError(AppError):
    code = "rate_limited"

    def __init__(self, message: str, retry_after: int) -> None:
        super().__init__(message)
        self.retry_after = retry_after


class UserNotFoundError(NotFoundError):
    code = "user_not_found"


class NoteNotFoundError(NotFoundError):
    code = "note_not_found"


class PhoneAlreadyExistsError(AlreadyExistsError):
    code = "phone_already_exists"


class EmailAlreadyExistsError(AlreadyExistsError):
    code = "email_already_exists"


class LoginRequiredError(AppError):
    code = "login_required"


class WrongPasswordError(AppError):
    """Неверный текущий пароль при смене своего. Не AuthenticationError: на 401 фронтенд
    решил бы, что истёк токен."""

    code = "wrong_current_password"


class WeakPasswordError(AppError):
    code = "weak_password"


class InvalidOtpError(AppError):
    """Неверный, истёкший, не запрошенный или исчерпанный код: причина одна для всех, иначе
    по ней можно узнать, отправлялся ли код на номер."""

    code = "invalid_otp"


class OtpDeliveryError(AppError):
    """SMS-шлюз не ответил или ответил ошибкой."""

    code = "otp_unavailable"


class FileTooLargeError(AppError):
    code = "file_too_large"


class InvalidImageError(AppError):
    code = "invalid_image"


class UploadTimeoutError(AppError):
    code = "upload_timeout"


class StorageUnavailableError(AppError):
    code = "storage_unavailable"
