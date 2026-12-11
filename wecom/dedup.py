"""事件落库、去重与一次性处理。

去重键在数据库上有唯一约束，唯一约束是并发下唯一可信的仲裁者：
插入成功的请求负责调用业务处理器，重复推送只做幂等应答。
"""

from __future__ import annotations

import hashlib
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models import WeComCallbackEvent
from wecom.events import ParsedEvent, build_dedup_key

STATUS_RECEIVED = "received"
STATUS_PROCESSED = "processed"
STATUS_FAILED = "failed"

OUTCOME_PROCESSED = "processed"
OUTCOME_RETRIED = "retried"
OUTCOME_DUPLICATE = "duplicate"
OUTCOME_IN_FLIGHT = "duplicate_in_flight"

EventHandler = Callable[[WeComCallbackEvent], None]


class EventProcessingError(RuntimeError):
    """业务处理器失败；原始异常通过链式异常保留，但不进入 HTTP 响应。"""


@dataclass(frozen=True)
class IngestResult:
    outcome: str
    event_id: uuid.UUID
    duplicate: bool
    handler_called: bool


def dedup_ref(dedup_key: str) -> str:
    """给日志用的不可逆短引用，避免把用户 ID 与事件指纹写进日志。"""
    return hashlib.sha256(dedup_key.encode("utf-8")).hexdigest()[:12]


def ingest_event(session: Session, event: ParsedEvent, handler: EventHandler) -> IngestResult:
    """幂等落库并处理一次事件。

    - 首次推送：插入 status=received -> 调用 handler -> status=processed；
    - 重复推送（已 processed）：不再调用 handler；
    - 并发在途（received）：不再调用 handler，由首个请求完成处理；
    - 上次失败（failed）：复用同一行重试 handler，不新增行。
    """
    key = build_dedup_key(event)
    event_id = uuid.uuid4()
    inserted = False

    try:
        with session.begin_nested():
            session.add(
                WeComCallbackEvent(
                    id=event_id,
                    dedup_key=key,
                    event_type=event.event_type,
                    payload_json=event.payload,
                    status=STATUS_RECEIVED,
                )
            )
            session.flush()
        inserted = True
    except IntegrityError:
        row = session.execute(
            select(WeComCallbackEvent).where(WeComCallbackEvent.dedup_key == key)
        ).scalar_one()
        if row.status == STATUS_PROCESSED:
            session.commit()
            return IngestResult(OUTCOME_DUPLICATE, row.id, True, False)
        if row.status == STATUS_RECEIVED:
            session.commit()
            return IngestResult(OUTCOME_IN_FLIGHT, row.id, True, False)
        row.status = STATUS_RECEIVED
        row.processed_at = None
        row.event_type = event.event_type
        row.payload_json = event.payload
        session.flush()
        event_id = row.id

    row = session.get(WeComCallbackEvent, event_id)
    if row is None:
        session.rollback()
        raise EventProcessingError("event row disappeared")
    try:
        handler(row)
    except Exception as exc:
        row.status = STATUS_FAILED
        session.commit()
        raise EventProcessingError("event handler failed") from exc

    row.status = STATUS_PROCESSED
    row.processed_at = datetime.now(timezone.utc)
    session.commit()
    return IngestResult(
        OUTCOME_PROCESSED if inserted else OUTCOME_RETRIED,
        event_id,
        False,
        True,
    )
