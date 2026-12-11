"""AC1：加解密往返、拆包校验与签名计算（含冻结向量与手工计算值比对）。"""

from __future__ import annotations

import base64
import hashlib
import struct

import pytest
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

import helpers
from wecom.crypto import (
    BLOCK_SIZE,
    WeComCryptoError,
    compute_signature,
    decode_encoding_aes_key,
    decrypt_message,
    encrypt_message,
    pkcs7_pad,
    pkcs7_unpad,
    verify_signature,
)


def _manual_signature(token: str, timestamp: str, nonce: str, encrypted: str) -> str:
    """测试内独立实现：排序后拼接再做 SHA1，不复用被测函数。"""
    joined = "".join(sorted([token, timestamp, nonce, encrypted]))
    return hashlib.sha1(joined.encode("utf-8")).hexdigest()


def _encrypt_raw_body(body: bytes) -> str:
    padded = pkcs7_pad(body)
    encryptor = Cipher(algorithms.AES(helpers.KEY), modes.CBC(helpers.KEY[:16])).encryptor()
    return base64.b64encode(encryptor.update(padded) + encryptor.finalize()).decode("ascii")


def test_signature_matches_manual_sha1():
    timestamp = helpers.VECTOR["signature_timestamp"]
    nonce = helpers.VECTOR["signature_nonce"]
    encrypted = helpers.VECTOR["echo_encrypted"]

    expected = _manual_signature(helpers.TOKEN, timestamp, nonce, encrypted)

    assert compute_signature(helpers.TOKEN, timestamp, nonce, encrypted) == expected


def test_signature_is_independent_of_argument_order():
    timestamp, nonce, encrypted = "1765012800", "n-1", "abc123"
    first = compute_signature(helpers.TOKEN, timestamp, nonce, encrypted)
    second = compute_signature(nonce, encrypted, helpers.TOKEN, timestamp)
    assert first == second


def test_frozen_vector_signature_is_reproducible():
    assert (
        compute_signature(
            helpers.TOKEN,
            helpers.VECTOR["signature_timestamp"],
            helpers.VECTOR["signature_nonce"],
            helpers.VECTOR["echo_encrypted"],
        )
        == helpers.VECTOR["echo_signature"]
    )


def test_verify_signature_accepts_uppercase_and_rejects_tampering():
    encrypted = helpers.VECTOR["echo_encrypted"]
    timestamp = helpers.VECTOR["signature_timestamp"]
    nonce = helpers.VECTOR["signature_nonce"]
    signature = helpers.VECTOR["echo_signature"]

    assert verify_signature(helpers.TOKEN, signature.upper(), timestamp, nonce, encrypted)
    assert not verify_signature(helpers.TOKEN, "0" * 40, timestamp, nonce, encrypted)
    assert not verify_signature(helpers.TOKEN, None, timestamp, nonce, encrypted)
    assert not verify_signature("", signature, timestamp, nonce, encrypted)


def test_decode_encoding_aes_key_yields_32_bytes():
    key = decode_encoding_aes_key(helpers.ENCODING_AES_KEY)
    assert key == helpers.KEY
    assert len(key) == 32


@pytest.mark.parametrize("bad_key", ["", "A" * 42, "A" * 44, "!" * 43])
def test_decode_encoding_aes_key_rejects_invalid_input(bad_key):
    with pytest.raises(WeComCryptoError):
        decode_encoding_aes_key(bad_key)


def test_pkcs7_padding_uses_32_byte_blocks():
    for size in (0, 1, 31, 32, 33, 64):
        padded = pkcs7_pad(b"x" * size)
        assert len(padded) % BLOCK_SIZE == 0
        assert len(padded) > size
        assert pkcs7_unpad(padded) == b"x" * size


@pytest.mark.parametrize(
    "invalid",
    [
        b"",
        b"\x00" * 32,
        b"\x21" * 32,
        b"\x05" * 31 + b"\x04",
    ],
)
def test_pkcs7_unpad_rejects_invalid_padding(invalid):
    with pytest.raises(WeComCryptoError):
        pkcs7_unpad(invalid)


def test_encrypt_decrypt_roundtrip_is_identical():
    plaintext = "poc-echo-roundtrip-8f3a"
    encrypted = encrypt_message(plaintext, helpers.CORP_ID, helpers.KEY, helpers.RANDOM_PREFIX)
    decrypted = decrypt_message(encrypted, helpers.KEY, helpers.CORP_ID)
    assert decrypted.message == plaintext
    assert decrypted.receive_id == helpers.CORP_ID
    assert decrypted.random_prefix == helpers.RANDOM_PREFIX


def test_frozen_ciphertext_is_reproducible():
    assert (
        encrypt_message(
            helpers.VECTOR["echo_plain"],
            helpers.CORP_ID,
            helpers.KEY,
            helpers.RANDOM_PREFIX,
        )
        == helpers.VECTOR["echo_encrypted"]
    )


def test_frozen_change_contact_event_decrypts_to_original_xml():
    decrypted = decrypt_message(
        helpers.VECTOR["change_contact_encrypted"], helpers.KEY, helpers.CORP_ID
    )
    assert decrypted.message == helpers.VECTOR["change_contact_xml"]
    assert (
        compute_signature(
            helpers.TOKEN,
            helpers.VECTOR["signature_timestamp"],
            helpers.VECTOR["signature_nonce"],
            helpers.VECTOR["change_contact_encrypted"],
        )
        == helpers.VECTOR["change_contact_signature"]
    )


def test_decrypt_rejects_wrong_receive_id():
    encrypted = encrypt_message("payload", "ww-other-corp", helpers.KEY, helpers.RANDOM_PREFIX)
    with pytest.raises(WeComCryptoError):
        decrypt_message(encrypted, helpers.KEY, helpers.CORP_ID)


def test_decrypt_rejects_invalid_base64_and_block_length():
    with pytest.raises(WeComCryptoError):
        decrypt_message("not-base64!!", helpers.KEY, helpers.CORP_ID)

    ciphertext = base64.b64decode(helpers.VECTOR["echo_encrypted"])
    wrong_length = base64.b64encode(ciphertext + b"\x00" * 16).decode("ascii")
    with pytest.raises(WeComCryptoError):
        decrypt_message(wrong_length, helpers.KEY, helpers.CORP_ID)


def test_unpack_rejects_truncated_message():
    body = (
        helpers.RANDOM_PREFIX
        + struct.pack(">I", 50)
        + b"short"
        + helpers.CORP_ID.encode("utf-8")
    )
    with pytest.raises(WeComCryptoError):
        decrypt_message(_encrypt_raw_body(body), helpers.KEY, helpers.CORP_ID)


def test_unpack_rejects_oversized_declared_length():
    body = (
        helpers.RANDOM_PREFIX
        + struct.pack(">I", (1 << 20) + 1)
        + b"small"
        + helpers.CORP_ID.encode("utf-8")
    )
    with pytest.raises(WeComCryptoError):
        decrypt_message(_encrypt_raw_body(body), helpers.KEY, helpers.CORP_ID)


def test_encrypt_rejects_wrong_key_size():
    with pytest.raises(WeComCryptoError):
        encrypt_message("payload", helpers.CORP_ID, b"short-key")
