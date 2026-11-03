from __future__ import annotations


class FsrsSchedulingError(Exception):
    pass


class InvalidFsrsStateError(FsrsSchedulingError):
    pass


class CardNotFoundError(FsrsSchedulingError):
    pass


class CardNotReviewableError(FsrsSchedulingError):
    pass


class CardNotDueError(FsrsSchedulingError):
    pass


class InvalidReviewSessionError(FsrsSchedulingError):
    pass
