# 生产部署与运维

本项目只支持单机 SQLite 部署，生产环境必须同时满足：

- 一个 FastAPI 进程（Uvicorn `--workers 1`）；
- 一个飞书 worker 进程；
- 一个 `ReminderScheduler`，且只存在于 worker 进程内。

**Docker Compose 与 systemd 二选一。** 不要在同一台主机上同时运行两套 api/worker，也不要对 worker 扩容；重复进程会重复消费飞书事件、重复回复并重复发送提醒。

## Docker Compose 首次部署

前置条件：Docker Engine，以及 **Docker Compose 2.24.0 或更高版本**。Compose 文件使用 `env_file.required` 和 `service_completed_successfully` 等较新语法，不要降级为旧语法。项目根目录包含 `Dockerfile`、`docker-compose.yml` 和 `deploy/production.env.example`。

当前 `Dockerfile` 是单阶段构建；依赖安装层位于 `COPY app` 之后，app 代码变化会使依赖缓存层失效并重新执行 `pip install`。这是已知的构建效率问题，不影响正确性，本轮不改为多阶段构建。

### 1. 准备生产配置

```bash
cp deploy/production.env.example .env
chmod 600 .env
```

编辑 `.env`，填写真实的 LLM 与飞书凭据。`.env` 只保存在主机上，不得提交到 Git，也不得写入镜像。至少确认：

```text
APP_ENV=production
DATABASE_URL=sqlite:///data/study.db
CARD_GENERATOR_PROVIDER=llm
LLM_BASE_URL=https://<你的模型服务>/v1
LLM_API_KEY=<你的模型密钥>
LLM_MODEL=<你的模型名称>
FEISHU_ENABLED=true
FEISHU_APP_ID=<你的 App ID>
FEISHU_APP_SECRET=<你的 App Secret>
```

`LLM_BASE_URL` 必须是合法的 HTTP(S) 地址，不能包含用户名、密码、查询参数或片段。生产环境预检会拒绝 `CARD_GENERATOR_PROVIDER=mock`、`FEISHU_ENABLED=false` 和缺失的凭据。

### 2. 构建镜像并执行迁移

发布镜像必须使用显式版本标签，不要使用 `latest`，也不要依赖默认的 `local` 标签做正式发布：

```bash
export APP_IMAGE=weixin-study-assistant:2026.11.03
docker compose build --pull
docker compose run --rm migrate
```

`migrate` 是一次性服务，执行 `alembic upgrade head && chmod 600 /app/data/study.db`，与 api/worker 共用同一个数据卷。迁移成功返回 0；失败时不要继续启动 api/worker，先排查数据库错误。镜像统一入口先执行 `umask 077` 再 `exec "$@"`，`migrate`、`api`、`worker` 都生效，新建的 `study.db`、`-wal`、`-shm` 从创建时即为 `0600`；migrate 的 `chmod 600` 同时收紧已有数据库。

### 3. 运行预检

迁移完成后执行：

```bash
docker compose run --rm --no-deps api python -m scripts.preflight
```

预检会逐项输出 `OK`/`FAIL`，包括生产环境、LLM 配置、飞书配置、数据库目录可写性、数据库连接和 Alembic head。架构校验通过后会执行只读安全的写锁探测：`BEGIN IMMEDIATE` 后在事务内写回 `PRAGMA user_version` 原值并立即 rollback，不写入业务数据；只读数据库、只读卷或文件权限不足会输出 `FAIL 数据库不可写`。任意一项失败时退出码为 1，且输出不包含密钥、数据库路径、SQL 或 SQLite 原始异常。

### 4. 启动 api 与 worker

```bash
docker compose up -d api worker
docker compose ps
curl --fail http://127.0.0.1:8000/healthz
```

健康检查成功返回：

```json
{"status":"ok"}
```

`/healthz` 会验证数据库连通性和当前 revision 是否等于 Alembic head；未迁移或数据库不可用时返回 HTTP 503。Compose 使用 Python `urllib` 做容器健康检查，不依赖 curl 或 wget。

