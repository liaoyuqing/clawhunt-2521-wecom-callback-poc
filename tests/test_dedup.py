"""AC3：同一事件重复推送只落一行、只处理一次，失败重试不新增行。"""

from __future__ import annotations

import pytest
from sqlalchemy.exc import IntegrityError

import helpers
from app.models import WeComCallbackEvent
from wecom.dedup import STATUS_FAILED, STATUS_PROCESSED, STATUS_RECEIVED
from wecom.events import build_dedup_key, normalize_event

FIELDS = {
    "Event": "change_external_contact",
    "ChangeType": "add_external_contact",
    "UserID": "poc-staff-2001",
    "ExternalUserID": "poc-ext-3001",
}


def _event_xml(create_time: str = "1765012800", external_user_id: str = "poc-ext-3001") -> str:
    fields = dict(helpers.BASE_EVENT_FIELDS)
    fields.update(FIELDS)
    fields["CreateTime"] = create_time
    fields["ExternalUserID"] = external_user_id
    return helpers.build_event_xml(fields)


def test_three_identical_pushes_store_one_row_and_process_once(client, rows, handler):
    for _ in range(3):
        response = helpers.post_event(client, _event_xml())
        assert response.status_code == 200
        assert response.text == "success"

    stored = rows()
    assert len(stored) == 1
    assert stored[0].status == STATUS_PROCESSED
    assert stored[0].processed_at is not None
    assert handler.calls == 1


def test_replay_after_processing_does_not_call_handler_again(client, rows, handler):
    helpers.post_event(client, _event_xml())
    assert handler.calls == 1
    for _ in range(2):
        assert helpers.post_event(client, _event_xml()).status_code == 200
    assert handler.calls == 1
    assert len(rows()) == 1


def test_different_create_time_is_a_different_event(client, rows, handler):
    assert helpers.post_event(client, _event_xml(create_time="1765012800")).status_code == 200
    assert helpers.post_event(client, _event_xml(create_time="1765012801")).status_code == 200
    assert len(rows()) == 2
    assert handler.calls == 2


def test_different_external_user_is_a_different_event(client, rows):
    helpers.post_event(client, _event_xml(external_user_id="poc-ext-3001"))
    helpers.post_event(client, _event_xml(external_user_id="poc-ext-3002"))
    assert len(rows()) == 2


def test_in_flight_duplicate_is_acknowledged_without_processing(client, rows, handler, session_factory):
    fields = dict(helpers.BASE_EVENT_FIELDS)
    fields.update(FIELDS)
    parsed = normalize_event(fields)
    with session_factory() as session:
        session.add(
            WeComCallbackEvent(
                dedup_key=build_dedup_key(parsed),
                event_type=parsed.event_type,
                payload_json=parsed.payload,
                status=STATUS_RECEIVED,
            )
        )
        session.commit()

    response = helpers.post_event(client, _event_xml())

    assert response.status_code == 200
    assert response.text == "success"
    assert handler.calls == 0
    stored = rows()
    assert len(stored) == 1
    assert stored[0].status == STATUS_RECEIVED


def test_handler_failure_marks_row_failed_then_redelivery_succeeds(
    client, rows, app, handler
):
    attempts = {"count": 0}

    def flaky(event):
        attempts["count"] += 1
        if attempts["count"] == 1:
            raise RuntimeError("simulated downstream failure")

    app.state.event_handler = flaky

    first = helpers.post_event(client, _event_xml())
    assert first.status_code == 500
    assert first.json()["error"] == "processing_failed"
    stored = rows()
    assert len(stored) == 1
    assert stored[0].status == STATUS_FAILED
    assert stored[0].processed_at is None

    app.state.event_handler = handler
    second = helpers.post_event(client, _event_xml())
    assert second.status_code == 200
    assert second.text == "success"
    stored = rows()
    assert len(stored) == 1
    assert stored[0].status == STATUS_PROCESSED
    assert handler.calls == 1


def test_database_unique_constraint_rejects_duplicate_dedup_key(session_factory):
    key = "poc-sys-1001|1765012800|change_contact|create_user|poc-staff-2001|-"
    with session_factory() as session:
        session.add(
            WeComCallbackEvent(
                dedup_key=key,
                event_type="change_contact",
                payload_json={"Event": "change_contact"},
            )
        )
        session.commit()

    with session_factory() as session:
        session.add(
            WeComCallbackEvent(
                dedup_key=key,
                event_type="change_contact",
                payload_json={"Event": "change_contact"},
            )
        )
        with pytest.raises(IntegrityError):
            session.commit()
