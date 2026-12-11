"""ASGI 入口：uvicorn app.asgi:app。启动前需设置 WECOM_* 环境变量。"""

from app.main import create_app

app = create_app()
