from __future__ import annotations

import logging
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Engine, select

from app.db.engine import create_engine_from_url
from app.db.models import Card, Reminder, Source, User
from app.db.session import Database
from app.domain.types import CardStatus, ReminderStatus, SourceStatus
from app.repositories.reminders import (
    claim_reminder,
    mark_reminder_failed,
    mark_reminder_sent,
)
from app.scheduling.reminders import (
    DAILY_REMINDER_KIND,
    REMINDER_TEXT,
    ReminderScheduler,
    ReminderService,
)

NOW = datetime(2026, 11, 3, 9, 0, tzinfo=UTC)


@pytest.fixture
def database_engine(migrated_database: tuple[str, Path]) -> Iterator[Engine]:
    database_url, _ = migrated_database
    engine = create_engine_from_url(database_url)
    yield engine
    engine.dispose()


@pytest.fixture
def database(database_engine: Engine) -> Database:
    return Database(database_engine)


@dataclass
class FakeSender:
    messages: list[tuple[str, str]] = field(default_factory=list)
    error: Exception | None = None

    def reply_text(self, message_id: str, text: str) -> None:
        pass

    def send_text(self, chat_id: str, text: str) -> None:
        if self.error is not None:
            raise self.error
        self.messages.append((chat_id, text))

    def reply_card(self, message_id: str, card: dict[str, Any]) -> None:
        pass

    def send_card(self, chat_id: str, card: dict[str, Any]) -> None:
        pass


@dataclass
class FakeScheduler:
    jobs: list[dict[str, Any]] = field(default_factory=list)
    starts: int = 0
    shutdowns: list[bool] = field(default_factory=list)
    start_error: Exception | None = None
    shutdown_error: Exception | None = None

    def add_job(self, func: Callable[[], None], **kwargs: Any) -> object:
        self.jobs.append({"func": func, **kwargs})
        return object()

    def start(self) -> None:
        if self.start_error is not None:
            raise self.start_error
        self.starts += 1

    def shutdown(self, wait: bool = True) -> None:
        self.shutdowns.append(wait)
        if self.shutdown_error is not None:
            raise self.shutdown_error


class FakeReminderService:
    def __init__(self, error: Exception | None = None) -> None:
        self.calls: list[datetime] = []
        self.error = error

    def run_once(self, now: datetime) -> object:
        self.calls.append(now)
        if self.error is not None:
            raise self.error
        return object()


def _user(
    database: Database,
    *,
    external_id: str = "ou_1",
    chat_id: str = "oc_1",
    timezone: str = "UTC",
    reminder_time: time = time(9, 0),
) -> str:
    with database.session() as session:
        user = User(
            channel="feishu",
            external_id=external_id,
            chat_id=chat_id,
            timezone=timezone,
            reminder_time=reminder_time,
        )
        session.add(user)
        session.commit()
        return user.id


def _due_card(
    database: Database,
    user_id: str,
    *,
    front: str = "问题",
    back: str = "答案",
    due_at: datetime = NOW - timedelta(minutes=1),
) -> str:
    with database.session() as session:
        source = Source(
            user_id=user_id,
            content="来源",
            status=SourceStatus.ACCEPTED,
        )
        session.add(source)
        session.flush()
        card = Card(
            user_id=user_id,
            source_id=source.id,
            front=front,
            back=back,
            status=CardStatus.ACTIVE,
            due_at=due_at,
        )
        session.add(card)
        session.commit()
        return card.id


def _reminders(database: Database) -> list[Reminder]:
    with database.session() as session:
        return list(
            session.scalars(
                select(Reminder).order_by(
                    Reminder.local_date.asc(),
                    Reminder.kind.asc(),
                )
            )
        )


