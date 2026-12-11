"""AC2 / AC3：事件推送的验签、时间窗、receiveid 校验与 4 类事件入库。"""

from __future__ import annotations

import time

import pytest

import helpers

DECRYPT_PATH = "app.main.decrypt_message"

EVENT_CASES = [
    (
        "change_contact",
        {
            "Event": "change_contact",
            "ChangeType": "create_user",
            "UserID": "poc-staff-2001",
        },
        "change_contact",
    ),
    (
        "add_external_contact",
        {
            "Event": "change_external_contact",
            "ChangeType": "add_external_contact",
            "UserID": "poc-staff-2001",
            "ExternalUserID": "poc-ext-3001",
        },
        "add_external_contact",
    ),
    (
        "del_external_contact",
        {
            "Event": "change_external_contact",
            "ChangeType": "del_external_contact",
            "UserID": "poc-staff-2001",
            "ExternalUserID": "poc-ext-3002",
        },
        "del_external_contact",
    ),
    (
        "edit_external_contact",
        {
            "Event": "change_external_contact",
            "ChangeType": "edit_external_contact",
            "UserID": "poc-staff-2001",
            "ExternalUserID": "poc-ext-3003",
        },
        "edit_external_contact",
    ),
]


def _fields(extra: dict) -> dict:
    fields = dict(helpers.BASE_EVENT_FIELDS)
    fields.update(extra)
    return fields


@pytest.mark.parametrize(("label", "extra", "expected_type"), EVENT_CASES)
def test_supported_events_are_persisted_once(
    client, rows, handler, label, extra, expected_type
):
    response = helpers.post_event(client, helpers.build_event_xml(_fields(extra)))

    assert response.status_code == 200
    assert response.text == "success"
    assert handler.calls == 1
    stored = rows()
    assert len(stored) == 1
    assert stored[0].event_type == expected_type
    assert stored[0].status == "processed"
    assert stored[0].processed_at is not None
    assert stored[0].dedup_key.startswith("poc-sys-1001|1765012800|")
    if extra.get("ExternalUserID"):
        assert stored[0].payload_json["ExternalUserID"] == extra["ExternalUserID"]
    else:
        assert stored[0].payload_json["UserID"] == "poc-staff-2001"


def test_legacy_external_event_form_is_supported(client, rows):
    fields = _fields(
        {
            "Event": "add_external_contact",
            "UserID": "poc-staff-2001",
            "ExternalUserID": "poc-ext-3010",
        }
    )
    response = helpers.post_event(client, helpers.build_event_xml(fields))
    assert response.status_code == 200
    assert rows()[0].event_type == "add_external_contact"


def test_bad_signature_is_403_without_decrypting_or_storing(client, rows, monkeypatch):
    calls: list[int] = []

    def forbidden_decrypt(*args, **kwargs):
        calls.append(1)
        raise AssertionError("decrypt must not run when signature is invalid")

    monkeypatch.setattr(DECRYPT_PATH, forbidden_decrypt)
    fields = _fields({"Event": "change_contact", "ChangeType": "create_user"})
    response = helpers.post_event(
        client, helpers.build_event_xml(fields), signature="a" * 40
    )

    assert response.status_code == 403
    assert response.json()["error"] == "invalid_signature"
    assert calls == []
    assert rows() == []


def test_missing_signature_query_is_403(client, rows):
    fields = _fields({"Event": "change_contact", "ChangeType": "create_user"})
    encrypted = helpers.encrypt(helpers.build_event_xml(fields))
    response = client.post(
        "/api/wecom/callback",
        content=helpers.build_envelope(encrypted).encode("utf-8"),
    )
    assert response.status_code == 403
    assert rows() == []


@pytest.mark.parametrize("offset", [-301, 301])
def test_stale_timestamp_is_403_without_storage(client, rows, offset):
    fields = _fields({"Event": "change_contact", "ChangeType": "create_user"})
    response = helpers.post_event(
        client,
        helpers.build_event_xml(fields),
        timestamp=int(time.time()) + offset,
    )
    assert response.status_code == 403
    assert response.json()["error"] == "timestamp_out_of_window"
    assert rows() == []


def test_receive_id_mismatch_is_403_without_storage(client, rows):
    fields = _fields({"Event": "change_contact", "ChangeType": "create_user"})
    response = helpers.post_event(
        client, helpers.build_event_xml(fields), receive_id="ww-other-corp"
    )
    assert response.status_code == 403
    assert response.json()["error"] == "decrypt_failed"
    assert rows() == []


def test_malformed_envelope_is_400(client):
    response = client.post(
        "/api/wecom/callback",
        params={"msg_signature": "x", "timestamp": "1", "nonce": "n"},
        content=b"<xml><Encrypt>",
    )
    assert response.status_code == 400
    assert response.json()["error"] == "invalid_envelope"


def test_missing_encrypt_field_is_400(client):
    response = client.post(
        "/api/wecom/callback",
        params={"msg_signature": "x", "timestamp": "1", "nonce": "n"},
        content=f"<xml><ToUserName>{helpers.CORP_ID}</ToUserName></xml>".encode("utf-8"),
    )
    assert response.status_code == 400
    assert response.json()["error"] == "missing_encrypt"


def test_oversized_body_is_413(client, settings):
    response = client.post(
        "/api/wecom/callback",
        params={"msg_signature": "x", "timestamp": "1", "nonce": "n"},
        content=b"a" * (settings.max_request_bytes + 1),
    )
    assert response.status_code == 413
    assert response.json()["error"] == "payload_too_large"


def test_unsupported_event_is_acknowledged_without_storage(client, rows, handler):
    fields = _fields({"Event": "subscribe"})
    response = helpers.post_event(client, helpers.build_event_xml(fields))
    assert response.status_code == 200
    assert response.text == "success"
    assert rows() == []
    assert handler.calls == 0


def test_invalid_event_fields_are_400(client, rows):
    fields = _fields({"Event": "change_contact", "CreateTime": "bad"})
    response = helpers.post_event(client, helpers.build_event_xml(fields))
    assert response.status_code == 400
    assert response.json()["error"] == "invalid_event"
    assert rows() == []
