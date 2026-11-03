# 飞书学习助手

当前仓库已包含 PR1 基础设施、PR2 AI 卡片生成、PR3 FSRS 复习排期与 PR4 飞书机器人基础能力：提供 FastAPI 应用骨架、配置、SQLite 数据层、Alembic 迁移、健康检查、可替换的卡片草稿生成器、卡片激活与复习评分，以及飞书私聊文本消息接收、用户落库、事件幂等、基础命令和帮助卡片。提醒调度、AI 卡片确认、复习会话状态机与群聊 @机器人尚未实现。

## 环境要求

- Python 3.12（`pyproject.toml` 要求 `>=3.12`）
- SQLite 由 Python 标准库提供
- Windows、Linux 或 macOS

```bash
python --version
```

## 安装

```bash
python -m venv .venv
source .venv/Scripts/activate        # Windows Git Bash
# PowerShell: .venv\Scripts\Activate.ps1
# Linux/macOS: source .venv/bin/activate

python -m pip install --upgrade pip
pip install -e ".[dev]"
```

## 配置

复制示例配置后按需修改，`.env` 不得提交：

```bash
cp .env.example .env
```

| 环境变量 | 必填 | 默认值 | 说明 |
| --- | --- | --- | --- |
| `DATABASE_URL` | 是 | 无 | SQLAlchemy 连接字符串，本地使用 `sqlite:///data/study.db` |
| `APP_ENV` | 否 | `development` | `development`、`test` 或 `production` |
| `LOG_LEVEL` | 否 | `INFO` | 应用日志级别，作用于 `app` 命名空间及根日志 |
| `CARD_GENERATOR_PROVIDER` | 否 | `mock` | 卡片生成实现：`mock` 或 `llm` |
| `LLM_BASE_URL` | `provider=llm` 时必填 | 无 | OpenAI-compatible API 根地址，必须是 HTTP/HTTPS URL 且不含认证信息、查询参数或片段，例如 `https://api.example.com/v1` |
| `LLM_API_KEY` | `provider=llm` 时必填 | 无 | 模型 API Key，使用 SecretStr 管理 |
| `LLM_MODEL` | `provider=llm` 时必填 | 无 | 模型名称 |
| `LLM_TIMEOUT_SECONDS` | 否 | `30` | 单次请求超时秒数，范围 1–120 |
| `LLM_MAX_RETRIES` | 否 | `2` | 可重试错误的最大重试次数，范围 0–3 |
| `LLM_MAX_CARDS` | 否 | `10` | 单次生成卡片上限，范围 1–10 |
| `FEISHU_ENABLED` | 否 | `false` | 是否启用飞书机器人 worker |
| `FEISHU_APP_ID` | `FEISHU_ENABLED=true` 时必填 | 无 | 飞书自建应用 App ID |
| `FEISHU_APP_SECRET` | `FEISHU_ENABLED=true` 时必填 | 无 | 飞书自建应用 App Secret，使用 SecretStr 管理 |

缺少 `DATABASE_URL` 时应用拒绝启动。`CARD_GENERATOR_PROVIDER=mock` 无需任何 LLM 配置；切换为 `llm` 时必须同时提供 `LLM_BASE_URL`、`LLM_API_KEY` 和 `LLM_MODEL`，否则应用拒绝启动。非空的 `LLM_BASE_URL` 必须是合法的 HTTP/HTTPS URL；包含认证信息、查询参数或片段的地址会被拒绝，应用无法启动。`LLM_API_KEY` 不会出现在 Settings 的 repr 或日志中。

飞书配置默认关闭，关闭时不配置 App ID 和 App Secret 也能正常启动 FastAPI。设置 `FEISHU_ENABLED=true` 后必须同时提供 `FEISHU_APP_ID` 和 `FEISHU_APP_SECRET`，空字符串会归一化为未配置并导致启动校验失败。`FEISHU_APP_SECRET` 使用 `SecretStr`，不会出现在 Settings 的 repr、日志或校验异常中。

## 数据库与迁移

数据库目录不会被自动备份或提交到 Git，首次运行前创建数据目录：

```bash
mkdir -p data
alembic upgrade head
```

迁移必须在部署流程中显式执行，应用启动时不会自动迁移。`alembic upgrade head` 可重复执行，已应用的迁移不会重复写入。当前包含 `0001`（初始结构）和 `0002`（用户一致性、状态约束与表结构加固）；`0002` 使用 SQLite batch 模式重建表，并在降级时可回到 `0001`。

```bash
alembic current
alembic history
```

