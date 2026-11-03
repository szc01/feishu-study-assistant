# 飞书学习助手

当前仓库已包含 PR1 基础设施、PR2 AI 卡片生成、PR3 FSRS 复习排期、PR4 飞书机器人基础能力与 PR5A 内容工作流：提供 FastAPI 应用骨架、配置、SQLite 数据层、Alembic 迁移、健康检查、可替换的卡片草稿生成器、卡片激活与复习评分，以及飞书私聊文本消息接收、学习内容转卡片草稿、`/pending` / `/accept` / `/discard`、事件租约与两次尝试。AI 调用在独立线程执行，不阻塞飞书长连接回调。复习会话、每日提醒与群聊 @机器人尚未实现。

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

迁移必须在部署流程中显式执行，应用启动时不会自动迁移。`alembic upgrade head` 可重复执行，已应用的迁移不会重复写入。当前包含 `0001`（初始结构）、`0002`（用户一致性、状态约束与表结构加固）、`0003`（内容工作流）和 `0004`（单用户单 open source）；`0002` 与 `0003` 使用 SQLite batch 模式重建表，均可降级到上一版本。`0003` 为来源增加 `external_message_id` 与 `(user_id, external_message_id)` 唯一约束，为卡片增加 `source_quote`、`confidence`，为事件表增加 `status`、`attempts`、`updated_at`、`last_error_type`；升级时已有事件视为 `completed`，已有来源的消息 ID 与已有卡片的摘录、置信度均为空。降级到 `0002` 时 `discarded` 来源会归一为 `failed`，其余数据保留。

`0004` 增加部分唯一索引 `uq_sources_one_open_per_user ON sources(user_id) WHERE status IN ('pending', 'drafted')`，同一用户最多只能有一条 `pending` 或 `drafted` 来源，`failed`、`accepted`、`discarded` 不占用该约束。升级前如果同一用户已存在多条 open source，`0004` 会因唯一约束失败并保持原 revision，不会删除或静默修改任何数据；需要手动把多余来源改为终态（或只保留一条）后重新执行 `alembic upgrade head`。降级 `0004` 到 `0003` 只删除该索引，保留全部数据。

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
- `activate_source_cards(session, *, source_id, user_id, now=None, commit=True)`：按 `created_at`、`id` 顺序激活同一来源下所有 `DRAFT` 卡片，返回本次新激活数量；已激活卡片跳过且不修改到期时间，遇到非法状态或损坏 FSRS 时整批回滚。`commit=False` 时服务自身不提交，由调用方在同一会话中继续写入并最终提交；异常时服务仍会回滚当前事务。PR5A 的 `/accept` 使用 `commit=False` 与来源状态更新组成单个事务。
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
- worker 启动时会验证数据库连通性和 Alembic head；数据库不可用或未迁移时 worker 会明确失败，不会构造 Feishu Client 或进入长连接。schema 校验在全部依赖之前完成。
- worker 的依赖创建顺序为数据库与 schema → 卡片生成器 → 工作流执行器 → Feishu Client → 学习工作流与 handler → 长连接 runtime；关闭顺序为 runtime → 生成器 → 执行器 → 数据库。生成器通过执行器自己的事件循环关闭：worker 先 `runtime.close()`，再用 `executor.submit(generator.close()).result(timeout=10)` 等待关闭，最后关闭执行器和数据库；生成器关闭失败只记录异常类型，不会阻断执行器与数据库释放。只有执行器不存在或 `submit` 本身失败时才退回 `asyncio.run(generator.close())`，不会在 executor 线程之外关闭仍绑定该事件循环的生成器。
- worker 不会自动执行 migration，部署前仍必须显式运行 `alembic upgrade head`。
- CLI 遇到未预期的运行异常时只记录固定文案和异常类型（`error_type`），不输出 traceback、SDK 原始响应或其他异常详情。
- worker 收到 `KeyboardInterrupt` 时记录日志并释放数据库连接；lark-oapi 1.7.5 没有公开的停止长连接 API，连接随进程退出由操作系统回收。

### 命令与消息

当前只支持私聊（`p2p`）文本消息；除命令外的普通文本会进入 PR5A 的内容工作流：

| 输入 | 回复 |
| --- | --- |
| `/ping` 或 `\ping` | 文本 `pong` |
| `/help` 或 `\help` | 帮助卡片 |
| `/pending` 或 `\pending` | 当前草稿摘要卡片；没有草稿时返回固定提示 |
| `/accept` 或 `\accept` | 激活当前草稿中的全部卡片，返回激活数量并提示后续 `/review` |
| `/discard` 或 `\discard` | 丢弃当前草稿并删除其草稿卡片 |
| 其他普通文本 | 按 PR5A 流程生成卡片草稿摘要卡片 |

