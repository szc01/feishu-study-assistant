# 飞书学习助手

> 面向个人学习场景的飞书智能复习助手：将学习材料转成记忆卡片，使用 FSRS 安排复习，并通过飞书私聊完成主动回忆、评分和每日提醒。

**项目状态：** MVP 已完成并部署验证

**运行方式：** 飞书长连接 worker + FastAPI 健康检查 + SQLite 单机存储

**适用场景：** 个人学习、课程复习、面试知识巩固

## 项目概览

用户只需把学习内容发送到飞书机器人私聊。系统会异步调用 OpenAI-compatible 模型，将内容拆成问答卡片，并在用户确认后进入 FSRS 复习流程。

项目重点不是简单调用模型，而是处理真实机器人服务中的工程问题：

- 飞书长连接回调与 AI 调用隔离；
- 事件幂等、租约、claim token 和启动恢复；
- FSRS 复习状态与卡片、日志的事务一致性；
- 每日提醒的时区、补发窗口和发送幂等；
- SIGTERM 优雅关闭和运行期自动重连；
- SQLite WAL、迁移、在线备份和恢复校验。

## 核心功能

| 能力 | 说明 |
| --- | --- |
| 学习内容转卡片 | 支持 Mock 和 OpenAI-compatible LLM，校验卡片结构与原文引用 |
| 草稿管理 | `/pending`、`/accept`、`/discard`、`/retry` |
| 卡片浏览与删除 | `/cards` 分页查看 active 卡片；`/delete` 预览并确认清除卡片正文、保留无内容删除标记 |
| 主动回忆 | `/review`、`/answer`，先回忆再查看答案 |
| 记忆排期 | 使用 FSRS，根据 `1-4` 评分计算下一次到期时间 |
| 每日提醒 | APScheduler 每分钟扫描，按用户时区在补发窗口内发送一次 |
| 事件恢复 | 持久化 payload 与 claim token，worker 启动时恢复遗留事件 |
| 运维能力 | Docker Compose、systemd、生产预检、备份、恢复和日志轮转 |
| 质量保障 | Ruff、mypy、pytest、Alembic upgrade/downgrade 和覆盖率测试 |

## 技术栈

| 分类 | 技术 |
| --- | --- |
| 语言与框架 | Python 3.12、FastAPI、Pydantic v2 |
| 飞书接入 | lark-oapi 1.7.5、WebSocket 长连接、`im.message.receive_v1` |
| AI 接入 | OpenAI-compatible Chat Completions、httpx、结构化 JSON 校验 |
| 记忆算法 | Py-FSRS 6.3.2 |
| 数据层 | SQLite WAL、SQLAlchemy 2、Alembic |
| 调度与异步 | APScheduler、asyncio、独立 workflow executor |
| 部署与运维 | Docker Compose、systemd、cron、SQLite 在线备份 |
| 质量工具 | pytest、pytest-cov、Ruff、mypy |

## 工程亮点

- **可靠事件处理：** 同步 claim 后才返回飞书回调，payload 和 token 持久化，旧 token 不能覆盖新领取者。
- **崩溃恢复：** 启动时恢复 `processing` 或 `failed` 且未达到总尝试上限的事件，语义为 at-least-once。
- **异步隔离：** 飞书回调只做短暂数据库 claim，AI 请求在独立 executor 事件循环中串行执行。
- **复习一致性：** 卡片 FSRS 状态、到期时间、复习日志和会话在同一事务内提交。
- **提醒幂等：** 使用用户、本地日期和提醒类型唯一约束，避免同一天重复发送。
- **可验证运维：** 提供生产预检、SIGTERM 验证、备份恢复和容器权限检查。

## 适用边界与已知限制

- 目标用户规模为个人或小规模单机使用，不宣称生产级高并发或高可用。
- 数据库使用单机 SQLite，不支持多实例共享写入和水平扩容。
- 飞书 worker 必须保持单实例，否则可能重复消费事件、回复和提醒。
- 当前只处理飞书私聊文本，不支持群聊 @机器人、图片、文件和交互卡片按钮。
- 事件恢复语义为 at-least-once，在发送成功后、完成状态写入前崩溃时可能重复回复。
- 启动恢复单次最多处理 50 条遗留事件，更大积压需要再次启动 worker。
- 移动端目前使用文本命令作为完整交互路径，不依赖交互卡片回调。
- 群聊或其他渠道入口、管理后台、完整出站 outbox 和多租户权限系统尚未实现。

## 最近验收结果

```text
自动化测试：766 passed, 5 skipped
覆盖率：约 94%
Python 源码：54 个文件通过 mypy
数据库迁移：0007 (head)
Docker Compose：配置通过
真实飞书：长连接、卡片生成、复习、提醒和重启恢复已验证
腾讯云：Ubuntu 24.04 + Docker Compose 单 worker 部署
```

## 文档导航

