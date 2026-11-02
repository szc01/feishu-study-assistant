from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from pydantic import ValidationError

from app.channels.base import IncomingTextMessage
from app.channels.feishu.errors import FeishuEventParseError
from app.channels.feishu.schemas import FeishuMessageReceiveEvent

SUPPORTED_EVENT_TYPE = "im.message.receive_v1"
SUPPORTED_MESSAGE_TYPE = "text"
SUPPORTED_CHAT_TYPE = "p2p"
SUPPORTED_SENDER_TYPE = "user"


def extract_event_id(payload: object) -> str | None:
    header = _read_attribute(payload, "header")
    event_id = _read_attribute(header, "event_id")
    if isinstance(event_id, str) and event_id:
        return event_id
    return None


def parse_message_receive_event(payload: object) -> IncomingTextMessage | None:
    event = _validate_event(payload)
    header = event.header
    if header is None:
        raise FeishuEventParseError("飞书事件缺少 header")
    event_id = _require_text(header.event_id, "event_id")
    if header.event_type is not None and header.event_type != SUPPORTED_EVENT_TYPE:
        return None

    body = event.event
    if body is None:
        raise FeishuEventParseError("飞书事件缺少 event")
    sender = body.sender
    message = body.message
    if sender is None:
        raise FeishuEventParseError("飞书事件缺少 sender")
    if message is None:
        raise FeishuEventParseError("飞书事件缺少 message")

    chat_type = _require_text(message.chat_type, "chat_type")
    if chat_type != SUPPORTED_CHAT_TYPE:
        return None

    message_type = _require_text(message.message_type, "message_type")
    if message_type != SUPPORTED_MESSAGE_TYPE:
        return None

    sender_type = _require_text(sender.sender_type, "sender_type")
    if sender_type != SUPPORTED_SENDER_TYPE:
        return None

    sender_id = sender.sender_id
    if sender_id is None:
        raise FeishuEventParseError("飞书事件缺少 sender_id")
    sender_open_id = _require_text(sender_id.open_id, "open_id")
    message_id = _require_text(message.message_id, "message_id")
    chat_id = _require_text(message.chat_id, "chat_id")
    content = _require_text(message.content, "content")
    text = _extract_text(content)

    return IncomingTextMessage(
        event_id=event_id,
        message_id=message_id,
        chat_id=chat_id,
        chat_type=chat_type,
        sender_open_id=sender_open_id,
        sender_type=sender_type,
        text=text,
    )


def _validate_event(payload: object) -> FeishuMessageReceiveEvent:
    try:
        return FeishuMessageReceiveEvent.model_validate(payload, from_attributes=True)
    except ValidationError:
        raise FeishuEventParseError("飞书事件结构无法解析") from None


def _extract_text(content: str) -> str:
    try:
        parsed = json.loads(content)
    except (json.JSONDecodeError, TypeError):
        raise FeishuEventParseError("飞书文本消息内容不是合法 JSON") from None
    if not isinstance(parsed, dict):
        raise FeishuEventParseError("飞书文本消息内容不是 JSON 对象")
    text = parsed.get("text")
    if not isinstance(text, str) or not text.strip():
        raise FeishuEventParseError("飞书文本消息缺少 text 字段")
    return text


def _require_text(value: str | None, field_name: str) -> str:
    if value is None or not value.strip():
        raise FeishuEventParseError(f"飞书事件缺少字段：{field_name}")
    return value


def _read_attribute(value: object, name: str) -> Any:
    if isinstance(value, Mapping):
        return value.get(name)
    return getattr(value, name, None)
