from __future__ import annotations

import asyncio
import logging
import threading
from collections.abc import Iterator

import pytest

from app.channels.feishu.executor import AsyncWorkflowExecutor


@pytest.fixture
def executor() -> Iterator[AsyncWorkflowExecutor]:
    instance = AsyncWorkflowExecutor(join_timeout=5.0)
    yield instance
    instance.close()


def test_tasks_run_on_dedicated_thread(executor: AsyncWorkflowExecutor) -> None:
    seen: list[int] = []
    main_thread = threading.get_ident()

    async def record_thread() -> None:
        seen.append(threading.get_ident())

    executor.submit(record_thread()).result(timeout=5)

    assert len(seen) == 1
    assert seen[0] != main_thread
    assert executor._thread.is_alive()


def test_tasks_execute_serially_in_submission_order(
    executor: AsyncWorkflowExecutor,
) -> None:
    order: list[int] = []

    async def task(index: int) -> None:
        order.append(index)
        await asyncio.sleep(0.01)
        order.append(index * 10)

    futures = [executor.submit(task(index)) for index in range(3)]
    for future in futures:
        future.result(timeout=5)

    assert order == [0, 0, 1, 10, 2, 20]


def test_task_exception_is_returned_without_details_in_logs(
    executor: AsyncWorkflowExecutor,
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def fail() -> None:
        raise RuntimeError("SECRET-PROMPT-BODY")

    with caplog.at_level(logging.ERROR, logger="app.channels.feishu.executor"):
        future = executor.submit(fail())

    with pytest.raises(RuntimeError, match="SECRET-PROMPT-BODY"):
        future.result(timeout=5)

    assert "RuntimeError" in caplog.text
    assert "SECRET-PROMPT-BODY" not in caplog.text


def test_close_drains_queued_tasks(executor: AsyncWorkflowExecutor) -> None:
    completed: list[int] = []

    async def task(index: int) -> None:
        await asyncio.sleep(0.01)
        completed.append(index)

    futures = [executor.submit(task(index)) for index in range(3)]
    executor.close()

    assert completed == [0, 1, 2]
    assert all(future.done() for future in futures)
    assert executor._thread.is_alive() is False


def test_submit_after_close_is_rejected(executor: AsyncWorkflowExecutor) -> None:
    executor.close()

    async def task() -> None:
        pass

    with pytest.raises(RuntimeError, match="已关闭"):
        executor.submit(task())


def test_close_is_idempotent(executor: AsyncWorkflowExecutor) -> None:
    executor.close()
    executor.close()

    assert executor._thread.is_alive() is False


def test_close_from_executor_thread_does_not_deadlock() -> None:
    executor = AsyncWorkflowExecutor(join_timeout=5.0)
    finished = threading.Event()

    async def stop() -> None:
        executor.close()
        finished.set()

    executor.submit(stop()).result(timeout=5)

    assert finished.is_set()
    executor.close()