命令会去除首尾空白且大小写不敏感。未知命令返回固定提示，不回显用户输入。群聊消息直接忽略；群聊 @机器人、`card.action.trigger` 和按钮交互留到 PR5B。

帮助卡片和草稿摘要卡片只包含标题、说明和纯文本元素，不包含按钮或回调数据，因此 PR5A 仍不实现 `card.action.trigger`。

### 幂等与失败处理

每条事件先通过 `processed_events.event_id` 唯一约束领取（claim），事件记录包含 `status`、`attempts`、`updated_at` 和 `last_error_type`：

- 新事件插入为 `processing`、`attempts=1`；
- `completed` 事件直接忽略；
- `failed` 事件可重新领取，`attempts+1`；
- `processing` 且租约未超过 5 分钟的事件忽略；
- `processing` 且超过 5 分钟的陈旧事件可重新领取，`attempts+1`。

领取使用唯一约束加条件 `UPDATE`，不做先读后写。每次事件投递最多自动尝试 2 次：第一次失败标记为 `failed` 后立即重领并重试；第二次仍失败时保留 `failed` 记录并记录 `error_type`，不再继续重试，避免无限循环和重复消息风暴。失败记录不再删除，也不再使用 `release_event`。

已知风险：`processing` 租约超过 5 分钟后可被重领，但当前长连接不会主动重放事件，也没有人工重放入口；claim 成功、处理完成前进程崩溃仍可能丢失该次处理。PR5B 将设计 outbox、恢复任务或人工重放入口覆盖该窗口。若首次发送实际成功但客户端报错，重试可能产生重复回复；这是当前两次尝试策略的已知代价。

用户以 `channel=feishu`、`open_id` 作为外部 ID 落库；同一用户再次发消息会更新其 `chat_id`。消息正文、open_id 和 App Secret 不写入应用日志；worker 只记录启动、关闭、事件 ID、处理结果和错误类型。

日志中的“飞书事件已入队”只表示 handler 已把任务提交给执行器，不代表 AI 生成或回复已完成；只有 handler 在 `mark_event_completed` 成功后才记录“飞书事件处理完成”。解析失败、提交失败和任务执行失败分别使用各自的固定日志。

## 飞书内容工作流（PR5A）

PR5A 覆盖“学习内容转卡片草稿、确认/丢弃、事件可靠性”，不包含复习会话和每日提醒。

### 内容生成流程

1. 用户在私聊中发送普通文本，worker 立即把处理任务提交到独立执行器，长连接回调不等待 AI。
2. `StudyWorkflowService` 去除首尾空白；空内容返回固定提示，超过 20000 字返回精简提示。
3. 按 `(user_id, external_message_id)` 查找同一条飞书消息；同一消息重复投递不会创建重复来源：
   - 已 `accepted` 或 `discarded`：返回固定状态提示；
   - 已 `drafted`：直接返回已有草稿摘要，不再次调用 AI；
   - `pending` 或 `failed`：继续为已有来源生成，不创建新来源。
4. 同一用户已有 `pending` 或 `drafted` 来源时，新内容返回“请先 /accept 或 /discard 处理当前草稿”，不创建新来源。
5. 否则创建 `pending` 来源并提交，调用现有 `CardGenerator`，`max_cards=10`。
6. 生成成功后在一个事务中写入卡片的 `front`、`back`、`tags`、`source_quote`、`confidence`，状态为 `draft`，`fsrs` 与 `due_at` 为空；来源变为 `drafted`，回复草稿摘要卡片。
7. 生成或写入失败时来源变为 `failed`，回复固定错误提示；用户重新发送相同内容（相同 `message_id`）会复用该来源重试生成，不产生重复来源。日志只记录来源 ID 和异常类型，不记录学习内容、模型输出或 provider 异常详情。

草稿摘要卡片只显示总数和前 5 张卡片正面，不显示背面答案或完整学习内容。

### 命令语义

- `/pending`：返回最近一条 `pending` 或 `drafted` 来源的摘要；最多 5 个正面，没有草稿时返回固定提示。
- `/accept`：对最近一条 `drafted` 来源批量激活全部草稿卡片并初始化 FSRS；重复调用不会重复激活或改变 `due_at`，部分卡片已激活时只激活剩余草稿。激活卡片、把来源改为 `accepted` 和更新 `updated_at` 在同一个事务中提交，任一步失败都会回滚全部改动，来源保持 `drafted`、卡片保持原状态。成功后回复本次激活数量和 `/review` 预告；只有 `DRAFT` 或 `ACTIVE` 卡片的来源可被接受，全部为 `deleted` 时返回无草稿提示。
- `/discard`：先检查当前 `drafted` 来源是否已有 `ACTIVE` 卡片；存在时返回“该草稿已有部分卡片激活，请发送 /accept 完成激活。”并且不修改任何数据。全部卡片为 `DRAFT` 或 `DELETED` 时，把 `DRAFT` 卡片标记为 `deleted`，来源变为 `discarded`；重复调用返回固定提示，不修改已处理数据。
- `/review` 尚未实现，`/accept` 的回复只包含后续功能预告。

