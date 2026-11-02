from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any, Protocol, cast

import lark_oapi
from lark_oapi.api.im.v1 import (
    CreateMessageRequest,
    CreateMessageRequestBody,
    ReplyMessageRequest,
    ReplyMessageRequestBody,
)

from app.channels.feishu.errors import FeishuDeliveryError

TEXT_MESSAGE_TYPE = "text"
CARD_MESSAGE_TYPE = "interactive"
_DELIVERY_ERROR = "飞书消息发送失败"
_DELIVERY_ERROR_WITH_CODE = "飞书消息发送失败（code={code}）"


class FeishuSdkResponse(Protocol):
    code: int | None
    msg: str | None

    def success(self) -> bool: ...


class FeishuSdkTransport(Protocol):
    def reply(self, message_id: str, *, msg_type: str, content: str) -> FeishuSdkResponse: ...

    def send(self, chat_id: str, *, msg_type: str, content: str) -> FeishuSdkResponse: ...


class LarkSdkTransport:
    def __init__(self, client: Any) -> None:
        self._client = client

    def reply(self, message_id: str, *, msg_type: str, content: str) -> FeishuSdkResponse:
        body = (
            ReplyMessageRequestBody.builder()
            .content(content)
            .msg_type(msg_type)
            .build()
        )
        request = (
            ReplyMessageRequest.builder()
            .message_id(message_id)
            .request_body(body)
            .build()
        )
        response = self._client.im.v1.message.reply(request)
        return cast(FeishuSdkResponse, response)

    def send(self, chat_id: str, *, msg_type: str, content: str) -> FeishuSdkResponse:
        body = (
            CreateMessageRequestBody.builder()
            .receive_id(chat_id)
            .msg_type(msg_type)
            .content(content)
            .build()
        )
        request = (
            CreateMessageRequest.builder()
            .receive_id_type("chat_id")
            .request_body(body)
            .build()
        )
        response = self._client.im.v1.message.create(request)
        return cast(FeishuSdkResponse, response)


class FeishuClient:
    def __init__(self, transport: FeishuSdkTransport) -> None:
        self._transport = transport

    def reply_text(self, message_id: str, text: str) -> None:
        self._deliver(
            lambda: self._transport.reply(
                message_id,
                msg_type=TEXT_MESSAGE_TYPE,
                content=_text_content(text),
            )
        )

    def send_text(self, chat_id: str, text: str) -> None:
        self._deliver(
            lambda: self._transport.send(
                chat_id,
                msg_type=TEXT_MESSAGE_TYPE,
                content=_text_content(text),
            )
        )

    def reply_card(self, message_id: str, card: dict[str, Any]) -> None:
        self._deliver(
            lambda: self._transport.reply(
                message_id,
                msg_type=CARD_MESSAGE_TYPE,
                content=_card_content(card),
            )
        )

    def send_card(self, chat_id: str, card: dict[str, Any]) -> None:
        self._deliver(
            lambda: self._transport.send(
                chat_id,
                msg_type=CARD_MESSAGE_TYPE,
                content=_card_content(card),
            )
        )

    @staticmethod
    def _deliver(call: Callable[[], FeishuSdkResponse]) -> None:
        try:
            response = call()
        except FeishuDeliveryError:
            raise
        except Exception:
            raise FeishuDeliveryError(_DELIVERY_ERROR) from None
        _ensure_success(response)


def _ensure_success(response: FeishuSdkResponse) -> None:
    try:
        succeeded = response.success()
    except Exception:
        raise FeishuDeliveryError(_DELIVERY_ERROR) from None
    if succeeded:
        return
    code = response.code
    if isinstance(code, int):
        raise FeishuDeliveryError(_DELIVERY_ERROR_WITH_CODE.format(code=code))
    raise FeishuDeliveryError(_DELIVERY_ERROR)


def _text_content(text: str) -> str:
    return json.dumps({"text": text}, ensure_ascii=False)


def _card_content(card: dict[str, Any]) -> str:
    return json.dumps(card, ensure_ascii=False)


def create_feishu_client(*, app_id: str, app_secret: str) -> FeishuClient:
    sdk_client = (
        lark_oapi.Client.builder()
        .app_id(app_id)
        .app_secret(app_secret)
        .build()
    )
    return FeishuClient(LarkSdkTransport(sdk_client))
