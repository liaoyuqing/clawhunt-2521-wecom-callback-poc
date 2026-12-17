# 企业微信回调接收 POC（验签 / 加解密 / 防重放）

一个可独立运行的最小服务：接收企业微信（WeCom）回调地址推送，完成 `msg_signature` 校验、
AES-256-CBC 解密、`receiveid` 校验、XML 事件解析、按业务键去重落库，并且**先验签后解密**。
企业微信后台、Token、EncodingAESKey、CorpID 均为虚构测试数据，不连接任何真实企业微信服务。

## 1. 目录结构

| 路径 | 说明 |
| --- | --- |
| `app/main.py` | FastAPI 应用工厂、`GET/POST /api/wecom/callback`、`/healthz`、错误码映射 |
| `app/config.py` | 环境变量读取与启动校验；密钥字段 `repr=False` |
| `app/db.py` / `app/models.py` | SQLAlchemy 引擎与会话工厂；`wecom_callback_event` 表模型 |
| `app/logging_setup.py` | 日志脱敏过滤器（Token / EncodingAESKey / 密文片段） |
| `app/asgi.py` | 进程入口 `app.asgi:app` |
| `wecom/crypto.py` | 签名计算/校验、EncodingAESKey 解码、PKCS#7、AES-256-CBC 加解密、拆包 |
| `wecom/events.py` | 安全 XML 解析（禁 DTD/ENTITY）、事件归一化、去重键构造 |
| `wecom/dedup.py` | 唯一约束仲裁的入库与「只处理一次」状态机 |
| `migrations/` | Alembic 迁移（建表 + 唯一约束 + 索引，可 downgrade） |
| `docs/vectors/wecom-test-vector.json` | 冻结的虚构测试向量（明文、密文、签名、时间戳） |
| `tests/` | 82 个 pytest 用例，覆盖 AC1–AC4 与迁移 |
| `scripts/` | 向量生成、独立签名复算、端到端演示（需显式指定同一数据库）、PG16 迁移检查 |
| `docs/evidence/` | 实跑证据（SQLite 与 PostgreSQL 16 的 pytest、端到端演示、迁移、签名复算） |

## 2. 运行环境与依赖

- Python 3.11+（实测 3.11.9）；**目标数据库为 PostgreSQL 16**（实测 16.16）。
  SQLite 仅保留为本地零依赖的可选方式，不是交付验收的目标库。
- 运行依赖见 `requirements.txt`，均已固定版本：FastAPI 0.115.6、Starlette 0.41.3、
  SQLAlchemy 2.0.36、Alembic 1.14.0、cryptography 50.0.2、uvicorn 0.34.0、psycopg[binary] 3.2.3。
  其中 `psycopg[binary]` 是 PostgreSQL 驱动，已随依赖安装，不需要另装系统客户端。
- 测试依赖：pytest 8.3.4、httpx 0.28.1。
- 不需要任何外部账号；测试与演示全部使用仓库内的虚构向量。本单不需要 pgvector 扩展。

安装：

```
python -m venv .venv
.venv/Scripts/activate      # POSIX: source .venv/bin/activate
pip install -r requirements.txt
```

## 3. 配置项

全部从环境变量读取，缺失或非法的启动直接失败（错误信息只报变量名，不回显值）。

| 变量 | 必填 | 默认 | 说明 |
| --- | --- | --- | --- |
| `WECOM_TOKEN` | 是 | — | 回调 Token，用于签名 |
| `WECOM_ENCODING_AES_KEY` | 是 | — | 43 字符 EncodingAESKey，补 `=` 后 Base64 解出 32 字节密钥 |
| `WECOM_CORP_ID` | 是 | — | 企业 CorpID，必须与明文尾部 `receiveid` 相等 |
| `DATABASE_URL` | 否（部署请显式设置） | 未设置时回落本地 `sqlite:///./wecom_callback.db` | 目标为 PostgreSQL 16，如 `postgresql+psycopg://<user>:<password>@<host>:<port>/<database>`；SQLite 仅本地可选 |
| `WECOM_MAX_CLOCK_SKEW_SECONDS` | 否 | `300` | 时间戳允许偏差（秒） |
| `WECOM_MAX_REQUEST_BYTES` | 否 | `1048576` | 请求体上限，超出返回 413 |
| `WECOM_LOG_LEVEL` | 否 | `INFO` | 服务日志级别 |

 `.env.example` 给出变量名与示例值形态；本服务不自动加载 `.env`，请由进程管理器注入。

