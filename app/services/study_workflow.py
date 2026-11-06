from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import datetime

from sqlalchemy import delete, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.ai.base import CardGenerator
from app.channels.base import OutgoingCard, OutgoingContent, OutgoingText
from app.channels.feishu.cards import build_draft_summary_card
from app.channels.feishu.commands import (
    UNKNOWN_COMMAND_TEXT,
    handle_command,
    parse_command,
)
from app.db.models import Card, Source
from app.db.session import Database
from app.domain.cards import GenerateCardsRequest
from app.domain.types import CardStatus, SourceStatus, utc_now
from app.services.card_management_service import (
    CardManagementService,
    CardNotFoundError,
    CardReferenceAmbiguousError,
    InvalidCardPageError,
    InvalidCardReferenceError,
)
from app.services.review_service import ReviewService
from app.services.review_session_service import (
    ReviewPrompt,
    ReviewPromptKind,
    ReviewSessionService,
    ReviewSummary,
)

logger = logging.getLogger("app.services.study_workflow")

_MAX_CARDS = 10
_MAX_SOURCE_LENGTH = 20000
_ACCEPT_FAILED_TEXT = "草稿激活失败，请稍后重试。"
_DISCARD_FAILED_TEXT = "草稿丢弃失败，请稍后重试。"
EMPTY_CONTENT_TEXT = "内容为空，请发送学习内容。"
CONTENT_TOO_LONG_TEXT = "内容过长，请精简后分段发送。"
PENDING_DRAFT_CONFLICT_TEXT = (
    "你还有未处理的草稿，请先发送 /accept 或 /discard 处理当前草稿。"
)
GENERATION_FAILED_TEXT = "卡片草稿生成失败，请稍后重新发送相同内容重试。"
ALREADY_ACCEPTED_TEXT = "这条消息的卡片已激活。"
ALREADY_DISCARDED_TEXT = "这条消息的草稿已丢弃。"
NO_PENDING_TEXT = "当前没有草稿。发送学习内容即可生成卡片草稿。"
NO_ACCEPTABLE_DRAFT_TEXT = "当前没有可接受的草稿。发送学习内容生成卡片草稿。"
NO_DRAFT_TO_DISCARD_TEXT = "当前没有可丢弃的草稿。"
DISCARD_ACTIVE_CARDS_TEXT = "该草稿已有部分卡片激活，请发送 /accept 完成激活。"
ACCEPTED_TEXT = "已激活 {count} 张卡片。发送 /review 开始复习。"
DISCARDED_TEXT = "当前草稿已丢弃。"
NO_DUE_REVIEW_TEXT = "暂无到期卡片。"
NO_ACTIVE_REVIEW_TEXT = "当前没有进行中的复习，发送 /review 开始复习。"
NO_REVIEWABLE_CARD_TEXT = "当前复习卡片不可用，发送 /review 重新开始复习。"
ANSWER_WRONG_STEP_TEXT = "当前无法查看答案，请发送 /review 开始或继续复习。"
RATE_WRONG_STEP_TEXT = "请先发送 /answer 查看答案，再使用 /1 到 /4 评分。"
RATE_USAGE_TEXT = "评分命令格式为 /rate 1 到 /rate 4，或直接发送 /1 到 /4。"
NO_RETRY_TEXT = "当前没有可重试的内容。发送学习内容即可生成卡片草稿。"
REVIEW_COMPLETED_TEXT = (
    "本次复习完成。共复习 {reviewed} 张，剩余到期 {remaining} 张。"
)
REVIEW_STOPPED_TEXT = (
    "已结束本次复习。共复习 {reviewed} 张，剩余到期 {remaining} 张。"
)
CARDS_USAGE_TEXT = "用法：/cards 或 /cards <页码>（1-100）。"
NO_ACTIVE_CARD_TEXT = (
    "当前没有 active 卡片。发送学习内容并用 /accept 激活后即可查看。"
)
CARD_NOT_FOUND_TEXT = "未找到匹配的 active 卡片，请发送 /cards 查看卡片编号。"
CARD_REFERENCE_AMBIGUOUS_TEXT = "该编号匹配多张卡片，请提供更长的编号前缀。"
CARD_DELETE_PREVIEW_TEXT = (
    "即将删除卡片 {reference}\n"
    "问题：{front}\n\n"
    "该操作会删除卡片内容、它的复习历史，并结束关联复习会话。\n"
    "发送 /delete {reference} confirm 确认删除。"
)
CARD_DELETED_TEXT = (
    "卡片已删除。\n"
    "该卡的复习历史已删除，原学习材料仍保留在来源记录中。"
)
CARD_DELETE_FAILED_TEXT = "卡片删除失败，请稍后重试。"
DELETE_USAGE_TEXT = "用法：/delete <编号> 预览，/delete <编号> confirm 确认删除。"
CARDS_PAGE_HEADER = "第 {page}/{total_pages} 页，共 {total} 张 active 卡片"
CARDS_LIST_FOOTER = "发送 /delete <编号> 预览删除。"


