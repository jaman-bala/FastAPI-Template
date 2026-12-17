from pydantic import BaseModel, Field


class PageParams(BaseModel):
    limit: int = Field(default=20, ge=1, le=100, description="Сколько записей вернуть")
    offset: int = Field(default=0, ge=0, le=1_000_000, description="Сколько записей пропустить")


class Page[T](BaseModel):
    items: list[T]
    total: int = Field(description="Всего записей")
    limit: int
    offset: int