查看日志：

```bash
docker compose logs -f --tail=100 api worker
```

只启动一个 api 容器和一个 worker 容器。`docker compose ps` 中 worker 不应出现多个副本，worker 也不暴露任何端口。

### 5. 停止、重启与升级

```bash
# 停止业务进程，保留数据卷
docker compose stop api worker

# 重启
docker compose restart api worker

# 完全停止并删除容器（默认保留命名卷）
docker compose down
```

`docker compose stop` 向 worker 发送 SIGTERM。worker CLI 在主线程安装 SIGTERM 处理器，首次收到信号时抛出内部 `WorkerShutdownRequested` 后依次停止 ReminderScheduler、关闭长连接、在 executor 事件循环内关闭 generator、关闭 executor 并释放数据库，正常停止返回退出码 0，不会触发 Docker 的失败重启；重复 SIGTERM 直接返回，不打断清理；`Ctrl+C` 返回 130，未预期异常返回 1。启动阶段会先恢复遗留事件，再启动 ReminderScheduler 和长连接；恢复失败时返回退出码 1，不会进入长连接循环。Compose 的 `stop_grace_period` 为 90 秒，为关闭流程留出时间。平台不支持 SIGTERM 时会安全跳过安装。

SDK 以 `auto_reconnect=True` 创建，运行期断线由 SDK 自动重连。`WorkerShutdownRequested` 继承 `KeyboardInterrupt`，不会被 SDK 的 `except Exception` 捕获，asyncio 在后台 Task 边界重新抛出该异常，SIGTERM 仍按正常停止返回 0。只有 `ClientException` 等未处理的致命异常才以退出码 1 退出，由 Compose `restart: unless-stopped` 重新拉起。

升级前必须先备份数据库。升级流程：

```bash
export APP_IMAGE=weixin-study-assistant:2026.11.04
docker compose build --pull
docker compose run --rm migrate
docker compose up -d --no-deps --force-recreate api worker
curl --fail http://127.0.0.1:8000/healthz
```

不要在未备份的情况下回滚，也不要对生产库执行任意 `alembic downgrade`。如果新版本需要回退，优先停止服务、恢复升级前的备份，再部署与备份 revision 匹配的旧镜像。

### 6. 定位 SQLite 命名卷并备份

Compose 使用命名卷 `study-data`，项目名为 `weixin-study-assistant`，完整卷名通常是 `weixin-study-assistant_study-data`：

```bash
docker volume ls | grep study-data
docker volume inspect weixin-study-assistant_study-data
```

不要把宿主机的 `./data` 直接覆盖到容器 `/app/data`，也不要把生产卷和本地开发目录混用。使用在线备份命令：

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

备份脚本使用 SQLite 在线备份 API，不直接复制正在写入的数据库文件；它先写临时文件、校验 `PRAGMA integrity_check` 和关键表，再原子重命名，并只清理文件名匹配 `study-assistant-<UTC 时间戳>.db` 的过期备份。CLI 运行期间设置 `umask 077` 并在 finally 中恢复；备份目录创建及已存在时都强制 `0700`，临时文件以 `0600` 创建，rename 后再次 chmod `0600`。Docker 部署可用宿主机 cron 或 systemd timer 定时执行上述命令；systemd 部署使用随仓库提供的备份 timer。

## systemd 部署（替代 Docker）

以下命令假设项目目录为 `/opt/weixin-study-assistant`。执行前确认没有运行 Docker Compose 版本。

### 1. 创建用户与目录

```bash
sudo useradd --system --home /opt/weixin-study-assistant \
  --shell /usr/sbin/nologin study-assistant
sudo mkdir -p /opt/weixin-study-assistant/data
sudo mkdir -m 700 -p /opt/weixin-study-assistant/backups
sudo chmod 700 /opt/weixin-study-assistant/backups
sudo chown -R study-assistant:study-assistant /opt/weixin-study-assistant
```

将仓库检出或同步到 `/opt/weixin-study-assistant`，然后以服务用户安装运行时依赖（不要安装 `[dev]`）：