def _add_reminder(
    database: Database,
    *,
    user_id: str,
    local_date: date = date(2026, 11, 3),
    kind: str = DAILY_REMINDER_KIND,
    status: ReminderStatus = ReminderStatus.DELIVERING,
    attempts: int = 1,
    updated_at: datetime = NOW,
) -> None:
    with database.session() as session:
        session.add(
            Reminder(
                user_id=user_id,
                local_date=local_date,
                kind=kind,
                status=status,
                attempts=attempts,
                updated_at=updated_at,
            )
        )
        session.commit()


def _service(database: Database, sender: FakeSender) -> ReminderService:
    return ReminderService(database=database, sender=sender)


def test_claim_creates_delivering_reminder(database: Database) -> None:
    user_id = _user(database)
    with database.session() as session:
        claimed = claim_reminder(
            session,
            user_id,
            date(2026, 11, 3),
            DAILY_REMINDER_KIND,
            NOW,
        )

    assert claimed is True
    reminder = _reminders(database)[0]
    assert reminder.status is ReminderStatus.DELIVERING
    assert reminder.attempts == 1
    assert reminder.last_error_type is None
    assert reminder.updated_at == NOW
    assert reminder.sent_at is None


def test_sent_reminder_is_never_reclaimed(database: Database) -> None:
    user_id = _user(database)
    with database.session() as session:
        assert claim_reminder(
            session, user_id, date(2026, 11, 3), DAILY_REMINDER_KIND, NOW
        )
        mark_reminder_sent(
            session,
            user_id,
            date(2026, 11, 3),
            DAILY_REMINDER_KIND,
            NOW,
        )

    with database.session() as session:
        claimed = claim_reminder(
            session,
            user_id,
            date(2026, 11, 3),
            DAILY_REMINDER_KIND,
            NOW + timedelta(minutes=10),
        )

    assert claimed is False
    reminder = _reminders(database)[0]
    assert reminder.status is ReminderStatus.SENT
    assert reminder.attempts == 1
    assert reminder.sent_at == NOW


def test_failed_reminder_retries_until_three_attempts(database: Database) -> None:
    user_id = _user(database)
    local_date = date(2026, 11, 3)

    with database.session() as session:
        assert claim_reminder(
            session, user_id, local_date, DAILY_REMINDER_KIND, NOW
        )
        mark_reminder_failed(
            session,
            user_id,
            local_date,
            DAILY_REMINDER_KIND,
            "RuntimeError",
            NOW,
        )

    with database.session() as session:
        assert claim_reminder(
            session,
            user_id,
            local_date,
            DAILY_REMINDER_KIND,
            NOW + timedelta(minutes=1),
        )
        mark_reminder_failed(
            session,
            user_id,
            local_date,
            DAILY_REMINDER_KIND,
            "RuntimeError",
            NOW + timedelta(minutes=1),
        )

    with database.session() as session:
        assert claim_reminder(
            session,
            user_id,
            local_date,
            DAILY_REMINDER_KIND,
            NOW + timedelta(minutes=2),
        )
        mark_reminder_failed(
            session,
            user_id,
            local_date,
            DAILY_REMINDER_KIND,
            "RuntimeError",
            NOW + timedelta(minutes=2),
        )

    with database.session() as session:
        claimed = claim_reminder(
            session,
            user_id,
            local_date,
            DAILY_REMINDER_KIND,
            NOW + timedelta(minutes=3),
        )

    assert claimed is False
    reminder = _reminders(database)[0]
    assert reminder.status is ReminderStatus.FAILED
    assert reminder.attempts == 3
    assert reminder.last_error_type == "RuntimeError"


def test_fresh_delivering_reminder_is_not_reclaimed(database: Database) -> None:
    user_id = _user(database)
    _add_reminder(database, user_id=user_id, updated_at=NOW)

    with database.session() as session:
        claimed = claim_reminder(
            session,
            user_id,
            date(2026, 11, 3),
            DAILY_REMINDER_KIND,
            NOW + timedelta(minutes=4),
        )

    assert claimed is False
    reminder = _reminders(database)[0]
    assert reminder.status is ReminderStatus.DELIVERING
    assert reminder.attempts == 1
    assert reminder.updated_at == NOW


