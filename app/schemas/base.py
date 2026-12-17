from pydantic import BaseModel, ConfigDict


class RequestModel(BaseModel):
    """Тело запроса: неизвестные поля дают 422, а не молча отбрасываются."""

    model_config = ConfigDict(extra="forbid")
