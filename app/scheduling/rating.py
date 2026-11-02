from __future__ import annotations

from app.domain.types import ReviewRating
from app.scheduling.errors import FsrsSchedulingError

_INVALID_RATING_MESSAGE = "评分必须是 1 到 4 的整数"


def normalize_review_rating(value: object) -> ReviewRating:
    if isinstance(value, ReviewRating):
        return value
    if isinstance(value, bool) or not isinstance(value, int):
        raise FsrsSchedulingError(_INVALID_RATING_MESSAGE)
    try:
        return ReviewRating(value)
    except ValueError:
        raise FsrsSchedulingError(_INVALID_RATING_MESSAGE) from None
