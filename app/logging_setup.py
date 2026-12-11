"""日志配置与敏感值脱敏。

应用自身的日志只记录事件类型、处理结果与不可逆短引用；
再加一层兜底过滤器，万一依赖库把 Token 或 AESKey 写进日志也会被替换。
"""

from __future__ import annotations

import logging
from typing import Sequence

from app.config import Settings

REDACTED = "[REDACTED]"


class SecretRedactingFilter(logging.Filter):
    def __init__(self, secrets: Sequence[str]) -> None:
        super().__init__()
        self._secrets = tuple(secret for secret in secrets if secret)

    def filter(self, record: logging.LogRecord) -> bool:
        if not self._secrets:
            return True
        try:
            message = record.getMessage()
        except Exception:
            return True
        redacted = message
        for secret in self._secrets:
            if secret in redacted:
                redacted = redacted.replace(secret, REDACTED)
        if redacted != message:
            record.msg = redacted
            record.args = ()
        return True


def configure_logging(settings: Settings) -> logging.Logger:
    """幂等配置 wecom 日志器；不接管 root，避免和宿主应用的日志配置冲突。"""
    logger = logging.getLogger("wecom")
    logger.setLevel(settings.log_level.upper())
    logger.propagate = False
    handler = logging.StreamHandler()
    handler.setFormatter(
        logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s")
    )
    handler.addFilter(
        SecretRedactingFilter(
            [settings.wecom_token, settings.wecom_encoding_aes_key, settings.wecom_corp_id]
        )
    )
    logger.handlers[:] = [handler]
    return logger