```bash
cd /opt/weixin-study-assistant
sudo -u study-assistant python3.12 -m venv .venv
sudo -u study-assistant .venv/bin/pip install --upgrade pip
sudo -u study-assistant .venv/bin/pip install .
```

### 2. 配置环境文件

```bash
sudo install -m 640 -o root -g study-assistant \
  deploy/production.env.example /etc/weixin-study-assistant.env
sudoedit /etc/weixin-study-assistant.env
```

填入真实凭据，保持 `APP_ENV=production`。文件权限为 `root:study-assistant` 640：systemd 以 root 读取，服务用户可读取以运行手工预检，但不能被其他用户读取。

```bash
# 迁移（数据库目录必须已存在）
sudo -u study-assistant bash -c \
  'set -a; . /etc/weixin-study-assistant.env; set +a; \
   cd /opt/weixin-study-assistant; .venv/bin/alembic upgrade head'

# 预检
sudo -u study-assistant bash -c \
  'set -a; . /etc/weixin-study-assistant.env; set +a; \
   cd /opt/weixin-study-assistant; .venv/bin/python -m scripts.preflight'
```

### 3. 安装并启动单元

```bash
sudo cp deploy/systemd/study-assistant-api.service \
  deploy/systemd/study-assistant-worker.service \
  deploy/systemd/study-assistant-backup.service \
  deploy/systemd/study-assistant-backup.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now study-assistant-api.service study-assistant-worker.service
sudo systemctl status study-assistant-api.service study-assistant-worker.service
```

API 只监听 `127.0.0.1:8000`，健康检查：

```bash
curl --fail http://127.0.0.1:8000/healthz
```

worker 使用 `KillSignal=SIGTERM` 和 `TimeoutStopSec=90s`，给在途提醒和关闭流程留出时间。收到 SIGTERM 后 worker 依次停止 ReminderScheduler、关闭长连接、关闭 generator、关闭 executor 并释放数据库，正常返回退出码 0，不会触发 `Restart=on-failure`；重复 SIGTERM 直接返回，不打断清理；`Ctrl+C` 返回 130。SDK 以 `auto_reconnect=True` 创建，运行期断线由 SDK 自动重连；`WorkerShutdownRequested` 继承 `KeyboardInterrupt`，绕过 SDK 的 `except Exception`，asyncio 在后台 Task 边界重新抛出，停止信号不会被吞掉。只有 `ClientException` 等未处理的致命异常才以退出码 1 退出并交给 systemd `Restart=on-failure` 重启。不要额外启动第二个 worker 或第二个 API 实例。

### 4. 安装并验证备份 timer

```bash
sudo systemctl enable --now study-assistant-backup.timer
systemctl list-timers study-assistant-backup.timer
sudo systemctl start study-assistant-backup.service
sudo journalctl -u study-assistant-backup.service -n 50 --no-pager
ls -ld /opt/weixin-study-assistant/backups
ls -l /opt/weixin-study-assistant/backups
```

timer 默认每天 03:15 UTC 执行，`Persistent=true` 会在主机停机后补跑。备份目录必须位于持久化磁盘，权限为 `0700`；脚本以 `umask 077` 运行，备份文件为 `0600`。用 `stat -c '%a %n'` 核对目录和文件权限。

### 5. 查看日志与卸载

```bash
sudo journalctl -u study-assistant-api.service -f
sudo journalctl -u study-assistant-worker.service -f
```

卸载顺序：

```bash
sudo systemctl disable --now study-assistant-api.service \
  study-assistant-worker.service study-assistant-backup.timer
sudo rm /etc/systemd/system/study-assistant-api.service \
  /etc/systemd/system/study-assistant-worker.service \
  /etc/systemd/system/study-assistant-backup.service \
  /etc/systemd/system/study-assistant-backup.timer
sudo systemctl daemon-reload
```

确认数据已经迁移或备份后，再删除 `/opt/weixin-study-assistant` 和 `/etc/weixin-study-assistant.env`。不要用卸载脚本自动删除数据目录。

