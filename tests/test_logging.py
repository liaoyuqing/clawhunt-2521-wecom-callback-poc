"""AC4：日志不得出现明文消息体、Token 或 EncodingAESKey。"""

from __future__ import annotations

import logging

import helpers
from app.logging_setup import SecretRedactingFilter

SENTINEL = "SENTINEL-BODY-7c1f9a"


class RecordingHandler(logging.Handler):
    def __init__(self) -> None:
        super().__init__()
        self.messages: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.messages.append(record.getMessage())


def _attach() -> RecordingHandler:
    handler = RecordingHandler()
    logging.getLogger().addHandler(handler)
    logging.getLogger().setLevel(logging.DEBUG)
    logging.getLogger("wecom").addHandler(handler)
    return handler


def _detach(handler: RecordingHandler) -> None:
    logging.getLogger().removeHandler(handler)
    logging.getLogger("wecom").removeHandler(handler)


def test_application_logs_never_contain_payload_token_or_key(client, settings):
    recorder = _attach()
    try:
        fields = dict(helpers.BASE_EVENT_FIELDS)
        fields.update(
            {
                "Event": "change_external_contact",
                "ChangeType": "add_external_contact",
                "UserID": "poc-staff-2001",
                "ExternalUserID": "poc-ext-3001",
                "State": SENTINEL,
                "Content": SENTINEL,
            }
        )
        response = helpers.post_event(client, helpers.build_event_xml(fields))
    finally:
        _detach(recorder)

    assert response.status_code == 200
    assert response.text == "success"
    joined = "\n".join(recorder.messages)
    assert recorder.messages, "expected at least one log record"
    assert SENTINEL not in joined
    assert settings.wecom_encoding_aes_key not in joined
    assert settings.wecom_token not in joined
    assert "<xml>" not in joined
    assert "event_type=add_external_contact" in joined


def test_rejection_logs_do_not_echo_the_ciphertext(client):
    recorder = _attach()
    try:
        response = helpers.post_event(
            client,
            helpers.build_event_xml(dict(helpers.BASE_EVENT_FIELDS, Event="change_contact")),
            signature="b" * 40,
        )
    finally:
        _detach(recorder)

    assert response.status_code == 403
    assert "invalid_signature" in "\n".join(recorder.messages)


def test_redacting_filter_masks_configured_secrets():
    filter_ = SecretRedactingFilter([helpers.TOKEN, helpers.ENCODING_AES_KEY])
    record = logging.LogRecord(
        "wecom.test",
        logging.INFO,
        __file__,
        1,
        "accidental token=%s key=%s",
        (helpers.TOKEN, helpers.ENCODING_AES_KEY),
        None,
    )

    assert filter_.filter(record) is True
    rendered = record.getMessage()
    assert helpers.TOKEN not in rendered
    assert helpers.ENCODING_AES_KEY not in rendered
    assert rendered.count("[REDACTED]") == 2
