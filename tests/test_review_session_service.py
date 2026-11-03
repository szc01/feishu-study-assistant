from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import Engine, func, select
from sqlalchemy.orm import Session

from app.db.engine import create_engine_from_url
from app.db.models import Card, ReviewLog, ReviewSession, Source, User
from app.db.session import Database
from app.domain.types import (
    CardStatus,
    ReviewRating,
    ReviewSessionStatus,
    ReviewStep,
    SourceStatus,
)
from app.scheduling.errors import FsrsSchedulingError
from app.services.review_service import ReviewService
from app.services.review_session_service import (
    ReviewPrompt,
    ReviewPromptKind,
    ReviewSessionService,
    ReviewSummary,
)

NOW = datetime(2026, 11, 3, 12, 0, tzinfo=UTC)
DUE_AT = NOW - timedelta(hours=1)


@pytest.fixture
def database_engine(migrated_database: tuple[str, Path]) -> Iterator[Engine]:
    database_url, _ = migrated_database
    engine = create_engine_from_url(database_url)
    yield engine
    engine.dispose()


@pytest.fixture
def database(database_engine: Engine) -> Database:
    return Database(database_engine)


@pytest.fixture
def review_service() -> ReviewService:
    return ReviewService()


@pytest.fixture
def service(
    database: Database,
    review_service: ReviewService,
) -> ReviewSessionService:
    return ReviewSessionService(
        database=database,
        review_service=review_service,
        now=lambda: NOW,
    )


def _user(database: Database, external_id: str = "ou_1", chat_id: str = "oc_1") -> str:
    with database.session() as session:
        user = User(channel="feishu", external_id=external_id, chat_id=chat_id)
        session.add(user)
        session.commit()
        return user.id


def _active_card(
    database: Database,
    *,
    user_id: str,
    front: str = "问题",
    back: str = "答案",
    activated_at: datetime = DUE_AT,
) -> str:
    with database.session() as session:
        source = Source(
            user_id=user_id,
            content=f"来源 {front}",
            status=SourceStatus.ACCEPTED,
        )
        session.add(source)
        session.flush()
        card = Card(
            user_id=user_id,
            source_id=source.id,
            front=front,
            back=back,
        )
        session.add(card)
        session.flush()
        card_id = card.id
        ReviewService().activate_card(
            session,
            card_id=card_id,
            user_id=user_id,
            now=activated_at,
        )
        return card_id


def _set_card_status(database: Database, card_id: str, status: CardStatus) -> None:
    with database.session() as session:
        card = session.get(Card, card_id)
        assert card is not None
        card.status = status
        session.commit()


def _sessions(database: Database, user_id: str | None = None) -> list[ReviewSession]:
    with database.session() as session:
        statement = select(ReviewSession).order_by(ReviewSession.created_at.asc())
        if user_id is not None:
            statement = statement.where(ReviewSession.user_id == user_id)
        return list(session.scalars(statement))


def _logs(database: Database, user_id: str | None = None) -> list[ReviewLog]:
    with database.session() as session:
        statement = select(ReviewLog)
        if user_id is not None:
            statement = statement.where(ReviewLog.user_id == user_id)
        return list(session.scalars(statement))


def _active_session(database: Database, user_id: str) -> ReviewSession | None:
    with database.session() as session:
        return session.scalar(
            select(ReviewSession).where(
                ReviewSession.user_id == user_id,
                ReviewSession.status == ReviewSessionStatus.ACTIVE,
            )
        )


def _other_session(
    database: Database,
    user_id: str,
    *,
    status: ReviewSessionStatus = ReviewSessionStatus.COMPLETED,
    created_at: datetime = NOW,
) -> str:
    with database.session() as session:
        review_session = ReviewSession(
            user_id=user_id,
            step=ReviewStep.AWAITING_REVIEW,
            version=1,
            status=status,
            created_at=created_at,
            updated_at=created_at,
        )
        session.add(review_session)
        session.commit()
        return review_session.id