def test_stale_delivering_reminder_is_reclaimed(database: Database) -> None:
    user_id = _user(database)
    _add_reminder(database, user_id=user_id, updated_at=NOW)
    later = NOW + timedelta(minutes=5, seconds=1)

    with database.session() as session:
        claimed = claim_reminder(
            session,
            user_id,
            date(2026, 11, 3),
            DAILY_REMINDER_KIND,
            later,
        )

    assert claimed is True
    reminder = _reminders(database)[0]
    assert reminder.status is ReminderStatus.DELIVERING
    assert reminder.attempts == 2
    assert reminder.updated_at == later
    assert reminder.last_error_type is None


def test_mark_sent_and_failed_update_delivery_fields(database: Database) -> None:
    first_user = _user(database, external_id="ou_first", chat_id="oc_first")
    second_user = _user(database, external_id="ou_second", chat_id="oc_second")
    with database.session() as session:
        assert claim_reminder(
            session, first_user, date(2026, 11, 3), DAILY_REMINDER_KIND, NOW
        )
        mark_reminder_sent(
            session,
            first_user,
            date(2026, 11, 3),
            DAILY_REMINDER_KIND,
            NOW + timedelta(seconds=3),
        )
        assert claim_reminder(
            session, second_user, date(2026, 11, 3), DAILY_REMINDER_KIND, NOW
        )
        mark_reminder_failed(
            session,
            second_user,
            date(2026, 11, 3),
            DAILY_REMINDER_KIND,
            "X" * 100,
            NOW + timedelta(seconds=4),
        )

    with database.session() as session:
        first = session.scalar(
            select(Reminder).where(Reminder.user_id == first_user)
        )
        second = session.scalar(
            select(Reminder).where(Reminder.user_id == second_user)
        )

    assert first is not None
    assert second is not None
    assert first.status is ReminderStatus.SENT
    assert first.sent_at == NOW + timedelta(seconds=3)
    assert first.updated_at == NOW + timedelta(seconds=3)
    assert second.status is ReminderStatus.FAILED
    assert second.updated_at == NOW + timedelta(seconds=4)
    assert second.last_error_type == "X" * 64


def test_claim_rejects_naive_now(database: Database) -> None:
    user_id = _user(database)

    with database.session() as session, pytest.raises(ValueError):
        claim_reminder(
            session,
            user_id,
            date(2026, 11, 3),
            DAILY_REMINDER_KIND,
            datetime(2026, 11, 3, 9, 0),
        )

    assert _reminders(database) == []


def test_run_once_sends_at_exact_reminder_time(database: Database) -> None:
    user_id = _user(database)
    _due_card(database, user_id, front="第一张")
    _due_card(database, user_id, front="第二张")
    sender = FakeSender()
    service = _service(database, sender)

    result = service.run_once(NOW)

    assert result.sent == 1
    assert result.failed == 0
    assert result.skipped == 0
    assert sender.messages == [
        ("oc_1", REMINDER_TEXT.format(count=2)),
    ]
    reminder = _reminders(database)[0]
    assert reminder.local_date == date(2026, 11, 3)
    assert reminder.status is ReminderStatus.SENT
    assert reminder.attempts == 1
    assert reminder.sent_at == NOW


def test_run_once_sends_during_catch_up_window(database: Database) -> None:
    user_id = _user(database)
    _due_card(database, user_id)
    sender = FakeSender()

    result = _service(database, sender).run_once(NOW + timedelta(hours=1, minutes=59))

    assert result.sent == 1
    assert len(sender.messages) == 1


@pytest.mark.parametrize(
    "moment",
    [
        datetime(2026, 11, 3, 8, 59, tzinfo=UTC),
        datetime(2026, 11, 3, 11, 0, tzinfo=UTC),
    ],
)
def test_run_once_skips_outside_catch_up_window(
    database: Database,
    moment: datetime,
) -> None:
    user_id = _user(database)
    _due_card(database, user_id)
    sender = FakeSender()

    result = _service(database, sender).run_once(moment)

    assert result.sent == 0
    assert result.skipped == 1
    assert sender.messages == []
    assert _reminders(database) == []