## 单进程约束

- FastAPI 必须是单 worker：`uvicorn app.main:app --workers 1`。
- 飞书长连接只能有一个 worker 进程：多进程会重复消费 `im.message.receive_v1`、重复回复，并可能重复发送每日提醒。
- `ReminderScheduler` 只在 worker 进程内创建，FastAPI 不启动 APScheduler。
- 不支持 Serverless、无状态按需实例或自动水平扩容。
- 停机时先让 worker 完成当前任务；Compose 的 `stop_grace_period` 为 90 秒，systemd 的 `TimeoutStopSec` 为 90 秒。
- 飞书回调返回前，handler 已同步领取事件并提交数据库；随后才把处理协程交给执行器。因此回调返回后、协程开始前的崩溃不会丢失事件，下次启动恢复仍能处理。执行器拒绝提交时事件被标记为 `failed` 并保留 payload；若标记也失败则保持 `processing`，两种状态都可恢复。
- worker 启动时会在启动提醒调度器和长连接前恢复一次遗留的 `processing`/`failed` 事件。恢复失败会以固定的“事件恢复失败”启动错误退出，避免在状态不明时继续接收新事件。
- 事件投递语义为 at-least-once：发送成功后、完成标记前崩溃时，恢复可能再次发送回复。重复回复是当前方案接受的代价；PR7A 不提供完整 outbox 或幂等键，也不能通过增加 worker 数量提高吞吐。
- worker CLI 在主线程安装 SIGTERM 处理器，优雅关闭后返回退出码 0；`Ctrl+C` 返回 130；未预期异常返回 1。禁止在子线程中安装信号处理器。
- SDK 客户端以 `auto_reconnect=True` 创建：运行期断线由 SDK 自动恢复；`WorkerShutdownRequested` 继承 `KeyboardInterrupt`，绕过 SDK 的 `except Exception`，asyncio 在 Task 边界重新抛出，停止信号不会被吞掉。

## 飞书应用配置

以下步骤需要在飞书开放平台手工确认，仓库无法代替控制台操作：

1. 创建企业自建应用。
2. 在“应用能力”中启用机器人。
3. 在“事件与回调 / 事件订阅”中选择**长连接**模式，订阅 `im.message.receive_v1`。
4. 在权限管理中开通接收私聊消息和以应用身份发送消息所需权限（例如接收消息、发送消息相关权限）。权限名称和审核要求以控制台为准，通常需要管理员审核。
5. 发布应用版本并通过审核，确保目标用户可用，并完成应用安装/授权。
6. 在私聊中添加机器人，或让用户直接搜索机器人名称发起私聊。当前只处理 `p2p` 私聊文本，群聊消息会被忽略。
7. 将 App ID 和 App Secret 写入运行环境的 `FEISHU_APP_ID`、`FEISHU_APP_SECRET`，不要写入代码、Compose 文件、systemd unit 或 Git。

长连接由 worker 主动连接飞书，不需要公网回调地址、签名或解密服务。SDK 运行期断线由 `auto_reconnect=True` 自动重连；只有 `ClientException` 等未处理的致命异常才退出并由进程管理器（systemd `Restart=on-failure` 或 Compose `restart: unless-stopped`）重启。修改凭据后重启 worker；不要同时启动两个 worker。

## 真实飞书联调

完整步骤和预期结果见 [`feishu-smoke-test.md`](feishu-smoke-test.md)。最短验证序列：

1. 私聊发送 `/ping`，应收到 `pong`。
2. 发送 `/help`，应收到帮助卡片。
3. 发送一段学习内容，应收到卡片草稿摘要。
4. 发送 `/pending`，应看到草稿摘要。
5. 发送 `/accept`，应提示已激活的卡片数量。
6. 发送 `/review`，应收到问题；发送 `/answer` 查看答案。
7. 发送 `/3` 给出“良好”评分，继续完成会话，最后发送 `/stop` 查看摘要。
8. 发送 `/retry` 验证失败或 `pending` 来源可重新生成。
9. 将测试用户的 `reminder_time` 调整到当前本地时间之前 2 小时内并确保有到期卡片，等待至多一个调度周期（60 秒），应只收到一条当日提醒。重复触发不会再次发送同一天同类提醒。

