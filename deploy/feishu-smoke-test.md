# 飞书真实联调清单

本清单只在测试租户、测试应用和测试账号上执行。下文所有 `<...>` 都是占位符，不要把真实 App ID、App Secret、open_id 或 chat_id 写入仓库、文档、截图或工单。

## 0. 部署前确认

```bash
# Docker Compose
docker compose ps
curl --fail http://127.0.0.1:8000/healthz

# systemd
systemctl status study-assistant-api.service study-assistant-worker.service
curl --fail http://127.0.0.1:8000/healthz
```

预期：api 为 healthy/运行中，worker 为运行中，健康检查返回 `{"status":"ok"}`；worker 日志出现“飞书 worker 启动”，没有启动失败或重复连接错误。

生产配置预检：

```bash
# Docker Compose
docker compose run --rm --no-deps api python -m scripts.preflight

# systemd
sudo -u study-assistant bash -c \
  'set -a; . /etc/weixin-study-assistant.env; set +a; \
   cd /opt/weixin-study-assistant; .venv/bin/python -m scripts.preflight'
```

预检必须全部为 `OK`，最后一行是 `OK 预检通过`。输出中不应出现任何密钥内容。

## 1. 飞书控制台手工确认

以下项目无法由仓库自动验证，必须在飞书开放平台逐项确认：

| 项目 | 需要确认的状态 |
| --- | --- |
| 应用类型 | 企业自建应用，测试租户可见 |
| 机器人能力 | 已启用 |
| 事件订阅方式 | 使用**长连接**接收事件，不是 HTTP 回调 |
| 事件列表 | 已订阅 `im.message.receive_v1` |
| 消息权限 | 已开通接收私聊消息、以应用身份发送消息所需权限，且管理员审核通过 |
| 应用发布 | 已发布版本并通过审核 |
| 应用安装/授权 | 已安装到测试租户，测试用户有权限使用 |
| 私聊入口 | 测试用户能与机器人建立 `p2p` 私聊；群聊消息不会处理 |
| 凭据 | `FEISHU_APP_ID`、`FEISHU_APP_SECRET` 已写入运行环境，未写入 Git |

如果控制台中显示权限名称或审核要求与本清单不同，以飞书控制台当前展示为准。

## 2. 基础命令

在机器人私聊中逐条发送：

| 发送内容 | 预期结果 |
| --- | --- |
| `/ping` | 收到文本 `pong` |
| `/help` | 收到帮助卡片，列出当前支持的命令 |
| `/pending` | 没有草稿时收到固定提示；有草稿时收到草稿摘要卡片 |

worker 日志应出现事件已入队和处理完成的记录，只包含事件 ID 和状态，不包含消息正文。

## 3. 内容工作流

1. 发送一段测试学习内容，例如三到五句带明确事实的文本。
2. 预期：收到卡片草稿摘要卡片；worker 完成一次卡片生成并写入 `sources` / `cards`。
3. 发送 `/pending`，预期：返回当前草稿摘要。
4. 发送 `/accept`，预期：提示已激活的卡片数量，并提示使用 `/review` 开始复习。
5. 再发送一次 `/accept`，预期：幂等处理，不会重复激活同一批卡片。

## 4. 复习会话

确保已经有 `ACTIVE` 且到期的卡片：

| 发送内容 | 预期结果 |
| --- | --- |
| `/review` | 收到第一张到期卡片的问题（正面），进入 `awaiting_review` |
| `/answer` | 收到答案（背面），进入 `awaiting_rating` |
| `/3` | 按“良好”评分，写入一条 `review_logs` 并返回下一张问题或本次摘要 |
| `/stop` | 结束当前会话，返回已复习数量和剩余到期数量 |

再次发送 `/review` 应能开始或恢复会话；没有到期卡片时应返回固定的“暂无到期卡片”提示。重复发送评分命令不应重复记录同一张卡片。

## 5. 重试

1. 构造一次失败或遗留的 `pending` 来源（例如在测试环境暂时使用错误的模型配置触发失败，验证后立即恢复）。
2. 恢复配置并重启 worker。
3. 发送 `/retry`，预期：重新生成卡片草稿，不创建新的来源；若存在其他 open source，返回固定冲突提示。

## 6. 每日提醒

提醒由 worker 内的 `ReminderScheduler` 每 60 秒检查一次，仅对“本地提醒时间已到且 2 小时补发窗口内”的用户发送，且必须存在到期卡片。每个用户每个本地日期每类提醒最多一条。

1. 确认测试用户有至少一张到期卡片（可先 `/accept` 一批新卡但不要立即复习）。
2. 将测试用户的提醒时间改为当前本地时间之前几分钟（仍在 2 小时窗口内）：

```bash
# Docker Compose：把 <HH:MM:SS> 和 <测试用户 open_id> 替换为测试值
docker compose run --rm --no-deps api python -c \
  "import sqlite3; c=sqlite3.connect('/app/data/study.db'); c.execute(\"UPDATE users SET reminder_time=? WHERE external_id=?\", ('<HH:MM:SS>', '<测试用户 open_id>')); c.commit(); c.close()"

# systemd
sudo -u study-assistant /opt/weixin-study-assistant/.venv/bin/python -c \
  "import sqlite3; c=sqlite3.connect('/opt/weixin-study-assistant/data/study.db'); c.execute(\"UPDATE users SET reminder_time=? WHERE external_id=?\", ('<HH:MM:SS>', '<测试用户 open_id>')); c.commit(); c.close()"
```

3. 等待至多一个调度周期（约 60 秒）。
4. 预期：私聊收到一条“今日有 N 张卡片到期，发送 /review 开始复习。”的提醒。
5. 再等待一个周期，预期：不会再次发送同一天同类提醒。
6. 检查 `reminders` 中该用户当天的记录状态为 `sent`；若发送失败，状态为 `failed`，日志只记录异常类型。

如果用户没有到期卡片或不在提醒时间窗口内，`ReminderScheduler` 会跳过，这是正常行为。不要把 `reminder_time` 改到未来 2 小时以外后立即等待。

## 7. 失败排查与日志范围

- 控制台没有事件：确认长连接、`im.message.receive_v1`、权限审核、应用安装和私聊状态。
- worker 启动失败：查看是否 `FEISHU_ENABLED=false`、凭据缺失、数据库未迁移或 LLM 配置非法。
- 事件处理失败：日志只应包含 `event_id` 和 `error_type`（例如 `FeishuEventParseError`、`RuntimeError`），不应包含消息正文、open_id、App Secret、API Key 或完整 SDK 响应。
- 需要提交问题时只提供事件 ID、发生时间、错误类型和脱敏后的日志片段，不要提供真实凭据或完整聊天内容。

## 8. 联调结束

- 恢复测试用户的提醒时间和模型配置。
- 停止测试 worker，避免它继续消费测试事件。
- 删除仅用于测试的临时数据库或备份时，确认它们是测试数据，不要误删生产卷。
