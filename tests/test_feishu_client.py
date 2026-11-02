from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

import pytest

from app.channels.feishu.client import (
    CARD_MESSAGE_TYPE,
    TEXT_MESSAGE_TYPE,
    FeishuClient,
    FeishuSdkResponse,
    LarkSdkTransport,
    create_feishu_client,
)
from app.channels.feishu.errors import FeishuDeliveryError


@dataclass
class FakeResponse:
    code: int | None = 0
    msg: str | None = "ok"

    def success(self) -> bool:
        return self.code is not None and self.code == 0


@dataclass
class RecordingCall:
    target: str
    msg_type: str
    content: str


@dataclass
class RecordingTransport:
    response: FeishuSdkResponse = field(default_factory=FakeResponse)
    error: Exception | None = None
    calls: list[RecordingCall] = field(default_factory=list)

    def reply(self, message_id: str, *, msg_type: str, content: str) -> FeishuSdkResponse:
        self.calls.append(RecordingCall(message_id, msg_type, content))
        if self.error is not None:
            raise self.error
        return self.response

    def send(self, chat_id: str, *, msg_type: str, content: str) -> FeishuSdkResponse:
        self.calls.append(RecordingCall(chat_id, msg_type, content))
        if self.error is not None:
            raise self.error
        return self.response


def test_reply_text_serializes_content_and_targets_message() -> None:
    transport = RecordingTransport()
    client = FeishuClient(transport)

    client.reply_text("om_1", "你好")

    assert len(transport.calls) == 1
    call = transport.calls[0]
    assert call.target == "om_1"
    assert call.msg_type == TEXT_MESSAGE_TYPE
    assert json.loads(call.content) == {"text": "你好"}
    assert "你好" in call.content


def test_send_text_targets_chat() -> None:
    transport = RecordingTransport()
    client = FeishuClient(transport)

    client.send_text("oc_1", "hello")

    call = transport.calls[0]
    assert call.target == "oc_1"
    assert call.msg_type == TEXT_MESSAGE_TYPE
    assert json.loads(call.content) == {"text": "hello"}


def test_reply_card_serializes_card_as_interactive_message() -> None:
    transport = RecordingTransport()
    client = FeishuClient(transport)
    card = {"header": {"title": {"tag": "plain_text", "content": "帮助"}}, "elements": []}

    client.reply_card("om_1", card)

    call = transport.calls[0]
    assert call.target == "om_1"
    assert call.msg_type == CARD_MESSAGE_TYPE
    assert json.loads(call.content) == card
    assert "帮助" in call.content


def test_send_card_targets_chat() -> None:
    transport = RecordingTransport()
    client = FeishuClient(transport)
    card = {"elements": [{"tag": "div", "text": {"tag": "plain_text", "content": "hi"}}]}

    client.send_card("oc_1", card)

    call = transport.calls[0]
    assert call.target == "oc_1"
    assert call.msg_type == CARD_MESSAGE_TYPE
    assert json.loads(call.content) == card


def test_non_zero_response_code_raises_delivery_error() -> None:
    transport = RecordingTransport(response=FakeResponse(code=230001, msg="bad request"))
    client = FeishuClient(transport)

    with pytest.raises(FeishuDeliveryError, match="230001") as exc_info:
        client.reply_text("om_1", "secret message")

    message = str(exc_info.value)
    assert "bad request" not in message
    assert "secret message" not in message


def test_missing_response_code_raises_fixed_delivery_error() -> None:
    transport = RecordingTransport(response=FakeResponse(code=None, msg="unknown"))
    client = FeishuClient(transport)

    with pytest.raises(FeishuDeliveryError) as exc_info:
        client.send_text("oc_1", "hello")

    assert str(exc_info.value) == "飞书消息发送失败"


def test_transport_exception_is_wrapped_without_details() -> None:
    transport = RecordingTransport(
        error=RuntimeError("app-secret and full response body"),
    )
    client = FeishuClient(transport)

    with pytest.raises(FeishuDeliveryError) as exc_info:
        client.reply_text("om_1", "message body")

    message = str(exc_info.value)
    assert message == "飞书消息发送失败"
    assert "app-secret" not in message
    assert "message body" not in message


def test_response_success_exception_is_wrapped() -> None:
    class BrokenResponse:
        code = 0
        msg = "ok"

        def success(self) -> bool:
            raise RuntimeError("broken response")

    transport = RecordingTransport(response=BrokenResponse())
    client = FeishuClient(transport)

    with pytest.raises(FeishuDeliveryError, match="飞书消息发送失败"):
        client.reply_card("om_1", {"elements": []})


class FakeSdkMessageApi:
    def __init__(self) -> None:
        self.reply_requests: list[Any] = []
        self.create_requests: list[Any] = []

    def reply(self, request: Any) -> FakeResponse:
        self.reply_requests.append(request)
        return FakeResponse()

    def create(self, request: Any) -> FakeResponse:
        self.create_requests.append(request)
        return FakeResponse()


class FakeSdkImV1:
    def __init__(self) -> None:
        self.message = FakeSdkMessageApi()


class FakeSdkIm:
    def __init__(self) -> None:
        self.v1 = FakeSdkImV1()


class FakeSdkClient:
    def __init__(self) -> None:
        self.im = FakeSdkIm()


def test_lark_sdk_transport_builds_reply_request() -> None:
    sdk_client = FakeSdkClient()
    transport = LarkSdkTransport(sdk_client)

    response = transport.reply("om_1", msg_type=TEXT_MESSAGE_TYPE, content='{"text":"hi"}')

    assert response.success() is True
    request = sdk_client.im.v1.message.reply_requests[0]
    assert request.message_id == "om_1"
    assert request.request_body.msg_type == TEXT_MESSAGE_TYPE
    assert request.request_body.content == '{"text":"hi"}'


def test_lark_sdk_transport_builds_create_request_with_chat_id() -> None:
    sdk_client = FakeSdkClient()
    transport = LarkSdkTransport(sdk_client)

    transport.send("oc_1", msg_type=CARD_MESSAGE_TYPE, content="{}")

    request = sdk_client.im.v1.message.create_requests[0]
    assert request.receive_id_type == "chat_id"
    assert request.request_body.receive_id == "oc_1"
    assert request.request_body.msg_type == CARD_MESSAGE_TYPE
    assert request.request_body.content == "{}"


def test_create_feishu_client_constructs_sdk_client_without_network() -> None:
    client = create_feishu_client(app_id="cli_test", app_secret="secret-for-test")

    assert isinstance(client, FeishuClient)
