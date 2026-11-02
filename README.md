# 飞书学习助手

当前仓库处于 PR1 基础设施阶段：提供 FastAPI 应用骨架、配置、SQLite 数据层、Alembic 迁移和健康检查。飞书接入、AI 卡片生成、FSRS 排期与提醒调度尚未实现。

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

缺少 `DATABASE_URL` 时应用拒绝启动。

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

测试全部使用 `pytest` 临时目录中的 SQLite 数据库，不读取或修改 `data/study.db`，也不访问真实飞书、模型或用户数据；临时数据库文件在测试结束后清理。

## 构建

```bash
python -m build
```

构建产物位于 `dist/`。`alembic/` 迁移文件属于部署所需内容，发布时应与源码或部署包一并提供。

## 目录结构

```text
app/
  api/health.py      健康检查路由
  config.py          Pydantic Settings
  db/                引擎、Session、ORM 模型、UTC 时间类型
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

## PR1 范围外

本阶段不实现飞书长连接、AI 生成、FSRS 算法、定时提醒、管理页面或部署脚本，也不引入这些功能所需的依赖。来源与复习会话的状态取值已由数据库约束，但状态流转和提醒发送流程将在后续 PR 中定义。
