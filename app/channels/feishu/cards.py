from __future__ import annotations

from typing import Any

HELP_CARD_TITLE = "飞书学习助手"
HELP_CARD_DESCRIPTION = "当前支持以下文本命令："
HELP_CARD_COMMANDS = (
    "/ping - 检查机器人是否在线",
    "/help - 查看帮助",
)


def build_help_card() -> dict[str, Any]:
    elements: list[dict[str, Any]] = [
        {
            "tag": "div",
            "text": {"tag": "plain_text", "content": HELP_CARD_DESCRIPTION},
        }
    ]
    elements.extend(
        {"tag": "div", "text": {"tag": "plain_text", "content": command}}
        for command in HELP_CARD_COMMANDS
    )
    return {
        "config": {"wide_screen_mode": True},
        "header": {
            "template": "blue",
            "title": {"tag": "plain_text", "content": HELP_CARD_TITLE},
        },
        "elements": elements,
    }
