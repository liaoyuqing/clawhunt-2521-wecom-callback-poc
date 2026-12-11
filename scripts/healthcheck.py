"""对运行中的实例做存活检查，只输出状态码与响应体，不打印监听地址。

环境变量：DEMO_BASE_URL（示例：由部署方设置到实际服务入口）
"""

from __future__ import annotations

import os
import urllib.request


def main() -> int:
    base_url = os.environ["DEMO_BASE_URL"].rstrip("/")
    with urllib.request.urlopen(base_url + "/healthz", timeout=10) as response:
        body = response.read().decode("utf-8")
        print(f"GET /healthz -> {response.status} {body}")
        return 0 if response.status == 200 else 1


if __name__ == "__main__":
    raise SystemExit(main())
