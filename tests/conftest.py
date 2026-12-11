"""pytest 夹具：每个用例一套独立的 SQLite 库与注入式事件处理器。"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

import helpers
from app.config import Settings
from app.db import Base, create_db_engine
from app.main import create_app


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
def settings(tmp_path) -> Settings:
    return Settings(
        wecom_token=helpers.TOKEN,
        wecom_encoding_aes_key=helpers.ENCODING_AES_KEY,
        wecom_corp_id=helpers.CORP_ID,
        database_url=f"sqlite:///{tmp_path / 'poc.sqlite3'}",
        log_level="DEBUG",
        verify_schema_at_startup=False,
    )


@pytest.fixture()
def engine(settings: Settings):
    engine = create_db_engine(settings.database_url)
    Base.metadata.create_all(engine)
    yield engine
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
