"""生成可复现的测试向量（虚构 CorpID 与自行生成的密钥）。

向量中所有标识均为虚构值，仅用于 POC 与 pytest，不对应任何真实企业。
运行：python scripts/gen_test_vector.py
输出：docs/vectors/wecom-test-vector.json
"""

from __future__ import annotations

import base64
import json
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from wecom.crypto import compute_signature, encrypt_message  # noqa: E402

TOKEN = "poc2521token9f4c"
CORP_ID = "wwpoc2521democorp"
KEY = bytes(range(32))
ENCODING_AES_KEY = base64.b64encode(KEY).decode("ascii").rstrip("=")
RANDOM_PREFIX = bytes(range(16))
TIMESTAMP = "1765012800"
NONCE = "poc-nonce-9c31"

ECHO_PLAIN = "poc-echo-5b1d"

CHANGE_CONTACT_XML = (
    "<xml>"
    "<ToUserName>wwpoc2521democorp</ToUserName>"
    "<FromUserName>poc-sys-1001</FromUserName>"
    "<CreateTime>1765012800</CreateTime>"
    "<MsgType>event</MsgType>"
    "<Event>change_contact</Event>"
    "<ChangeType>create_user</ChangeType>"
    "<UserID>poc-staff-2001</UserID>"
    "</xml>"
)

EXTERNAL_ADD_XML = (
    "<xml>"
    "<ToUserName>wwpoc2521democorp</ToUserName>"
    "<FromUserName>poc-sys-1001</FromUserName>"
    "<CreateTime>1765012801</CreateTime>"
    "<MsgType>event</MsgType>"
    "<Event>change_external_contact</Event>"
    "<ChangeType>add_external_contact</ChangeType>"
    "<UserID>poc-staff-2001</UserID>"
    "<ExternalUserID>poc-ext-3001</ExternalUserID>"
    "<State>poc-state-01</State>"
    "</xml>"
)


def main() -> int:
    echo_encrypted = encrypt_message(ECHO_PLAIN, CORP_ID, KEY, RANDOM_PREFIX)
    change_contact_encrypted = encrypt_message(CHANGE_CONTACT_XML, CORP_ID, KEY, RANDOM_PREFIX)
    external_add_encrypted = encrypt_message(EXTERNAL_ADD_XML, CORP_ID, KEY, RANDOM_PREFIX)

    vector = {
        "note": "Fictional test vector for this POC; not a real WeCom credential.",
        "token": TOKEN,
        "encoding_aes_key": ENCODING_AES_KEY,
        "corp_id": CORP_ID,
        "random_prefix_hex": RANDOM_PREFIX.hex(),
        "signature_timestamp": TIMESTAMP,
        "signature_nonce": NONCE,
        "echo_plain": ECHO_PLAIN,
        "echo_encrypted": echo_encrypted,
        "echo_signature": compute_signature(TOKEN, TIMESTAMP, NONCE, echo_encrypted),
        "change_contact_xml": CHANGE_CONTACT_XML,
        "change_contact_encrypted": change_contact_encrypted,
        "change_contact_signature": compute_signature(
            TOKEN, TIMESTAMP, NONCE, change_contact_encrypted
        ),
        "external_add_xml": EXTERNAL_ADD_XML,
        "external_add_encrypted": external_add_encrypted,
        "external_add_signature": compute_signature(
            TOKEN, TIMESTAMP, NONCE, external_add_encrypted
        ),
    }

    target = ROOT / "docs" / "vectors" / "wecom-test-vector.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(vector, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"vector written: {target.relative_to(ROOT)}")
    print(f"encoding_aes_key length: {len(ENCODING_AES_KEY)}")
    print(f"echo_signature: {vector['echo_signature']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