SQLite 连接启用 WAL、`foreign_keys` 和 5000ms `busy_timeout`，并使用 `check_same_thread=False`，以支持 FastAPI 线程池与后续后台调度并存。数据库时间统一以 UTC 写入，展示时区转换由应用层负责（默认 `Asia/Shanghai`）。

数据库文件必须位于持久化目录。生产环境应每日将数据库备份到部署目录之外；建议使用 SQLite 在线备份或在停止进程后复制整个 `data/` 目录（同目录下可能包含 `-wal` 和 `-shm` 文件）。

## AI 卡片生成

PR2 只生成卡片草稿，不写入数据库、不调用飞书、不进入复习排期。`app/domain/cards.py` 定义 `CardDraft`、`GenerateCardsRequest` 和 `GenerateCardsResult`：正面最多 500 字、背面最多 2000 字、标签最多 5 个且每个最多 32 字，`source_quote` 可选且最多 1000 字；非空的 `source_quote` 必须在折叠连续空白后能作为 `source_text` 的子串找到（不做模糊匹配或去标点），否则校验失败。结果按规范化后的正面去重并保留首次出现顺序，且不会超过请求的 `max_cards`；超限直接报错，不会静默截断。AI 领域模型不包含 ORM 卡片、数据库 ID 或 FSRS 状态。

`app/ai/` 提供可替换的 `CardGenerator` 协议和两种实现：

- `MockCardGenerator`：确定性、无网络，默认实现，适合本地开发和测试；
- `OpenAICompatibleCardGenerator`：使用 `httpx.AsyncClient` 调用 OpenAI-compatible 的 `POST {LLM_BASE_URL}/chat/completions`，不依赖厂商专用 SDK。

LLM 适配器只发送 `model`、`messages` 和 `temperature`（默认 `0.2`）。遇到 408、429、500、502、503、504、网络错误或超时会按 `LLM_MAX_RETRIES` 重试；其他 4xx 不重试。模型输出不是合法 JSON 或未通过卡片结构校验时，会追加一次修复提示并重试一次，仍失败则抛出类型化异常。异常与日志不会包含 API Key、完整原文、完整模型响应或 Authorization 头。提示词把学习材料视为不可信数据，要求只使用原文事实、正面不泄露答案，并只输出指定 JSON。

应用启动时通过 `create_card_generator` 选择实现，并保存在 `app.state.card_generator`。无论生成器由应用创建还是由调用方注入，`create_app` 都会在生命周期结束时调用一次 `close()`：

```python
from app.ai.factory import create_card_generator
from app.config import get_settings
from app.domain.cards import GenerateCardsRequest

generator = create_card_generator(get_settings())
try:
    result = await generator.generate(
        GenerateCardsRequest(source_text="……", max_cards=5)
    )
finally:
    await generator.close()
```

当前没有新增业务路由，`/healthz` 行为不变。

## FSRS 复习排期

