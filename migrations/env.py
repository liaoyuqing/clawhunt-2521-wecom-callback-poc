"""Alembic 运行环境。

连接串优先取 DATABASE_URL 环境变量，其次取 alembic.ini 的默认值（仅用于本地 SQLite）。
设置 POC_DB_SCHEMA 时先建 schema 并把 search_path 切过去，便于在共享测试库中隔离。
"""

from __future__ import annotations

import os
from logging.config import fileConfig

from alembic import context
from sqlalchemy import create_engine, pool

from app import models  # noqa: F401  （注册表结构）
from app.db import Base

config = context.config
fileConfig(config.config_file_name)

database_url = os.getenv("DATABASE_URL") or config.get_main_option("sqlalchemy.url")
target_metadata = Base.metadata
schema = (os.getenv("POC_DB_SCHEMA") or "").strip()


def run_migrations_offline() -> None:
    context.configure(
        url=database_url,
        target_metadata=target_metadata,
        literal_binds=True,
        compare_type=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    engine = create_engine(database_url, poolclass=pool.NullPool)
    with engine.connect() as connection:
        if schema:
            # 先提交建 schema 与会话级 SET，再交给 Alembic 开启并提交迁移事务。
            # 否则这里的隐式事务会让后面的迁移 DDL 不落库。
            with connection.begin():
                connection.exec_driver_sql(f'CREATE SCHEMA IF NOT EXISTS "{schema}"')
                connection.exec_driver_sql(f'SET search_path TO "{schema}", public')
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            compare_type=True,
        )
        with context.begin_transaction():
            context.run_migrations()
    engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