## 4. 初始化数据库与启动

```
# 目标库 PostgreSQL 16：先导出带驱动的连接串，再执行迁移
# export DATABASE_URL=postgresql+psycopg://<user>:<password>@<host>:<port>/<database>
python -m alembic upgrade head

# 本地没有 PostgreSQL 时可选的 SQLite 方式：先显式覆盖 DATABASE_URL
# export DATABASE_URL=sqlite:///./wecom_callback.db
# python -m alembic upgrade head

uvicorn app.asgi:app --port 8000
```

服务启动时会检查 `wecom_callback_event` 是否可读，缺表会在启动阶段失败并提示先执行迁移。
预期输出：`Uvicorn running` 后，`curl` 健康检查返回 `{"status":"ok"}`：

```
curl -s -o /dev/null -w '%{http_code}\n' http://<callback-host>:8000/healthz
```

`<callback-host>` 是部署方自己的域名或地址，本仓库不内置任何地址。

## 5. 接口行为

### GET `/api/wecom/callback`（企业微信后台校验 URL）

1. 取 `msg_signature`、`timestamp`、`nonce`、`echostr`；缺任一参数 → 403 `missing_parameter`；`timestamp` 非正整数 → 403 `invalid_timestamp`。
2. 用 `token + timestamp + nonce + echostr` 四个值字典序排序拼接后 SHA-1，与 `msg_signature` 常数时间比较；不匹配 → 403（**不解密**）。
3. `timestamp` 与服务端时间相差 > `WECOM_MAX_CLOCK_SKEW_SECONDS` → 403 `timestamp_out_of_window`。
4. 解密 `echostr`，校验 `receiveid == WECOM_CORP_ID`；失败 → 403 `decrypt_failed`。成功返回明文（`text/plain`）。

### POST `/api/wecom/callback`（事件推送）

处理顺序固定，任何一步失败都不会进入下一步：

1. 请求体大小检查（> 1 MiB → 413 `payload_too_large`）；解析外层 XML（非法 → 400 `invalid_envelope`），取 `Encrypt`（缺失 → 400 `missing_encrypt`）。
2. 取查询参数；缺失 → 403 `missing_parameter`；`timestamp` 非正整数 → 403 `invalid_timestamp`。
3. 签名校验（失败 → 403 `invalid_signature`，此时**尚未解密**，响应体只有错误码）。
4. `timestamp` 偏差检查（> 300 秒 → 403 `timestamp_out_of_window`）。
5. AES-256-CBC 解密：`EncodingAESKey + "="` Base64 解码得 32 字节密钥，IV 取密钥前 16 字节；
   PKCS#7 以 32 字节为块去填充。
6. 按 `16 字节随机串 + 4 字节大端长度 + 消息体 + receiveid` 拆包；长度越界、UTF-8 非法、`receiveid` 不匹配 → 403 `decrypt_failed`。
7. 安全解析事件 XML（拒绝 `DOCTYPE`/`ENTITY`，根元素必须是 `xml`），归一化为四类事件之一；非法 → 400 `invalid_event`；未支持的事件类型返回 `success` 但不落库。
8. 计算去重键并入库；首次写入调用业务处理器且置 `processed`，重复推送返回 `success` 但不再调用处理器。

成功统一返回 `text/plain` 的 `success`（企业微信要求 200 + 非错误响应体）。

错误码与状态码：

