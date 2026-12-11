"""运行时配置。Token、EncodingAESKey、CorpID 只从环境变量读取。

配置缺失或非法时在启动阶段直接失败，且错误信息只包含变量名，不包含变量值。
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Mapping

from wecom.crypto import WeComCryptoError, decode_encoding_aes_key

REQUIRED_ENV_VARS = ("WECOM_TOKEN", "WECOM_ENCODING_AES_KEY", "WECOM_CORP_ID")
DEFAULT_DATABASE_URL = "sqlite:///./wecom_callback.db"
DEFAULT_MAX_CLOCK_SKEW_SECONDS = 300
DEFAULT_MAX_REQUEST_BYTES = 1024 * 1024


class ConfigurationError(RuntimeError):
    """配置缺失或非法。信息只含变量名。"""


@dataclass(frozen=True)
class Settings:
    wecom_token: str = field(repr=False)
    wecom_encoding_aes_key: str = field(repr=False)
    wecom_corp_id: str
    database_url: str = DEFAULT_DATABASE_URL
    max_clock_skew_seconds: int = DEFAULT_MAX_CLOCK_SKEW_SECONDS
    max_request_bytes: int = DEFAULT_MAX_REQUEST_BYTES
    log_level: str = "INFO"
    verify_schema_at_startup: bool = True

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "Settings":
        source: Mapping[str, str] = os.environ if env is None else env
        missing = [name for name in REQUIRED_ENV_VARS if not (source.get(name) or "").strip()]
        if missing:
            raise ConfigurationError(
                "missing required environment variables: " + ", ".join(missing)
            )
        token = source["WECOM_TOKEN"].strip()
        encoding_aes_key = source["WECOM_ENCODING_AES_KEY"].strip()
        corp_id = source["WECOM_CORP_ID"].strip()
        if len(encoding_aes_key) != 43:
            raise ConfigurationError("WECOM_ENCODING_AES_KEY must be 43 characters")
        try:
            decode_encoding_aes_key(encoding_aes_key)
        except WeComCryptoError:
            raise ConfigurationError("WECOM_ENCODING_AES_KEY is not a valid key") from None
        return cls(
            wecom_token=token,
            wecom_encoding_aes_key=encoding_aes_key,
            wecom_corp_id=corp_id,
            database_url=(source.get("DATABASE_URL") or DEFAULT_DATABASE_URL).strip(),
            max_clock_skew_seconds=_read_int(
                source, "WECOM_MAX_CLOCK_SKEW_SECONDS", DEFAULT_MAX_CLOCK_SKEW_SECONDS
            ),
            max_request_bytes=_read_int(
                source, "WECOM_MAX_REQUEST_BYTES", DEFAULT_MAX_REQUEST_BYTES
            ),
            log_level=(source.get("WECOM_LOG_LEVEL") or "INFO").strip().upper(),
        )


def _read_int(source: Mapping[str, str], name: str, default: int) -> int:
    raw = source.get(name)
    if raw is None or not str(raw).strip():
        return default
    try:
        value = int(str(raw).strip())
    except ValueError:
        raise ConfigurationError(f"{name} must be an integer") from None
    if value <= 0:
        raise ConfigurationError(f"{name} must be positive")
    return value
