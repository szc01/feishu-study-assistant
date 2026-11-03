from __future__ import annotations

import logging
from typing import Protocol

from app.channels.base import (
    ChannelReplySender,
    IncomingTextMessage,
    OutgoingContent,
    OutgoingText,
)
from app.channels.feishu.executor import WorkflowExecutor
from app.db.session import Database
from app.domain.types import utc_now
from app.repositories.processed_events import (
    claim_event,
    mark_event_completed,
    mark_event_failed,
)
from app.repositories.users import upsert_feishu_user

logger = logging.getLogger("app.channels.feishu.handler")

MAX_EVENT_ATTEMPTS = 2


class MessageWorkflow(Protocol):
    async def handle_message(
        self,
        user_id: str,
        chat_id: str,
        message_id: str,
        text: str,
    ) -> OutgoingContent: ...


class FeishuMessageHandler:
    def __init__(
        self,
        *,
        database: Database,
        sender: ChannelReplySender,
        workflow: MessageWorkflow,
        executor: WorkflowExecutor,
    ) -> None:
        self._database = database
        self._sender = sender
        self._workflow = workflow
        self._executor = executor

    def handle(self, message: IncomingTextMessage) -> None:
        self._executor.submit(self._process(message))

    async def _process(self, message: IncomingTextMessage) -> None:
        try:
            await self._process_with_retries(message)
        except Exception as exc:
            logger.error(
                "飞书事件处理异常 event_id=%s error_type=%s",
                message.event_id,
                type(exc).__name__,
            )

    async def _process_with_retries(self, message: IncomingTextMessage) -> None:
        for attempt in range(1, MAX_EVENT_ATTEMPTS + 1):
            if not self._claim(message.event_id):
                return
            try:
                await self._execute(message)
            except Exception as exc:
                error_type = type(exc).__name__
                self._mark_failed(message.event_id, error_type)
                logger.warning(
                    "飞书事件处理失败 event_id=%s attempt=%s error_type=%s",
                    message.event_id,
                    attempt,
                    error_type,
                )
                if attempt >= MAX_EVENT_ATTEMPTS:
                    logger.error(
                        "飞书事件达到最大尝试次数 event_id=%s attempts=%s",
                        message.event_id,
                        attempt,
                    )
                    return
                continue

            if not self._mark_completed(message.event_id):
                return
            logger.info("飞书事件处理完成 event_id=%s", message.event_id)
            return

    async def _execute(self, message: IncomingTextMessage) -> None:
        with self._database.session() as session:
            user = upsert_feishu_user(
                session,
                open_id=message.sender_open_id,
                chat_id=message.chat_id,
            )
            user_id = user.id
        content = await self._workflow.handle_message(
            user_id,
            message.chat_id,
            message.message_id,
            message.text,
        )
        if isinstance(content, OutgoingText):
            self._sender.reply_text(message.message_id, content.text)
        else:
            self._sender.reply_card(message.message_id, content.card)

    def _claim(self, event_id: str) -> bool:
        with self._database.session() as session:
            return claim_event(session, event_id, utc_now())

    def _mark_completed(self, event_id: str) -> bool:
        try:
            with self._database.session() as session:
                mark_event_completed(session, event_id, utc_now())
        except Exception as exc:
            logger.error(
                "飞书事件完成状态写入失败 event_id=%s error_type=%s",
                event_id,
                type(exc).__name__,
            )
            return False
        return True

    def _mark_failed(self, event_id: str, error_type: str) -> None:
        try:
            with self._database.session() as session:
                mark_event_failed(session, event_id, error_type, utc_now())
        except Exception as exc:
            logger.error(
                "飞书事件失败状态写入失败 event_id=%s error_type=%s",
                event_id,
                type(exc).__name__,
            )