- [系统架构](#系统架构)
- [演示材料与录屏规范](#演示材料与录屏规范)
- [快速开始](#快速开始)
- [环境要求](#环境要求)
- [配置](#配置)
- [数据库与迁移](#数据库与迁移)
- [部署与运维](#部署与运维pr6)
- [测试与代码质量](#测试与代码质量)
- [项目结构与数据模型](#目录结构)

## 实现摘要

当前仓库已包含 PR1 基础设施、PR2 AI 卡片生成、PR3 FSRS 复习排期、PR4 飞书机器人基础能力、PR5A 内容工作流、PR5B 复习会话和每日提醒，以及 PR6 生产部署与运维：提供 FastAPI 应用骨架、配置、SQLite 数据层、Alembic 迁移、健康检查、可替换的卡片草稿生成器、卡片激活与复习评分，以及飞书私聊文本消息接收、学习内容转卡片草稿、`/pending` / `/accept` / `/discard`、`/review` / `/answer` / `/rate` / `/stop` / `/retry`、复习会话状态机、每日飞书提醒、事件租约、每次投递两次尝试、最多 5 次总尝试与启动恢复。AI 调用在独立线程执行，不阻塞飞书长连接回调。每日提醒由 APScheduler 在 worker 进程内调度，仅运行在飞书 worker，不随 FastAPI 启动。PR6 增加 Docker Compose、systemd 单元、生产预检、SQLite 在线备份与运维文档。PR7A 增加可恢复事件收件箱：持久化事件 payload、claim token，并在 worker 启动时恢复遗留事件；投递语义为 at-least-once。PR8 增加文本卡片管理：`/cards` 分页查看 active 卡片，`/delete` 预览并以 `/delete <编号> confirm` 清除卡片正文、保留无内容删除标记，同时清理其复习历史并按需放弃关联复习会话；首次和重复 confirm 均为幂等成功，来源原文保留。群聊 @机器人、交互卡片按钮、管理页面与完整 outbox 尚未实现。

## 系统架构

```mermaid
flowchart LR
    User["飞书用户<br/>私聊文本与命令"]

    subgraph Feishu["飞书开放平台"]
        Event["im.message.receive_v1"]
        Reply["消息回复与卡片发送"]
    end

    LLM["OpenAI-compatible API<br/>DeepSeek 等"]

    subgraph Host["Ubuntu 云服务器 / Docker Compose"]
        subgraph Worker["Feishu Worker 单实例"]
            WS["长连接客户端<br/>自动重连"]
            Handler["消息解析与 Handler<br/>同步 claim"]
            Executor["AsyncWorkflowExecutor<br/>独立线程与事件循环"]
            Workflow["StudyWorkflowService<br/>卡片、复习与命令"]
            Review["ReviewSessionService<br/>FSRS 排期"]
            Scheduler["APScheduler<br/>每日提醒"]
        end

        DB[("SQLite WAL<br/>Docker 命名卷")]
        Health["FastAPI<br/>/healthz"]
        Backup["每日备份任务"]
        BackupDir[("备份目录<br/>0700 / 0600")]

        User -->|"发送私聊消息"| Event
        Event -->|"出站长连接推送"| WS
        WS --> Handler
        Handler -->|"payload + claim token"| DB
        Handler -->|"提交已领取事件"| Executor
        Executor --> Workflow
        Workflow --> Review
        Workflow -->|"结构化卡片请求"| LLM
        LLM -->|"JSON 卡片结果"| Workflow
        Review --> DB
        Workflow -->|"文本或交互卡片"| Reply
        Reply --> User
        Scheduler -->|"查询到期卡片"| DB
        Scheduler -->|"每日提醒"| Reply
        Health --> DB
        Backup -->|"SQLite 在线备份 API"| DB
        Backup --> BackupDir
    end
```

关键约束：

- Feishu worker 必须单实例运行；多实例会重复消费事件、回复和提醒。
- 飞书连接由 worker 主动建立，生产服务器不需要开放入站 HTTP 端口。
- Handler 在飞书回调返回前同步持久化 payload 与 claim token，AI 和业务处理随后进入独立 executor。
- SQLite 使用 WAL、外键和事务保证一致性，适用于单机部署，不支持水平扩容。
- FastAPI 与 worker 是独立进程；当前 FastAPI 只提供健康检查，不运行业务定时任务。
- 每日备份由 cron 或 timer 触发，备份文件与运行数据库分离保存。

## 演示材料与录屏规范

演示材料用于让招聘方在不接触真实飞书租户和密钥的情况下快速理解项目。截图与视频尚未提交时，本节作为制作清单；材料完成后放入 `docs/assets/demo/`，再把对应图片或链接嵌入本 README。

### 推荐截图清单

| 建议文件名 | 展示内容 | 拍摄要求 | 隐私处理 |
| --- | --- | --- | --- |
| `01-ping.png` | 私聊发送 `/ping`，机器人返回 `pong` | 同时显示用户消息和机器人回复 | 裁剪其他聊天和联系人信息 |
| `02-card-generation.png` | 一段学习材料生成卡片草稿摘要 | 材料使用公开、无敏感信息的示例 | 不展示真实学习笔记 |
| `03-pending-accept.png` | `/pending` 和 `/accept` 的结果 | 能看到卡片数量和接受提示 | 不展示 open_id、chat_id |
| `04-review-question.png` | `/review` 返回问题和复习提示 | 保留私聊机器人名称和问题内容 | 问题内容使用演示数据 |
| `05-review-answer.png` | `/answer` 展示答案及评分提示 | 与上一张保持同一张卡片 | 不展示真实账号信息 |
| `06-rating-summary.png` | `/3` 评分后的下一张或复习摘要 | 说明评分已更新 FSRS 排期 | 隐藏时间和个人姓名 |
| `07-daily-reminder.png` | 每日提醒文本及到期卡片数量 | 与数据库提醒记录配合截图 | 不展示真实聊天列表 |
| `08-worker-running.png` | 云端 `docker compose ps` 和启动日志 | 只显示 worker 为 `Up` | 隐藏公网 IP、用户名和实例 ID |
| `09-backup-restore.png` | 备份文件、`integrity=ok`、revision `0007` | 终端字号清晰，关键行可读 | 不显示数据库内容、密钥或连接串 |
| `10-card-management.png` | `/cards` 列表、删除预览、确认成功，以及重复 confirm 的幂等成功结果 | 画面使用同一演示卡片；可补拍一次重复 confirm 说明重试幂等 | 不展示真实卡片正文或用户标识 |

截图规范：

- 使用 1080p 或更高分辨率，不要使用缩略图。
- 飞书手机截图保持原始比例，终端截图保留必要上下文后裁剪。
- 每个功能只截一张主图，避免堆叠相似截图。
- 图上不要出现 App ID、App Secret、API Key、open_id、chat_id、公网 IP、真实姓名或真实学习内容。
- 图片建议控制在 500KB 到 1MB，上传前可压缩但必须保证文字清晰。
- 文件统一放在 `docs/assets/demo/`，文件名使用小写英文和连字符。

### 推荐演示视频

目标时长 45 到 60 秒，横屏录制为 16:9；如果只录手机飞书界面，可使用 9:16，但建议在开头叠加项目名称和技术栈。

| 时间 | 画面 | 操作 | 预期结果 |
| --- | --- | --- | --- |
| 0-5 秒 | 项目标题和架构图 | 不做操作 | 展示“飞书学习助手”和核心链路 |
| 5-12 秒 | 飞书私聊 | 发送 `/ping`、`/help` | 收到 `pong` 和帮助卡片 |
| 12-25 秒 | 飞书私聊 | 发送三到五句公开示例知识 | 收到卡片草稿摘要 |
| 25-34 秒 | 飞书私聊 | 发送 `/pending`、`/accept` | 查看并激活卡片 |
| 34-45 秒 | 飞书私聊 | `/review`、`/answer`、`/3` | 完成一次主动回忆和评分 |
| 45-52 秒 | 飞书私聊 | 发送 `/stop` | 显示复习数量和剩余到期数量 |
| 52-57 秒 | 飞书私聊 | 展示每日提醒 | 说明每天只发送一次 |
| 57-60 秒 | 云端终端 | 显示 worker `Up` 和备份校验 | 说明已部署并具备恢复能力 |

录制步骤：

1. 确认云端 worker 为 `Up`，本地 worker 已停止。
2. 使用测试账号和公开演示资料，清理无关聊天通知。
3. 开始录屏后先停 1 到 2 秒，再按脚本操作，避免画面跳动过快。
4. AI 生成时间较长时，可在后期以 2 倍速播放，但要保留“生成中”的完整过程。
5. 终端画面只展示 `docker compose ps`、关键日志和脱敏后的备份校验结果。
6. 视频中不要展示 `.env`、密钥、公网 IP、真实用户信息或完整学习笔记。
7. 导出 H.264 MP4，1080p，文件尽量小于 50MB；较大的视频上传到 B 站、YouTube 私有链接或 GitHub Release，不要直接提交到普通 Git 仓库。

建议在完成截图和视频后替换以下占位内容。不要在文件尚未存在时提前加入图片链接，避免 README 出现破图。

```markdown
![飞书卡片生成](docs/assets/demo/02-card-generation.png)
![飞书复习](docs/assets/demo/04-review-question.png)

[观看 60 秒演示视频](https://你的演示视频地址)
```

### 演示前检查

- [ ] 云端 worker `Up`
- [ ] 本地 worker 已停止
- [ ] 飞书 `/ping` 返回 `pong`
- [ ] 至少有一张可复习卡片
- [ ] 截图和视频已删除密钥、账号和公网 IP
- [ ] 演示视频链接可被无痕窗口访问

## 快速开始

本地开发可使用 Mock 生成器，不需要真实 LLM：

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -e ".[dev]"
cp .env.example .env
alembic upgrade head

uvicorn app.main:app --workers 1 --host 127.0.0.1 --port 8000
```

另一个终端启动飞书 worker：

```bash
python -m app.channels.feishu.worker
```

本地开发可先保持 `FEISHU_ENABLED=false`，只验证数据库、迁移和测试。真实飞书联调需要配置 App ID、App Secret、机器人能力、长连接事件订阅和消息权限，详见 [`deploy/feishu-smoke-test.md`](deploy/feishu-smoke-test.md)。

Docker Compose 部署、生产预检、备份恢复和 systemd 方式见[部署与运维](#部署与运维pr6)及 [`deploy/README.md`](deploy/README.md)。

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

迁移必须在部署流程中显式执行，应用启动时不会自动迁移。`alembic upgrade head` 可重复执行，已应用的迁移不会重复写入。当前包含 `0001`（初始结构）、`0002`（用户一致性、状态约束与表结构加固）、`0003`（内容工作流）、`0004`（单用户单 open source）、`0005`（复习会话复合外键与提醒投递状态）、`0006`（复习日志关联会话）和 `0007`（可恢复事件收件箱）；`0002`、`0003`、`0005`、`0006` 与 `0007` 使用 SQLite batch 模式重建表，均可降级到上一版本。`0003` 为来源增加 `external_message_id` 与 `(user_id, external_message_id)` 唯一约束，为卡片增加 `source_quote`、`confidence`，为事件表增加 `status`、`attempts`、`updated_at`、`last_error_type`；升级时已有事件视为 `completed`，已有来源的消息 ID 与已有卡片的摘录、置信度均为空。降级到 `0002` 时 `discarded` 来源会归一为 `failed`，其余数据保留。

`0004` 增加部分唯一索引 `uq_sources_one_open_per_user ON sources(user_id) WHERE status IN ('pending', 'drafted')`，同一用户最多只能有一条 `pending` 或 `drafted` 来源，`failed`、`accepted`、`discarded` 不占用该约束。升级前如果同一用户已存在多条 open source，`0004` 会因唯一约束失败并保持原 revision，不会删除或静默修改任何数据；需要手动把多余来源改为终态（或只保留一条）后重新执行 `alembic upgrade head`。降级 `0004` 到 `0003` 只删除该索引，保留全部数据。

`0005` 修改 `review_sessions.current_card_id` 为复合外键 `(current_card_id, user_id) -> cards(id, user_id) ON DELETE CASCADE`，替换原先的单列外键；`current_card_id` 仍允许 NULL，非空时卡片必须与 session 属于同一用户，删除当前卡片会级联删除该复习会话（复习历史 `review_logs` 保留）。同时为 `reminders` 增加投递状态：`status`（`delivering` / `sent` / `failed`，默认 `sent`）、`attempts`（默认 1，`>=1`）、`updated_at`（UTC，默认 `CURRENT_TIMESTAMP`）和 `last_error_type`（可空）；已有提醒视为 `sent`。降级 `0005` 会还原单列外键并移除提醒投递列，保留全部数据。

`0006` 为 `review_logs` 增加可空 `session_id`（`String(36)`），并通过单列外键 `fk_review_logs_session_id_review_sessions` 引用 `review_sessions.id`，删除会话时 `ON DELETE SET NULL`，复习日志本身保留。该列建立索引 `ix_review_logs_session_id`。升级前已有的日志 `session_id` 保持 NULL，不做基于时间的回填，避免把历史评分错误归入某个会话。降级 `0006` 只删除索引、外键和列，保留全部日志数据。

`0007` 为 `processed_events` 增加可空的恢复字段：`claim_token`（`String(36)`）、`message_id`、`chat_id`、`sender_open_id`（`String(128)`）、`chat_type`（`String(16)`）、`sender_type`（`String(32)`）和 `text`（`Text`），并增加索引 `ix_processed_events_status_updated_at(status, updated_at)`。升级前已有事件的新字段全部保持 NULL，不回填、不伪造历史消息；降级 `0007` 删除索引和这些列，保留已有事件记录。

```bash
alembic current
alembic history
```

SQLite 连接启用 WAL、`foreign_keys` 和 5000ms `busy_timeout`，并使用 `check_same_thread=False`，以支持 FastAPI 线程池与后续后台调度并存。数据库时间统一以 UTC 写入，展示时区转换由应用层负责（默认 `Asia/Shanghai`）。

数据库文件必须位于持久化目录。生产环境应每日将数据库备份到部署目录之外；使用 `python -m scripts.backup_sqlite` 的 SQLite 在线备份 API，不要直接复制正在写入的 `study.db`。备份、恢复与保留策略见[部署与运维](#部署与运维pr6)和 [`deploy/README.md`](deploy/README.md)。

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
- `review_card(session, *, card_id, user_id, rating, reviewed_at=None, commit=True, review_session_id=None)`：仅 `ACTIVE` 且已到期的卡片可复习，未到期返回 `CardNotDueError`，不做提前复习。校验存储的 FSRS 状态与 `cards.due_at` 一致后调用官方调度器，更新 `cards.fsrs`、`cards.due_at`、`cards.updated_at`，并写入一条 `review_logs`（评分、复习时间、评分前后到期时间）；任一步失败时卡片与日志一起回滚。传入 `review_session_id` 时必须存在且属于同一用户，否则抛出 `InvalidReviewSessionError("复习会话无效")`；日志写入 `session_id`。默认 `None` 保持直接复习兼容，此时日志的 `session_id` 为 NULL。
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
| `/cards` 或 `\cards` | 分页列出当前用户的 active 卡片，每页 10 张，显示短编号和问题摘要 |
| `/delete <编号>` 或 `\delete <编号>` | 预览待删除卡片；不修改数据库 |
| `/delete <编号> confirm` | 清除该 active 卡片的正文并保留无内容删除标记；重复 confirm 幂等成功 |
| `/accept` 或 `\accept` | 激活当前草稿中的全部卡片，返回激活数量并提示后续 `/review` |
| `/discard` 或 `\discard` | 丢弃当前 `pending` 或 `drafted` 来源；存在激活卡片时拒绝并提示 `/accept` |
| `/review` 或 `\review` | 开始或恢复复习会话；返回当前卡片问题或答案 |
| `/answer` 或 `\answer` | 查看答案；仅在 `awaiting_review` 步骤可用 |
| `/rate 1-4` 或 `/1`–`/4` | 为当前卡片评分；`/1` 忘记、`/2` 困难、`/3` 良好、`/4` 简单 |
| `/stop` 或 `\stop` | 结束当前复习会话，返回本次复习摘要 |
| `/retry` 或 `\retry` | 重试最近一条 `pending` 或 `failed` 来源的卡片生成 |
| 其他普通文本 | 按 PR5A 流程生成卡片草稿摘要卡片 |

命令会去除首尾空白且大小写不敏感。未知命令返回固定提示，不回显用户输入。群聊消息直接忽略；群聊 @机器人、`card.action.trigger` 和按钮交互尚未实现。

卡片短编号取 UUID 去掉连字符后的前 12 位小写十六进制字符；`/delete` 接受 8–32 位十六进制前缀。预览只匹配当前用户的 `active` 卡片；confirm 为支持重试幂等，可匹配当前用户的 `active` 卡片或经 `/delete` 清理的无内容删除标记，但 draft、suspended 以及 `/discard` 产生的普通 deleted 草稿不参与匹配。编号冲突时返回固定提示且不修改任何数据；`/cards` 只列出当前用户的 `active` 卡片，所有响应都不显示完整 UUID、open_id 或 chat_id。

`/delete <编号> confirm` 在同一事务内清除卡片正文并保留无内容删除标记：`front` / `back` 置空，`tags`、`source_quote`、`confidence`、`fsrs`、`due_at` 清空，同时物理删除该卡的复习历史；如果该卡正被复习会话使用，所有关联会话会标记为 `abandoned`、清空 `current_card_id` 并递增版本。首次删除和重复 confirm 都返回相同的幂等成功结果，因此 Feishu 回复失败后的事件重试不会退化为“卡片不存在”。`deleted` 状态本身不等于安全 tombstone：`/discard` 产生的历史 deleted 草稿仍保留正文，不会被 `/delete` 视为删除成功，也不参与编号冲突；只有 `front` / `back` 为空且 `tags`、`source_quote`、`confidence`、`fsrs`、`due_at` 全部清空的 deleted 卡片才支持幂等 confirm。本功能不是安全擦除，不清理 SQLite 空闲页、WAL 或历史备份；删除只作用于卡片，不会删除 `sources.content` 中的原学习材料或既有备份，也不会修改提醒历史。后续 `/cards`、`/review` 和每日到期数量自然不再包含已清理卡片。来源原文管理留待后续 `/sources`、`/delete-source` 单独设计，本功能不会静默删除来源。

帮助卡片和草稿摘要卡片只包含标题、说明和纯文本元素，不包含按钮或回调数据，因此 PR5A 仍不实现 `card.action.trigger`。

### 幂等、恢复与失败处理

每条事件先通过 `processed_events.event_id` 唯一约束领取（claim）。事件记录包含 `status`、`attempts`、`updated_at`、`last_error_type`、`claim_token` 以及原始消息字段（`message_id`、`chat_id`、`chat_type`、`sender_open_id`、`sender_type`、`text`）：

- 新事件插入为 `processing`、`attempts=1`，保存完整消息 payload 和本次 claim token；
- `completed` 事件直接忽略；
- `failed` 事件可重新领取，`attempts+1` 并轮换 claim token；
- 普通投递中，`processing` 且租约未超过 5 分钟的事件忽略；超过 5 分钟的陈旧事件可重新领取，`attempts+1` 并轮换 token；
- worker 启动恢复允许重领单进程内遗留的 `processing` 事件，同样受总尝试次数限制。

领取使用唯一约束加条件 `UPDATE`，不做先读后写。完成和失败标记必须匹配 `event_id + claim_token + status=processing`，旧 token 无法覆盖新 claim 的结果。单次飞书投递仍最多自动尝试 2 次；跨投递的总尝试次数上限为 5 次。成功完成后清除消息 payload 和 `claim_token`；第 5 次尝试仍失败时保留 `failed` 状态和错误类型，同时清除消息 payload 与 token，避免继续恢复。失败记录不再删除，也不再使用 `release_event`。

claim 在 `FeishuMessageHandler.handle()` 内同步执行并单独提交，随后才向执行器提交处理协程；因此飞书回调返回前事件已落库，worker 在回调返回后、协程开始前崩溃也能在下次启动时恢复。回调内不执行 AI 生成、业务工作流、消息发送或恢复扫描，只做一次短数据库 claim。claim 未命中（重复或已完成事件）时不提交协程。claim 成功但执行器拒绝提交时，handler 关闭协程并以当前 token 调用 `mark_event_failed`，事件保持 `failed` 且保留 payload 供下次启动恢复；若标记本身也失败，事件保持 `processing` 和有效 token，仍可恢复。失败日志只记录事件 ID 和异常类型。

worker 在构造 handler 后、启动提醒调度器和长连接前执行一次启动恢复：查询状态为 `processing` 或 `failed`、`attempts < 5` 且恢复字段完整的事件，按 `updated_at`、`id` 稳定排序，最多 50 条；重新 claim 后提交到同一执行器，复用普通处理路径。恢复失败时 worker 以固定的“事件恢复失败”启动错误退出，日志只记录恢复数量和异常类型，不记录 SQL、消息正文或底层异常文本。

投递语义为 at-least-once，而不是 exactly-once：进程在发送回复前崩溃时，事件会在下次启动恢复后重新处理；发送成功后、标记完成前崩溃时，恢复可能再次发送回复。重复回复是当前方案接受的已知代价；PR7A 不实现完整 outbox 或幂等键，也不提供自动重放调度器或人工重放入口。`/ping`、复习会话和卡片生成的行为不变。若首次发送实际成功但客户端报错，同一投递内的重试同样可能产生重复回复。

用户以 `channel=feishu`、`open_id` 作为外部 ID 落库；同一用户再次发消息会更新其 `chat_id`。消息正文、open_id 和 App Secret 不写入应用日志；worker 只记录启动、关闭、事件 ID、恢复数量、处理结果和错误类型。

日志中的“飞书事件已入队”只在 `handle()` 返回 `True`（claim 已提交且执行器接受协程）时记录，不代表 AI 生成或回复已完成；claim 未命中、重复事件或执行器拒绝提交时不记录“已入队”。只有 handler 在 `mark_event_completed` 成功后才记录“飞书事件处理完成”。解析失败、提交失败和任务执行失败分别使用各自的固定日志。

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
- `/discard`：先检查当前 `pending` 或 `drafted` 来源是否已有 `ACTIVE` 卡片；存在时返回”该草稿已有部分卡片激活，请发送 /accept 完成激活。”并且不修改任何数据。全部卡片为 `DRAFT` 或 `DELETED` 时，把 `DRAFT` 卡片标记为 `deleted`，来源变为 `discarded`；重复调用返回固定提示，不修改已处理数据。PR5B 扩展为同时处理 `pending` 来源（直接标记 `discarded`，不创建卡片）。
- `/review`、`/answer`、`/rate`、`/stop`、`/retry` 由 PR5B 实现，详见下方复习会话与每日提醒章节。

所有来源和卡片查询都带 `user_id`，命令不会读取或修改其他用户的数据。

### 执行器隔离

`app/channels/feishu/executor.py` 提供 `AsyncWorkflowExecutor`：独立线程持有持久事件循环和 `asyncio.Queue`，按入队顺序串行执行任务。飞书回调只负责解析事件并调用 `submit()`，AI 请求和数据库工作都在执行器线程中完成，因此最长 30 秒以上的模型调用不会阻塞 lark-oapi 的 asyncio 事件循环。任务异常通过 `Future` 返回，日志只记录异常类型。worker 在关闭时先关闭长连接，再通过执行器提交并等待生成器关闭，接着关闭执行器和数据库；生成器的 `generate` 与 `close` 在同一执行器线程和事件循环中运行，任一关闭步骤失败不会阻断后续资源释放。

## 复习会话与每日提醒（PR5B）

PR5B 实现 `/review`、`/answer`、`/rate`、`/stop`、`/retry` 命令，以及每日飞书提醒。复习会话由 `ReviewSessionService` 管理，提醒由 `ReminderService` 和 `ReminderScheduler` 调度。

### 复习会话状态机

`ReviewSessionService` 维护每个用户的活动复习会话，会话状态存储在 `review_sessions` 表。每个用户最多一个 `active` 会话（由部分唯一索引 `uq_review_sessions_active_user` 保证）。

**会话生命周期：**

1. **开始复习（`/review`）**：
   - 查找用户的 `active` 会话；存在则恢复，不创建新会话。
   - 不存在时查询到期 `ACTIVE` 卡片（`due_at <= now`），按 `due_at`、`id` 升序取最早一张。
   - 无到期卡片返回固定"暂无到期卡片"。
   - 创建 `active` 会话：`current_card_id=card.id`、`step=awaiting_review`、`version=1`。
   - 返回卡片正面、进度（已复习/剩余到期）和命令提示。

2. **查看答案（`/answer`）**：
   - 必须有 `active` 会话且 `step=awaiting_review`。
   - 返回卡片正面、背面和评分提示。
   - 更新 `step=awaiting_rating`、`version+1`。
   - 无会话或步骤不正确返回固定提示。

3. **评分（`/rate 1-4` 或 `/1`–`/4`）**：
   - 必须有 `active` 会话且 `step=awaiting_rating`。
   - 使用 `normalize_review_rating` 校验评分（1–4 整数）。
   - 调用 `ReviewService.review_card(..., commit=False, review_session_id=session.id)` 更新卡片 FSRS 状态并写入关联当前会话的 `review_log`，但不提交。
   - 在同一事务中查询下一张到期卡片（排除当前卡片）：
     - 有下一张：`current_card_id=next.id`、`step=awaiting_review`、`version+1`。
     - 无下一张：`status=completed`、`current_card_id=None`、`version+1`。
   - 卡片、`review_log`、会话一并提交；任一步失败全部回滚。
   - 有下一张时返回问题提示；无下一张时返回完成摘要（已复习/剩余到期）。
   - 重复评分（会话已完成后再次 `/rate`）返回固定提示，不写入重复 `review_log`。
   - 已复习计数只统计 `review_logs.session_id = 当前会话 ID` 的记录；`session_id` 为 NULL 的直接复习日志和其他会话的日志不计入，问题、答案、完成摘要与 `/stop` 摘要保持同一口径。

4. **结束复习（`/stop`）**：
   - `active` 会话存在时：`status=abandoned`、`current_card_id=None`、`version+1`，提交。
   - 返回本次复习摘要（已复习/剩余到期）。
   - 无 `active` 会话返回固定提示；重复 `/stop` 幂等。

**会话恢复：**

- `active` 会话的 `current_card_id` 不存在、非 `ACTIVE` 或不属于用户时，`start` 会放弃旧会话并尝试创建新会话。
- `step=awaiting_review` 时 `/review` 返回当前问题；`step=awaiting_rating` 时返回当前答案和评分提示。
- 每次状态更新必须递增 `version`，用于乐观并发控制。

**数据隔离：**

- 所有查询和更新都带 `user_id`，不会读取或修改其他用户的会话或卡片。
- 不在日志中输出卡片正面、背面或用户回答内容。

**`ReviewService.review_card` 事务扩展：**

- 新增 `commit: bool = True` 和 `review_session_id: str | None = None` 参数；默认行为不变。
- `review_session_id` 非空时先校验会话存在且 `user_id` 一致，否则抛出固定文案的 `InvalidReviewSessionError`，不写入日志。
- `commit=False` 时服务不自行提交，由调用方在同一事务中继续更新 `ReviewSession` 并最终提交。
- 异常时仍回滚，保证卡片、FSRS、`due_at`、`review_log` 和会话一致性。

**复习日志与会话关联：**

- `review_logs.session_id` 可空，引用 `review_sessions.id`，删除会话时置 NULL，日志保留。
- `ReviewSessionService` 的 `_reviewed_count` 只统计当前会话 `session_id` 的日志，不再使用 `reviewed_at >= created_at` 推断。
- 迁移前已有的日志不回填，`session_id` 保持 NULL。

### 每日提醒

`ReminderService` 和 `ReminderScheduler` 实现每日飞书提醒，调度规则：

1. 查询所有用户，按 `user.timezone` 使用 `ZoneInfo` 计算本地时间；无效时区记录异常类型并跳过该用户。
2. 每日提醒计划时间为 `user.reminder_time`（默认 09:00）。
3. 允许 2 小时补发窗口：`now` 在 `[scheduled, scheduled + 2h)` 内才发送。
4. 跨午夜场景正确计算 `local_date`：例如 `reminder_time=23:30`、用户时区 `UTC`、`now=次日 00:30 UTC`，`local_date` 为前一天。
5. 查询该用户当前到期卡片数量（`ACTIVE` 且 `due_at <= now`）。
6. `due_count=0` 时不创建 `reminder` 记录、不发送消息。
7. 发送内容固定：`"今日有 {count} 张卡片到期，发送 /review 开始复习。"`，不包含卡片问题或答案。
8. 使用提醒唯一约束和 `status` 做幂等。

**Reminder claim 语义：**

`app/repositories/reminders.py` 提供 `claim_reminder`、`mark_reminder_sent`、`mark_reminder_failed`：

- 新提醒以 `status=delivering`、`attempts=1` 插入。
- `sent` 状态不重领。
- `failed` 且 `attempts < 3` 可重领。
- `delivering` 新鲜租约 5 分钟内不重领；超过 5 分钟可重领。
- 领取使用唯一约束 + 条件 `UPDATE`，不做先查后写。
- 成功时 `status=sent`、`sent_at=now`、`updated_at=now`。
- 失败时 `status=failed`、`last_error_type=异常类名`（截断至 64 字符）。
- 单日最多 3 次自动发送尝试。
- 不记录消息正文或 SDK 响应。

**ReminderScheduler 生命周期：**

- 使用 APScheduler `BackgroundScheduler`，`timezone=UTC`。
- 每 60 秒运行一次 `ReminderService.run_once`。
- `max_instances=1`、`coalesce=True`、`misfire_grace_time=30`。
- `start`/`stop`/`shutdown` 幂等。
- `stop()` 使用 `shutdown(wait=True)`，等待运行中的提醒任务结束后再释放数据库和飞书 client。
- `start()` 中 `add_job` 或 `scheduler.start()` 失败时立即调用 `shutdown(wait=True)` 清理；对象随后不可再次 `start`，再次 `stop` 不会重复 shutdown。清理自身异常只记录异常类型，原始启动异常继续向上抛出。
- 测试使用 fake scheduler 或直接测试服务，不启动真实 APScheduler 后台线程。

**Worker 集成：**

- Worker `main` 创建顺序：DB + schema → CardGenerator → AsyncWorkflowExecutor → Feishu Client → ReviewService + ReviewSessionService → StudyWorkflowService → Handler → ReminderService + ReminderScheduler → Runtime。
- 启动顺序：`reminder_scheduler.start()` → `runtime.start()`。
- 关闭顺序：`reminder_scheduler.stop()` → `runtime.close()` → generator close via executor → `executor.close()` → `database.dispose()`。
- Scheduler 启动失败时会先执行 `shutdown(wait=True)` 清理，再关闭已创建资源；关闭异常只记录类型，不阻断后续释放。
- CLI 启动路径在主线程安装 `SIGTERM` 处理器，首次收到信号时抛出内部 `WorkerShutdownRequested`，按上述顺序优雅关闭并返回退出码 0；重复 SIGTERM 直接返回，不打断正在进行的清理；`Ctrl+C` 返回 130，未预期异常返回 1。平台不支持 `SIGTERM` 时安全跳过。
- `WorkerShutdownRequested` 继承 `KeyboardInterrupt`，因此不会被 SDK 的 `except Exception` 捕获；初始 `_connect()` 在停止信号下抛出的异常会直接传给 `main()` 执行统一清理。asyncio 会在后台 Task 边界重新抛出 `KeyboardInterrupt` 类异常，SIGTERM 不再被吞掉。
- SDK 客户端显式以 `auto_reconnect=True` 创建：运行期断线由 SDK 自动重连；只有 `ClientException` 等未处理的致命异常才以退出码 1 退出，交给进程管理器（systemd `Restart=on-failure` / Compose `restart: unless-stopped`）重启。

### /retry 与 /discard 扩展

**`/retry`：**

- 查找用户最近一条 `pending` 或 `failed` 来源。
- 若其他 open source（`pending` 或 `drafted`）存在，返回现有冲突提示。
- 若来源已 `discarded` 或 `accepted`，返回固定提示。
- 对 `pending`/`failed` 来源重新调用现有 AI 生成流程，不创建新来源。
- 用于恢复 worker 崩溃后遗留的 `pending` 来源或重试 `failed` 来源。

**`/discard` 扩展：**

- PR5B 扩展为同时处理 `pending` 和 `drafted` 来源。
- `pending` 来源直接标记 `discarded`，不创建卡片。
- `drafted` 来源行为不变：把 `DRAFT` 卡片标记为 `deleted`，来源变为 `discarded`。
- 存在 `ACTIVE` 卡片时仍拒绝并提示 `/accept`。
- 重复调用幂等。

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

## 部署与运维（PR6）

生产部署只支持单机 SQLite，并强制：一个 FastAPI 进程（`--workers 1`）、一个飞书 worker 进程、一个 `ReminderScheduler`（只在 worker 内运行）。**Docker Compose 与 systemd 二选一**，不能同时运行两套 api/worker，也不要把 worker 扩容；重复进程会重复消费飞书事件、重复回复和重复发送提醒。

Docker 部署要求 **Docker Compose 2.24.0 或更高版本**（使用 `env_file.required` 和 `service_completed_successfully` 等语法），不要降级为旧版 Compose 语法。

当前 `Dockerfile` 为**单阶段**构建。依赖安装层位于 `COPY app` 之后，因此 app 代码变化会使依赖缓存层失效并重新执行 `pip install`；这是已知构建效率问题，不影响正确性，后续可再评估多阶段优化。

完整操作手册见 [`deploy/README.md`](deploy/README.md)，真实飞书联调见 [`deploy/feishu-smoke-test.md`](deploy/feishu-smoke-test.md)。

### Docker Compose 首次部署

```bash
cp deploy/production.env.example .env
chmod 600 .env
# 编辑 .env，填写 LLM 与飞书凭据
export APP_IMAGE=weixin-study-assistant:2026.11.03
docker compose build --pull
docker compose run --rm migrate
docker compose run --rm --no-deps api python -m scripts.preflight
docker compose up -d api worker
docker compose ps
curl --fail http://127.0.0.1:8000/healthz
```

- `.env` 只保存在主机，不提交、不写入镜像；所有 Compose 服务共用该 env_file。
- 镜像统一入口为 `sh -c 'umask 077; exec "$@"'`，对 `migrate`、`api`、`worker` 全部生效；新建的 `study.db`、`-wal`、`-shm` 从创建时即为 `0600`，信号和退出码由 `exec` 原样传递。
- `migrate` 是一次性服务，执行 `alembic upgrade head && chmod 600 /app/data/study.db`，与 api/worker 共用命名卷 `study-data`；迁移失败时不要启动业务进程，`chmod` 同时收紧已有数据库。
- api/worker 都等待 migrate 成功；worker 不暴露端口，`stop_grace_period` 为 90 秒。
- 镜像必须使用显式版本标签（示例 `2026.11.03`），禁止 `latest` 策略。
- 容器健康检查使用 Python `urllib`，不依赖 curl 或 wget；`/healthz` 成功返回 `{"status":"ok"}`，数据库未就绪返回 503。

查看日志：

```bash
docker compose logs -f --tail=100 api worker
```

### 生产预检

```bash
# Docker Compose
docker compose run --rm --no-deps api python -m scripts.preflight

# systemd 或本地虚拟环境
python -m scripts.preflight
```

逐项输出 `OK`/`FAIL`：`APP_ENV=production`、非空 `DATABASE_URL`、`CARD_GENERATOR_PROVIDER=llm`、`LLM_BASE_URL` / `LLM_API_KEY` / `LLM_MODEL`、`FEISHU_ENABLED=true`、`FEISHU_APP_ID` / `FEISHU_APP_SECRET`、数据库目录可写、数据库连接和 Alembic head。架构校验通过后还会执行只读安全的写锁探测：`BEGIN IMMEDIATE` 后在事务内写回 `PRAGMA user_version` 原值并立即 rollback，不写入业务数据；可写时输出 `OK 数据库可写`，只读数据库、只读卷或权限不足会输出 `FAIL 数据库不可写`。任意失败退出 1；输出不包含密钥、数据库路径、SQL 或 SQLite 原始异常。预检不访问飞书或真实模型。

### 停止、重启与升级

```bash
docker compose stop api worker
docker compose restart api worker
docker compose down          # 默认保留命名卷

# 升级：先备份，再用新标签构建、迁移并重启
export APP_IMAGE=weixin-study-assistant:2026.11.04
docker compose build --pull
docker compose run --rm migrate
docker compose up -d --no-deps --force-recreate api worker
```

升级前必须备份。回滚时先停止服务、恢复升级前备份，再部署与备份 revision 匹配的旧镜像；不要在生产库上执行任意 `alembic downgrade`。恢复后执行 `alembic current`，再做 `/ping`、`/review`、`/stop` 冒烟测试。

### SQLite 备份与恢复

```bash
mkdir -m 700 -p backups
chmod 700 backups
docker compose run --rm --no-deps \
  -v "$PWD/backups:/backups" \
  api python -m scripts.backup_sqlite \
  --source /app/data/study.db \
  --backup-dir /backups \
  --retention-days 14
```

脚本使用 SQLite 在线备份 API，先写临时文件，校验 `PRAGMA integrity_check` 和关键表后原子重命名；默认保留 14 天，只删除匹配 `study-assistant-<UTC 时间戳>.db` 的旧备份，不删除未知文件。运行期间脚本设置 `umask 077` 并在结束时恢复，备份目录强制 `0700`，临时文件创建即 `0600`，最终文件 rename 后再次 chmod `0600`。Compose 命名卷通常为 `weixin-study-assistant_study-data`：

```bash
docker volume ls | grep study-data
docker volume inspect weixin-study-assistant_study-data
```

不要用宿主机 `./data` 覆盖容器 `/app/data`，也不要把生产卷和开发目录混用。恢复时必须先停止 api/worker、校验备份、删除旧 WAL/SHM，再复制并原子替换数据库；复制后显式执行 `os.chmod(target, 0o600)`（systemd 流程使用 `chmod 600`），确保备份文件权限不会放宽数据库。完整恢复流程（含 `alembic current`、启动和冒烟）见 `deploy/README.md`。

### systemd 替代方案

`deploy/systemd/` 提供 api、worker、backup service 和每日 backup timer，使用 `/etc/weixin-study-assistant.env` 与 `/opt/weixin-study-assistant` 下的虚拟环境：

```bash
sudo cp deploy/systemd/study-assistant-*.service \
  deploy/systemd/study-assistant-backup.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now study-assistant-api.service study-assistant-worker.service
sudo systemctl enable --now study-assistant-backup.timer
systemctl list-timers study-assistant-backup.timer
sudo systemctl start study-assistant-backup.service
```

worker 使用 `KillSignal=SIGTERM` 和 `TimeoutStopSec=90s`；收到 SIGTERM 后按关闭顺序释放 ReminderScheduler、长连接、generator、executor 和数据库，退出码 0，不会触发 `Restart=on-failure`；重复 SIGTERM 直接返回，不打断清理。SDK 运行期断线由 `auto_reconnect=True` 自动恢复；`WorkerShutdownRequested` 继承 `KeyboardInterrupt`，绕过 SDK 的 `except Exception` 并由 asyncio 在 Task 边界重新抛出。只有 `ClientException` 等未处理的致命异常才以退出码 1 退出并交给 `Restart=on-failure` 重启。安装、环境文件、预检、备份验证和卸载步骤见 `deploy/README.md`。Docker 与 systemd 只能选一种。

### 飞书应用与真实联调

飞书控制台需要：启用机器人、使用长连接订阅 `im.message.receive_v1`、开通并审核接收/发送消息权限、发布版本、安装到租户，并由测试用户发起私聊。随后按 `/ping` → `/help` → 发送学习内容 → `/pending` → `/accept` → `/review` → `/answer` → `/3` → `/stop` → `/retry` 验证；将测试用户提醒时间调到当前本地时间之前几分钟并保留到期卡片，等待至多 60 秒验证每日提醒只发送一次。控制台手工确认项、命令预期结果和提醒测试命令见 [`deploy/feishu-smoke-test.md`](deploy/feishu-smoke-test.md)。

### 故障排查与日志轮转

常见问题包括 `FEISHU_ENABLED=false`、飞书凭据缺失、数据库未迁移、LLM URL 非法、重复 worker、当日提醒已发送、长连接收不到事件和 SQLite locked；对应处理见 `deploy/README.md` 的故障排查表。

Compose 已配置 `json-file` 日志驱动（`max-size=10m`、`max-file=5`）；systemd 使用 journald，建议设置 `SystemMaxUse` 和 `SystemMaxFileSize`；如重定向到文件，使用 `logrotate` 按天轮转。日志不要写入数据库目录或备份目录。

### 隐私与安全

- 仓库 `.env` 权限 `600`；systemd 环境文件使用 `640 root:study-assistant`。
- 永不提交 `.env`、`data/`、`*.db`、`*.db-wal`、`*.db-shm`、真实 App Secret 或模型密钥。
- 数据库和备份包含学习内容与 open_id，备份目录建议 `700`、文件 `600`；Docker 命名卷只允许运维账号访问；异地备份先加密。
- 日志只保留事件 ID、状态和异常类型，不记录消息正文、凭据或完整外部响应。

## 测试与代码质量

```bash
pytest
pytest --cov=app --cov-report=term-missing
ruff check .
mypy app scripts
```

测试全部使用 `pytest` 临时目录中的 SQLite 数据库，不读取或修改 `data/study.db`，也不访问真实飞书、模型或用户数据；LLM 适配器测试使用 `httpx.MockTransport` 和注入的 sleep，不会发出真实网络请求。飞书测试使用普通 dict 或离线构造的 SDK 事件对象，client、runtime、generator 和 executor 均通过 fake 注入，不启动真实长连接，也不访问飞书 API；执行器测试等待真实线程任务完成，但只执行短协程，不等待真实 AI。迁移测试覆盖 `0003`、`0005`、`0006` 与 `0007` 的升级、降级、再次升级、数据保留、唯一约束、CHECK 约束、`review_logs.session_id` 外键与索引，以及 `processed_events` 恢复字段和状态更新时间索引。事件恢复测试覆盖 payload/token 持久化、token 轮换、总尝试次数上限、崩溃后启动恢复和恢复提交失败后的安全状态。提醒调度器测试使用 fake scheduler，不启动后台线程。PR6 测试覆盖生产预检、SQLite 在线备份与保留策略、Dockerfile/Compose 静态约束、systemd 单元、部署文档必备章节以及 Git 忽略规则；备份测试只使用临时目录和临时数据库，不触碰 `data/study.db`。临时数据库文件在测试结束后清理。

## 构建

```bash
python -m build
docker build -t weixin-study-assistant:2026.11.03 .
```

Python 构建产物位于 `dist/`。`alembic/`、`scripts/` 和 `README.md` 属于运行与部署所需内容，发布时应与源码或部署包一并提供。Docker 镜像必须使用显式版本标签（如上例），不要使用 `latest`；生产 Compose 通过 `APP_IMAGE` 指定同一个显式标签，构建与运行保持一致。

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
  services/          复习激活/评分、到期队列、卡片管理与学习内容工作流
  factory.py         FastAPI 应用工厂
  main.py            Uvicorn 入口
alembic/             Alembic 配置与迁移
deploy/              生产环境模板、systemd 单元、部署与联调文档
docs/                SDK 核对与设计记录
scripts/             preflight 与 SQLite 在线备份脚本
tests/               测试
Dockerfile           运行时镜像（Python 3.12 slim、非 root）
docker-compose.yml   migrate / api / worker 编排
```

## 数据模型

- `users`：渠道、外部 ID、聊天 ID、时区、提醒时间、每日新卡上限
- `sources`：原始学习内容、飞书消息 ID 及处理状态（`pending`、`drafted`、`accepted`、`discarded`、`failed`）
- `cards`：正反面、标签 JSON、来源摘录、置信度、状态、FSRS JSON、到期时间
- `review_logs`：评分、复习时间、评分前后到期时间、可空 `session_id`（关联产生该评分的复习会话）
- `review_sessions`：当前卡片、步骤（`awaiting_review`、`answer_revealed`、`awaiting_rating`）、版本号；每个用户最多一个活动会话
- `processed_events`：事件 ID、状态（`processing`、`completed`、`failed`）、尝试次数、更新时间、最近错误类型、claim token 与原始消息 payload（完成或永久失败后清空）
- `reminders`：用户、本地日期、提醒类型、发送时间

`sources`、`cards` 均以 `(id, user_id)` 唯一，`cards.source_id` 与 `review_logs.card_id` 通过复合外键绑定到同一用户的来源与卡片，防止跨用户引用。`sources` 另有 `(user_id, external_message_id)` 唯一约束，`external_message_id` 为空时不参与去重。删除用户时，其来源、卡片、复习记录、会话和提醒按外键级联清理。

`reminders` 在用户首次领取发送任务时先写入记录（`sent_at` 可为空），利用 `UNIQUE(user_id, local_date, kind)` 保证进程重启后也不会重复发送同一天的同类提醒。

## 后续阶段

PR1–PR8 已完成基础设施、AI 卡片生成、FSRS 复习排期、飞书机器人、内容工作流、复习会话与每日提醒、Docker Compose/systemd 部署、生产预检、SQLite 备份与运维文档、带启动恢复的可恢复事件收件箱，以及文本卡片浏览与选择性删除。后续阶段计划实现群聊 @机器人、交互卡片按钮、来源原文管理、完整 outbox/自动重放、管理页面和更完善的可观测性；当前仍只支持单机 SQLite 与单 worker 部署。
