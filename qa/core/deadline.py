"""Share one time budget across the services called by a single question."""

from contextlib import contextmanager
from contextvars import ContextVar
from time import monotonic

from .errors import BackendUnavailable


_deadline: ContextVar[float | None] = ContextVar("qa_deadline", default=None)


class QuestionTimeout(BackendUnavailable):
    def __init__(self):
        super().__init__("本轮查询已超时，请稍后重试。")


@contextmanager
def question_deadline(seconds: float | None):
    token = _deadline.set(None if seconds is None else monotonic() + seconds)
    try:
        yield
    finally:
        _deadline.reset(token)


def remaining(cap: float | None = None) -> float | None:
    deadline = _deadline.get()
    if deadline is None:
        return cap
    available = deadline - monotonic()
    if available <= 0:
        raise QuestionTimeout()
    return available if cap is None else min(available, cap)
