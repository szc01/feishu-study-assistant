from __future__ import annotations

from pydantic import BaseModel, ConfigDict

_EVENT_MODEL_CONFIG: ConfigDict = ConfigDict(
    extra="ignore",
    from_attributes=True,
    strict=True,
)


class FeishuEventHeader(BaseModel):
    model_config = _EVENT_MODEL_CONFIG

    event_id: str | None = None
    event_type: str | None = None


class FeishuSenderId(BaseModel):
    model_config = _EVENT_MODEL_CONFIG

    open_id: str | None = None


class FeishuSender(BaseModel):
    model_config = _EVENT_MODEL_CONFIG

    sender_id: FeishuSenderId | None = None
    sender_type: str | None = None


class FeishuMessage(BaseModel):
    model_config = _EVENT_MODEL_CONFIG

    message_id: str | None = None
    chat_id: str | None = None
    chat_type: str | None = None
    message_type: str | None = None
    content: str | None = None


class FeishuMessageEvent(BaseModel):
    model_config = _EVENT_MODEL_CONFIG

    sender: FeishuSender | None = None
    message: FeishuMessage | None = None


class FeishuMessageReceiveEvent(BaseModel):
    model_config = _EVENT_MODEL_CONFIG

    header: FeishuEventHeader | None = None
    event: FeishuMessageEvent | None = None