PR3 使用 [Py-FSRS](https://github.com/open-spaced-repetition/py-fsrs) 并精确锁定 `fsrs==6.3.2`，不安装 optimizer 相关可选依赖。调度器使用 `Scheduler(enable_fuzzing=False)`，`desired_retention` 保持默认 `0.9`；MVP 阶段关闭随机模糊以保证测试和排期结果可复现。

`app/scheduling/fsrs_adapter.py` 是纯领域适配层，不接触数据库：

- `new_card(card_uuid, now)` 创建 FSRS `Learning` 状态，`due == now`；
- `review(card_state, rating, reviewed_at)` 调用官方 `Scheduler.review_card()`，返回新状态和官方 `ReviewLog`；
- `serialize_state()` / `deserialize_state()` 使用官方 `to_dict()` / `from_dict()`，不手写字段转换。

FSRS 内部 `card_id` 由卡片 UUID 确定性转换（`UUID(card_uuid).int`），不依赖时间、随机数或数据库自增。所有时间必须带时区并统一转为 UTC；Py-FSRS 只接受 UTC，naive 时间或本地时区会在进入算法前被拒绝。`FsrsCardState` 使用 Pydantic 严格校验（`extra="forbid"`）卡片 ID、状态、步骤、stability、difficulty、UTC `due` 与可选 `last_review`；非法 JSON、缺字段、非法状态或非 UTC 时间统一抛出 `InvalidFsrsStateError`，异常信息不包含卡片正文或完整 FSRS 载荷。

`app/services/review_service.py` 提供三个操作，全部由调用方传入 SQLAlchemy `Session`，成功时显式提交，异常向上传播并由会话层回滚：

- `activate_card(session, *, card_id, user_id, now=None)`：仅 `DRAFT` 卡片可首次激活为 `ACTIVE`，初始化 FSRS、写入 `cards.fsrs` 并将 `due_at` 设为 FSRS 到期时间；已激活卡片重复调用是幂等的，不会重置进度或修改到期时间；`SUSPENDED`、`DELETED`、不存在或其他用户的卡片会被拒绝；`DRAFT` 但已存在 FSRS 数据视为损坏并拒绝覆盖。
- `review_card(session, *, card_id, user_id, rating, reviewed_at=None)`：仅 `ACTIVE` 且已到期的卡片可复习，未到期返回 `CardNotDueError`，不做提前复习。校验存储的 FSRS 状态与 `cards.due_at` 一致后调用官方调度器，更新 `cards.fsrs`、`cards.due_at`、`cards.updated_at`，并写入一条 `review_logs`（评分、复习时间、评分前后到期时间）；任一步失败时卡片与日志一起回滚。
- `list_due_cards(session, *, user_id, now=None, limit=20)`：只返回 `ACTIVE`、`due_at` 非空且 `<= now` 的卡片，按 `due_at`、`id` 升序稳定排序，`limit` 限制为 1–50；只读取数据库，不修改状态。

评分使用 1–4 的整数枚举，与 FSRS 官方评分一一对应：

| 评分 | 含义 |
| --- | --- |
| 1 `AGAIN` | 完全忘记，需要重学 |
| 2 `HARD` | 回忆困难，勉强答对 |
| 3 `GOOD` | 正常回忆，答对 |
| 4 `EASY` | 轻松答对 |

`reviewed_at` 缺省使用当前 UTC 时间；naive 时间被拒绝，带非 UTC 时区的时间会先转换为 UTC。PR3 不实现飞书消息、提醒发送、复习会话状态机、卡片确认 UI 或任何新公开路由，这些属于 PR4/PR5。

## 飞书机器人（PR4）

PR4 使用飞书官方 Python SDK `lark-oapi==1.7.5` 的长连接模式接收 `im.message.receive_v1` 事件，只处理私聊（`p2p`）中的文本消息。SDK 接口核对结果见 [`docs/feishu-sdk-spike.md`](docs/feishu-sdk-spike.md)。

### 飞书应用配置

1. 在飞书开放平台创建企业自建应用。
2. 在应用能力中开启机器人。
3. 在事件订阅中选择长连接模式，并订阅 `im.message.receive_v1`。
4. 在权限管理中开通接收消息、以应用身份发送消息等所需权限。权限名称和审核要求在飞书控制台中查看，以控制台为准。
5. 发布应用版本，并确保目标用户可用。
6. 将 App ID 和 App Secret 写入运行环境的 `FEISHU_APP_ID`、`FEISHU_APP_SECRET`，不要提交到 Git。

长连接由 worker 进程主动连接飞书，无需公网 HTTP 回调地址，也无需自行实现签名或解密。

### 启动方式

FastAPI 与飞书 worker 必须是两个独立进程：

```bash
# 进程 1：HTTP 服务
uvicorn app.main:app --workers 1 --host 0.0.0.0 --port 8000

# 进程 2：飞书长连接 worker
python -m app.channels.feishu.worker
```

- 飞书 worker 不启动 Uvicorn、APScheduler 或任何 HTTP 路由。
- 同一个飞书应用只能运行一个 worker 进程，多进程会重复消费事件和重复回复。
- `FEISHU_ENABLED=false` 时 worker 会记录明确错误并以非零状态退出，不会建立长连接。
- worker 启动时会验证数据库连通性和 Alembic head；数据库不可用或未迁移时 worker 会明确失败，不会构造 Feishu Client 或进入长连接。
- worker 不会自动执行 migration，部署前仍必须显式运行 `alembic upgrade head`。
- CLI 遇到未预期的运行异常时只记录固定文案和异常类型（`error_type`），不输出 traceback、SDK 原始响应或其他异常详情。
- worker 收到 `KeyboardInterrupt` 时记录日志并释放数据库连接；lark-oapi 1.7.5 没有公开的停止长连接 API，连接随进程退出由操作系统回收。

### 命令与消息

当前只支持私聊文本消息：

| 输入 | 回复 |
| --- | --- |
| `/ping` 或 `\ping` | 文本 `pong` |
| `/help` 或 `\help` | 帮助卡片 |

命令会去除首尾空白且大小写不敏感。其他文本返回固定简短帮助，不回显用户原文，也不包含用户输入的命令内容。群聊消息直接忽略；群聊 @机器人和按钮交互留到 PR5。

帮助卡片只包含标题、说明和纯文本元素，不包含按钮或回调数据，因此 PR4 不实现 `card.action.trigger`。

### 幂等与失败处理

每条事件先通过 `processed_events.event_id` 唯一约束领取（claim）：领取成功才继续处理用户落库和命令回复，重复事件直接忽略。处理或发送失败时会删除该事件记录并重新抛出异常，使同一条事件可以再次尝试。

已知风险：claim 成功后、处理完成前如果进程崩溃，该事件不会自动重试，因为当前表只记录事件 ID。PR5 将引入状态、租约或 outbox 来覆盖这个窗口。发送失败自动重试仍属于 PR5 前待处理风险；当前实现不会无限重试，避免形成重复消息风暴。

用户以 `channel=feishu`、`open_id` 作为外部 ID 落库；同一用户再次发消息会更新其 `chat_id`。消息正文、open_id 和 App Secret 不写入应用日志；worker 只记录启动、关闭、事件 ID、处理结果和错误类型。

## 启动

```bash
uvicorn app.main:app --workers 1 --host 0.0.0.0 --port 8000
curl http://127.0.0.1:8000/healthz
```

健康检查成功返回：

```json
{"status":"ok"}
```

健康检查会验证数据库连通性、`alembic_version` 是否存在，以及当前 revision 是否等于代码中的 Alembic head。数据库不可用、未迁移或 revision 过期时返回 HTTP 503，错误信息不包含数据库路径、连接字符串或内部异常文本；请先执行 `alembic upgrade head`。

必须只启动一个 Uvicorn worker。飞书长连接运行在独立的 worker 进程中，且同一应用只能运行一个 worker；多进程会导致重复消费事件和重复回复。后续定时任务同样要求常驻单进程，本项目不支持部署到无状态按需运行的 Serverless 平台。

## 测试与代码质量

```bash
pytest
pytest --cov=app --cov-report=term-missing
ruff check .
mypy app
```

测试全部使用 `pytest` 临时目录中的 SQLite 数据库，不读取或修改 `data/study.db`，也不访问真实飞书、模型或用户数据；LLM 适配器测试使用 `httpx.MockTransport` 和注入的 sleep，不会发出真实网络请求。飞书测试使用普通 dict 或离线构造的 SDK 事件对象，client 与 worker 通过 fake transport / fake runtime 注入，不启动真实长连接，也不访问飞书 API。临时数据库文件在测试结束后清理。

## 构建

```bash
python -m build
```

构建产物位于 `dist/`。`alembic/` 迁移文件属于部署所需内容，发布时应与源码或部署包一并提供。

## 目录结构

```text
app/
  ai/                CardGenerator 协议、Mock、OpenAI-compatible 适配器与工厂
  api/health.py      健康检查路由
  channels/          渠道 DTO、飞书事件解析、命令、卡片、client、handler 与 worker
  config.py          Pydantic Settings
  db/                引擎、Session、ORM 模型、UTC 时间类型
  domain/cards.py    卡片草稿领域模型与校验
  domain/types.py    领域枚举、UUID 与 UTC 辅助函数
  repositories/      用户 upsert 与事件幂等仓储
  scheduling/        FSRS 适配器、状态 DTO、类型化异常
  services/          复习激活、评分与到期队列服务
  factory.py         FastAPI 应用工厂
  main.py            Uvicorn 入口
alembic/             Alembic 配置与迁移
docs/                SDK 核对与设计记录
tests/               测试
```

## 数据模型

- `users`：渠道、外部 ID、聊天 ID、时区、提醒时间、每日新卡上限
- `sources`：原始学习内容及处理状态（`pending`、`drafted`、`accepted`、`failed`）
- `cards`：正反面、标签 JSON、状态、FSRS JSON、到期时间
- `review_logs`：评分、复习时间、评分前后到期时间
- `review_sessions`：当前卡片、步骤（`awaiting_review`、`answer_revealed`、`awaiting_rating`）、版本号；每个用户最多一个活动会话
- `processed_events`：已处理的飞书事件 ID
- `reminders`：用户、本地日期、提醒类型、发送时间

`sources`、`cards` 均以 `(id, user_id)` 唯一，`cards.source_id` 与 `review_logs.card_id` 通过复合外键绑定到同一用户的来源与卡片，防止跨用户引用。删除用户时，其来源、卡片、复习记录、会话和提醒按外键级联清理。

`reminders` 在用户首次领取发送任务时先写入记录（`sent_at` 可为空），利用 `UNIQUE(user_id, local_date, kind)` 保证进程重启后也不会重复发送同一天的同类提醒。

## 后续阶段

PR4 已提供飞书私聊文本消息接收、用户落库、事件幂等、`/ping`、`/help`、纯文本回复和帮助卡片，但尚未接入 AI 卡片确认与 FSRS 业务流程。群聊 @机器人、交互卡片按钮、复习会话状态机、提醒调度、管理页面和部署脚本将在 PR5 及后续阶段实现。
