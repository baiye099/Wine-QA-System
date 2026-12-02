"""把浏览器请求交给现有问答服务，同源提供构建后的 Vue 页面。"""

from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import PlainTextResponse
from fastapi.staticfiles import StaticFiles

from .. import __version__
from ..bootstrap import build_service
from ..core.config import Settings
from ..core.paths import ROOT
from ..schemas.response import QAResponse
from ..schemas.web import AskRequest, AskResponse, ConversationCreated, HealthResponse
from .web_sessions import ConversationStore, api_error

PRODUCT_FIELDS = (
    "product_id", "name", "winery_id", "winery_name", "region_id", "region_name", "vintage", "vintage_status",
    "volume_ml", "color", "sweetness", "is_sparkling", "alcohol_pct_vol", "grape_varieties", "record_scope", "source_ids",
)
WINERY_FIELDS = (
    "winery_id", "name", "region_id", "region_name", "address_normalized", "address_raw", "location_raw", "founded_year",
    "introduction", "source_ids",
)


def web_answer(answer: QAResponse) -> AskResponse:
    products = []
    for product in answer.products:
        row = {key: product[key] for key in PRODUCT_FIELDS if key in product}
        if quote := product.get("eligible_price"):
            row["eligible_price"] = {key: quote[key] for key in ("amount_min", "verified_at", "source_id")}
        if price := product.get("display_price"):
            row["display_price"] = price
        products.append(row)
    wineries = [{key: winery[key] for key in WINERY_FIELDS if key in winery} for winery in answer.wineries]
    return AskResponse(
        answer=answer.model_copy(update={"products": products, "wineries": wineries}),
        has_more=bool(answer.list_page and answer.list_page.has_more),
    )


def create_app(settings: Settings | None = None, web_directory: Path = ROOT / "fronted" / "dist") -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        service = build_service(settings)
        app.state.service = service
        app.state.sessions = ConversationStore()
        try:
            yield
        finally:
            service.close()

    app = FastAPI(title="宁夏葡萄酒智能问答 API", version=__version__, lifespan=lifespan, redoc_url=None)

    @app.get("/api/health")
    def health(request: Request) -> HealthResponse:
        return HealthResponse(backend=request.app.state.service.settings.backend, version=__version__)

    @app.post("/api/conversations", status_code=201)
    def create_conversation(request: Request) -> ConversationCreated:
        return ConversationCreated(conversation_id=request.app.state.sessions.create())

    @app.post("/api/ask")
    def ask(payload: AskRequest, request: Request) -> AskResponse:
        with request.app.state.sessions.use(payload.conversation_id) as session:
            previous = session.last_request
            if previous and previous.request_id == payload.request_id:
                if previous.question != payload.question:
                    raise api_error(409, "request_id_conflict", "这条请求标识已用于另一条问题。")
                return session.last_response
            try:
                answer = request.app.state.service.ask(payload.question, session.state)
                result = web_answer(answer)
            finally:
                # HTTP 客户端展示问答历史，服务端只需保留多轮解析用到的上下文。
                session.state.messages.clear()
            session.last_request, session.last_response = payload, result
            return result

    if (web_directory / "index.html").is_file():
        app.mount("/", StaticFiles(directory=web_directory, html=True), name="fronted")
    else:
        @app.get("/", include_in_schema=False)
        def frontend_not_built():
            return PlainTextResponse("请先在 fronted 目录运行 npm ci 和 npm run build，或通过 npm run dev 启动前端。",
                                     status_code=503)

    return app
