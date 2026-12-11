"""事件 XML 解析、事件归一化与去重键构造。"""

from __future__ import annotations

import pytest

import helpers
from wecom.events import (
    SUPPORTED_EVENT_TYPES,
    WeComEventError,
    build_dedup_key,
    normalize_event,
    parse_event_xml,
    parse_wrapper_xml,
)


def test_parse_wrapper_and_event_xml():
    wrapper = parse_wrapper_xml(
        helpers.build_envelope(helpers.VECTOR["echo_encrypted"]).encode("utf-8")
    )
    assert wrapper["ToUserName"] == helpers.CORP_ID
    assert wrapper["Encrypt"] == helpers.VECTOR["echo_encrypted"]

    fields = parse_event_xml(helpers.VECTOR["change_contact_xml"].encode("utf-8"))
    assert fields["Event"] == "change_contact"
    assert fields["ChangeType"] == "create_user"
    assert fields["UserID"] == "poc-staff-2001"


def test_normalize_change_contact():
    fields = parse_event_xml(helpers.VECTOR["change_contact_xml"].encode("utf-8"))
    event = normalize_event(fields)
    assert event is not None
    assert event.event_type == "change_contact"
    assert event.event == "change_contact"
    assert event.change_type == "create_user"
    assert event.user_id == "poc-staff-2001"
    assert event.external_user_id is None
    assert event.create_time == 1765012800


@pytest.mark.parametrize(
    ("event", "change_type", "expected"),
    [
        ("change_external_contact", "add_external_contact", "add_external_contact"),
        ("change_external_contact", "del_external_contact", "del_external_contact"),
        ("change_external_contact", "edit_external_contact", "edit_external_contact"),
        ("add_external_contact", None, "add_external_contact"),
    ],
)
def test_normalize_external_contact_events(event, change_type, expected):
    fields = dict(helpers.BASE_EVENT_FIELDS)
    fields.update(
        {
            "Event": event,
            "UserID": "poc-staff-2001",
            "ExternalUserID": "poc-ext-3001",
        }
    )
    if change_type:
        fields["ChangeType"] = change_type
    parsed = normalize_event(fields)
    assert parsed is not None
    assert parsed.event_type == expected
    assert parsed.external_user_id == "poc-ext-3001"
    assert set(SUPPORTED_EVENT_TYPES) >= {expected}


@pytest.mark.parametrize(
    "unsupported",
    [
        {"Event": "change_external_contact", "ChangeType": "add_half_external_contact"},
        {"Event": "subscribe"},
        {"Event": ""},
    ],
)
def test_normalize_unsupported_events_returns_none(unsupported):
    fields = dict(helpers.BASE_EVENT_FIELDS)
    fields.update(unsupported)
    assert normalize_event(fields) is None


def test_normalize_rejects_missing_from_user():
    fields = dict(helpers.BASE_EVENT_FIELDS)
    fields.pop("FromUserName")
    fields["Event"] = "change_contact"
    with pytest.raises(WeComEventError):
        normalize_event(fields)


@pytest.mark.parametrize("bad_time", ["", "not-a-number", "0", "-5"])
def test_normalize_rejects_invalid_create_time(bad_time):
    fields = dict(helpers.BASE_EVENT_FIELDS)
    fields["Event"] = "change_contact"
    fields["CreateTime"] = bad_time
    with pytest.raises(WeComEventError):
        normalize_event(fields)


def test_dedup_key_composition_and_stability():
    base = dict(helpers.BASE_EVENT_FIELDS)
    base.update(
        {
            "Event": "change_external_contact",
            "ChangeType": "add_external_contact",
            "UserID": "poc-staff-2001",
            "ExternalUserID": "poc-ext-3001",
        }
    )
    first = normalize_event(base)
    second = normalize_event(dict(base))
    assert build_dedup_key(first) == build_dedup_key(second)
    assert build_dedup_key(first) == (
        "poc-sys-1001|1765012800|change_external_contact|add_external_contact"
        "|poc-staff-2001|poc-ext-3001"
    )


def test_dedup_key_changes_with_relevant_fields():
    base = dict(helpers.BASE_EVENT_FIELDS)
    base.update(
        {
            "Event": "change_external_contact",
            "ChangeType": "add_external_contact",
            "UserID": "poc-staff-2001",
            "ExternalUserID": "poc-ext-3001",
        }
    )
    original = build_dedup_key(normalize_event(base))
    changed_time = dict(base, CreateTime="1765012899")
    changed_external = dict(base, ExternalUserID="poc-ext-3002")
    changed_type = dict(base, ChangeType="edit_external_contact")

    assert build_dedup_key(normalize_event(changed_time)) != original
    assert build_dedup_key(normalize_event(changed_external)) != original
    assert build_dedup_key(normalize_event(changed_type)) != original


@pytest.mark.parametrize(
    "payload",
    [
        b"<!DOCTYPE xml [<!ENTITY x " + b"y" * 10 + b">]><xml><Event>change_contact</Event></xml>",
        b'<xml><Event>change_contact</Event></xml><!ENTITY a "b">',
        b"",
        b"<not-xml>",
        b"<root><Event>x</Event></root>",
    ],
)
def test_parse_rejects_malicious_or_malformed_xml(payload):
    with pytest.raises(WeComEventError):
        parse_event_xml(payload)


def test_parse_rejects_oversized_xml():
    payload = b"<xml>" + b"a" * (64 * 1024) + b"</xml>"
    with pytest.raises(WeComEventError):
        parse_event_xml(payload)
