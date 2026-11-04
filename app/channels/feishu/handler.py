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
    EventClaim,
    claim_event,
    find_recoverable_messages,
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

    def handle(self, message: IncomingTextMessage) -> bool:
        claim = self._claim(message)
        if claim is None:
            return False
        coro = self._process(message, claim)
        try:
            self._executor.submit(coro)
        except Exception as exc:
            coro.close()
            self._mark_failed(claim, type(exc).__name__)
            logger.error(
                "飞书事件提交失败 event_id=%s error_type=%s",
                message.event_id,
                type(exc).__name__,
            )
            return False
        return True

    def recover_pending_events(self, *, limit: int = 50) -> int:
        with self._database.session() as session:
            messages = find_recoverable_messages(session, limit=limit)

        recovered = 0
        for message in messages:
            with self._database.session() as session:
                claim = claim_event(
                    session,
                    message,
                    utc_now(),
                    allow_processing=True,
                )
            if claim is None:
                continue
            coro = self._process_recovered(message, claim)
            try:
                self._executor.submit(coro)
            except Exception:
                coro.close()
                raise
            recovered += 1
        return recovered

    async def _process(
        self,
        message: IncomingTextMessage,
        claim: EventClaim,
    ) -> None:
        try:
            await self._process_claim(message, claim)
        except Exception as exc:
            logger.error(
                "飞书事件处理异常 event_id=%s error_type=%s",
                message.event_id,
                type(exc).__name__,
            )

    async def _process_recovered(
        self,
        message: IncomingTextMessage,
        claim: EventClaim,
    ) -> None:
        try:
            await self._process_claim(message, claim)
        except Exception as exc:
            logger.error(
                "飞书恢复事件处理异常 event_id=%s error_type=%s",
                message.event_id,
                type(exc).__name__,
            )

    async def _process_claim(
        self,
        message: IncomingTextMessage,
        claim: EventClaim,
    ) -> None:
        for attempt in range(1, MAX_EVENT_ATTEMPTS + 1):
            try:
                await self._execute(message)
            except Exception as exc:
                error_type = type(exc).__name__
                self._mark_failed(claim, error_type)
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
                next_claim = self._claim(message)
                if next_claim is None:
                    return
                claim = next_claim
                continue

            if not self._mark_completed(claim):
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

    def _claim(self, message: IncomingTextMessage) -> EventClaim | None:
        with self._database.session() as session:
            return claim_event(session, message, utc_now())

    def _mark_completed(self, claim: EventClaim) -> bool:
        try:
            with self._database.session() as session:
                return mark_event_completed(session, claim, utc_now())
        except Exception as exc:
            logger.error(
                "飞书事件完成状态写入失败 event_id=%s error_type=%s",
                claim.event_id,
                type(exc).__name__,
            )
            return False

    def _mark_failed(self, claim: EventClaim, error_type: str) -> bool:
        try:
            with self._database.session() as session:
                return mark_event_failed(session, claim, error_type, utc_now())
        except Exception as exc:
            logger.error(
                "飞书事件失败状态写入失败 event_id=%s error_type=%s",
                claim.event_id,
                type(exc).__name__,
            )
            return False
