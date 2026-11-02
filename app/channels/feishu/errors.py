from __future__ import annotations


class FeishuChannelError(Exception):
    """飞书渠道错误的基类。"""


class FeishuEventParseError(FeishuChannelError):
    """飞书事件结构无法解析或缺少必需字段。"""


class FeishuDeliveryError(FeishuChannelError):
    """飞书消息发送失败。"""


class FeishuWorkerError(FeishuChannelError):
    """飞书 worker 无法启动或运行。"""