所有来源和卡片查询都带 `user_id`，命令不会读取或修改其他用户的数据。

### 执行器隔离

`app/channels/feishu/executor.py` 提供 `AsyncWorkflowExecutor`：独立线程持有持久事件循环和 `asyncio.Queue`，按入队顺序串行执行任务。飞书回调只负责解析事件并调用 `submit()`，AI 请求和数据库工作都在执行器线程中完成，因此最长 30 秒以上的模型调用不会阻塞 lark-oapi 的 asyncio 事件循环。任务异常通过 `Future` 返回，日志只记录异常类型。worker 在关闭时先关闭长连接，再通过执行器提交并等待生成器关闭，接着关闭执行器和数据库；生成器的 `generate` 与 `close` 在同一执行器线程和事件循环中运行，任一关闭步骤失败不会阻断后续资源释放。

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

测试全部使用 `pytest` 临时目录中的 SQLite 数据库，不读取或修改 `data/study.db`，也不访问真实飞书、模型或用户数据；LLM 适配器测试使用 `httpx.MockTransport` 和注入的 sleep，不会发出真实网络请求。飞书测试使用普通 dict 或离线构造的 SDK 事件对象，client、runtime、generator 和 executor 均通过 fake 注入，不启动真实长连接，也不访问飞书 API；执行器测试等待真实线程任务完成，但只执行短协程，不等待真实 AI。迁移测试覆盖 `0003` 的升级、降级、再次升级、数据保留、唯一约束和 CHECK 约束。临时数据库文件在测试结束后清理。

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
  channels/          渠道 DTO、飞书事件解析、命令、卡片、client、handler、executor 与 worker
  config.py          Pydantic Settings
  db/                引擎、Session、ORM 模型、UTC 时间类型
  domain/cards.py    卡片草稿领域模型与校验
  domain/types.py    领域枚举、UUID 与 UTC 辅助函数
  repositories/      用户 upsert 与事件租约仓储
  scheduling/        FSRS 适配器、状态 DTO、类型化异常
  services/          复习激活/评分、到期队列与学习内容工作流
  factory.py         FastAPI 应用工厂
  main.py            Uvicorn 入口
alembic/             Alembic 配置与迁移
docs/                SDK 核对与设计记录
tests/               测试
```

## 数据模型

- `users`：渠道、外部 ID、聊天 ID、时区、提醒时间、每日新卡上限
- `sources`：原始学习内容、飞书消息 ID 及处理状态（`pending`、`drafted`、`accepted`、`discarded`、`failed`）
- `cards`：正反面、标签 JSON、来源摘录、置信度、状态、FSRS JSON、到期时间
- `review_logs`：评分、复习时间、评分前后到期时间
- `review_sessions`：当前卡片、步骤（`awaiting_review`、`answer_revealed`、`awaiting_rating`）、版本号；每个用户最多一个活动会话
- `processed_events`：事件 ID、状态（`processing`、`completed`、`failed`）、尝试次数、更新时间与最近错误类型
- `reminders`：用户、本地日期、提醒类型、发送时间

`sources`、`cards` 均以 `(id, user_id)` 唯一，`cards.source_id` 与 `review_logs.card_id` 通过复合外键绑定到同一用户的来源与卡片，防止跨用户引用。`sources` 另有 `(user_id, external_message_id)` 唯一约束，`external_message_id` 为空时不参与去重。删除用户时，其来源、卡片、复习记录、会话和提醒按外键级联清理。

`reminders` 在用户首次领取发送任务时先写入记录（`sent_at` 可为空），利用 `UNIQUE(user_id, local_date, kind)` 保证进程重启后也不会重复发送同一天的同类提醒。

## 后续阶段

PR5A 已提供飞书私聊学习内容转卡片草稿、`/pending`、`/accept`、`/discard`、事件租约、两次尝试与独立工作流执行器，但尚未实现 `/review`、复习会话状态机、每日提醒和群聊 @机器人。PR5B 将实现复习问答、会话状态机与提醒调度；群聊 @机器人、交互卡片按钮、事件 outbox/人工重放、管理页面和部署脚本在后续阶段实现。
