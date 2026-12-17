"""pytest 夹具：默认使用临时 SQLite；设置 TEST_DATABASE_URL 时切换到 PostgreSQL。

设置 TEST_DATABASE_URL（PostgreSQL 连接串，建议带 CREATEDB 权限的运维账号）后：
- 整个测试会话创建独立随机数据库，全部用例结束后 DROP DATABASE；
- 常规用例共用一个专用 schema，每个用例前后 TRUNCATE 事件表，数据彼此隔离；
- 迁移用例各用一个临时 schema，结束即 DROP SCHEMA ... CASCADE，不影响常规用例。
未设置时保持临时 SQLite 文件，作为本地零依赖的可选方式。
"""

from __future__ import annotations

import os
import re
import uuid
from dataclasses import dataclass, field

import psycopg
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.orm import sessionmaker

import helpers
from app.config import Settings
from app.db import Base, create_db_engine
from app.main import create_app

PG_ENV_VAR = "TEST_DATABASE_URL"
_IDENTIFIER = re.compile(r"^[a-z][a-z0-9_]{0,62}$")


@dataclass(frozen=True)
class DatabaseBackend:
    """当前测试使用的数据库入口与隔离 schema。"""

    url: str = field(repr=False)
    schema: str | None
    dialect: str
    server_version: str | None = None


def _pg_kwargs(url: URL) -> dict:
    """从 SQLAlchemy URL 取出 libpq 连接参数；调用方不得打印返回值。"""
    if not url.host or not url.username:
        raise pytest.UsageError(f"{PG_ENV_VAR} 必须包含主机与用户名")
    kwargs = {
        "host": url.host,
        "port": url.port or 5432,
        "user": url.username,
        "connect_timeout": 15,
    }
    if url.password is not None:
        kwargs["password"] = url.password
    return kwargs


def _require_pg_url(raw: str) -> URL:
    url = make_url(raw)
    if not url.drivername.startswith("postgresql"):
        raise pytest.UsageError(f"{PG_ENV_VAR} 必须是 PostgreSQL 连接串")
    return url


def _engine_for(backend: DatabaseBackend):
    if backend.schema is not None:
        return create_engine(
            backend.url,
            pool_pre_ping=True,
            connect_args={"options": f"-csearch_path={backend.schema}"},
        )
    return create_db_engine(backend.url)


@pytest.fixture(scope="session")
def pg_server(request):
    """为整个测试会话创建独立数据库，并在结束后强制删除。"""
    raw = os.environ.get(PG_ENV_VAR, "").strip()
    if not raw:
        yield None
        return

    admin_url = _require_pg_url(raw)
    maintenance_db = admin_url.database or "postgres"
    db_name = f"wecom_t_{uuid.uuid4().hex[:16]}"
    work_schema = f"s_{uuid.uuid4().hex[:12]}"
    assert _IDENTIFIER.match(db_name) and _IDENTIFIER.match(work_schema)
    with psycopg.connect(
        dbname=maintenance_db, **_pg_kwargs(admin_url), autocommit=True
    ) as admin:
        server_version = admin.execute("SHOW server_version").fetchone()[0]
        admin.execute(f'CREATE DATABASE "{db_name}"')

    session_url = admin_url.set(drivername="postgresql+psycopg", database=db_name)
    info = {
        "url": session_url,
        "database_url": session_url.render_as_string(hide_password=False),
        "database": db_name,
        "schema": work_schema,
        "server_version": server_version,
        "temporary_schemas_dropped": 0,
    }
    reporter = request.config.pluginmanager.get_plugin("terminalreporter")
    if reporter is not None:
        reporter.write_line(
            f"[db] backend=PostgreSQL server_version={server_version} "
            f"database={db_name} schema={work_schema} (session-scoped, cleaned at teardown)"
        )
    try:
        with psycopg.connect(
            dbname=db_name, **_pg_kwargs(admin_url), autocommit=True
        ) as session_admin:
            session_admin.execute(f'CREATE SCHEMA "{work_schema}"')
        yield info
    finally:
        with psycopg.connect(
            dbname=maintenance_db, **_pg_kwargs(admin_url), autocommit=True
        ) as admin:
            admin.execute(f'DROP DATABASE IF EXISTS "{db_name}" WITH (FORCE)')
        if reporter is not None:
            reporter.write_line(
                f"[db] dropped database {db_name}; shared schema={work_schema}; "
                f"temporary schemas dropped={info['temporary_schemas_dropped']}"
            )


