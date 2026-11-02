# lark-oapi 1.7.5 接口核对

本文记录 PR4 实现前对飞书官方 Python SDK `lark-oapi==1.7.5` 的实际核对结果。核对环境为
Python 3.12.14，所有结论来自读取已安装包源码与本地构造对象，未连接真实飞书服务。

## 安装与导入

```bash
pip install lark-oapi==1.7.5
```

SDK 包没有 `py.typed`，因此 `pyproject.toml` 为 `lark_oapi.*` 配置了
`ignore_missing_imports = true`，未使用 `type: ignore`。

实际可用的导入路径：

```python
import lark_oapi
from lark_oapi.api.im.v1 import P2ImMessageReceiveV1
from lark_oapi.core.enum import LogLevel
from lark_oapi.event.dispatcher_handler import EventDispatcherHandler
from lark_oapi.ws import Client as LarkWsClient
```

## HTTP 客户端

```python
client = lark_oapi.Client.builder().app_id(app_id).app_secret(app_secret).build()
```

构建过程不发起网络请求。

## 长连接客户端

```python
LarkWsClient(
    app_id: str,
    app_secret,
    log_level: LogLevel = LogLevel.INFO,
    event_handler: EventDispatcherHandler = None,
    domain: str = "https://open.feishu.cn",
    auto_reconnect: bool = True,
    ...
)
```

- `start() -> None` 是唯一公开的运行入口，内部通过事件循环阻塞运行，直到连接失败或收到中断。
- `ws.Client` 没有公开的 `stop()` 或 `close()`；PR4 的 runtime 关闭方法只释放应用侧引用，
  进程退出依赖操作系统回收连接。worker 因此必须是独立常驻进程。
- SDK 默认在 INFO 级别输出连接日志，DEBUG 级别会输出包含事件 payload 的日志。PR4 显式传入
  `LogLevel.WARNING`，避免消息正文进入日志。
- SDK 的 logger 名称为 `Lark`（大写 L），应用日志配置不会主动提升其级别。

## 事件注册

```python
dispatcher = (
    EventDispatcherHandler.builder(encrypt_key, verification_token)
    .register_p2_im_message_receive_v1(callback)
    .build()
)
```

- `EventDispatcherHandler.builder("", "")` 可用于长连接模式；长连接不需要自行实现签名或解密。
- `register_p2_im_message_receive_v1` 的回调接收 `P2ImMessageReceiveV1`。
- `im.message.receive_v1` 事件字段：
  - `header.event_id`
  - `event.sender.sender_id.open_id`
  - `event.sender.sender_type`
  - `event.message.message_id`
  - `event.message.chat_id`
  - `event.message.chat_type`（`p2p` / `group`）
  - `event.message.message_type`（`text` / `image` 等）
  - `event.message.content`（JSON 字符串，文本消息为 `{"text": "..."}`）
- 事件模型可以由普通 `dict` 构造，测试无需真实网络：

```python
P2ImMessageReceiveV1(
    {
        "header": {"event_id": "evt", "event_type": "im.message.receive_v1"},
        "event": {
            "sender": {
                "sender_id": {"open_id": "ou"},
                "sender_type": "user",
            },
            "message": {
                "message_id": "om",
                "chat_id": "oc",
                "chat_type": "p2p",
                "message_type": "text",
                "content": '{"text":"/ping"}',
            },
        },
    }
)
```

## 回复与发送

回复指定消息：

```python
body = ReplyMessageRequestBody.builder().content(content).msg_type("text").build()
request = ReplyMessageRequest.builder().message_id(message_id).request_body(body).build()
response = client.im.v1.message.reply(request)
```

路径为 `/open-apis/im/v1/messages/:message_id/reply`。

发送到会话：

```python
body = (
    CreateMessageRequestBody.builder()
    .receive_id(chat_id)
    .msg_type("text")
    .content(content)
    .build()
)
request = (
    CreateMessageRequest.builder()
    .receive_id_type("chat_id")
    .request_body(body)
    .build()
)
response = client.im.v1.message.create(request)
```

卡片使用 `msg_type="interactive"`，`content` 为卡片 JSON 字符串。PR4 只构造普通 dict，
不依赖 SDK 卡片对象构造器。

## 响应与错误

`ReplyMessageResponse` / `CreateMessageResponse` 继承 `BaseResponse`：

- `.code: Optional[int]`，成功为 `0`；
- `.msg: Optional[str]`；
- `.success()` 当且仅当 `code == 0`；
- `.raw`、`.error` 可能包含完整响应和请求上下文。

PR4 只把 `.code` 写入 `FeishuDeliveryError` 的固定描述，不记录 `.msg`、`.raw`、`.error`，
避免 App Secret、消息正文或完整响应进入异常与日志。

## PR4 未使用的能力

- 卡片按钮与 `card.action.trigger` 回调（PR5）；
- 群聊 @机器人（PR5）；
- 旧包 `larksuiteoapi`；
- 自行实现签名、解密或 HTTP 回调。