联调失败时日志只记录事件 ID 和异常类型，不应输出消息正文、open_id、App Secret、API Key 或完整 SDK 响应。

## 日志与轮转

- Docker Compose 已为所有服务配置 `json-file` 驱动，`max-size=10m`、`max-file=5`（单文件 10 MB、最多 5 个文件）。
- systemd 部署使用 journald，建议在 `/etc/systemd/journald.conf` 设置 `SystemMaxUse=` 和 `SystemMaxFileSize=`，并定期检查 `journalctl --disk-usage`。
- 如果使用文件重定向或外部采集，配置 `logrotate` 按天轮转并压缩，保留时间与备份策略一致。
- 不要把日志写入数据库目录或备份目录，避免日志占满磁盘影响 SQLite。
- 应用日志不包含学习正文、密钥、open_id 或完整模型/飞书响应；不要通过增加调试日志绕过该约束。

## 备份、恢复与回滚

### 备份

- 统一使用 `scripts.backup_sqlite`，不要直接复制正在写入的 `study.db`。
- 默认保留 14 天，可用 `--retention-days` 调整；脚本只删除匹配当前前缀和时间戳格式的备份，不删除未知文件。
- CLI 设置 `umask 077` 并在 finally 中恢复；备份目录创建时使用 `0700`，已存在时也会显式 chmod `0700`，失败则返回固定错误。
- 临时备份文件以 `0600` 创建，避免先写入敏感数据再改权限；最终 rename 后再次 chmod `0600`。
- 备份文件包含学习内容、用户 open_id、聊天 ID 等敏感数据，必须放在受限目录。
- 每日备份只能降低风险，不能替代升级、回滚前的临时备份。

### 恢复（Docker Compose）

```bash
# 1. 停止业务进程，避免恢复期间继续写入
docker compose stop api worker

# 2. 校验备份（输出 ok）
docker compose run --rm --no-deps -v "$PWD/backups:/backups:ro" api \
  python -c "import sqlite3,sys; print(sqlite3.connect(sys.argv[1]).execute('PRAGMA integrity_check').fetchone())" \
  /backups/<备份文件名>

# 3. 替换数据库并删除旧 WAL/SHM，复制后显式收紧为 0600
docker compose run --rm --no-deps -v "$PWD/backups:/backups:ro" api \
  python -c "import os,pathlib,shutil; d=pathlib.Path('/app/data'); target=d/'study.db'; [p.unlink(missing_ok=True) for p in (d/'study.db-wal', d/'study.db-shm')]; restore=d/'.study.db.restore'; shutil.copyfile('/backups/<备份文件名>', restore); os.chmod(restore, 0o600); restore.replace(target); os.chmod(target, 0o600)"

# 4. 确认 revision，再启动
docker compose run --rm --no-deps api alembic current
docker compose up -d api worker
curl --fail http://127.0.0.1:8000/healthz
```

恢复后执行一次 `/ping`、`/review` 和 `/stop` 冒烟测试。如果备份 revision 与当前镜像要求的 head 不一致，先部署匹配的镜像或重新迁移，不要直接启动。

### 恢复（systemd）

```bash
sudo systemctl stop study-assistant-api.service study-assistant-worker.service
sudo -u study-assistant python -c "import sqlite3,sys; print(sqlite3.connect(sys.argv[1]).execute('PRAGMA integrity_check').fetchone())" \
  /opt/weixin-study-assistant/backups/<备份文件名>
sudo -u study-assistant rm -f /opt/weixin-study-assistant/data/study.db-wal \
  /opt/weixin-study-assistant/data/study.db-shm
sudo -u study-assistant cp /opt/weixin-study-assistant/backups/<备份文件名> \
  /opt/weixin-study-assistant/data/.study.db.restore
sudo -u study-assistant mv /opt/weixin-study-assistant/data/.study.db.restore \
  /opt/weixin-study-assistant/data/study.db
sudo -u study-assistant chmod 600 /opt/weixin-study-assistant/data/study.db
sudo -u study-assistant bash -c \
  'set -a; . /etc/weixin-study-assistant.env; set +a; \
   cd /opt/weixin-study-assistant; .venv/bin/alembic current'
sudo systemctl start study-assistant-api.service study-assistant-worker.service
```

