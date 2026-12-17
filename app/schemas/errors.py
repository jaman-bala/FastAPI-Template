from pydantic import BaseModel, ConfigDict, Field


class ErrorResponse(BaseModel):
    """Тело любой ошибки. Фронтенд переводит по code, detail не разбирает."""

    detail: str = Field(description="Текст для разработчика", examples=["Invalid credentials"])
    code: str = Field(description="Машинный код ошибки", examples=["invalid_credentials"])
    request_id: str | None = Field(
        description="Id запроса, тот же что в X-Request-ID: показать пользователю для поддержки",
        examples=["0f9c3b7e2a8d4c1b9e6f5a4d3c2b1a09"],
    )


class ValidationErrorItem(BaseModel):
    loc: list[str | int] = Field(description="Путь к полю", examples=[["body", "phone"]])
    msg: str = Field(
        description="Текст для разработчика",
        examples=["Invalid phone number, use international format: +<country><number>"],
    )
    type: str = Field(description="Машинный тип ошибки поля", examples=["invalid_phone"])


class ValidationErrorResponse(ErrorResponse):
    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "detail": "Validation error",
                    "code": "validation_error",
                    "request_id": "0f9c3b7e2a8d4c1b9e6f5a4d3c2b1a09",
                    "errors": [
                        {
                            "loc": ["body", "phone"],
                            "msg": "Invalid phone number, use international format: "
                            "+<country><number>",
                            "type": "invalid_phone",
                        }
                    ],
                }
            ]
        }
    )

    errors: list[ValidationErrorItem]