def _insert_log(
    database: Database,
    *,
    user_id: str,
    card_id: str,
    session_id: str | None,
    reviewed_at: datetime = NOW,
) -> None:
    with database.session() as session:
        session.add(
            ReviewLog(
                card_id=card_id,
                user_id=user_id,
                session_id=session_id,
                rating=int(ReviewRating.GOOD),
                reviewed_at=reviewed_at,
                due_before=reviewed_at,
                due_after=reviewed_at,
            )
        )
        session.commit()


def _started(service: ReviewSessionService, user_id: str) -> ReviewPrompt:
    prompt = service.start(user_id)
    assert prompt.kind is ReviewPromptKind.QUESTION
    return prompt


def test_start_without_due_cards_returns_no_due(service: ReviewSessionService) -> None:
    database = service._database
    user_id = _user(database)

    prompt = service.start(user_id)

    assert prompt.kind is ReviewPromptKind.NO_DUE
    assert _sessions(database) == []


def test_start_creates_active_session_and_returns_question(
    service: ReviewSessionService,
) -> None:
    database = service._database
    user_id = _user(database)
    card_id = _active_card(database, user_id=user_id, front="光合作用是什么？")

    prompt = service.start(user_id)

    assert prompt.kind is ReviewPromptKind.QUESTION
    assert prompt.card_id == card_id
    assert prompt.front == "光合作用是什么？"
    assert prompt.back is None
    assert prompt.reviewed_count == 0
    assert prompt.remaining_due_count == 1
    sessions = _sessions(database)
    assert len(sessions) == 1
    session = sessions[0]
    assert session.user_id == user_id
    assert session.current_card_id == card_id
    assert session.step is ReviewStep.AWAITING_REVIEW
    assert session.status is ReviewSessionStatus.ACTIVE
    assert session.version == 1


def test_start_resumes_awaiting_review_session(
    service: ReviewSessionService,
) -> None:
    database = service._database
    user_id = _user(database)
    _active_card(database, user_id=user_id)

    first = _started(service, user_id)
    second = service.start(user_id)

    assert second.kind is ReviewPromptKind.QUESTION
    assert second.card_id == first.card_id
    sessions = _sessions(database)
    assert len(sessions) == 1
    assert sessions[0].version == 1


def test_start_resumes_answer_stage_session(
    service: ReviewSessionService,
) -> None:
    database = service._database
    user_id = _user(database)
    _active_card(database, user_id=user_id, front="问题", back="答案")
    _started(service, user_id)
    revealed = service.reveal(user_id)
    assert revealed.kind is ReviewPromptKind.ANSWER

    prompt = service.start(user_id)

    assert prompt.kind is ReviewPromptKind.ANSWER
    assert prompt.front == "问题"
    assert prompt.back == "答案"
    assert len(_sessions(database)) == 1
    assert _sessions(database)[0].version == 2


def test_reveal_without_session_returns_no_session(
    service: ReviewSessionService,
) -> None:
    database = service._database
    user_id = _user(database)

    prompt = service.reveal(user_id)

    assert prompt.kind is ReviewPromptKind.NO_SESSION


def test_reveal_returns_answer_and_increments_version(
    service: ReviewSessionService,
) -> None:
    database = service._database
    user_id = _user(database)
    card_id = _active_card(database, user_id=user_id, front="问题", back="答案")
    _started(service, user_id)

    prompt = service.reveal(user_id)

    assert prompt.kind is ReviewPromptKind.ANSWER
    assert prompt.card_id == card_id
    assert prompt.front == "问题"
    assert prompt.back == "答案"
    assert prompt.reviewed_count == 0
    assert prompt.remaining_due_count == 1
    session = _sessions(database)[0]
    assert session.step is ReviewStep.AWAITING_RATING
    assert session.version == 2


def test_reveal_twice_returns_wrong_step(service: ReviewSessionService) -> None:
    database = service._database
    user_id = _user(database)
    _active_card(database, user_id=user_id)
    _started(service, user_id)
    service.reveal(user_id)

    prompt = service.reveal(user_id)

    assert prompt.kind is ReviewPromptKind.WRONG_STEP
    session = _sessions(database)[0]
    assert session.step is ReviewStep.AWAITING_RATING
    assert session.version == 2


