from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone
from uuid import uuid4

import pytest
from fsrs import State

from app.domain.types import ReviewRating
from app.scheduling.errors import FsrsSchedulingError, InvalidFsrsStateError
from app.scheduling.fsrs_adapter import FsrsAdapter
from app.scheduling.schemas import FsrsCardState

_NOW = datetime(2026, 11, 2, 12, 0, tzinfo=UTC)
_MARKER = "PAYLOAD-MUST-NOT-LEAK"


@pytest.fixture
def adapter() -> FsrsAdapter:
    return FsrsAdapter()


def _new_state(adapter: FsrsAdapter, card_uuid: str | None = None) -> FsrsCardState:
    return adapter.new_card(card_uuid or str(uuid4()), _NOW)


def _payload(adapter: FsrsAdapter) -> dict[str, object]:
    return adapter.serialize_state(_new_state(adapter))


def test_new_card_is_learning_and_due_equals_now(adapter: FsrsAdapter) -> None:
    state = adapter.new_card(str(uuid4()), _NOW)

    assert state.state is State.Learning
    assert state.step == 0
    assert state.due == _NOW
    assert state.last_review is None


def test_card_id_is_stable_for_same_uuid(adapter: FsrsAdapter) -> None:
    card_uuid = str(uuid4())

    first = adapter.new_card(card_uuid, _NOW)
    second = adapter.new_card(card_uuid, _NOW + timedelta(days=30))

    assert first.card_id == second.card_id
    assert first.card_id == adapter.card_id_for(card_uuid)


def test_different_uuids_produce_different_card_ids(adapter: FsrsAdapter) -> None:
    first = adapter.new_card(str(uuid4()), _NOW)
    second = adapter.new_card(str(uuid4()), _NOW)

    assert first.card_id != second.card_id


def test_invalid_card_uuid_is_rejected(adapter: FsrsAdapter) -> None:
    with pytest.raises(FsrsSchedulingError):
        adapter.new_card("not-a-uuid", _NOW)


@pytest.mark.parametrize("rating", list(ReviewRating))
def test_review_rating_mapping(adapter: FsrsAdapter, rating: ReviewRating) -> None:
    outcome = adapter.review(_new_state(adapter), rating, _NOW)

    assert outcome.rating is rating
    assert outcome.fsrs_rating == int(rating)


@pytest.mark.parametrize("rating", [True, False, 0, 5, -1, "1", "GOOD", 1.0])
def test_review_rejects_invalid_ratings(adapter: FsrsAdapter, rating: object) -> None:
    with pytest.raises(FsrsSchedulingError):
        adapter.review(_new_state(adapter), rating, _NOW)


@pytest.mark.parametrize("rating", [1, 2, 3, 4])
def test_review_accepts_integer_ratings(adapter: FsrsAdapter, rating: int) -> None:
    outcome = adapter.review(_new_state(adapter), rating, _NOW)

    assert outcome.rating is ReviewRating(rating)
    assert outcome.fsrs_rating == rating


@pytest.mark.parametrize("rating", [ReviewRating.GOOD, ReviewRating.EASY])
def test_good_and_easy_schedule_later_than_review(
    adapter: FsrsAdapter,
    rating: ReviewRating,
) -> None:
    outcome = adapter.review(_new_state(adapter), rating, _NOW)

    assert outcome.state.due > _NOW
    assert outcome.reviewed_at == _NOW
    assert outcome.state.last_review == _NOW


def test_again_on_new_card_stays_in_learning(adapter: FsrsAdapter) -> None:
    outcome = adapter.review(_new_state(adapter), ReviewRating.AGAIN, _NOW)

    assert outcome.state.state is State.Learning
    assert outcome.state.step == 0
    assert outcome.state.due == _NOW + timedelta(minutes=1)


def test_again_on_review_card_enters_relearning(adapter: FsrsAdapter) -> None:
    easy = adapter.review(_new_state(adapter), ReviewRating.EASY, _NOW)
    again = adapter.review(easy.state, ReviewRating.AGAIN, easy.state.due)

    assert again.state.state is State.Relearning
    assert again.state.step == 0
    assert again.state.due == easy.state.due + timedelta(minutes=10)


def test_serialize_and_deserialize_round_trip(adapter: FsrsAdapter) -> None:
    state = adapter.review(_new_state(adapter), ReviewRating.GOOD, _NOW).state

    restored = adapter.deserialize_state(adapter.serialize_state(state))

    assert restored == state


def test_serialized_payload_uses_official_fsrs_shape(adapter: FsrsAdapter) -> None:
    payload = _payload(adapter)

    assert set(payload) == {
        "card_id",
        "state",
        "step",
        "stability",
        "difficulty",
        "due",
        "last_review",
    }
    assert isinstance(payload["state"], int)
    assert isinstance(payload["due"], str)
    assert payload["due"].endswith("+00:00")


@pytest.mark.parametrize(
    "payload",
    [
        {"card_id": 1, "state": 1, "step": 0, "due": "2026-11-02T12:00:00+00:00"},
        {"card_id": 1, "state": 99, "step": 0, "due": "2026-11-02T12:00:00+00:00"},
        {
            "card_id": 1,
            "state": 1,
            "step": 0,
            "stability": None,
            "difficulty": None,
            "due": "2026-11-02T12:00:00",
            "last_review": None,
        },
        {
            "card_id": 1,
            "state": 1,
            "step": 0,
            "stability": None,
            "difficulty": None,
            "due": "2026-11-02T20:00:00+08:00",
            "last_review": None,
        },
    ],
)
def test_deserialize_rejects_invalid_payloads(
    adapter: FsrsAdapter,
    payload: dict[str, object],
) -> None:
    with pytest.raises(InvalidFsrsStateError):
        adapter.deserialize_state(payload)


def test_deserialize_rejects_extra_fields(adapter: FsrsAdapter) -> None:
    payload = _payload(adapter)
    payload["extra"] = _MARKER

    with pytest.raises(InvalidFsrsStateError):
        adapter.deserialize_state(payload)


def test_invalid_payload_error_does_not_leak_content(adapter: FsrsAdapter) -> None:
    payload = _payload(adapter)
    payload["due"] = f"{_MARKER}-not-a-date"

    with pytest.raises(InvalidFsrsStateError) as exc_info:
        adapter.deserialize_state(payload)

    assert _MARKER not in str(exc_info.value)


def test_naive_times_are_rejected(adapter: FsrsAdapter) -> None:
    with pytest.raises(FsrsSchedulingError):
        adapter.new_card(str(uuid4()), datetime(2026, 11, 2, 12, 0))

    with pytest.raises(FsrsSchedulingError):
        adapter.review(_new_state(adapter), ReviewRating.GOOD, datetime(2026, 11, 2, 12, 0))


def test_non_utc_aware_review_time_is_converted(adapter: FsrsAdapter) -> None:
    reviewed_at = _NOW.astimezone(timezone(timedelta(hours=8)))

    outcome = adapter.review(_new_state(adapter), ReviewRating.GOOD, reviewed_at)

    assert outcome.reviewed_at == _NOW
    assert outcome.state.due.tzinfo is UTC


def test_fuzzing_disabled_produces_deterministic_due(adapter: FsrsAdapter) -> None:
    card_uuid = str(uuid4())

    first = adapter.review(adapter.new_card(card_uuid, _NOW), ReviewRating.GOOD, _NOW)
    second = adapter.review(adapter.new_card(card_uuid, _NOW), ReviewRating.GOOD, _NOW)

    assert first.state.due == second.state.due
    assert first.state.stability == second.state.stability
    assert first.state.difficulty == second.state.difficulty