def test_run_once_skips_when_no_cards_are_due(database: Database) -> None:
    _user(database)
    sender = FakeSender()

    result = _service(database, sender).run_once(NOW)

    assert result.sent == 0
    assert result.failed == 0
    assert result.skipped == 1
    assert sender.messages == []
    assert _reminders(database) == []


def test_run_once_is_idempotent_within_window(database: Database) -> None:
    user_id = _user(database)
    _due_card(database, user_id)
    sender = FakeSender()
    service = _service(database, sender)

    first = service.run_once(NOW)
    second = service.run_once(NOW + timedelta(minutes=1))

    assert first.sent == 1
    assert second.sent == 0
    assert second.skipped == 1
    assert len(sender.messages) == 1
    reminder = _reminders(database)[0]
    assert reminder.status is ReminderStatus.SENT
    assert reminder.attempts == 1


def test_run_once_retries_failed_reminder(database: Database) -> None:
    user_id = _user(database)
    _due_card(database, user_id)
    sender = FakeSender(error=RuntimeError("RAW-SENDER-DETAIL"))
    service = _service(database, sender)

    failed = service.run_once(NOW)

    assert failed.failed == 1
    assert failed.sent == 0
    reminder = _reminders(database)[0]
    assert reminder.status is ReminderStatus.FAILED
    assert reminder.attempts == 1
    assert reminder.last_error_type == "RuntimeError"
    assert reminder.sent_at is None

    sender.error = None
    retried_at = NOW + timedelta(minutes=1)
    retried = service.run_once(retried_at)

    assert retried.sent == 1
    assert retried.failed == 0
    assert sender.messages == [("oc_1", REMINDER_TEXT.format(count=1))]
    reminder = _reminders(database)[0]
    assert reminder.status is ReminderStatus.SENT
    assert reminder.attempts == 2
    assert reminder.sent_at == retried_at
    assert reminder.last_error_type is None


def test_run_once_stops_after_three_failed_attempts(database: Database) -> None:
    user_id = _user(database)
    _due_card(database, user_id)
    sender = FakeSender(error=RuntimeError("send failed"))
    service = _service(database, sender)

    results = [
        service.run_once(NOW + timedelta(minutes=offset)) for offset in range(3)
    ]
    final = service.run_once(NOW + timedelta(minutes=3))

    assert [result.failed for result in results] == [1, 1, 1]
    assert final.skipped == 1
    assert sender.messages == []
    reminder = _reminders(database)[0]
    assert reminder.status is ReminderStatus.FAILED
    assert reminder.attempts == 3


def test_run_once_reclaims_stale_delivering_reminder(database: Database) -> None:
    user_id = _user(database)
    _due_card(database, user_id)
    _add_reminder(
        database,
        user_id=user_id,
        updated_at=NOW - timedelta(minutes=6),
    )
    sender = FakeSender()

    result = _service(database, sender).run_once(NOW)

    assert result.sent == 1
    assert len(sender.messages) == 1
    reminder = _reminders(database)[0]
    assert reminder.status is ReminderStatus.SENT
    assert reminder.attempts == 2


def test_run_once_skips_fresh_delivering_reminder(database: Database) -> None:
    user_id = _user(database)
    _due_card(database, user_id)
    _add_reminder(
        database,
        user_id=user_id,
        updated_at=NOW - timedelta(minutes=1),
    )
    sender = FakeSender()

    result = _service(database, sender).run_once(NOW)

    assert result.sent == 0
    assert result.skipped == 1
    assert sender.messages == []
    reminder = _reminders(database)[0]
    assert reminder.status is ReminderStatus.DELIVERING
    assert reminder.attempts == 1