def test_rate_before_reveal_returns_wrong_step_without_log(
    service: ReviewSessionService,
) -> None:
    database = service._database
    user_id = _user(database)
    _active_card(database, user_id=user_id)
    _started(service, user_id)

    prompt = service.rate(user_id, 3)

    assert isinstance(prompt, ReviewPrompt)
    assert prompt.kind is ReviewPromptKind.WRONG_STEP
    assert _logs(database) == []
    session = _sessions(database)[0]
    assert session.step is ReviewStep.AWAITING_REVIEW
    assert session.version == 1


def test_rate_without_session_returns_no_session(service: ReviewSessionService) -> None:
    database = service._database
    user_id = _user(database)
    _active_card(database, user_id=user_id)

    prompt = service.rate(user_id, 3)

    assert isinstance(prompt, ReviewPrompt)
    assert prompt.kind is ReviewPromptKind.NO_SESSION
    assert _logs(database) == []


def test_rate_advances_to_next_due_card(service: ReviewSessionService) -> None:
    database = service._database
    user_id = _user(database)
    first_id = _active_card(
        database,
        user_id=user_id,
        front="第一张",
        activated_at=NOW - timedelta(hours=2),
    )
    second_id = _active_card(
        database,
        user_id=user_id,
        front="第二张",
        activated_at=NOW - timedelta(hours=1),
    )
    started = _started(service, user_id)
    assert started.card_id == first_id
    service.reveal(user_id)

    prompt = service.rate(user_id, ReviewRating.GOOD)

    assert isinstance(prompt, ReviewPrompt)
    assert prompt.kind is ReviewPromptKind.QUESTION
    assert prompt.card_id == second_id
    assert prompt.front == "第二张"
    assert prompt.back is None
    assert prompt.reviewed_count == 1
    assert prompt.remaining_due_count == 1
    session = _active_session(database, user_id)
    assert session is not None
    assert session.current_card_id == second_id
    assert session.step is ReviewStep.AWAITING_REVIEW
    assert session.version == 3
    logs = _logs(database)
    assert len(logs) == 1
    assert logs[0].card_id == first_id
    assert logs[0].rating == int(ReviewRating.GOOD)


def test_rate_last_card_completes_session(service: ReviewSessionService) -> None:
    database = service._database
    user_id = _user(database)
    card_id = _active_card(database, user_id=user_id)
    _started(service, user_id)
    service.reveal(user_id)

    result = service.rate(user_id, 3)

    assert isinstance(result, ReviewSummary)
    assert result.reviewed_count == 1
    assert result.remaining_due_count == 0
    assert result.session_stopped is False
    session = _sessions(database)[0]
    assert session.status is ReviewSessionStatus.COMPLETED
    assert session.current_card_id is None
    assert session.version == 3
    logs = _logs(database)
    assert len(logs) == 1
    assert logs[0].card_id == card_id


@pytest.mark.parametrize("rating", [1, 2, 3, 4])
def test_rate_accepts_all_four_ratings(
    service: ReviewSessionService,
    rating: int,
) -> None:
    database = service._database
    user_id = _user(database)
    _active_card(database, user_id=user_id)
    _started(service, user_id)
    service.reveal(user_id)

    result = service.rate(user_id, rating)

    assert isinstance(result, ReviewSummary)
    assert result.reviewed_count == 1
    logs = _logs(database)
    assert [log.rating for log in logs] == [rating]


@pytest.mark.parametrize("rating", [0, 5, True, "3", None, 3.0])
def test_rate_rejects_invalid_rating_without_state_change(
    service: ReviewSessionService,
    rating: object,
) -> None:
    database = service._database
    user_id = _user(database)
    _active_card(database, user_id=user_id)
    _started(service, user_id)
    service.reveal(user_id)

    with pytest.raises(FsrsSchedulingError):
        service.rate(user_id, rating)

    assert _logs(database) == []
    session = _sessions(database)[0]
    assert session.step is ReviewStep.AWAITING_RATING
    assert session.version == 2