| 状态码 | `error` | 触发条件 |
| --- | --- | --- |
| 400 | `invalid_envelope` | 外层 XML 结构非法 |
| 400 | `missing_encrypt` | 外层 XML 缺 `Encrypt` |
| 400 | `invalid_event` | 事件 XML 非法、含 DTD、字段不合法 |
| 403 | `missing_parameter` | 缺少 `msg_signature` / `timestamp` / `nonce`（GET 另含 `echostr`） |
| 403 | `invalid_timestamp` | `timestamp` 不是正整数 |
| 403 | `invalid_signature` | 签名不匹配（此时不解密） |
| 403 | `timestamp_out_of_window` | 时间戳偏差超过阈值 |
| 403 | `decrypt_failed` | 解密/拆包/`receiveid`/UTF-8 校验失败 |
| 413 | `payload_too_large` | 请求体超过上限 |
| 500 | `processing_failed` | 业务处理器抛错；事件行保留 `failed` 供重试 |

## 6. 事件与去重

支持 4 类事件，兼容 `change_external_contact + ChangeType` 与旧式 `Event=add_external_contact` 两种写法：

| 归一化 `event_type` | 来源 |
| --- | --- |
| `change_contact` | `Event=change_contact`，`ChangeType` 原样保留 |
| `add_external_contact` | `change_external_contact/ChangeType=add_external_contact` 或 `Event=add_external_contact` |
| `del_external_contact` | 同上，`del_external_contact` |
| `edit_external_contact` | 同上，`edit_external_contact` |

 去重键由 `FromUserName + CreateTime + Event + ChangeType + UserID/ExternalUserID` 组成，空字段统一用 `-` 作为空值标记，
写入 `dedup_key` 唯一约束。并发重复推送由数据库唯一约束仲裁：只有插入成功的那一次执行处理器，
其余请求读到已存在的行后直接返回成功。`status` 取值 `received` / `processed` / `failed`。

表结构（`wecom_callback_event`）：`id`、`org_id`、`site_id`、`dedup_key`、`event_type`、`payload_json`（PG 上为 JSONB）、
`status`、`received_at`、`processed_at`、`created_at`、`created_by`、`updated_at`、`deleted_at`；
唯一约束 `uq_wecom_callback_event_dedup_key`，索引覆盖 `event_type`、`received_at`、`status`。

## 7. 安全设计

- **先验签后解密**：签名不匹配时请求体不会被解密，避免把攻击者可控密文送进解密路径。
- **常数时间比较**：签名用 `hmac.compare_digest`，避免时序侧信道。
- **重放防护**：`timestamp` 与服务端时间偏差超过阈值直接拒绝；同一事件重复推送因唯一约束只处理一次。
- **密钥只从环境变量读取**：不落配置文件、不写日志；`Settings` 中密钥字段 `repr=False`。
- **日志脱敏**：`SecretRedactingFilter` 对 Token、EncodingAESKey 与密文串做替换，日志只记录 `event_type`、
  `dedup_ref`（去重键 SHA-256 前 12 位）与结果，不记录消息体。
- **XML 安全**：拒绝 `DOCTYPE`/`ENTITY`，限制文档长度，根元素白名单，防止 XXE 与实体膨胀。
- **输入边界**：请求体大小、`msglen` 上限、UTF-8 解码失败均按错误处理，不进入业务逻辑。

## 8. 测试与验证

### PostgreSQL 16（目标后端，必跑）

测试套件用环境变量 `TEST_DATABASE_URL` 切换后端：设置后整套用例（含迁移用例）都连接
PostgreSQL 16；未设置时才使用临时 SQLite 文件作本地可选。连接串请使用有 `CREATEDB`
权限的测试账号，密码中的 URL 保留字符需先做百分号编码。

```
export TEST_DATABASE_URL='postgresql+psycopg://<user>:<password>@<host>:<port>/<database>'
python -m pytest -vv
```

测试隔离与清理（由 `tests/conftest.py` 自动完成，不需要手工建表或清理）：

- 每个测试会话建一个随机独占数据库 `wecom_t_*`；常规用例共用其中的会话专用 schema，
  每个用例前后 `TRUNCATE` 事件表；迁移用例各用一个临时 schema，结束即 `DROP SCHEMA ... CASCADE`。