class StudyWorkflowService:
    def __init__(
        self,
        *,
        database: Database,
        generator: CardGenerator,
        review_service: ReviewService | None = None,
        review_session_service: ReviewSessionService | None = None,
        card_management_service: CardManagementService | None = None,
        now: Callable[[], datetime] = utc_now,
    ) -> None:
        self._database = database
        self._generator = generator
        self._review_service = review_service or ReviewService()
        self._review_session_service = review_session_service or ReviewSessionService(
            database=database,
            review_service=self._review_service,
            now=now,
        )
        self._card_management = card_management_service or CardManagementService(
            database=database,
            now=now,
        )
        self._now = now

    async def handle_message(
        self,
        user_id: str,
        chat_id: str,
        message_id: str,
        text: str,
    ) -> OutgoingContent:
        del chat_id
        stripped = text.strip()
        if not stripped:
            return OutgoingText(text=EMPTY_CONTENT_TEXT)

        command = parse_command(stripped)
        if command is not None:
            return await self._handle_command(user_id, command)
        if len(stripped) > _MAX_SOURCE_LENGTH:
            return OutgoingText(text=CONTENT_TOO_LONG_TEXT)
        return await self._handle_content(user_id, message_id, stripped)

    async def _handle_content(
        self,
        user_id: str,
        message_id: str,
        text: str,
    ) -> OutgoingContent:
        existing = self._find_source_by_message(user_id, message_id)
        if existing is not None:
            return await self._handle_existing_source(existing, user_id)
        if self._find_pending_or_drafted_source(user_id) is not None:
            return OutgoingText(text=PENDING_DRAFT_CONFLICT_TEXT)

        source = self._create_source(user_id, message_id, text)
        if source is None:
            if self._find_pending_or_drafted_source(user_id) is not None:
                return OutgoingText(text=PENDING_DRAFT_CONFLICT_TEXT)
            return OutgoingText(text=GENERATION_FAILED_TEXT)
        if source.external_message_id != message_id:
            return await self._handle_existing_source(source, user_id)
        return await self._generate_for_source(source.id, user_id)

    async def _handle_existing_source(
        self,
        source: Source,
        user_id: str,
    ) -> OutgoingContent:
        if (
            source.status in {SourceStatus.PENDING, SourceStatus.FAILED}
            and self._find_other_open_source(user_id, source.id) is not None
        ):
            return OutgoingText(text=PENDING_DRAFT_CONFLICT_TEXT)
        if source.status is SourceStatus.ACCEPTED:
            return OutgoingText(text=ALREADY_ACCEPTED_TEXT)
        if source.status is SourceStatus.DISCARDED:
            return OutgoingText(text=ALREADY_DISCARDED_TEXT)
        if source.status is SourceStatus.DRAFTED:
            return self._summary_for_source(source.id, user_id)
        return await self._generate_for_source(source.id, user_id)

    async def _generate_for_source(
        self,
        source_id: str,
        user_id: str,
    ) -> OutgoingContent:
        source = self._get_source(source_id, user_id)
        if source is None:
            return OutgoingText(text=GENERATION_FAILED_TEXT)
        if source.status is SourceStatus.DRAFTED:
            return self._summary_for_source(source.id, user_id)
        if source.status is SourceStatus.ACCEPTED:
            return OutgoingText(text=ALREADY_ACCEPTED_TEXT)
        if source.status is SourceStatus.DISCARDED:
            return OutgoingText(text=ALREADY_DISCARDED_TEXT)
        if self._find_other_open_source(user_id, source.id) is not None:
            return OutgoingText(text=PENDING_DRAFT_CONFLICT_TEXT)

        try:
            request = GenerateCardsRequest(
                source_text=source.content,
                max_cards=_MAX_CARDS,
            )
            result = await self._generator.generate(request)
            drafts = list(result.cards)[:_MAX_CARDS]
            if not drafts:
                raise ValueError("卡片生成结果为空")
        except Exception as exc:
            self._mark_source_failed(source.id, user_id)
            logger.warning(
                "卡片草稿生成失败 source_id=%s error_type=%s",
                source.id,
                type(exc).__name__,
            )
            return OutgoingText(text=GENERATION_FAILED_TEXT)

        try:
            with self._database.session() as session:
                stored = self._select_source(session, source.id, user_id)
                if stored is None:
                    return OutgoingText(text=GENERATION_FAILED_TEXT)
                if stored.status is SourceStatus.DRAFTED:
                    return self._summary_for_source(stored.id, user_id)
                if stored.status is SourceStatus.ACCEPTED:
                    return OutgoingText(text=ALREADY_ACCEPTED_TEXT)
                if stored.status is SourceStatus.DISCARDED:
                    return OutgoingText(text=ALREADY_DISCARDED_TEXT)
                if (
                    self._select_other_open_source(session, user_id, stored.id)
                    is not None
                ):
                    return OutgoingText(text=PENDING_DRAFT_CONFLICT_TEXT)

                now = self._now()
                session.execute(
                    delete(Card).where(
                        Card.user_id == user_id,
                        Card.source_id == stored.id,
                        Card.status == CardStatus.DRAFT,
                    )
                )
                for draft in drafts:
                    session.add(
                        Card(
                            user_id=user_id,
                            source_id=stored.id,
                            front=draft.front,
                            back=draft.back,
                            tags=list(draft.tags),
                            source_quote=draft.source_quote,
                            confidence=draft.confidence,
                            status=CardStatus.DRAFT,
                        )
                    )
                stored.status = SourceStatus.DRAFTED
                stored.updated_at = now
                session.commit()
        except Exception as exc:
            logger.error(
                "卡片草稿写入失败 source_id=%s error_type=%s",
                source.id,
                type(exc).__name__,
            )
            self._mark_source_failed(source.id, user_id)
            return OutgoingText(text=GENERATION_FAILED_TEXT)

        return OutgoingCard(
            card=build_draft_summary_card(
                fronts=[draft.front for draft in drafts],
                total=len(drafts),
            )
        )

    async def _handle_command(self, user_id: str, command: str) -> OutgoingContent:
        if command in {"ping", "help"}:
            return handle_command(f"/{command}")
        if command == "pending":
            return self._pending(user_id)
        if command == "cards":
            return self._cards(user_id, 1)
        if command.startswith("cards "):
            return self._cards_with_arguments(user_id, command)
        if command == "delete":
            return OutgoingText(text=DELETE_USAGE_TEXT)
        if command.startswith("delete "):
            return self._delete(user_id, command)
        if command == "accept":
            return self._accept(user_id)
        if command == "discard":
            return self._discard(user_id)
        if command == "review":
            return self._review(user_id)
        if command == "answer":
            return self._answer(user_id)
        if command in {"1", "2", "3", "4"}:
            return self._rate(user_id, int(command))
        if command == "rate":
            return OutgoingText(text=RATE_USAGE_TEXT)
        if command.startswith("rate "):
            parts = command.split()
            if len(parts) == 2 and parts[1] in {"1", "2", "3", "4"}:
                return self._rate(user_id, int(parts[1]))
            return OutgoingText(text=RATE_USAGE_TEXT)
        if command == "stop":
            return self._stop(user_id)
        if command == "retry":
            return await self._retry(user_id)
        return OutgoingText(text=UNKNOWN_COMMAND_TEXT)

    def _review(self, user_id: str) -> OutgoingContent:
        prompt = self._review_session_service.start(user_id)
        return _render_review_prompt(prompt)

    def _answer(self, user_id: str) -> OutgoingContent:
        prompt = self._review_session_service.reveal(user_id)
        if prompt.kind is ReviewPromptKind.WRONG_STEP:
            return OutgoingText(text=ANSWER_WRONG_STEP_TEXT)
        return _render_review_prompt(prompt)

    def _rate(self, user_id: str, rating: int) -> OutgoingContent:
        result = self._review_session_service.rate(user_id, rating)
        if isinstance(result, ReviewSummary):
            return OutgoingText(
                text=REVIEW_COMPLETED_TEXT.format(
                    reviewed=result.reviewed_count,
                    remaining=result.remaining_due_count,
                )
            )
        if result.kind is ReviewPromptKind.WRONG_STEP:
            return OutgoingText(text=RATE_WRONG_STEP_TEXT)
        return _render_review_prompt(result)

    def _stop(self, user_id: str) -> OutgoingContent:
        summary = self._review_session_service.stop(user_id)
        if not summary.session_stopped:
            return OutgoingText(text=NO_ACTIVE_REVIEW_TEXT)
        return OutgoingText(
            text=REVIEW_STOPPED_TEXT.format(
                reviewed=summary.reviewed_count,
                remaining=summary.remaining_due_count,
            )
        )

    async def _retry(self, user_id: str) -> OutgoingContent:
        with self._database.session() as session:
            source = session.scalar(
                select(Source)
                .where(
                    Source.user_id == user_id,
                    Source.status.in_([SourceStatus.PENDING, SourceStatus.FAILED]),
                )
                .order_by(Source.created_at.desc(), Source.id.desc())
                .limit(1)
            )
            if source is None:
                return OutgoingText(text=NO_RETRY_TEXT)
            source_id = source.id
        return await self._generate_for_source(source_id, user_id)

    def _pending(self, user_id: str) -> OutgoingContent:
        with self._database.session() as session:
            source = session.scalar(
                select(Source)
                .where(
                    Source.user_id == user_id,
                    Source.status.in_(
                        [SourceStatus.PENDING, SourceStatus.DRAFTED]
                    ),
                )
                .order_by(Source.created_at.desc(), Source.id.desc())
                .limit(1)
            )
            if source is None:
                return OutgoingText(text=NO_PENDING_TEXT)
            source_id = source.id
        return self._summary_for_source(source_id, user_id)

    def _accept(self, user_id: str) -> OutgoingContent:
        with self._database.session() as session:
            source = self._select_latest_drafted_source(session, user_id)
            if source is None:
                return OutgoingText(text=NO_ACCEPTABLE_DRAFT_TEXT)
            has_cards = session.scalar(
                select(Card.id).where(
                    Card.user_id == user_id,
                    Card.source_id == source.id,
                    Card.status.in_([CardStatus.DRAFT, CardStatus.ACTIVE]),
                )
            )
            if has_cards is None:
                return OutgoingText(text=NO_ACCEPTABLE_DRAFT_TEXT)

            now = self._now()
            try:
                activated = self._review_service.activate_source_cards(
                    session,
                    source_id=source.id,
                    user_id=user_id,
                    now=now,
                    commit=False,
                )
                source.status = SourceStatus.ACCEPTED
                source.updated_at = now
                session.commit()
            except Exception as exc:
                session.rollback()
                logger.error("草稿激活失败 error_type=%s", type(exc).__name__)
                return OutgoingText(text=_ACCEPT_FAILED_TEXT)
        return OutgoingText(text=ACCEPTED_TEXT.format(count=activated))

    def _discard(self, user_id: str) -> OutgoingContent:
        with self._database.session() as session:
            source = self._select_latest_open_source(session, user_id)
            if source is None:
                return OutgoingText(text=NO_DRAFT_TO_DISCARD_TEXT)
            has_active = session.scalar(
                select(Card.id)
                .where(
                    Card.user_id == user_id,
                    Card.source_id == source.id,
                    Card.status == CardStatus.ACTIVE,
                )
                .limit(1)
            )
            if has_active is not None:
                return OutgoingText(text=DISCARD_ACTIVE_CARDS_TEXT)

            now = self._now()
            try:
                session.execute(
                    update(Card)
                    .where(
                        Card.user_id == user_id,
                        Card.source_id == source.id,
                        Card.status == CardStatus.DRAFT,
                    )
                    .values(status=CardStatus.DELETED, updated_at=now)
                )
                source.status = SourceStatus.DISCARDED
                source.updated_at = now
                session.commit()
            except Exception as exc:
                session.rollback()
                logger.error("草稿丢弃失败 error_type=%s", type(exc).__name__)
                return OutgoingText(text=_DISCARD_FAILED_TEXT)
        return OutgoingText(text=DISCARDED_TEXT)

    def _cards_with_arguments(self, user_id: str, command: str) -> OutgoingContent:
        parts = command.split()
        if len(parts) != 2 or not parts[1].isdigit():
            return OutgoingText(text=CARDS_USAGE_TEXT)
        return self._cards(user_id, int(parts[1]))

    def _cards(self, user_id: str, page: int) -> OutgoingContent:
        try:
            card_page = self._card_management.list_active_cards(user_id, page=page)
        except InvalidCardPageError:
            return OutgoingText(text=CARDS_USAGE_TEXT)
        if card_page.total == 0:
            return OutgoingText(text=NO_ACTIVE_CARD_TEXT)

        lines = [
            CARDS_PAGE_HEADER.format(
                page=card_page.page,
                total_pages=card_page.total_pages,
                total=card_page.total,
            )
        ]
        lines.extend(
            f"{index}. {card.reference}  {card.front}"
            for index, card in enumerate(card_page.cards, start=1)
        )
        lines.extend(["", CARDS_LIST_FOOTER])
        return OutgoingText(text="\n".join(lines))

    def _delete(self, user_id: str, command: str) -> OutgoingContent:
        parts = command.split()
        if len(parts) == 2:
            return self._delete_preview(user_id, parts[1])
        if len(parts) == 3 and parts[2] == "confirm":
            return self._delete_confirm(user_id, parts[1])
        return OutgoingText(text=DELETE_USAGE_TEXT)

    def _delete_preview(self, user_id: str, reference: str) -> OutgoingContent:
        try:
            card = self._card_management.resolve_active_card(user_id, reference)
        except InvalidCardReferenceError:
            return OutgoingText(text=DELETE_USAGE_TEXT)
        except CardNotFoundError:
            return OutgoingText(text=CARD_NOT_FOUND_TEXT)
        except CardReferenceAmbiguousError:
            return OutgoingText(text=CARD_REFERENCE_AMBIGUOUS_TEXT)
        return OutgoingText(
            text=CARD_DELETE_PREVIEW_TEXT.format(
                reference=card.reference,
                front=card.front,
            )
        )

    def _delete_confirm(self, user_id: str, reference: str) -> OutgoingContent:
        try:
            self._card_management.delete_active_card(
                user_id,
                reference,
                self._now(),
            )
        except InvalidCardReferenceError:
            return OutgoingText(text=DELETE_USAGE_TEXT)
        except CardNotFoundError:
            return OutgoingText(text=CARD_NOT_FOUND_TEXT)
        except CardReferenceAmbiguousError:
            return OutgoingText(text=CARD_REFERENCE_AMBIGUOUS_TEXT)
        except Exception as exc:
            logger.error("卡片删除失败 error_type=%s", type(exc).__name__)
            return OutgoingText(text=CARD_DELETE_FAILED_TEXT)
        return OutgoingText(text=CARD_DELETED_TEXT)

    def _summary_for_source(self, source_id: str, user_id: str) -> OutgoingContent:
        with self._database.session() as session:
            cards = session.scalars(
                select(Card)
                .where(
                    Card.user_id == user_id,
                    Card.source_id == source_id,
                    Card.status == CardStatus.DRAFT,
                )
                .order_by(Card.created_at.asc(), Card.id.asc())
            ).all()
            fronts = [card.front for card in cards[:5]]
            total = len(cards)
        if total == 0:
            return OutgoingText(text=NO_PENDING_TEXT)
        return OutgoingCard(
            card=build_draft_summary_card(fronts=fronts, total=total)
        )

    def _create_source(
        self,
        user_id: str,
        message_id: str,
        text: str,
    ) -> Source | None:
        with self._database.session() as session:
            source = Source(
                user_id=user_id,
                external_message_id=message_id,
                content=text,
                status=SourceStatus.PENDING,
            )
            session.add(source)
            try:
                session.commit()
            except IntegrityError:
                session.rollback()
                return self._select_source_by_message(session, user_id, message_id)
            return source

    def _find_source_by_message(self, user_id: str, message_id: str) -> Source | None:
        with self._database.session() as session:
            return self._select_source_by_message(session, user_id, message_id)

    @staticmethod
    def _select_source_by_message(
        session: Session,
        user_id: str,
        message_id: str,
    ) -> Source | None:
        return session.scalar(
            select(Source).where(
                Source.user_id == user_id,
                Source.external_message_id == message_id,
            )
        )

    def _find_pending_or_drafted_source(self, user_id: str) -> Source | None:
        with self._database.session() as session:
            return session.scalar(
                select(Source)
                .where(
                    Source.user_id == user_id,
                    Source.status.in_(
                        [SourceStatus.PENDING, SourceStatus.DRAFTED]
                    ),
                )
                .order_by(Source.created_at.desc(), Source.id.desc())
                .limit(1)
            )

    def _find_other_open_source(self, user_id: str, source_id: str) -> str | None:
        with self._database.session() as session:
            return self._select_other_open_source(session, user_id, source_id)

    @staticmethod
    def _select_other_open_source(
        session: Session,
        user_id: str,
        source_id: str,
    ) -> str | None:
        return session.scalar(
            select(Source.id)
            .where(
                Source.user_id == user_id,
                Source.id != source_id,
                Source.status.in_(
                    [SourceStatus.PENDING, SourceStatus.DRAFTED]
                ),
            )
            .limit(1)
        )

    def _get_source(self, source_id: str, user_id: str) -> Source | None:
        with self._database.session() as session:
            return self._select_source(session, source_id, user_id)

    @staticmethod
    def _select_source(
        session: Session,
        source_id: str,
        user_id: str,
    ) -> Source | None:
        return session.scalar(
            select(Source).where(
                Source.id == source_id,
                Source.user_id == user_id,
            )
        )

    @staticmethod
    def _select_latest_drafted_source(session: Session, user_id: str) -> Source | None:
        return session.scalar(
            select(Source)
            .where(
                Source.user_id == user_id,
                Source.status == SourceStatus.DRAFTED,
            )
            .order_by(Source.created_at.desc(), Source.id.desc())
            .limit(1)
        )

    @staticmethod
    def _select_latest_open_source(session: Session, user_id: str) -> Source | None:
        return session.scalar(
            select(Source)
            .where(
                Source.user_id == user_id,
                Source.status.in_([SourceStatus.PENDING, SourceStatus.DRAFTED]),
            )
            .order_by(Source.created_at.desc(), Source.id.desc())
            .limit(1)
        )

    def _mark_source_failed(self, source_id: str, user_id: str) -> None:
        try:
            with self._database.session() as session:
                source = self._select_source(session, source_id, user_id)
                if source is None or source.status not in {
                    SourceStatus.PENDING,
                    SourceStatus.FAILED,
                }:
                    return
                source.status = SourceStatus.FAILED
                source.updated_at = self._now()
                session.commit()
        except Exception as exc:
            logger.error(
                "来源状态更新失败 source_id=%s error_type=%s",
                source_id,
                type(exc).__name__,
            )


