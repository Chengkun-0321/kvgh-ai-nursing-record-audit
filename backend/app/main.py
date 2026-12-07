"""建立 FastAPI app：middleware、exception handler、router。"""

import asyncio
import contextlib
import logging
import re
import time
import uuid
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from typing import Any, Final

from fastapi import FastAPI, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy.exc import SQLAlchemyError
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.api.v1.router import api_router
from app.core.config import get_settings
from app.core.exceptions import AppError
from app.core.log_context import request_id_var
from app.core.logging import (
    SAFE_SETTINGS,
    configure_logging,
    log_event,
    shutdown_logging,
    take_over_loggers,
)
from app.crud import llm_config as llm_config_crud
from app.db.session import dispose_engine, get_session_factory
from app.preflight import read_current_revision
from app.services.audit.batch import SessionFactory, interrupt_running_batches
from app.services.audit.scheduler import start_audit_scheduler
from app.services.hospital_data.source import HospitalDataSource
from app.services.llm import chatgpt_auth

logger = logging.getLogger(__name__)

_API_PREFIX: Final = "/api/v1"
_ALLOWED_METHODS: Final = ["GET", "POST", "PUT", "PATCH", "DELETE"]
# nginx 的 $request_id（32 位小寫十六進位）或標準 uuid；其他格式一律不採用
_INCOMING_REQUEST_ID: Final = re.compile(
    r"[0-9a-f]{32}|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
)


