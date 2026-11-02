from __future__ import annotations

import json
from typing import Any

import pytest
from lark_oapi.api.im.v1 import P2ImMessageReceiveV1

from app.channels.feishu.errors import FeishuEventParseError
from app.channels.feishu.events import extract_event_id, parse_message_receive_event


def _payload() -> dict[str, Any]:
    return {
        "header": {
            "event_id": "evt-1",
            "event_type": "im.message.receive_v1",
        },
        "event": {
            "sender": {
                "sender_id": {"open_id": "ou_user"},
                "sender_type": "user",
            },
            "message": {
                "message_id": "om_1",
                "chat_id": "oc_1",
                "chat_type": "p2p",
                "message_type": "text",
                "content": json.dumps({"text": "/ping"}),
            },
        },
    }


def _message(payload: dict[str, Any]) -> dict[str, Any]:
    return payload["event"]["message"]


def _sender(payload: dict[str, Any]) -> dict[str, Any]:
    return payload["event"]["sender"]


def test_parses_p2p_text_message_from_dict() -> None:
    message = parse_message_receive_event(_payload())

    assert message is not None
    assert message.event_id == "evt-1"
    assert message.message_id == "om_1"
    assert message.chat_id == "oc_1"
    assert message.chat_type == "p2p"
    assert message.sender_open_id == "ou_user"
    assert message.sender_type == "user"
    assert message.text == "/ping"


def test_parses_sdk_event_object() -> None:
    event = P2ImMessageReceiveV1(_payload())

    message = parse_message_receive_event(event)

    assert message is not None
    assert message.message_id == "om_1"
    assert message.text == "/ping"


def test_uses_json_loading_instead_of_string_slicing() -> None:
    payload = _payload()
    content = json.dumps({"text": '带 "引号" 与 {大括号} 的文本'})
    _message(payload)["content"] = content

    message = parse_message_receive_event(payload)

    assert message is not None
    assert message.text == '带 "引号" 与 {大括号} 的文本'


def test_missing_event_type_is_tolerated() -> None:
    payload = _payload()
    payload["header"].pop("event_type")

    assert parse_message_receive_event(payload) is not None


def test_other_event_type_is_ignored() -> None:
    payload = _payload()
    payload["header"]["event_type"] = "im.message.reaction.created_v1"

    assert parse_message_receive_event(payload) is None


def test_non_p2p_chat_is_ignored() -> None:
    payload = _payload()
    _message(payload)["chat_type"] = "group"

    assert parse_message_receive_event(payload) is None


def test_non_text_message_is_ignored() -> None:
    payload = _payload()
    _message(payload)["message_type"] = "image"

    assert parse_message_receive_event(payload) is None


def test_non_user_sender_is_ignored() -> None:
    payload = _payload()
    _sender(payload)["sender_type"] = "app"

    assert parse_message_receive_event(payload) is None


@pytest.mark.parametrize(
    ("content", "reason"),
    [
        ("not-json", "不是合法 JSON"),
        ("[]", "不是 JSON 对象"),
        ('{"text": 1}', "缺少 text 字段"),
        ('{"text": ""}', "缺少 text 字段"),
        ('{"text": "   "}', "缺少 text 字段"),
    ],
)
def test_invalid_text_content_is_rejected(content: str, reason: str) -> None:
    payload = _payload()
    _message(payload)["content"] = content

    with pytest.raises(FeishuEventParseError, match=reason):
        parse_message_receive_event(payload)


@pytest.mark.parametrize(
    "mutate",
    [
        lambda payload: payload.pop("header"),
        lambda payload: payload["header"].pop("event_id"),
        lambda payload: payload.pop("event"),
        lambda payload: payload["event"].pop("sender"),
        lambda payload: payload["event"].pop("message"),
        lambda payload: _sender(payload).pop("sender_id"),
        lambda payload: _sender(payload)["sender_id"].pop("open_id"),
        lambda payload: _sender(payload).pop("sender_type"),
        lambda payload: _message(payload).pop("message_id"),
        lambda payload: _message(payload).pop("chat_id"),
        lambda payload: _message(payload).pop("chat_type"),
        lambda payload: _message(payload).pop("message_type"),
        lambda payload: _message(payload).pop("content"),
    ],
)
def test_missing_required_field_is_rejected(mutate: Any) -> None:
    payload = _payload()
    mutate(payload)

    with pytest.raises(FeishuEventParseError):
        parse_message_receive_event(payload)


def test_non_structural_payload_is_rejected() -> None:
    with pytest.raises(FeishuEventParseError):
        parse_message_receive_event({})


def test_extract_event_id_supports_dict_and_sdk_object() -> None:
    payload = _payload()

    assert extract_event_id(payload) == "evt-1"
    assert extract_event_id(P2ImMessageReceiveV1(payload)) == "evt-1"


@pytest.mark.parametrize("payload", [None, {}, "text", {"header": {}}, {"header": {"event_id": 1}}])
def test_extract_event_id_returns_none_for_unknown_payload(payload: object) -> None:
    assert extract_event_id(payload) is None