def _render_review_prompt(prompt: ReviewPrompt) -> OutgoingContent:
    if prompt.kind in {ReviewPromptKind.QUESTION, ReviewPromptKind.ANSWER}:
        if prompt.front is None or (
            prompt.kind is ReviewPromptKind.ANSWER and prompt.back is None
        ):
            return OutgoingText(text=NO_REVIEWABLE_CARD_TEXT)
        progress = (
            f"进度：已复习 {prompt.reviewed_count} 张，"
            f"剩余到期 {prompt.remaining_due_count} 张。"
        )
        if prompt.kind is ReviewPromptKind.QUESTION:
            text = (
                f"{prompt.front}\n\n{progress}\n"
                "发送 /answer 查看答案，发送 /stop 结束复习。"
            )
        else:
            text = (
                f"{prompt.front}\n\n答案：{prompt.back}\n\n{progress}\n"
                "请发送 /1 到 /4 进行评分（1 忘记，2 困难，3 良好，4 简单）。"
            )
        return OutgoingText(text=text)
    if prompt.kind is ReviewPromptKind.NO_DUE:
        return OutgoingText(text=NO_DUE_REVIEW_TEXT)
    if prompt.kind is ReviewPromptKind.NO_SESSION:
        return OutgoingText(text=NO_ACTIVE_REVIEW_TEXT)
    if prompt.kind is ReviewPromptKind.NO_REVIEWABLE_CARD:
        return OutgoingText(text=NO_REVIEWABLE_CARD_TEXT)
    return OutgoingText(text=NO_ACTIVE_REVIEW_TEXT)
