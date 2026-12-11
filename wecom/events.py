"""回调 XML 的安全解析、事件归一化与去重键生成。

只接受 4 类事件：成员变更 change_contact，以及外部联系人的
add_external_contact / del_external_contact / edit_external_contact。
外部联系人事件既支持 Event=change_external_contact + ChangeType 的形式，
也兼容早期直接以 ChangeType 作为 Event 的推送。
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
from dataclasses import dataclass
from typing import Mapping

MAX_XML_BYTES = 64 * 1024

EXTERNAL_CONTACT_EVENTS = frozenset(
    {"add_external_contact", "del_external_contact", "edit_external_contact"}
)
SUPPORTED_EVENT_TYPES = ("change_contact",) + tuple(sorted(EXTERNAL_CONTACT_EVENTS))

_FORBIDDEN_DECLARATIONS = (b"<!doctype", b"<!entity")


class WeComEventError(ValueError):
    """XML 结构或事件字段不合法。错误信息不携带消息内容。"""


@dataclass(frozen=True)
class ParsedEvent:
    event_type: str
    event: str
    change_type: str | None
    from_user: str
    create_time: int
    user_id: str | None
    external_user_id: str | None
    payload: dict[str, str]


def _local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def parse_xml_document(raw: bytes) -> dict[str, str]:
    """解析扁平的 <xml> 文档为字段字典。

    拒绝 DOCTYPE / ENTITY 声明（防实体膨胀与外部实体），限制报文大小，
    只读取根节点下一层子元素的文本。
    """
    if not isinstance(raw, (bytes, bytearray)) or not raw:
        raise WeComEventError("empty xml")
    data = bytes(raw)
    if len(data) > MAX_XML_BYTES:
        raise WeComEventError("xml too large")
    lowered = data.lower()
    if any(marker in lowered for marker in _FORBIDDEN_DECLARATIONS):
        raise WeComEventError("xml declaration rejected")
    try:
        root = ET.fromstring(data)
    except ET.ParseError:
        raise WeComEventError("invalid xml") from None
    if _local_name(root.tag) != "xml":
        raise WeComEventError("unexpected root element")
    fields: dict[str, str] = {}
    for child in root:
        fields[_local_name(child.tag)] = (child.text or "").strip()
    return fields


def parse_wrapper_xml(raw: bytes) -> dict[str, str]:
    """解析回调外层信封，取出 ToUserName / Encrypt 等字段。"""
    return parse_xml_document(raw)


def parse_event_xml(raw: bytes) -> dict[str, str]:
    """解析解密后的业务事件 XML。"""
    return parse_xml_document(raw)


def normalize_event(fields: Mapping[str, str]) -> ParsedEvent | None:
    """把字段字典归一化为受支持的事件；不支持的事件返回 None。"""
    event = (fields.get("Event") or "").strip()
    change_type = (fields.get("ChangeType") or "").strip() or None

    if event in EXTERNAL_CONTACT_EVENTS:
        event_type: str | None = event
    elif event == "change_external_contact":
        event_type = change_type if change_type in EXTERNAL_CONTACT_EVENTS else None
    elif event == "change_contact":
        event_type = "change_contact"
    else:
        return None

    if event_type is None:
        return None

    from_user = (fields.get("FromUserName") or "").strip()
    if not from_user:
        raise WeComEventError("missing from user")
    create_time_raw = (fields.get("CreateTime") or "").strip()
    try:
        create_time = int(create_time_raw)
    except ValueError:
        raise WeComEventError("invalid create time") from None
    if create_time <= 0:
        raise WeComEventError("invalid create time")

    user_id = (fields.get("UserID") or "").strip() or None
    external_user_id = (fields.get("ExternalUserID") or "").strip() or None

    return ParsedEvent(
        event_type=event_type,
        event=event,
        change_type=change_type,
        from_user=from_user,
        create_time=create_time,
        user_id=user_id,
        external_user_id=external_user_id,
        payload=dict(fields),
    )


def build_dedup_key(event: ParsedEvent) -> str:
    """去重键 = FromUserName + CreateTime + Event + ChangeType + 相关 UserID / ExternalUserID。"""
    parts = [
        event.from_user,
        str(event.create_time),
        event.event or "-",
        event.change_type or "-",
        event.user_id or "-",
        event.external_user_id or "-",
    ]
    return "|".join(parts)
