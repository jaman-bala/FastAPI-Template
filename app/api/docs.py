from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse
from scalar_fastapi import AgentScalarConfig, get_scalar_api_reference

router = APIRouter(include_in_schema=False)

# Версия зафиксирована: без неё CDN отдаёт последнюю, и код страницы меняется без нашего ведома
SCALAR_JS_URL = "https://cdn.jsdelivr.net/npm/@scalar/api-reference@1.88.2"


@router.get("/docs")
async def scalar_docs(request: Request) -> HTMLResponse:
    return get_scalar_api_reference(
        openapi_url=request.app.openapi_url,
        title=request.app.title,
        scalar_js_url=SCALAR_JS_URL,
        telemetry=False,
        agent=AgentScalarConfig(disabled=True),
    )