@asynccontextmanager
async def _lifespan(_: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    runtime = await asyncio.to_thread(configure_logging, settings)
    try:
        settings.DATA_DIR.mkdir(parents=True, exist_ok=True)
        chatgpt_auth.configure_token_dir(settings.CHATGPT_TOKEN_DIR)
        session_factory = get_session_factory()
        await _interrupt_stale_batches(session_factory)
        scheduler = start_audit_scheduler(
            HospitalDataSource(settings.HOSPITAL_DATA_DIR), session_factory
        )
        try:
            await _log_start(session_factory)
            take_over_loggers(runtime)
            yield
        finally:
            scheduler.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await scheduler
            await dispose_engine()
    finally:
        await asyncio.to_thread(shutdown_logging)


async def _log_start(session_factory: SessionFactory) -> None:
    settings = get_settings()
    fields: dict[str, object] = {
        "version": settings.APP_VERSION,
        "migration_revision": None,
        "llm_config_name": None,
        "llm_model": None,
        "settings": settings.model_dump(mode="json", include=set(SAFE_SETTINGS)),
    }
    try:
        fields["migration_revision"] = await read_current_revision(settings)
        async with session_factory() as session:
            active = await llm_config_crud.get_active(session)
            if active is not None:
                fields.update(llm_config_name=active.name, llm_model=active.model)
    except SQLAlchemyError as exc:
        log_event("error", level=logging.ERROR, exc_info=exc, where="startup.metadata")
    logger.info("app.start", extra={"event": "app.start", "fields": fields})


async def _interrupt_stale_batches(session_factory: SessionFactory) -> None:
    # 上一個行程停止時仍在執行的批次改為「中斷」，排程下一輪會接著跑。
    # 資料庫尚未升級（缺資料表）時不阻擋啟動，排程每輪檢查會再記錄錯誤
    try:
        await interrupt_running_batches(session_factory)
    except SQLAlchemyError as error:
        logger.error("無法標記中斷的批次稽核：error=%s", type(error).__name__)


async def _handle_app_error(_: Request, exc: Exception) -> JSONResponse:
    if not isinstance(exc, AppError):  # 只註冊給 AppError，型別由 Starlette 介面決定
        raise exc
    return JSONResponse(status_code=exc.status_code, content={"detail": exc.message})


async def _handle_validation_error(_: Request, exc: Exception) -> JSONResponse:
    if not isinstance(exc, RequestValidationError):
        raise exc
    return JSONResponse(
        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        content={"detail": _describe_validation_errors(exc.errors())},
    )


def _describe_validation_errors(errors: Sequence[Any]) -> str:
    # schema 內自訂的 ValueError 訊息已是繁中，優先顯示；其餘只列出欄位名稱
    custom_messages = [
        str(error["ctx"]["error"])
        for error in errors
        if error.get("type") == "value_error" and "error" in error.get("ctx", {})
    ]
    if custom_messages:
        return "；".join(dict.fromkeys(custom_messages))
    fields = sorted({str(error["loc"][-1]) for error in errors if error.get("loc")})
    detail = "輸入資料格式不正確"
    return f"{detail}，請檢查欄位：{'、'.join(fields)}" if fields else detail


async def _handle_unexpected_error(_: Request, exc: Exception) -> JSONResponse:
    # 前端不顯示 stack trace。log 只記例外類型與各層位置（檔名、行號、函式名），
    # 不記例外訊息、原始碼行文字與區域變數：它們可能帶有病患資料、API 金鑰或請求內容
    log_event("error", level=logging.ERROR, exc_info=exc, where="http.unexpected")
    return JSONResponse(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        content={"detail": "伺服器發生錯誤，請稍後再試"},
    )


def _resolve_request_id(scope: Scope) -> str:
    """採用 nginx 傳入的 X-Request-ID 以便與 nginx access log 對照；格式不符則自行產生。"""
    for name, value in scope.get("headers", []):
        if name == b"x-request-id":
            try:
                candidate = value.decode("ascii")
            except UnicodeDecodeError:
                break
            if _INCOMING_REQUEST_ID.fullmatch(candidate):
                return str(candidate)
            break
    return str(uuid.uuid4())


class RequestLoggingMiddleware:
    """包在 ServerErrorMiddleware 外，追蹤碼直到 500／串流本文結束才清除。"""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not scope["path"].startswith("/api/"):
            await self.app(scope, receive, send)
            return
        request_id = _resolve_request_id(scope)
        scope.setdefault("state", {})["request_id"] = request_id
        token = request_id_var.set(request_id)
        exchange = _RequestExchange(scope, receive, send)
        try:
            await self.app(scope, exchange.receive, exchange.send)
        except asyncio.CancelledError:
            exchange.aborted = not exchange.completed
            raise
        finally:
            try:
                exchange.log()
            finally:
                request_id_var.reset(token)


class _RequestExchange:
    def __init__(self, scope: Scope, receive: Receive, send: Send) -> None:
        self.scope, self._receive, self._send = scope, receive, send
        self.started = time.perf_counter()
        self.status = status.HTTP_500_INTERNAL_SERVER_ERROR
        self.streaming = False
        self.completed = False
        self.completed_at: float | None = None
        self.aborted = False

    async def receive(self) -> Message:
        message = await self._receive()
        if message["type"] == "http.disconnect" and not self.completed:
            self.aborted = True
        return message

    async def send(self, message: Message) -> None:
        if message["type"] == "http.response.start":
            self.status = message["status"]
            headers = dict(message.get("headers", []))
            self.streaming = headers.get(b"content-type", b"").startswith(b"text/event-stream") or (
                b"content-length" not in headers
                and self.scope["method"] != "HEAD"
                and self.status not in {status.HTTP_204_NO_CONTENT, status.HTTP_304_NOT_MODIFIED}
            )
        if message["type"] == "http.response.body" and message.get("more_body", False):
            self.streaming = True
        try:
            await self._send(message)
        except OSError:
            self.aborted = True
            raise
        if message["type"] == "http.response.body" and not message.get("more_body", False):
            self.completed = True
            self.completed_at = time.perf_counter()

    def log(self) -> None:
        if self.scope.get("state", {}).get("skip_access_log", False):
            return
        route = self.scope.get("route")
        fields: dict[str, object] = {
            "method": self.scope["method"],
            "route": _route_template(route),
            "status": self.status,
            "duration_ms": round(
                ((self.completed_at or time.perf_counter()) - self.started) * 1000, 3
            ),
            "client_aborted": self.aborted,
        }
        patient_key = self.scope.get("path_params", {}).get("patient_key")
        if patient_key is not None:
            fields["patient_key"] = patient_key
        if self.streaming:
            fields["stream_outcome"] = (
                "completed" if self.completed and not self.aborted else "aborted"
            )
        logger.info("http.request", extra={"event": "http.request", "fields": fields})


def _route_template(route: object) -> str:
    """路由樣板（不含 query）；FastAPI 子路由只記得相對路徑，補上 API 前綴。"""
    path = getattr(route, "path", None)
    if not isinstance(path, str):
        return "unmatched"
    return path if path.startswith("/api/") else f"{_API_PREFIX}{path}"


class LoggedFastAPI(FastAPI):
    """保留 FastAPI 介面，將請求紀錄包在完整錯誤處理堆疊外。"""

    def build_middleware_stack(self) -> ASGIApp:
        """最外層包裝確保 500 handler 也能讀取 request_id。"""
        return RequestLoggingMiddleware(super().build_middleware_stack())


def create_app() -> FastAPI:
    """建立 FastAPI app。"""
    settings = get_settings()
    app = LoggedFastAPI(title="高榮 AI 護理紀錄稽核 API", lifespan=_lifespan)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.CORS_ORIGINS,
        # 登入 session 存在 cookie；本機開發前端（3000）跨來源呼叫後端（8000）時要帶上
        allow_credentials=True,
        allow_methods=_ALLOWED_METHODS,
        allow_headers=["Content-Type"],
    )
    app.add_exception_handler(AppError, _handle_app_error)
    app.add_exception_handler(RequestValidationError, _handle_validation_error)
    app.add_exception_handler(Exception, _handle_unexpected_error)
    app.include_router(api_router, prefix=_API_PREFIX)
    return app


app = create_app()
