from __future__ import annotations

from collections.abc import Sequence
from typing import Any

HELP_CARD_TITLE = "飞书学习助手"
HELP_CARD_DESCRIPTION = "发送学习内容生成卡片草稿；当前支持以下文本命令："
HELP_CARD_COMMANDS = (
    "/ping - 检查机器人是否在线",
    "/help - 查看帮助",
    "/pending - 查看当前草稿",
    "/cards - 查看 active 卡片",
    "/delete <编号> - 预览删除",
    "/delete <编号> confirm - 确认删除",
    "/accept - 激活当前草稿",
    "/discard - 丢弃当前待生成或草稿",
    "/retry - 重试待生成或失败的内容",
    "/review - 开始或继续复习",
    "/answer - 查看当前卡片答案",
    "/rate 1-4 - 为当前卡片评分",
    "/1 到 /4 - 评分快捷命令",
    "/stop - 结束本次复习",
)
DRAFT_SUMMARY_TITLE = "卡片草稿"
_MAX_SUMMARY_FRONTS = 5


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


def build_draft_summary_card(*, fronts: Sequence[str], total: int) -> dict[str, Any]:
    elements: list[dict[str, Any]] = [
        {
            "tag": "div",
            "text": {"tag": "plain_text", "content": f"共 {total} 张卡片。"},
        }
    ]
    elements.extend(
        {
            "tag": "div",
            "text": {"tag": "plain_text", "content": f"{index}. {front}"},
        }
        for index, front in enumerate(fronts[:_MAX_SUMMARY_FRONTS], start=1)
    )
    if total > _MAX_SUMMARY_FRONTS:
        elements.append(
            {
                "tag": "div",
                "text": {"tag": "plain_text", "content": "仅显示前 5 张卡片正面。"},
            }
        )
    elements.append(
        {
            "tag": "div",
            "text": {
                "tag": "plain_text",
                "content": "发送 /accept 激活全部卡片，或发送 /discard 丢弃当前草稿。",
            },
        }
    )
    return {
        "config": {"wide_screen_mode": True},
        "header": {
            "template": "orange",
            "title": {"tag": "plain_text", "content": DRAFT_SUMMARY_TITLE},
        },
        "elements": elements,
    }
