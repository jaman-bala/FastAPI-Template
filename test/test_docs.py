import re

from conftest import make_settings
from httpx import ASGITransport, AsyncClient

from app.api.docs import SCALAR_JS_URL
from app.main import create_app

PROD_VALUES = {
    "MODE": "PROD",
    "POSTGRES_PASSWORD": "prod-postgres-password",
    "REDIS_PASSWORD": "prod-redis-password",
    "JWT_SECRET_KEY": "prod-jwt-secret-key-with-enough-length-0123",
}
S3_VALUES = {
    "MODE": "DEV",
    "FILE_STORAGE": "s3",
    "SEAWEEDFS_ACCESS_KEY": "test-access-key",
    "SEAWEEDFS_SECRET_KEY": "test-secret-key",
}


def _client(mode_values: dict[str, str]) -> AsyncClient:
    # Для /docs и /openapi.json БД и Redis не нужны, lifespan не запускаем
    app = create_app(make_settings(**mode_values))
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


async def test_docs_available_in_dev() -> None:
    async with _client({"MODE": "DEV"}) as client:
        docs = await client.get("/docs")
        openapi = await client.get("/openapi.json")
    assert docs.status_code == 200
    assert SCALAR_JS_URL in docs.text
    assert openapi.status_code == 200
    assert "/docs" not in openapi.json()["paths"]


async def test_docs_hidden_in_prod() -> None:
    async with _client(PROD_VALUES) as client:
        docs = await client.get("/docs")
        openapi = await client.get("/openapi.json")
    assert docs.status_code == 404
    assert openapi.status_code == 404


async def test_request_id_generated() -> None:
    async with _client({"MODE": "DEV"}) as client:
        response = await client.get("/health/live")
    assert re.fullmatch(r"[0-9a-f]{32}", response.headers["X-Request-ID"])


async def test_request_id_echoed() -> None:
    async with _client({"MODE": "DEV"}) as client:
        response = await client.get("/health/live", headers={"X-Request-ID": "abc-123"})
    assert response.headers["X-Request-ID"] == "abc-123"


async def test_malformed_request_id_replaced() -> None:
    async with _client({"MODE": "DEV"}) as client:
        response = await client.get(
            "/health/live", headers={"X-Request-ID": "bad id\twith spaces" + "x" * 80}
        )
    request_id = response.headers["X-Request-ID"]
    assert re.fullmatch(r"[0-9a-f]{32}", request_id)


async def test_openapi_uses_own_error_schemas() -> None:
    async with _client({"MODE": "DEV"}) as client:
        schema = (await client.get("/openapi.json")).json()
    components = schema["components"]["schemas"]
    assert "HTTPValidationError" not in components
    assert "ValidationError" not in components

    responses = schema["paths"]["/api/v1/auth/login"]["post"]["responses"]

    def ref(status: str) -> str:
        result: str = responses[status]["content"]["application/json"]["schema"]["$ref"]
        return result.rsplit("/", 1)[-1]

    assert ref("422") == "ValidationErrorResponse"
    for status in ("401", "429", "500", "503"):
        assert ref(status) == "ErrorResponse"
    assert "Retry-After" in responses["429"]["headers"]


async def test_openapi_users_errors() -> None:
    async with _client({"MODE": "DEV"}) as client:
        schema = (await client.get("/openapi.json")).json()
    paths = schema["paths"]

    def schema_of(path: str, method: str, status: str) -> dict[str, object]:
        result: dict[str, object] = paths[path][method]["responses"][status]["content"][
            "application/json"
        ]["schema"]
        return result

    error_ref = {"$ref": "#/components/schemas/ErrorResponse"}
    validation_ref = {"$ref": "#/components/schemas/ValidationErrorResponse"}
    # Слабый пароль — 422 с телом ErrorResponse, а не ValidationErrorResponse
    for path, method in [
        ("/api/v1/users", "post"),
        ("/api/v1/users/me/password", "post"),
        ("/api/v1/users/{user_id}/password", "post"),
    ]:
        assert schema_of(path, method, "422") == {"anyOf": [validation_ref, error_ref]}
    assert schema_of("/api/v1/users/{user_id}", "patch", "422") == {
        "anyOf": [validation_ref, error_ref]
    }

    expected = {
        ("/api/v1/users/me", "get"): {"401"},
        ("/api/v1/users/me/password", "post"): {"400", "401", "429"},
        ("/api/v1/users", "post"): {"401", "403", "409"},
        ("/api/v1/users", "get"): {"401", "403"},
        ("/api/v1/users/{user_id}", "patch"): {"401", "403", "404", "409"},
        ("/api/v1/users/{user_id}/role", "patch"): {"401", "403", "404"},
    }
    for (path, method), statuses in expected.items():
        for status in statuses:
            assert schema_of(path, method, status) == error_ref, (path, method, status)
    assert "/api/v1/users/me" in paths
    assert "Page_UserResponse_" in schema["components"]["schemas"]
    assert "hashed_password" not in schema["components"]["schemas"]["UserResponse"]["properties"]


async def test_openapi_avatar_upload() -> None:
    async with _client(S3_VALUES) as client:
        schema = (await client.get("/openapi.json")).json()
    avatar = schema["paths"]["/api/v1/users/me/avatar"]
    upload = avatar["put"]

    content = upload["requestBody"]["content"]
    assert set(content) == {"image/jpeg", "image/png", "image/webp"}
    assert all(
        item["schema"] == {"type": "string", "format": "binary"} for item in content.values()
    )
    assert upload["requestBody"]["required"] is True

    error_ref = {"$ref": "#/components/schemas/ErrorResponse"}
    for status in ("400", "401", "408", "413", "422", "429", "503"):
        assert upload["responses"][status]["content"]["application/json"]["schema"] == error_ref
    assert "Retry-After" in upload["responses"]["429"]["headers"]
    assert set(avatar["delete"]["responses"]) >= {"204", "401"}

    user_schema = schema["components"]["schemas"]["UserResponse"]
    assert "avatar_url" in user_schema["required"]
    assert "photo" not in user_schema["properties"]


async def test_avatar_absent_without_file_storage() -> None:
    async with _client({"MODE": "DEV"}) as client:
        schema = (await client.get("/openapi.json")).json()
    assert "/api/v1/users/me/avatar" not in schema["paths"]
    assert "avatar_url" in schema["components"]["schemas"]["UserResponse"]["required"]
