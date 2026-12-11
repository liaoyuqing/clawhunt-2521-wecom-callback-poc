"""企业微信回调消息的签名校验、AES-256-CBC 加解密与明文拆包。

实现依据企业微信「回调消息加解密」约定：

- 签名 = SHA1(sort(token, timestamp, nonce, 密文) 后按字典序拼接)；
- EncodingAESKey 补一个 "=" 后做 Base64 解码，得到 32 字节密钥；
- 加密算法 AES-256-CBC，IV 取密钥前 16 字节，PKCS#7 填充块长 32 字节；
- 明文结构 = 16 字节随机串 + 4 字节大端消息长度 + 消息体 + receiveid。

本模块的异常信息只描述错误类别，不携带密文、密钥或明文，避免错误被记录进日志。
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import os
import struct
from dataclasses import dataclass

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

BLOCK_SIZE = 32
RANDOM_PREFIX_SIZE = 16
MIN_PACKAGE_SIZE = RANDOM_PREFIX_SIZE + 4
MAX_MESSAGE_SIZE = 1 << 20


class WeComCryptoError(ValueError):
    """加解密、拆包或签名校验失败。错误信息不含任何敏感内容。"""


@dataclass(frozen=True)
class DecryptedMessage:
    """解密结果。random_prefix 仅用于测试向量复现，不参与业务判断。"""

    message: str
    receive_id: str
    random_prefix: bytes


def compute_signature(token: str, timestamp: str, nonce: str, encrypted: str) -> str:
    """按企业微信规则计算 msg_signature（小写十六进制 SHA1）。"""
    parts = sorted([str(token), str(timestamp), str(nonce), str(encrypted)])
    return hashlib.sha1("".join(parts).encode("utf-8")).hexdigest()


def verify_signature(
    token: str, msg_signature: str | None, timestamp: str, nonce: str, encrypted: str
) -> bool:
    """常量时间比较签名；缺少任一参数一律视为校验失败。"""
    if not token or not msg_signature or not timestamp or not nonce or not encrypted:
        return False
    expected = compute_signature(token, timestamp, nonce, encrypted)
    return hmac.compare_digest(expected, str(msg_signature).strip().lower())


def decode_encoding_aes_key(encoding_aes_key: str) -> bytes:
    """EncodingAESKey（43 字符）补 "=" 后解码为 32 字节密钥。"""
    value = (encoding_aes_key or "").strip()
    if len(value) != 43:
        raise WeComCryptoError("invalid encoding aes key length")
    try:
        key = base64.b64decode(value + "=", validate=True)
    except (binascii.Error, ValueError):
        raise WeComCryptoError("invalid encoding aes key encoding") from None
    if len(key) != 32:
        raise WeComCryptoError("invalid encoding aes key size")
    return key


def pkcs7_pad(data: bytes, block_size: int = BLOCK_SIZE) -> bytes:
    if block_size < 1 or block_size > 255:
        raise ValueError("invalid block size")
    padding = block_size - (len(data) % block_size)
    return data + bytes([padding]) * padding


def pkcs7_unpad(data: bytes, block_size: int = BLOCK_SIZE) -> bytes:
    if not data or len(data) % block_size != 0:
        raise WeComCryptoError("invalid padded length")
    padding = data[-1]
    if padding < 1 or padding > block_size or padding > len(data):
        raise WeComCryptoError("invalid padding")
    if data[-padding:] != bytes([padding]) * padding:
        raise WeComCryptoError("invalid padding")
    return data[:-padding]


def _require_key(key: bytes) -> None:
    if not isinstance(key, (bytes, bytearray)) or len(key) != 32:
        raise WeComCryptoError("invalid aes key")


def encrypt_message(
    plaintext: str,
    receive_id: str,
    key: bytes,
    random_prefix: bytes | None = None,
) -> str:
    """加密消息体，返回 Base64 密文。random_prefix 仅测试向量需要固定值。"""
    _require_key(key)
    message = plaintext.encode("utf-8")
    if len(message) > MAX_MESSAGE_SIZE:
        raise WeComCryptoError("message too large")
    prefix = os.urandom(RANDOM_PREFIX_SIZE) if random_prefix is None else bytes(random_prefix)
    if len(prefix) != RANDOM_PREFIX_SIZE:
        raise WeComCryptoError("invalid random prefix")
    body = prefix + struct.pack(">I", len(message)) + message + receive_id.encode("utf-8")
    padded = pkcs7_pad(body)
    encryptor = Cipher(algorithms.AES(key), modes.CBC(key[:16])).encryptor()
    ciphertext = encryptor.update(padded) + encryptor.finalize()
    return base64.b64encode(ciphertext).decode("ascii")


def decrypt_message(encrypted: str, key: bytes, corp_id: str) -> DecryptedMessage:
    """解密回调密文并校验 receiveid 与配置的 CorpID 一致。"""
    _require_key(key)
    if not corp_id:
        raise WeComCryptoError("missing corp id")
    try:
        ciphertext = base64.b64decode(str(encrypted).strip(), validate=True)
    except (binascii.Error, ValueError):
        raise WeComCryptoError("invalid base64 payload") from None
    if not ciphertext or len(ciphertext) % BLOCK_SIZE != 0:
        raise WeComCryptoError("invalid ciphertext length")
    decryptor = Cipher(algorithms.AES(key), modes.CBC(key[:16])).decryptor()
    padded = decryptor.update(ciphertext) + decryptor.finalize()
    payload = pkcs7_unpad(padded)
    if len(payload) < MIN_PACKAGE_SIZE:
        raise WeComCryptoError("package too short")
    message_size = struct.unpack(">I", payload[RANDOM_PREFIX_SIZE:MIN_PACKAGE_SIZE])[0]
    if message_size > MAX_MESSAGE_SIZE:
        raise WeComCryptoError("message too large")
    message_end = MIN_PACKAGE_SIZE + message_size
    if len(payload) < message_end:
        raise WeComCryptoError("truncated message")
    message = payload[MIN_PACKAGE_SIZE:message_end]
    receive_id = payload[message_end:]
    if not hmac.compare_digest(receive_id, str(corp_id).encode("utf-8")):
        raise WeComCryptoError("receive id mismatch")
    try:
        text = message.decode("utf-8")
    except UnicodeDecodeError:
        raise WeComCryptoError("message is not utf-8") from None
    return DecryptedMessage(message=text, receive_id=receive_id.decode("utf-8"), random_prefix=payload[:RANDOM_PREFIX_SIZE])