def test_run_once_skips_users_with_invalid_timezone(
    database: Database,
    caplog: pytest.LogCaptureFixture,
) -> None:
    user_id = _user(
        database,
        external_id="ou_bad_zone",
        chat_id="oc_bad_zone",
        timezone="Bad/Zone",
    )
    _due_card(database, user_id)
    sender = FakeSender()

    with caplog.at_level(logging.WARNING, logger="app.scheduling.reminders"):
        result = _service(database, sender).run_once(NOW)

    assert result.sent == 0
    assert result.skipped == 1
    assert sender.messages == []
    assert _reminders(database) == []
    assert "ZoneInfoNotFoundError" in caplog.text
    assert "ou_bad_zone" not in caplog.text
    assert "oc_bad_zone" not in caplog.text


def test_run_once_sends_only_to_users_with_due_cards(database: Database) -> None:
    due_user = _user(database, external_id="ou_due", chat_id="oc_due")
    idle_user = _user(database, external_id="ou_idle", chat_id="oc_idle")
    _due_card(database, due_user)
    sender = FakeSender()

    result = _service(database, sender).run_once(NOW)

    assert result.sent == 1
    assert result.skipped == 1
    assert sender.messages == [("oc_due", REMINDER_TEXT.format(count=1))]
    reminders = _reminders(database)
    assert len(reminders) == 1
    assert reminders[0].user_id == due_user
    assert reminders[0].user_id != idle_user


def test_run_once_uses_previous_local_date_across_midnight(database: Database) -> None:
    user_id = _user(database, reminder_time=time(23, 30))
    _due_card(database, user_id)
    sender = FakeSender()

    result = _service(database, sender).run_once(
        datetime(2026, 11, 4, 0, 30, tzinfo=UTC)
    )

    assert result.sent == 1
    reminder = _reminders(database)[0]
    assert reminder.local_date == date(2026, 11, 3)


def test_run_once_uses_user_local_time(database: Database) -> None:
    user_id = _user(database, timezone="Asia/Shanghai", reminder_time=time(17, 0))
    _due_card(database, user_id)
    sender = FakeSender()

    result = _service(database, sender).run_once(
        datetime(2026, 11, 3, 17, 0, tzinfo=timezone(timedelta(hours=8)))
    )

    assert result.sent == 1
    assert _reminders(database)[0].local_date == date(2026, 11, 3)


def test_run_once_rejects_naive_now(database: Database) -> None:
    sender = FakeSender()

    with pytest.raises(ValueError):
        _service(database, sender).run_once(datetime(2026, 11, 3, 9, 0))


def test_run_once_message_has_no_card_content(
    database: Database,
    caplog: pytest.LogCaptureFixture,
) -> None:
    user_id = _user(database)
    _due_card(database, user_id, front="SECRET-CARD-FRONT", back="SECRET-ANSWER")
    sender = FakeSender()

    with caplog.at_level(logging.INFO, logger="app.scheduling.reminders"):
        _service(database, sender).run_once(NOW)

    assert sender.messages == [("oc_1", REMINDER_TEXT.format(count=1))]
    assert "SECRET-CARD-FRONT" not in caplog.text
    assert "SECRET-ANSWER" not in caplog.text


def test_run_once_logs_send_failure_type_without_detail(
    database: Database,
    caplog: pytest.LogCaptureFixture,
) -> None:
    user_id = _user(database)
    _due_card(database, user_id)
    sender = FakeSender(error=RuntimeError("RAW-SENDER-DETAIL"))

    with caplog.at_level(logging.WARNING, logger="app.scheduling.reminders"):
        result = _service(database, sender).run_once(NOW)

    assert result.failed == 1
    assert "RuntimeError" in caplog.text
    assert "RAW-SENDER-DETAIL" not in caplog.text


def test_scheduler_start_adds_single_interval_job() -> None:
    fake_scheduler = FakeScheduler()
    fake_service = FakeReminderService()
    scheduler = ReminderScheduler(fake_service, scheduler=fake_scheduler)

    scheduler.start()

    assert fake_scheduler.starts == 1
    assert len(fake_scheduler.jobs) == 1
    job = fake_scheduler.jobs[0]
    assert job["trigger"] == "interval"
    assert job["seconds"] == 60
    assert job["id"] == "daily-reminders"
    assert job["max_instances"] == 1
    assert job["coalesce"] is True
    assert job["misfire_grace_time"] == 30
    assert job["replace_existing"] is True


