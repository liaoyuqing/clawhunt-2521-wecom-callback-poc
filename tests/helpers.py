"""测试公共工具：从冻结向量读取虚构凭据，构造签名与密文。"""

from __future__ import annotations

import json
import pathlib
import time
from typing import Mapping

from wecom.crypto import compute_signature, decode_encoding_aes_key, encrypt_message

ROOT = pathlib.Path(__file__).resolve().parents[1]
VECTOR = json.loads(
    (ROOT / "docs" / "vectors" / "wecom-test-vector.json").read_text(encoding="utf-8")
)

TOKEN = VECTOR["token"]
CORP_ID = VECTOR["corp_id"]
ENCODING_AES_KEY = VECTOR["encoding_aes_key"]
KEY = decode_encoding_aes_key(ENCODING_AES_KEY)
RANDOM_PREFIX = bytes.fromhex(VECTOR["random_prefix_hex"])
NONCE = "poc-nonce-test"

BASE_EVENT_FIELDS = {
    "ToUserName": CORP_ID,
    "FromUserName": "poc-sys-1001",
    "CreateTime": "1765012800",
    "MsgType": "event",
}


def build_event_xml(fields: Mapping[str, str]) -> str:
    body = "".join(f"<{key}>{value}</{key}>" for key, value in fields.items())
    return f"<xml>{body}</xml>"


def build_envelope(encrypted: str, to_user: str = CORP_ID) -> str:
    return f"<xml><ToUserName>{to_user}</ToUserName><Encrypt>{encrypted}</Encrypt></xml>"


def sign(encrypted: str, timestamp: str, nonce: str = NONCE) -> str:
    return compute_signature(TOKEN, timestamp, nonce, encrypted)


def encrypt(plaintext: str, receive_id: str = CORP_ID, prefix: bytes = RANDOM_PREFIX) -> str:
    return encrypt_message(plaintext, receive_id, KEY, prefix)


def signed_params(encrypted: str, timestamp: int | None = None, nonce: str = NONCE) -> dict:
    ts = str(int(time.time()) if timestamp is None else timestamp)
    return {
        "msg_signature": sign(encrypted, ts, nonce),
        "timestamp": ts,
        "nonce": nonce,
    }


def post_event(
    client,
    event_xml: str,
    *,
    timestamp: int | None = None,
    nonce: str = NONCE,
    receive_id: str = CORP_ID,
    signature: str | None = None,
    envelope_to_user: str = CORP_ID,
    encrypted: str | None = None,
):
    cipher_text = encrypted if encrypted is not None else encrypt(event_xml, receive_id)
    params = signed_params(cipher_text, timestamp, nonce)
    if signature is not None:
        params["msg_signature"] = signature
    return client.post(
        "/api/wecom/callback",
        params=params,
        content=build_envelope(cipher_text, envelope_to_user).encode("utf-8"),
        headers={"Content-Type": "text/xml"},
    )


def get_echo(
    client,
    echo_plain: str | None = None,
    *,
    timestamp: int | None = None,
    receive_id: str = CORP_ID,
    signature: str | None = None,
    encrypted: str | None = None,
):
    plain = VECTOR["echo_plain"] if echo_plain is None else echo_plain
    cipher_text = encrypted if encrypted is not None else encrypt(plain, receive_id)
    params = signed_params(cipher_text, timestamp)
    params["echostr"] = cipher_text
    if signature is not None:
        params["msg_signature"] = signature
    return client.get("/api/wecom/callback", params=params)
