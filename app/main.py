"""企业微信回调接入 POC 的 FastAPI 应用。

GET  /api/wecom/callback   URL 验证：验签 -> 校验时间窗 -> 解密 echostr -> 返回明文
POST /api/wecom/callback   事件推送：验签 -> 校验时间窗 -> 解密 -> 校验 receiveid
                           -> XML 解析 -> 归一化 -> 去重落库并处理一次
GET  /healthz              存活检查
"""

from __future__ import annotations

import logging
import time
from typing import Callable, Optional

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, PlainTextResponse
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from app.config import ConfigurationError, Settings
from app.db import create_db_engine, create_session_factory
from app.logging_setup import configure_logging
from app.models import WeComCallbackEvent
from wecom.crypto import (
    WeComCryptoError,
    decode_encoding_aes_key,
    decrypt_message,
    verify_signature,
)
from wecom.dedup import (
    EventProcessingError,
    dedup_ref,
    ingest_event,
)
from wecom.events import (
    WeComEventError,
    build_dedup_key,
    normalize_event,
    parse_event_xml,
    parse_wrapper_xml,
)

logger = logging.getLogger("wecom.callback")

EVENT_TABLE = "wecom_callback_event"


def default_event_handler(event: WeComCallbackEvent) -> None:
    """默认处理器只记录元数据；实际业务在此接入。"""
    logger.info(
        "event handled event_id=%s event_type=%s",
        event.id,
        event.event_type,
    )


def _reject(code: str, status_code: int = 403) -> JSONResponse:
    logger.warning("callback rejected reason=%s status=%s", code, status_code)
    return JSONResponse(status_code=status_code, content={"error": code})


def _parse_timestamp(value: str | None) -> Optional[int]:
    if not value:
        return None
    try:
        parsed = int(str(value).strip())
    except ValueError:
        return None
    if parsed <= 0:
        return None
    return parsed


def _verify_schema(engine) -> None:
    try:
        with engine.connect() as connection:
            connection.execute(text(f"SELECT dedup_key FROM {EVENT_TABLE} LIMIT 1"))
    except SQLAlchemyError:
        raise ConfigurationError(
            f"table {EVENT_TABLE} is not available; run alembic upgrade head first"
        ) from None


def create_app(
    settings: Settings | None = None,
    *,
    engine=None,
    session_factory=None,
    event_handler: Callable[[WeComCallbackEvent], None] | None = None,
) -> FastAPI:
    settings = settings or Settings.from_env()
    configure_logging(settings)
    crypto_key = decode_encoding_aes_key(settings.wecom_encoding_aes_key)

    if engine is None:
        engine = create_db_engine(settings.database_url)
    if session_factory is None:
        session_factory = create_session_factory(engine)
    if settings.verify_schema_at_startup:
        _verify_schema(engine)

    app = FastAPI(title="WeCom Callback POC", version="1.0.0")
    app.state.settings = settings
    app.state.engine = engine
    app.state.session_factory = session_factory
    app.state.event_handler = event_handler or default_event_handler
    app.state.crypto_key = crypto_key

    @app.get("/healthz")
    def healthz() -> dict:
        return {"status": "ok"}

    @app.get("/api/wecom/callback", response_class=PlainTextResponse)
    def verify_url(
        msg_signature: str | None = None,
        timestamp: str | None = None,
        nonce: str | None = None,
        echostr: str | None = None,
    ) -> PlainTextResponse:
        if not all([msg_signature, timestamp, nonce, echostr]):
            return _reject("missing_parameter")
        parsed_timestamp = _parse_timestamp(timestamp)
        if parsed_timestamp is None:
            return _reject("invalid_timestamp")
        if not verify_signature(
            settings.wecom_token, msg_signature, timestamp, nonce, echostr
        ):
            return _reject("invalid_signature")
        if abs(int(time.time()) - parsed_timestamp) > settings.max_clock_skew_seconds:
            return _reject("timestamp_out_of_window")
        try:
            decrypted = decrypt_message(echostr, crypto_key, settings.wecom_corp_id)
        except WeComCryptoError:
            return _reject("decrypt_failed")
        logger.info("url verification succeeded")
        return PlainTextResponse(decrypted.message)

    @app.post("/api/wecom/callback", response_class=PlainTextResponse)
    async def receive_event(request: Request) -> PlainTextResponse:
        raw = await request.body()
        if len(raw) > settings.max_request_bytes:
            return _reject("payload_too_large", status_code=413)
        try:
            wrapper = parse_wrapper_xml(raw)
        except WeComEventError:
            return _reject("invalid_envelope", status_code=400)
        encrypted = wrapper.get("Encrypt", "")
        if not encrypted:
            return _reject("missing_encrypt", status_code=400)

        params = request.query_params
        msg_signature = params.get("msg_signature")
        timestamp = params.get("timestamp")
        nonce = params.get("nonce")
        if not (msg_signature and timestamp and nonce):
            return _reject("missing_parameter")
        parsed_timestamp = _parse_timestamp(timestamp)
        if parsed_timestamp is None:
            return _reject("invalid_timestamp")

        # 验签失败时绝不进入解密分支。
        if not verify_signature(
            settings.wecom_token, msg_signature, timestamp, nonce, encrypted
        ):
            return _reject("invalid_signature")
        if abs(int(time.time()) - parsed_timestamp) > settings.max_clock_skew_seconds:
            return _reject("timestamp_out_of_window")

        try:
            decrypted = decrypt_message(encrypted, crypto_key, settings.wecom_corp_id)
        except WeComCryptoError:
            return _reject("decrypt_failed")

        try:
            fields = parse_event_xml(decrypted.message.encode("utf-8"))
            parsed_event = normalize_event(fields)
        except WeComEventError:
            return _reject("invalid_event", status_code=400)

        if parsed_event is None:
            logger.info("event ignored reason=unsupported_event")
            return PlainTextResponse("success")

        dedup_key = build_dedup_key(parsed_event)
        session = session_factory()
        try:
            result = ingest_event(session, parsed_event, request.app.state.event_handler)
        except EventProcessingError:
            logger.error(
                "event processing failed event_type=%s dedup_ref=%s",
                parsed_event.event_type,
                dedup_ref(dedup_key),
            )
            return _reject("processing_failed", status_code=500)
        finally:
            session.close()

        logger.info(
            "callback accepted event_type=%s outcome=%s dedup_ref=%s",
            parsed_event.event_type,
            result.outcome,
            dedup_ref(dedup_key),
        )
        return PlainTextResponse("success")

    return app
