# 飞书学习助手

当前仓库已包含 PR1 基础设施与 PR2 AI 卡片生成：提供 FastAPI 应用骨架、配置、SQLite 数据层、Alembic 迁移、健康检查，以及可替换的卡片草稿生成器。飞书接入、卡片持久化、FSRS 排期与提醒调度尚未实现。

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

缺少 `DATABASE_URL` 时应用拒绝启动。`CARD_GENERATOR_PROVIDER=mock` 无需任何 LLM 配置；切换为 `llm` 时必须同时提供 `LLM_BASE_URL`、`LLM_API_KEY` 和 `LLM_MODEL`，否则应用拒绝启动。非空的 `LLM_BASE_URL` 必须是合法的 HTTP/HTTPS URL；包含认证信息、查询参数或片段的地址会被拒绝，应用无法启动。`LLM_API_KEY` 不会出现在 Settings 的 repr 或日志中。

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

必须只启动一个 Uvicorn worker。后续飞书长连接和定时任务都要求常驻单进程，多 worker 会导致重复消费事件和重复发送提醒；本项目不支持部署到无状态按需运行的 Serverless 平台。

## 测试与代码质量

```bash
pytest
pytest --cov=app --cov-report=term-missing
ruff check .
mypy app
```

测试全部使用 `pytest` 临时目录中的 SQLite 数据库，不读取或修改 `data/study.db`，也不访问真实飞书、模型或用户数据；LLM 适配器测试使用 `httpx.MockTransport` 和注入的 sleep，不会发出真实网络请求；临时数据库文件在测试结束后清理。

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
  config.py          Pydantic Settings
  db/                引擎、Session、ORM 模型、UTC 时间类型
  domain/cards.py    卡片草稿领域模型与校验
  domain/types.py    领域枚举、UUID 与 UTC 辅助函数
  factory.py         FastAPI 应用工厂
  main.py            Uvicorn 入口
alembic/             Alembic 配置与迁移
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

当前仍不包含飞书长连接、数据库卡片持久化、FSRS 算法、定时提醒、管理页面或部署脚本。PR2 只提供卡片草稿生成；状态流转、持久化和排期将在后续 PR 中实现。
