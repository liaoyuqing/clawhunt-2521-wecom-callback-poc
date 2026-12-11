"""独立复算 AC1 的签名：用一段与 wecom.crypto 无关的 hashlib 实现重算，

并与模块输出、冻结向量中的期望值三方比对；只打印摘要，不打印 token 或密文原文。

用法：python scripts/signature_handcheck.py
"""

from __future__ import annotations

import hashlib
import json
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from wecom.crypto import compute_signature  # noqa: E402

VECTOR = json.loads((ROOT / "docs" / "vectors" / "wecom-test-vector.json").read_text("utf-8"))


def independent_signature(token: str, timestamp: str, nonce: str, encrypted: str) -> str:
    """按企业微信文档的字面描述重写：四值字典序排序后拼接，取 SHA-1 十六进制。"""
    parts = sorted([token, timestamp, nonce, encrypted])
    payload = "".join(parts).encode("utf-8")
    return hashlib.sha1(payload).hexdigest()


def main() -> int:
    token = VECTOR["token"]
    timestamp = VECTOR["signature_timestamp"]
    nonce = VECTOR["signature_nonce"]
    cases = [
        ("echo", timestamp, nonce, VECTOR["echo_encrypted"], VECTOR["echo_signature"]),
        (
            "change_contact",
            timestamp,
            nonce,
            VECTOR["change_contact_encrypted"],
            VECTOR["change_contact_signature"],
        ),
        (
            "add_external_contact",
            timestamp,
            nonce,
            VECTOR["external_add_encrypted"],
            VECTOR["external_add_signature"],
        ),
    ]

    ok = True
    for name, timestamp, nonce, encrypted, frozen in cases:
        independent = independent_signature(token, str(timestamp), nonce, encrypted)
        module = compute_signature(token, str(timestamp), nonce, encrypted)
        match = independent == module == frozen
        ok = ok and match
        print(
            f"case={name} independent_sha1={independent} module_sha1={module} "
            f"frozen_sha1={frozen} match={match}"
        )

    print("RESULT: OK" if ok else "RESULT: FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