### 回滚

先备份当前数据库，再回滚应用版本。若旧版本无法读取新 schema，使用升级前的备份恢复，而不是在生产库上执行任意 downgrade。恢复完成后确认 `alembic current` 与旧镜像的 head 一致，再启动服务。

## 故障排查

| 现象 | 常见原因 | 处理 |
| --- | --- | --- |
| worker 启动即退出，日志提示“飞书机器人未启用（FEISHU_ENABLED=false）” | `FEISHU_ENABLED` 未设为 true | 修改 `.env` 或 `/etc/weixin-study-assistant.env`，重启 worker |
| worker 启动失败，提示飞书配置不完整 | `FEISHU_APP_ID` / `FEISHU_APP_SECRET` 缺失或为空 | 补齐凭据并重启；不要提交到 Git |
| `/healthz` 返回 503，提示“数据库架构未就绪” | 未执行迁移或 revision 落后 | 停止 api/worker，执行 `alembic upgrade head`，再启动 |
| 应用启动失败，提示 `LLM_BASE_URL` 非法 | URL 含认证信息、查询参数、片段或不是 HTTP(S) | 使用纯 `https://host/path` 形式，重启 |
| 同一条消息收到多次回复或提醒重复 | 启动了多个 worker / 多套部署 | 只保留一个 worker；检查 `docker compose ps` 或 `systemctl status`，停掉另一套 |
| 当天已收到提醒后不再发送 | `reminders` 的 `UNIQUE(user_id, local_date, kind)` 防重 | 这是预期行为；需要验证下一天或使用新的测试日期/用户 |
| 长连接没有收到任何事件 | 未启用长连接、未订阅 `im.message.receive_v1`、权限未审核、应用未安装、不是私聊 | 逐项检查飞书控制台和 worker 日志 |
| 日志出现 `database is locked` | 存在长事务、外部 sqlite 写入或运行了多套进程 | 停止额外进程，避免手工写库，等待 `busy_timeout`；备份使用在线备份脚本 |
| 备份失败，提示完整性校验未通过 | 源数据库损坏或备份期间异常 | 停止写入，检查源库 `PRAGMA integrity_check`，保留现场并恢复最近可用备份 |
| 备份失败，提示“备份目录权限设置失败” | 备份目录属于其他用户、只读挂载或无法 chmod | 使用服务用户执行 `mkdir -m 700 -p backups && chmod 700 backups`，确认目录在可写磁盘上 |
| 预检输出“FAIL 数据库不可写” | 数据库文件只读、卷以只读方式挂载或运行用户无写权限 | 修正文件/卷写权限后重跑预检；不要用只读副本启动 worker |

## 隐私与安全

- 仓库根目录 `.env` 权限设为 `600`；systemd 的 `/etc/weixin-study-assistant.env` 设为 `640 root:study-assistant`。
- 永远不要提交 `.env`、`data/`、`*.db`、`*.db-wal`、`*.db-shm`、真实 App Secret、模型密钥或生产备份。
- 数据库和备份包含学习内容、open_id、chat_id 等个人数据。备份目录建议 `700`，备份文件 `600`，只允许运维账号和服务用户访问。
- Docker 命名卷由 Docker 管理，宿主机上通常需要 root 才能读取；不要把卷目录挂载到共享目录、Web 根目录或代码仓库中。
- 异地备份应先加密再传输；不要通过聊天工具、公开对象存储或 Git 传递备份。
- 日志只保留事件 ID、状态和异常类型，不记录消息正文、凭据或完整外部响应。
