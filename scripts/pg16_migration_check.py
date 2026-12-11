"""PostgreSQL 16 迁移与约束实跑检查（连接信息只从环境变量读取，不打印地址）。

用法（仅在本机验证时使用）：
    PG_ADMIN_DSN=postgresql://<user>:<pwd>@<host>:<port>/postgres \
        python scripts/pg16_migration_check.py

脚本自建独立数据库 wecom_poc_2521（默认），跑完整套迁移与约束检查后删除该库，
不触碰共享库里其它项目的 alembic 记录。
"""

from __future__ import annotations

import os
import pathlib
import subprocess
import sys

import psycopg

ROOT = pathlib.Path(__file__).resolve().parents[1]
TABLE = "wecom_callback_event"
DB_NAME = os.environ.get("POC_DB_NAME", "wecom_poc_2521")


def _admin_dsn() -> str:
    raw = os.environ["PG_ADMIN_DSN"]
    return raw.replace("postgresql+psycopg://", "postgresql://", 1)


def _target_dsn() -> str:
    dsn = _admin_dsn()
    base, _, _ = dsn.rpartition("/")
    return f"{base}/{DB_NAME}"


def _alembic(database_url: str, *args: str) -> None:
    env = os.environ.copy()
    env["PYTHONPATH"] = str(ROOT)
    env["DATABASE_URL"] = database_url.replace("postgresql://", "postgresql+psycopg://", 1)
    env.pop("POC_DB_SCHEMA", None)
    completed = subprocess.run(
        [sys.executable, "-m", "alembic", *args],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=180,
    )
    sys.stdout.write(completed.stdout)
    sys.stderr.write(completed.stderr)
    if completed.returncode != 0:
        raise SystemExit(f"alembic {' '.join(args)} failed with {completed.returncode}")


def _create_database() -> None:
    with psycopg.connect(_admin_dsn(), autocommit=True, connect_timeout=15) as connection:
        connection.execute(f'DROP DATABASE IF EXISTS "{DB_NAME}" WITH (FORCE)')
        connection.execute(f'CREATE DATABASE "{DB_NAME}"')
        version = connection.execute("SHOW server_version").fetchone()[0]
    print(f"server_version={version}")
    print(f"database={DB_NAME}")


def _drop_database() -> None:
    with psycopg.connect(_admin_dsn(), autocommit=True, connect_timeout=15) as connection:
        connection.execute(f'DROP DATABASE IF EXISTS "{DB_NAME}" WITH (FORCE)')
    print(f"database_dropped={DB_NAME}")


def main() -> int:
    _create_database()
    try:
        target = _target_dsn()
        _alembic(target, "upgrade", "head")

        with psycopg.connect(target, connect_timeout=15) as connection:
            exists = connection.execute(
                "SELECT to_regclass(%s) IS NOT NULL", (TABLE,)
            ).fetchone()[0]
            print(f"table_exists_after_upgrade={exists}")
            if not exists:
                raise SystemExit("table missing after upgrade")

            columns = [
                row[0]
                for row in connection.execute(
                    "SELECT column_name FROM information_schema.columns "
                    "WHERE table_schema = 'public' AND table_name = %s "
                    "ORDER BY ordinal_position",
                    (TABLE,),
                )
            ]
            print(f"column_count={len(columns)}")
            print("columns=" + ",".join(columns))

            constraints = [
                row[0]
                for row in connection.execute(
                    "SELECT conname FROM pg_constraint c JOIN pg_class t ON t.oid = c.conrelid "
                    "WHERE t.relname = %s AND c.contype = 'u'",
                    (TABLE,),
                )
            ]
            print("unique_constraints=" + ",".join(sorted(constraints)))

            indexes = [
                row[0]
                for row in connection.execute(
                    "SELECT indexname FROM pg_indexes WHERE schemaname = 'public' "
                    "AND tablename = %s",
                    (TABLE,),
                )
            ]
            print(f"index_count={len(indexes)}")
            print("indexes=" + ",".join(sorted(indexes)))

            payload_type = connection.execute(
                "SELECT data_type FROM information_schema.columns "
                "WHERE table_schema = 'public' AND table_name = %s "
                "AND column_name = 'payload_json'",
                (TABLE,),
            ).fetchone()[0]
            print(f"payload_json_type={payload_type}")

            insert_sql = (
                f"INSERT INTO {TABLE} (id, dedup_key, event_type, payload_json) "
                "VALUES (%s, %s, %s, %s)"
            )
            key = "poc|1765012800|change_contact|create_user|poc-user-pg|-"
            connection.execute(
                insert_sql,
                ("11111111-1111-1111-1111-111111111111", key, "change_contact", "{}"),
            )
            connection.commit()
            duplicate_rejected = False
            try:
                connection.execute(
                    insert_sql,
                    ("22222222-2222-2222-2222-222222222222", key, "change_contact", "{}"),
                )
                connection.commit()
            except psycopg.errors.UniqueViolation:
                duplicate_rejected = True
                connection.rollback()
            print(f"duplicate_key_rejected={duplicate_rejected}")
            if not duplicate_rejected:
                raise SystemExit("unique constraint did not reject duplicate dedup_key")

        _alembic(target, "downgrade", "base")

        with psycopg.connect(target, connect_timeout=15) as connection:
            gone = connection.execute(
                "SELECT to_regclass(%s) IS NULL", (TABLE,)
            ).fetchone()[0]
            print(f"table_absent_after_downgrade={gone}")
            if not gone:
                raise SystemExit("downgrade did not remove the table")
    finally:
        _drop_database()

    print("RESULT: OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
