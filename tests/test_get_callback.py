"""AC2：URL 验证接口的验签、时间窗与解密失败路径。"""

from __future__ import annotations

import time

import pytest

import helpers

DECRYPT_PATH = "app.main.decrypt_message"


def test_valid_echo_is_decrypted_and_returned(client):
    response = helpers.get_echo(client)
    assert response.status_code == 200
    assert response.text == helpers.VECTOR["echo_plain"]


def test_missing_query_parameter_is_rejected(client):
    response = client.get("/api/wecom/callback")
    assert response.status_code == 403
    assert response.json()["error"] == "missing_parameter"


def test_bad_signature_is_403_and_skips_decryption(client, monkeypatch):
    calls: list[int] = []

    def forbidden_decrypt(*args, **kwargs):
        calls.append(1)
        raise AssertionError("decrypt must not run when signature is invalid")

    monkeypatch.setattr(DECRYPT_PATH, forbidden_decrypt)
    response = helpers.get_echo(client, signature="f" * 40)

    assert response.status_code == 403
    assert response.json()["error"] == "invalid_signature"
    assert calls == []


@pytest.mark.parametrize("offset", [-301, 301, -3600, 3600])
def test_timestamp_outside_window_is_403(client, offset):
    response = helpers.get_echo(client, timestamp=int(time.time()) + offset)
    assert response.status_code == 403
    assert response.json()["error"] == "timestamp_out_of_window"


def test_timestamp_inside_window_is_accepted(client):
    response = helpers.get_echo(client, timestamp=int(time.time()) - 299)
    assert response.status_code == 200


def test_non_numeric_timestamp_is_403(client):
    encrypted = helpers.encrypt(helpers.VECTOR["echo_plain"])
    params = helpers.signed_params(encrypted)
    params["timestamp"] = "not-a-timestamp"
    response = client.get("/api/wecom/callback", params={**params, "echostr": encrypted})
    assert response.status_code == 403
    assert response.json()["error"] == "invalid_timestamp"


def test_decrypt_failure_is_403(client):
    response = helpers.get_echo(client, receive_id="ww-other-corp")
    assert response.status_code == 403
    assert response.json()["error"] == "decrypt_failed"


def test_invalid_echostr_is_403(client):
    encrypted = "AAAA" + helpers.VECTOR["echo_encrypted"]
    params = helpers.signed_params(encrypted)
    params["echostr"] = encrypted
    response = client.get("/api/wecom/callback", params=params)
    assert response.status_code == 403
    assert response.json()["error"] == "decrypt_failed"