def test_scheduler_start_is_idempotent() -> None:
    fake_scheduler = FakeScheduler()
    scheduler = ReminderScheduler(
        FakeReminderService(), scheduler=fake_scheduler
    )

    scheduler.start()
    scheduler.start()

    assert fake_scheduler.starts == 1
    assert len(fake_scheduler.jobs) == 1


def test_scheduler_stop_before_start_is_noop() -> None:
    fake_scheduler = FakeScheduler()
    scheduler = ReminderScheduler(
        FakeReminderService(), scheduler=fake_scheduler
    )

    scheduler.stop()

    assert fake_scheduler.shutdowns == []
    scheduler.start()
    assert fake_scheduler.starts == 0


def test_scheduler_stop_shuts_down_once() -> None:
    fake_scheduler = FakeScheduler()
    scheduler = ReminderScheduler(
        FakeReminderService(), scheduler=fake_scheduler
    )

    scheduler.start()
    scheduler.stop()
    scheduler.stop()
    scheduler.shutdown()

    assert fake_scheduler.shutdowns == [True]


def test_scheduler_start_failure_shuts_down_with_wait() -> None:
    fake_scheduler = FakeScheduler(start_error=RuntimeError("RAW-START-DETAIL"))
    scheduler = ReminderScheduler(FakeReminderService(), scheduler=fake_scheduler)

    with pytest.raises(RuntimeError, match="RAW-START-DETAIL"):
        scheduler.start()

    assert fake_scheduler.starts == 0
    assert fake_scheduler.shutdowns == [True]

    scheduler.start()
    scheduler.stop()

    assert fake_scheduler.starts == 0
    assert fake_scheduler.shutdowns == [True]


def test_scheduler_start_failure_logs_cleanup_error_type_only(
    caplog: pytest.LogCaptureFixture,
) -> None:
    fake_scheduler = FakeScheduler(
        start_error=RuntimeError("RAW-START-DETAIL"),
        shutdown_error=RuntimeError("RAW-CLEANUP-DETAIL"),
    )
    scheduler = ReminderScheduler(FakeReminderService(), scheduler=fake_scheduler)

    with (
        caplog.at_level(logging.WARNING, logger="app.scheduling.reminders"),
        pytest.raises(RuntimeError, match="RAW-START-DETAIL"),
    ):
        scheduler.start()

    assert fake_scheduler.shutdowns == [True]
    assert "RuntimeError" in caplog.text
    assert "RAW-START-DETAIL" not in caplog.text
    assert "RAW-CLEANUP-DETAIL" not in caplog.text


def test_scheduler_runs_service_with_utc_time() -> None:
    fake_scheduler = FakeScheduler()
    fake_service = FakeReminderService()
    scheduler = ReminderScheduler(fake_service, scheduler=fake_scheduler)
    scheduler.start()

    fake_scheduler.jobs[0]["func"]()

    assert len(fake_service.calls) == 1
    called_at = fake_service.calls[0]
    assert called_at.tzinfo is not None
    assert called_at.utcoffset() == timedelta(0)


def test_scheduler_contains_service_exception(
    caplog: pytest.LogCaptureFixture,
) -> None:
    fake_scheduler = FakeScheduler()
    fake_service = FakeReminderService(error=RuntimeError("RAW-SERVICE-DETAIL"))
    scheduler = ReminderScheduler(fake_service, scheduler=fake_scheduler)
    scheduler.start()

    with caplog.at_level(logging.ERROR, logger="app.scheduling.reminders"):
        fake_scheduler.jobs[0]["func"]()

    assert "RuntimeError" in caplog.text
    assert "RAW-SERVICE-DETAIL" not in caplog.text
