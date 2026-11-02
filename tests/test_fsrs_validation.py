from __future__ import annotations

from datetime import UTC, datetime

import pytest
from fsrs import State
from pydantic import ValidationError

from app.domain.types import ReviewRating
from app.scheduling.errors import FsrsSchedulingError, InvalidFsrsStateError
from app.scheduling.fsrs_adapter import FsrsAdapter
from app.scheduling.schemas import FsrsCardState, FsrsReviewOutcome

_NOW = datetime(2026, 11, 2, 12, 0, tzinfo=UTC)
_MARKER = "PAYLOAD-MUST-NOT-LEAK"


def _learning_payload(**overrides: object) -> dict[str, object]:
    payload: dict[str, object] = {
        "card_id": 123,
        "state": 1,
        "step": 0,
        "stability": None,
        "difficulty": None,
        "due": "2026-11-02T12:00:00+00:00",
        "last_review": None,
    }
    payload.update(overrides)
    return payload


def _review_payload(**overrides: object) -> dict[str, object]:
    payload: dict[str, object] = {
        "card_id": 123,
        "state": 2,
        "step": None,
        "stability": 2.5,
        "difficulty": 5.0,
        "due": "2026-11-03T12:00:00+00:00",
        "last_review": "2026-11-02T12:00:00+00:00",
    }
    payload.update(overrides)
    return payload


def _relearning_payload(**overrides: object) -> dict[str, object]:
    payload: dict[str, object] = {
        "card_id": 123,
        "state": 3,
        "step": 0,
        "stability": 2.5,
        "difficulty": 5.0,
        "due": "2026-11-03T12:00:00+00:00",
        "last_review": "2026-11-02T12:00:00+00:00",
    }
    payload.update(overrides)
    return payload


def _outcome(**overrides: object) -> FsrsReviewOutcome:
    fields: dict[str, object] = {
        "state": FsrsCardState.model_validate(_review_payload()),
        "reviewed_at": _NOW,
        "rating": ReviewRating.GOOD,
        "fsrs_rating": 3,
    }
    fields.update(overrides)
    return FsrsReviewOutcome.model_validate(fields)


@pytest.mark.parametrize("value", [True, False, 1.0, "1"])
def test_card_id_requires_strict_integer(value: object) -> None:
    with pytest.raises(ValidationError):
        FsrsCardState.model_validate(_learning_payload(card_id=value))


@pytest.mark.parametrize("value", [True, False, -1, 1.0, "1"])
def test_step_requires_non_negative_strict_integer(value: object) -> None:
    with pytest.raises(ValidationError):
        FsrsCardState.model_validate(_learning_payload(step=value))


@pytest.mark.parametrize("value", [True, False, 1.0, "1", "Learning"])
def test_state_rejects_non_integer_inputs(value: object) -> None:
    with pytest.raises(ValidationError):
        FsrsCardState.model_validate(_learning_payload(state=value))


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        (_learning_payload(), State.Learning),
        (_review_payload(), State.Review),
        (_relearning_payload(), State.Relearning),
    ],
)
def test_state_accepts_valid_integers(
    payload: dict[str, object],
    expected: State,
) -> None:
    state = FsrsCardState.model_validate(payload)

    assert state.state is expected


@pytest.mark.parametrize(
    "value",
    [0, -0.1, float("nan"), float("inf"), float("-inf"), True, "1.0"],
)
def test_stability_requires_finite_positive_number(value: object) -> None:
    with pytest.raises(ValidationError):
        FsrsCardState.model_validate(_relearning_payload(stability=value))


@pytest.mark.parametrize(
    "value",
    [0, 0.9, 10.1, float("nan"), float("inf"), float("-inf"), True, "1.0"],
)
def test_difficulty_requires_finite_number_in_range(value: object) -> None:
    with pytest.raises(ValidationError):
        FsrsCardState.model_validate(_relearning_payload(difficulty=value))


@pytest.mark.parametrize(
    ("stability", "difficulty"),
    [(0.001, 1), (1.0, 10), (0.001, 10.0)],
)
def test_numeric_boundaries_are_accepted(stability: float, difficulty: float) -> None:
    state = FsrsCardState.model_validate(
        _relearning_payload(stability=stability, difficulty=difficulty)
    )

    assert state.stability == stability
    assert state.difficulty == difficulty


@pytest.mark.parametrize("value", [True, 0, 1.0])
def test_due_rejects_non_datetime_inputs(value: object) -> None:
    with pytest.raises(ValidationError):
        FsrsCardState.model_validate(_learning_payload(due=value))


@pytest.mark.parametrize("value", [True, 0, 1.0])
def test_last_review_rejects_non_datetime_inputs(value: object) -> None:
    with pytest.raises(ValidationError):
        FsrsCardState.model_validate(_review_payload(last_review=value))


def test_due_before_last_review_is_rejected() -> None:
    with pytest.raises(ValidationError):
        FsrsCardState.model_validate(
            _review_payload(
                due="2026-11-01T11:00:00+00:00",
                last_review="2026-11-01T12:00:00+00:00",
            )
        )


def test_due_equal_to_last_review_is_accepted() -> None:
    state = FsrsCardState.model_validate(
        _review_payload(
            due="2026-11-01T12:00:00+00:00",
            last_review="2026-11-01T12:00:00+00:00",
        )
    )

    assert state.due == state.last_review


def test_adapter_converts_invalid_state_to_invalid_state_error() -> None:
    adapter = FsrsAdapter()
    state = adapter.new_card("00000000-0000-0000-0000-000000000123", _NOW)
    payload = adapter.serialize_state(state)
    payload["state"] = True

    with pytest.raises(InvalidFsrsStateError):
        adapter.deserialize_state(payload)


@pytest.mark.parametrize("value", [True, False])
def test_outcome_rejects_bool_rating(value: bool) -> None:
    with pytest.raises(FsrsSchedulingError):
        _outcome(rating=value)


@pytest.mark.parametrize("value", [0, 5, -1, "1", "GOOD", 1.0, None])
def test_outcome_rejects_invalid_ratings(value: object) -> None:
    with pytest.raises(FsrsSchedulingError):
        _outcome(rating=value)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (ReviewRating.AGAIN, ReviewRating.AGAIN),
        (ReviewRating.HARD, ReviewRating.HARD),
        (ReviewRating.GOOD, ReviewRating.GOOD),
        (ReviewRating.EASY, ReviewRating.EASY),
        (1, ReviewRating.AGAIN),
        (2, ReviewRating.HARD),
        (3, ReviewRating.GOOD),
        (4, ReviewRating.EASY),
    ],
)
def test_outcome_accepts_enum_and_integer_ratings(
    value: object,
    expected: ReviewRating,
) -> None:
    outcome = _outcome(rating=value, fsrs_rating=int(expected))

    assert outcome.rating is expected
    assert outcome.fsrs_rating == int(expected)


@pytest.mark.parametrize("value", [True, 0, 5])
def test_outcome_rejects_invalid_fsrs_rating(value: object) -> None:
    with pytest.raises(ValidationError):
        _outcome(fsrs_rating=value)


def test_outcome_rejects_mismatched_fsrs_rating() -> None:
    with pytest.raises(ValidationError):
        _outcome(rating=ReviewRating.GOOD, fsrs_rating=2)


def test_outcome_rating_error_does_not_leak_input() -> None:
    with pytest.raises(FsrsSchedulingError) as exc_info:
        _outcome(rating=_MARKER)

    assert _MARKER not in str(exc_info.value)
