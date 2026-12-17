"""对运行中的实例做一次端到端演示：URL 验证、4 类事件、重复推送、拒绝场景。

只从环境变量读取凭据与入口地址，输出经过脱敏（不打印地址、Token、AESKey 与明文报文）。

环境变量：DEMO_BASE_URL、WECOM_TOKEN、WECOM_ENCODING_AES_KEY、WECOM_CORP_ID、DATABASE_URL。
DATABASE_URL 必填且必须指向服务实际使用的同一个库（目标 PostgreSQL 16；本地可选 SQLite）。
"""

from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from sqlalchemy import create_engine, text  # noqa: E402

from wecom.crypto import (  # noqa: E402
    compute_signature,
    decode_encoding_aes_key,
    encrypt_message,
)
from wecom.events import build_dedup_key, normalize_event  # noqa: E402

BASE_URL = os.environ["DEMO_BASE_URL"].rstrip("/")
TOKEN = os.environ["WECOM_TOKEN"]
AES_KEY = os.environ["WECOM_ENCODING_AES_KEY"]
CORP_ID = os.environ["WECOM_CORP_ID"]
KEY = decode_encoding_aes_key(AES_KEY)
DATABASE_URL = os.environ["DATABASE_URL"]


def call(method: str, path: str, params: dict | None = None, body: bytes | None = None):
    url = BASE_URL + path
    if params:
        url = url + "?" + urllib.parse.urlencode(params)
    request = urllib.request.Request(url, data=body, method=method)
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            return response.status, response.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8")


def signed_params(encrypted: str, timestamp: int | None = None) -> dict:
    ts = str(timestamp if timestamp is not None else int(time.time()))
    nonce = "poc-nonce-demo"
    return {
        "msg_signature": compute_signature(TOKEN, ts, nonce, encrypted),
        "timestamp": ts,
        "nonce": nonce,
        "echostr": encrypted,
    }


def envelope(encrypted: str) -> bytes:
    return f"<xml><ToUserName>{CORP_ID}</ToUserName><Encrypt>{encrypted}</Encrypt></xml>".encode("utf-8")


def event_xml(event: str, change_type: str, user_id: str, external_user_id: str, create_time: int) -> str:
    fields = {
        "ToUserName": CORP_ID,
        "FromUserName": "poc-sys-1001",
        "CreateTime": str(create_time),
        "MsgType": "event",
        "Event": event,
        "ChangeType": change_type,
        "UserID": user_id,
        "ExternalUserID": external_user_id,
        "State": "poc-state-demo",
    }
    body = "".join(f"<{key}>{value}</{key}>" for key, value in fields.items() if value)
    return f"<xml>{body}</xml>"


def push(xml_text: str, timestamp: int | None = None) -> tuple[int, str]:
    encrypted = encrypt_message(xml_text, CORP_ID, KEY)
    params = signed_params(encrypted, timestamp)
    params.pop("echostr")
    return call("POST", "/api/wecom/callback", params, envelope(encrypted))


def main() -> int:
    failures = 0

    status, body = call("GET", "/healthz")
    print(f"GET /healthz -> {status} {body}")
    failures += 0 if status == 200 else 1

    echo = "poc-echo-demo"
    encrypted_echo = encrypt_message(echo, CORP_ID, KEY)
    status, body = call(
        "GET", "/api/wecom/callback", signed_params(encrypted_echo), None
    )
    print(f"GET callback (valid signature) -> {status} body={body!r}")
    failures += 0 if (status == 200 and body == echo) else 1

    bad_params = signed_params(encrypted_echo)
    bad_params["msg_signature"] = "0" * 40
    status, body = call("GET", "/api/wecom/callback", bad_params, None)
    print(f"GET callback (bad signature) -> {status} {body}")
    failures += 0 if status == 403 else 1

    stale_ts = int(time.time()) - 3600
    status, body = call(
        "GET", "/api/wecom/callback", signed_params(encrypted_echo, stale_ts), None
    )
    print(f"GET callback (stale timestamp) -> {status} {body}")
    failures += 0 if status == 403 else 1

    create_time = int(time.time())
    dedup_keys = []
    cases = [
        ("change_contact", "create_user", "poc-staff-2001", ""),
        ("change_external_contact", "add_external_contact", "poc-staff-2001", "poc-ext-3001"),
        ("change_external_contact", "del_external_contact", "poc-staff-2001", "poc-ext-3002"),
        ("change_external_contact", "edit_external_contact", "poc-staff-2001", "poc-ext-3003"),
    ]
    for index, (event, change_type, user_id, external_user_id) in enumerate(cases):
        xml_text = event_xml(
            event, change_type, user_id, external_user_id, create_time + index
        )
        parsed = normalize_event(
            {
                "Event": event,
                "ChangeType": change_type,
                "FromUserName": "poc-sys-1001",
                "CreateTime": str(create_time + index),
                "UserID": user_id,
                "ExternalUserID": external_user_id,
            }
        )
        dedup_keys.append(build_dedup_key(parsed))
        for attempt in range(1, 4):
            status, body = push(xml_text)
            print(
                f"POST {change_type} attempt {attempt} -> {status} {body}"
            )
            failures += 0 if (status == 200 and body == "success") else 1

    status, body = push(
        event_xml(
            "change_external_contact",
            "add_external_contact",
            "poc-staff-2001",
            "poc-ext-3009",
            create_time + 90,
        ),
        int(time.time()) - 3600,
    )
    print(f"POST (stale timestamp) -> {status} {body}")
    failures += 0 if status == 403 else 1

    engine = create_engine(DATABASE_URL)
    with engine.connect() as connection:
        if engine.dialect.name == "postgresql":
            version = connection.execute(text("SHOW server_version")).scalar_one()
        elif engine.dialect.name == "sqlite":
            version = connection.execute(text("SELECT sqlite_version()")).scalar_one()
        else:
            raise RuntimeError("unsupported demo database backend")
        print(f"database backend={engine.dialect.name} version={version}")
        for dedup_key in dedup_keys:
            count = connection.execute(
                text("SELECT count(*) FROM wecom_callback_event WHERE dedup_key = :key"),
                {"key": dedup_key},
            ).scalar_one()
            print(f"rows for one dedup key -> {count}")
            failures += 0 if count == 1 else 1
        processed = connection.execute(
            text("SELECT count(*) FROM wecom_callback_event WHERE status = 'processed'")
        ).scalar_one()
        print(f"rows with status=processed -> {processed}")
    engine.dispose()

    print(f"demo finished failures={failures} at {datetime.now(timezone.utc).isoformat()}")
    return 0 if failures == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
