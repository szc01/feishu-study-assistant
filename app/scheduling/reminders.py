from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Protocol, cast
from zoneinfo import ZoneInfo

from apscheduler.schedulers.background import BackgroundScheduler
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.channels.base import ChannelReplySender
from app.db.models import Card, User
from app.db.session import Database
from app.domain.types import CardStatus, utc_now
from app.repositories.reminders import (
    claim_reminder,
    mark_reminder_failed,
    mark_reminder_sent,
)

logger = logging.getLogger("app.scheduling.reminders")

DAILY_REMINDER_KIND = "daily"
REMINDER_TEXT = "今日有 {count} 张卡片到期，发送 /review 开始复习。"
CATCH_UP_WINDOW = timedelta(hours=2)
_JOB_ID = "daily-reminders"


@dataclass(frozen=True)
class ReminderRunResult:
    sent: int = 0
    failed: int = 0
    skipped: int = 0


class ReminderService:
    def __init__(
        self,
        *,
        database: Database,
        sender: ChannelReplySender,
    ) -> None:
        self._database = database
        self._sender = sender

    def run_once(self, now: datetime) -> ReminderRunResult:
        moment = _normalize_now(now)
        sent = 0
        failed = 0
        skipped = 0
        with self._database.session() as session:
            users = session.scalars(
                select(User).order_by(User.created_at.asc(), User.id.asc())
            ).all()
            for user in users:
                local_date = _reminder_date(user, moment)
                if local_date is None:
                    skipped += 1
                    continue
                due_count = _due_count(session, user.id, moment)
                if due_count == 0:
                    skipped += 1
                    continue
                if not claim_reminder(
                    session,
                    user.id,
                    local_date,
                    DAILY_REMINDER_KIND,
                    moment,
                ):
                    skipped += 1
                    continue

                text = REMINDER_TEXT.format(count=due_count)
                try:
                    self._sender.send_text(user.chat_id, text)
                except Exception as exc:
                    error_type = type(exc).__name__
                    try:
                        mark_reminder_failed(
                            session,
                            user.id,
                            local_date,
                            DAILY_REMINDER_KIND,
                            error_type,
                            moment,
                        )
                    except Exception as mark_exc:
                        logger.error(
                            "提醒失败状态写入失败 error_type=%s",
                            type(mark_exc).__name__,
                        )
                    logger.warning("提醒发送失败 error_type=%s", error_type)
                    failed += 1
                    continue

                try:
                    mark_reminder_sent(
                        session,
                        user.id,
                        local_date,
                        DAILY_REMINDER_KIND,
                        moment,
                    )
                except Exception as exc:
                    logger.error(
                        "提醒发送状态写入失败 error_type=%s",
                        type(exc).__name__,
                    )
                sent += 1
        return ReminderRunResult(sent=sent, failed=failed, skipped=skipped)


class SchedulerLike(Protocol):
    def add_job(
        self,
        func: Callable[[], None],
        *,
        trigger: str,
        seconds: int,
        id: str,
        max_instances: int,
        coalesce: bool,
        misfire_grace_time: int,
        replace_existing: bool,
    ) -> object: ...

    def start(self) -> None: ...

    def shutdown(self, wait: bool = True) -> None: ...


class ReminderScheduler:
    def __init__(
        self,
        service: ReminderService,
        *,
        scheduler: SchedulerLike | None = None,
        interval_seconds: int = 60,
        misfire_grace_time: int = 30,
    ) -> None:
        self._service = service
        self._scheduler = scheduler or _create_background_scheduler()
        self._interval_seconds = interval_seconds
        self._misfire_grace_time = misfire_grace_time
        self._started = False
        self._shutdown = False

    def start(self) -> None:
        if self._started or self._shutdown:
            return
        try:
            self._scheduler.add_job(
                self._run_once,
                trigger="interval",
                seconds=self._interval_seconds,
                id=_JOB_ID,
                max_instances=1,
                coalesce=True,
                misfire_grace_time=self._misfire_grace_time,
                replace_existing=True,
            )
            self._scheduler.start()
        except Exception:
            self._shutdown = True
            try:
                self._scheduler.shutdown(wait=True)
            except Exception as cleanup_exc:
                logger.warning(
                    "提醒调度器启动失败后的清理失败 error_type=%s",
                    type(cleanup_exc).__name__,
                )
            raise
        self._started = True

    def stop(self) -> None:
        if self._shutdown:
            return
        self._shutdown = True
        if not self._started:
            return
        self._scheduler.shutdown(wait=True)
        self._started = False

    def shutdown(self) -> None:
        self.stop()

    def _run_once(self) -> None:
        try:
            self._service.run_once(utc_now())
        except Exception as exc:
            logger.error("提醒任务执行失败 error_type=%s", type(exc).__name__)


def _create_background_scheduler() -> SchedulerLike:
    return cast(SchedulerLike, BackgroundScheduler(timezone=UTC))


def _normalize_now(now: datetime) -> datetime:
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("now 必须包含时区信息")
    return now.astimezone(UTC)


def _reminder_date(user: User, moment: datetime) -> date | None:
    try:
        zone = ZoneInfo(user.timezone)
    except Exception as exc:
        logger.warning("提醒时区无效 error_type=%s", type(exc).__name__)
        return None
    local_now = moment.astimezone(zone)
    for days_ago in (0, 1):
        candidate = local_now.date() - timedelta(days=days_ago)
        scheduled_at = datetime.combine(candidate, user.reminder_time, tzinfo=zone)
        if scheduled_at <= local_now < scheduled_at + CATCH_UP_WINDOW:
            return candidate
    return None


def _due_count(session: Session, user_id: str, moment: datetime) -> int:
    count = session.scalar(
        select(func.count())
        .select_from(Card)
        .where(
            Card.user_id == user_id,
            Card.status == CardStatus.ACTIVE,
            Card.due_at.is_not(None),
            Card.due_at <= moment,
        )
    )
    return int(count or 0)