@pytest.fixture(scope="session")
def pg_engine(pg_server):
    """常规用例共用的 PostgreSQL 引擎；事件表在会话开始建一次。"""
    if pg_server is None:
        yield None
        return
    engine = _engine_for(
        DatabaseBackend(
            url=pg_server["database_url"],
            schema=pg_server["schema"],
            dialect="postgresql",
        )
    )
    Base.metadata.create_all(engine)
    try:
        yield engine
    finally:
        engine.dispose()


@pytest.fixture()
def db_backend(pg_server, tmp_path) -> DatabaseBackend:
    """常规用例后端：PostgreSQL 共用会话 schema；SQLite 每用例临时文件。"""
    if pg_server is None:
        yield DatabaseBackend(
            url=f"sqlite:///{tmp_path / 'poc.sqlite3'}",
            schema=None,
            dialect="sqlite",
        )
        return
    yield DatabaseBackend(
        url=pg_server["database_url"],
        schema=pg_server["schema"],
        dialect="postgresql",
        server_version=pg_server["server_version"],
    )


@pytest.fixture()
def isolated_db_backend(pg_server, tmp_path) -> DatabaseBackend:
    """迁移用例后端：PostgreSQL 每用例一个临时 schema，结束 DROP CASCADE。"""
    if pg_server is None:
        yield DatabaseBackend(
            url=f"sqlite:///{tmp_path / 'migration.sqlite3'}",
            schema=None,
            dialect="sqlite",
        )
        return

    schema = f"t_{uuid.uuid4().hex[:16]}"
    assert _IDENTIFIER.match(schema)
    with psycopg.connect(
        dbname=pg_server["database"],
        **_pg_kwargs(pg_server["url"]),
        autocommit=True,
    ) as admin:
        admin.execute(f'CREATE SCHEMA "{schema}"')
    try:
        yield DatabaseBackend(
            url=pg_server["database_url"],
            schema=schema,
            dialect="postgresql",
            server_version=pg_server["server_version"],
        )
    finally:
        with psycopg.connect(
            dbname=pg_server["database"],
            **_pg_kwargs(pg_server["url"]),
            autocommit=True,
        ) as admin:
            admin.execute(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
        pg_server["temporary_schemas_dropped"] += 1


@pytest.fixture()
def make_engine(db_backend: DatabaseBackend):
    """常规用例的引擎工厂；PostgreSQL 复用会话引擎，不重复建表。"""
    def _make_engine():
        return _engine_for(db_backend)

    return _make_engine


@pytest.fixture()
def make_isolated_engine(isolated_db_backend: DatabaseBackend):
    """迁移用例的引擎工厂：连接该用例专属 schema。"""
    def _make_engine():
        return _engine_for(isolated_db_backend)

    return _make_engine


class Recorder:
    """记录处理器被调用的次数与事件 id。"""

    def __init__(self) -> None:
        self.event_ids: list = []

    def __call__(self, event) -> None:
        self.event_ids.append(event.id)

    @property
    def calls(self) -> int:
        return len(self.event_ids)


@pytest.fixture()
def settings(db_backend: DatabaseBackend) -> Settings:
    return Settings(
        wecom_token=helpers.TOKEN,
        wecom_encoding_aes_key=helpers.ENCODING_AES_KEY,
        wecom_corp_id=helpers.CORP_ID,
        database_url=db_backend.url,
        log_level="DEBUG",
        verify_schema_at_startup=False,
    )


@pytest.fixture()
def engine(db_backend: DatabaseBackend, pg_engine, make_engine):
    if db_backend.dialect == "postgresql":
        with pg_engine.begin() as connection:
            connection.execute(text("TRUNCATE TABLE wecom_callback_event"))
        try:
            yield pg_engine
        finally:
            with pg_engine.begin() as connection:
                connection.execute(text("TRUNCATE TABLE wecom_callback_event"))
        return

    engine = make_engine()
    Base.metadata.create_all(engine)
    try:
        yield engine
    finally:
        engine.dispose()


@pytest.fixture()
def session_factory(engine):
    return sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


@pytest.fixture()
def handler() -> Recorder:
    return Recorder()


@pytest.fixture()
def app(settings: Settings, engine, session_factory, handler: Recorder):
    return create_app(
        settings,
        engine=engine,
        session_factory=session_factory,
        event_handler=handler,
    )


@pytest.fixture()
def client(app):
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture()
def rows(session_factory):
    def _rows():
        from sqlalchemy import select

        from app.models import WeComCallbackEvent

        with session_factory() as session:
            return list(
                session.execute(
                    select(WeComCallbackEvent).order_by(WeComCallbackEvent.received_at)
                ).scalars()
            )

    return _rows