- 会话结束执行 `DROP DATABASE ... WITH (FORCE)`，不读写 `dazi_test16` 等已有库中的其它表。
- 实际后端、`server_version`、临时库名/共享 schema 与清理统计会打印在 pytest 输出中。

实测结果：**PostgreSQL 16.16 上 82 passed**，退出码 0；完整输出见 `docs/evidence/pytest-pg16.txt`。
其中 AC3 的 `tests/test_dedup.py` 也在 PG16 上通过：同一事件推送 3 次只落 1 行、
`status=processed`、处理器只调用 1 次（见同一证据文件的 `test_dedup.py` 各用例）。

### SQLite（仅本地可选回归）

```
# 清除 TEST_DATABASE_URL 后运行；每个用例使用独立临时 SQLite 文件
python -m pytest -v
```

实测结果：**82 passed**，退出码 0；完整输出见 `docs/evidence/pytest.txt`。
这只是本地可选回归；目标库 PostgreSQL 16 的全量结果以上一节为准。

| AC | 判据 | 覆盖用例 |
| --- | --- | --- |
| AC1 | 自建向量加解密往返一致；签名与独立复算值一致 | `tests/test_crypto.py`、`tests/test_events.py`、`scripts/signature_handcheck.py` |
| AC2 | 签名错误 403；时间戳偏差 >300 秒 403；两种情况均有测试且不解密 | `tests/test_get_callback.py`、`tests/test_post_callback.py` |
| AC3 | 同一事件推 3 次，表内 1 条、处理器只执行 1 次 | `tests/test_dedup.py`、`tests/test_post_callback.py` |
| AC4 | 捕获日志断言不含明文消息体与 EncodingAESKey | `tests/test_logging.py` |

端到端演示（真实 HTTP，非 ASGI 直调）。`demo_client.py` 现在要求显式提供 `DATABASE_URL`，
且必须与服务端是同一个数据库；目标为 PostgreSQL 16，本地可选 SQLite。

```
# 服务端与演示端导出同一个 DATABASE_URL、同一组 WECOM_* 变量后启动服务；
# 另开一个终端导出同样的变量，并设置演示入口 DEMO_BASE_URL 后执行：
python scripts/healthcheck.py
python scripts/demo_client.py
```

演示覆盖：健康检查、GET 有效/坏签名/过期时间戳、四类事件各推 3 次、过期时间戳 POST、
按去重键统计行数与 `processed` 计数，并打印实际数据库后端与版本（不打印连接串）。
PostgreSQL 16.16 实跑 `failures=0`，输出见 `docs/evidence/demo-e2e-pg16.txt`；
SQLite 本地可选用例输出见 `docs/evidence/demo-e2e.txt`。

迁移与约束实测（独立库，跑完即删）：

```
# 导出 PG_ADMIN_DSN 与 PGPASSWORD 后：
python scripts/pg16_migration_check.py
```

实测输出 `RESULT: OK`：13 列、唯一约束、5 个索引（含主键与唯一索引）、`payload_json` 为 `jsonb`、
重复 `dedup_key` 被数据库拒绝、`downgrade base` 后表已删除。见 `docs/evidence/migration-pg16.txt`。

## 9. 接企业微信后台时的配置

在企业微信管理后台把「接收事件服务器」指向部署方的 `https://<domain>/api/wecom/callback`，
并把后台的 Token、EncodingAESKey、CorpID 分别注入同名环境变量；后台点「保存」时平台会发起一次 GET 校验，
本服务按第 5 节流程返回解密后的 `echostr` 明文。密钥轮换时同时更新后台与环境变量并重启进程。

## 10. 已知限制（POC 范围）

- 去重依赖数据库唯一约束，单库多实例部署可用，但不做跨库分布式去重。
- `processing_failed` 只保留失败行供重试，未内置重试队列与告警。
- 未实现企业微信「主动调用接口」与通讯录同步，仅接收回调。
- 目标数据库是 PostgreSQL 16（迁移、JSONB、全量测试与端到端演示均已在 16.16 实测）；
  SQLite 仅用于本地可选的快速回归/演示，不作为交付验收环境。
