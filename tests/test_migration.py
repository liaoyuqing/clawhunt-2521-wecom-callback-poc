"""迁移验证：Alembic upgrade 建表、唯一约束生效、downgrade 可回滚。"""

from __future__ import annotations

import os
import subprocess
import sys
import uuid
import pathlib

import pytest
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import IntegrityError

ROOT = pathlib.Path(__file__).resolve().parents[1]
TABLE = "wecom_callback_event"


def _alembic(db_url: str, *args: str) -> subprocess.CompletedProcess:
    env = os.environ.copy()
    env["DATABASE_URL"] = db_url
    env["PYTHONPATH"] = str(ROOT)
    env.pop("POC_DB_SCHEMA", None)
    return subprocess.run(
        [sys.executable, "-m", "alembic", *args],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
    )


def test_upgrade_creates_table_and_unique_constraint(tmp_path):
    db_url = f"sqlite:///{tmp_path / 'migration.sqlite3'}"
    completed = _alembic(db_url, "upgrade", "head")
    assert completed.returncode == 0, completed.stderr
    assert "Running upgrade" in completed.stderr

    engine = create_engine(db_url)
    try:
        inspector = inspect(engine)
        assert TABLE in inspector.get_table_names()
        columns = {column["name"] for column in inspector.get_columns(TABLE)}
        assert {
            "id",
            "org_id",
            "site_id",
            "dedup_key",
            "event_type",
            "payload_json",
            "status",
            "received_at",
            "processed_at",
            "created_at",
            "created_by",
            "updated_at",
            "deleted_at",
        } <= columns
        unique_names = {
            constraint["name"] for constraint in inspector.get_unique_constraints(TABLE)
        }
        assert "uq_wecom_callback_event_dedup_key" in unique_names

        insert = text(
            f"INSERT INTO {TABLE} (id, dedup_key, event_type, payload_json) "
            "VALUES (:id, :dedup_key, :event_type, :payload_json)"
        )
        with engine.begin() as connection:
            connection.execute(
                insert,
                {
                    "id": uuid.uuid4().hex,
                    "dedup_key": "poc|1|change_contact|create_user|poc-user|-",
                    "event_type": "change_contact",
                    "payload_json": "{}",
                },
            )
        with pytest.raises(IntegrityError):
            with engine.begin() as connection:
                connection.execute(
                    insert,
                    {
                        "id": uuid.uuid4().hex,
                        "dedup_key": "poc|1|change_contact|create_user|poc-user|-",
                        "event_type": "change_contact",
                        "payload_json": "{}",
                    },
                )
    finally:
        engine.dispose()


def test_downgrade_removes_table(tmp_path):
    db_url = f"sqlite:///{tmp_path / 'rollback.sqlite3'}"
    assert _alembic(db_url, "upgrade", "head").returncode == 0
    downgraded = _alembic(db_url, "downgrade", "base")
    assert downgraded.returncode == 0, downgraded.stderr

    engine = create_engine(db_url)
    try:
        assert TABLE not in inspect(engine).get_table_names()
    finally:
        engine.dispose()