def test_repeated_rate_after_completion_adds_no_log(
    service: ReviewSessionService,
) -> None:
    database = service._database
    user_id = _user(database)
    _active_card(database, user_id=user_id)
    _started(service, user_id)
    service.reveal(user_id)
    first = service.rate(user_id, 3)
    assert isinstance(first, ReviewSummary)

    second = service.rate(user_id, 3)

    assert isinstance(second, ReviewPrompt)
    assert second.kind is ReviewPromptKind.NO_SESSION
    assert len(_logs(database)) == 1
    assert _sessions(database)[0].status is ReviewSessionStatus.COMPLETED


def test_rate_commit_failure_rolls_back_card_log_and_session(
    service: ReviewSessionService,
    database_engine: Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    database = service._database
    user_id = _user(database)
    card_id = _active_card(database, user_id=user_id)
    _started(service, user_id)
    service.reveal(user_id)
    with database.session() as session:
        stored_card = session.get(Card, card_id)
        assert stored_card is not None
        stored_fsrs = dict(stored_card.fsrs or {})
        stored_due = stored_card.due_at
    session_id = _sessions(database)[0].id

    def failing_commit(session: Session) -> None:
        raise RuntimeError("forced rate commit failure")

    monkeypatch.setattr(Session, "commit", failing_commit)

    with pytest.raises(RuntimeError, match="forced rate commit failure"):
        service.rate(user_id, 3)

    with Session(database_engine) as fresh_session:
        card = fresh_session.get(Card, card_id)
        assert card is not None
        assert card.fsrs == stored_fsrs
        assert card.due_at == stored_due
        stored_session = fresh_session.get(ReviewSession, session_id)
        assert stored_session is not None
        assert stored_session.status is ReviewSessionStatus.ACTIVE
        assert stored_session.step is ReviewStep.AWAITING_RATING
        assert stored_session.current_card_id == card_id
        assert stored_session.version == 2
        assert fresh_session.scalar(select(func.count()).select_from(ReviewLog)) == 0


def test_stop_abandons_active_session(service: ReviewSessionService) -> None:
    database = service._database
    user_id = _user(database)
    _active_card(database, user_id=user_id)
    _started(service, user_id)
    service.reveal(user_id)

    summary = service.stop(user_id)

    assert summary.session_stopped is True
    assert summary.reviewed_count == 0
    assert summary.remaining_due_count == 1
    session = _sessions(database)[0]
    assert session.status is ReviewSessionStatus.ABANDONED
    assert session.current_card_id is None
    assert session.version == 3


def test_stop_without_active_session_reports_counts(
    service: ReviewSessionService,
) -> None:
    database = service._database
    user_id = _user(database)
    _active_card(database, user_id=user_id)

    summary = service.stop(user_id)

    assert summary.session_stopped is False
    assert summary.reviewed_count == 0
    assert summary.remaining_due_count == 1


def test_stop_is_idempotent(service: ReviewSessionService) -> None:
    database = service._database
    user_id = _user(database)
    _active_card(database, user_id=user_id)
    _started(service, user_id)
    first = service.stop(user_id)

    second = service.stop(user_id)

    assert first.session_stopped is True
    assert second.session_stopped is False
    assert len(_sessions(database)) == 1
    assert _sessions(database)[0].status is ReviewSessionStatus.ABANDONED


def test_stop_counts_reviews_in_current_session(
    service: ReviewSessionService,
) -> None:
    database = service._database
    user_id = _user(database)
    _active_card(database, user_id=user_id, activated_at=NOW - timedelta(hours=2))
    _active_card(database, user_id=user_id, activated_at=NOW - timedelta(hours=1))
    _started(service, user_id)
    service.reveal(user_id)
    service.rate(user_id, 3)

    summary = service.stop(user_id)

    assert summary.session_stopped is True
    assert summary.reviewed_count == 1
    assert summary.remaining_due_count == 1


def test_start_abandons_invalid_session_and_picks_next_card(
    service: ReviewSessionService,
) -> None:
    database = service._database
    user_id = _user(database)
    first_id = _active_card(
        database,
        user_id=user_id,
        front="第一张",
        activated_at=NOW - timedelta(hours=2),
    )
    second_id = _active_card(
        database,
        user_id=user_id,
        front="第二张",
        activated_at=NOW - timedelta(hours=1),
    )
    started = _started(service, user_id)
    assert started.card_id == first_id
    _set_card_status(database, first_id, CardStatus.DELETED)

    prompt = service.start(user_id)

    assert prompt.kind is ReviewPromptKind.QUESTION
    assert prompt.card_id == second_id
    sessions = _sessions(database)
    assert len(sessions) == 2
    statuses = {session.status for session in sessions}
    assert statuses == {ReviewSessionStatus.ABANDONED, ReviewSessionStatus.ACTIVE}
    abandoned = next(
        session
        for session in sessions
        if session.status is ReviewSessionStatus.ABANDONED
    )
    assert abandoned.current_card_id is None
    assert abandoned.version == 2
    active = _active_session(database, user_id)
    assert active is not None
    assert active.current_card_id == second_id


def test_start_reports_no_due_when_invalid_session_has_no_replacement(
    service: ReviewSessionService,
) -> None:
    database = service._database
    user_id = _user(database)
    card_id = _active_card(database, user_id=user_id)
    _started(service, user_id)
    _set_card_status(database, card_id, CardStatus.DELETED)

    prompt = service.start(user_id)

    assert prompt.kind is ReviewPromptKind.NO_DUE
    session = _sessions(database)[0]
    assert session.status is ReviewSessionStatus.ABANDONED
    assert session.current_card_id is None
    assert session.version == 2


def test_reveal_abandons_session_when_card_is_not_active(
    service: ReviewSessionService,
) -> None:
    database = service._database
    user_id = _user(database)
    card_id = _active_card(database, user_id=user_id)
    _started(service, user_id)
    _set_card_status(database, card_id, CardStatus.SUSPENDED)

    prompt = service.reveal(user_id)

    assert prompt.kind is ReviewPromptKind.NO_REVIEWABLE_CARD
    session = _sessions(database)[0]
    assert session.status is ReviewSessionStatus.ABANDONED
    assert session.version == 2


def test_rate_abandons_session_when_card_is_not_active(
    service: ReviewSessionService,
) -> None:
    database = service._database
    user_id = _user(database)
    card_id = _active_card(database, user_id=user_id)
    _started(service, user_id)
    service.reveal(user_id)
    _set_card_status(database, card_id, CardStatus.DELETED)

    prompt = service.rate(user_id, 3)

    assert isinstance(prompt, ReviewPrompt)
    assert prompt.kind is ReviewPromptKind.NO_REVIEWABLE_CARD
    assert _logs(database) == []
    session = _sessions(database)[0]
    assert session.status is ReviewSessionStatus.ABANDONED
    assert session.current_card_id is None
    assert session.version == 3


def test_reviewed_count_excludes_direct_logs_without_session_id(
    service: ReviewSessionService,
    database: Database,
) -> None:
    user_id = _user(database)
    prior_card_id = _active_card(
        database,
        user_id=user_id,
        front="旧卡片",
        activated_at=NOW - timedelta(hours=3),
    )
    _active_card(
        database,
        user_id=user_id,
        front="当前卡片",
        activated_at=NOW - timedelta(hours=1),
    )
    with database.session() as session:
        ReviewService().review_card(
            session,
            card_id=prior_card_id,
            user_id=user_id,
            rating=ReviewRating.GOOD,
            reviewed_at=NOW - timedelta(minutes=5),
        )

    prompt = _started(service, user_id)

    assert prompt.reviewed_count == 0
    assert prompt.remaining_due_count == 1


def test_reviewed_count_ignores_logs_from_other_sessions(
    service: ReviewSessionService,
    database: Database,
) -> None:
    user_id = _user(database)
    _active_card(
        database,
        user_id=user_id,
        front="旧会话卡片",
        activated_at=NOW - timedelta(hours=2),
    )
    _started(service, user_id)
    service.reveal(user_id)
    summary = service.rate(user_id, int(ReviewRating.GOOD))
    assert isinstance(summary, ReviewSummary)
    assert summary.reviewed_count == 1

    second_card_id = _active_card(
        database,
        user_id=user_id,
        front="新会话卡片",
        activated_at=NOW - timedelta(hours=1),
    )
    prompt = _started(service, user_id)

    assert prompt.card_id == second_card_id
    assert prompt.reviewed_count == 0
    stopped = service.stop(user_id)
    assert stopped.reviewed_count == 0


def test_reviewed_count_tracks_current_session_ratings(
    service: ReviewSessionService,
    database: Database,
) -> None:
    user_id = _user(database)
    for index in range(3):
        _active_card(
            database,
            user_id=user_id,
            front=f"卡片 {index}",
            activated_at=NOW - timedelta(hours=1),
        )

    first = _started(service, user_id)
    assert first.reviewed_count == 0

    service.reveal(user_id)
    second = service.rate(user_id, int(ReviewRating.GOOD))
    assert isinstance(second, ReviewPrompt)
    assert second.reviewed_count == 1

    service.reveal(user_id)
    third = service.rate(user_id, int(ReviewRating.GOOD))
    assert isinstance(third, ReviewPrompt)
    assert third.reviewed_count == 2

    service.reveal(user_id)
    summary = service.rate(user_id, int(ReviewRating.GOOD))
    assert isinstance(summary, ReviewSummary)
    assert summary.reviewed_count == 3


def test_reviewed_count_ignores_same_time_logs_from_other_session(
    service: ReviewSessionService,
    database: Database,
) -> None:
    user_id = _user(database)
    other_card_id = _active_card(
        database,
        user_id=user_id,
        front="其他会话卡片",
        activated_at=NOW - timedelta(hours=2),
    )
    other_session_id = _other_session(database, user_id, created_at=NOW)
    _insert_log(
        database,
        user_id=user_id,
        card_id=other_card_id,
        session_id=other_session_id,
        reviewed_at=NOW,
    )

    prompt = _started(service, user_id)

    assert prompt.reviewed_count == 0


def test_stop_excludes_direct_logs_without_session(
    service: ReviewSessionService,
    database: Database,
) -> None:
    user_id = _user(database)
    direct_card_id = _active_card(
        database,
        user_id=user_id,
        front="直接复习卡片",
        activated_at=NOW - timedelta(hours=2),
    )
    with database.session() as session:
        ReviewService().review_card(
            session,
            card_id=direct_card_id,
            user_id=user_id,
            rating=ReviewRating.GOOD,
            reviewed_at=NOW - timedelta(minutes=10),
        )
    _active_card(
        database,
        user_id=user_id,
        front="会话卡片",
        activated_at=NOW - timedelta(hours=1),
    )
    _started(service, user_id)

    summary = service.stop(user_id)

    assert summary.reviewed_count == 0
    assert summary.session_stopped is True


def test_sessions_and_due_cards_are_scoped_by_user(
    service: ReviewSessionService,
) -> None:
    database = service._database
    first_user = _user(database, external_id="ou_first", chat_id="oc_first")
    second_user = _user(database, external_id="ou_second", chat_id="oc_second")
    first_card = _active_card(database, user_id=first_user, front="第一用户")
    _started(service, first_user)

    assert service.start(second_user).kind is ReviewPromptKind.NO_DUE
    assert service.reveal(second_user).kind is ReviewPromptKind.NO_SESSION
    assert service.rate(second_user, 3).kind is ReviewPromptKind.NO_SESSION

    prompt = service.start(first_user)
    assert prompt.kind is ReviewPromptKind.QUESTION
    assert prompt.card_id == first_card
    assert len(_sessions(database, first_user)) == 1
    assert _sessions(database, second_user) == []
