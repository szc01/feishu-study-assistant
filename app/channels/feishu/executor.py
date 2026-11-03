from __future__ import annotations

import asyncio
import logging
import threading
from collections.abc import Coroutine
from concurrent.futures import Future
from typing import Any, Protocol

logger = logging.getLogger("app.channels.feishu.executor")

_Task = tuple[Coroutine[Any, Any, None], Future[None]]


class WorkflowExecutor(Protocol):
    def submit(self, coro: Coroutine[Any, Any, None]) -> Future[None]: ...

    def close(self) -> None: ...


class AsyncWorkflowExecutor:
    def __init__(self, *, join_timeout: float = 10.0) -> None:
        self._tasks: asyncio.Queue[_Task | None] = asyncio.Queue()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._lock = threading.Lock()
        self._closed = False
        self._started = threading.Event()
        self._startup_error: BaseException | None = None
        self._join_timeout = join_timeout
        self._thread = threading.Thread(
            target=self._run,
            name="feishu-workflow-executor",
            daemon=True,
        )
        self._thread.start()
        if not self._started.wait(timeout=5.0):
            self.close()
            raise RuntimeError("工作流执行器启动超时")
        if self._startup_error is not None:
            raise RuntimeError("工作流执行器启动失败") from None

    def submit(self, coro: Coroutine[Any, Any, None]) -> Future[None]:
        with self._lock:
            loop = self._loop
            if self._closed or loop is None or loop.is_closed():
                coro.close()
                raise RuntimeError("工作流执行器已关闭")
            future: Future[None] = Future()
            loop.call_soon_threadsafe(self._enqueue, coro, future)
        future.add_done_callback(_log_failed_task)
        return future

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            loop = self._loop
            if loop is None or loop.is_closed():
                return
            try:
                loop.call_soon_threadsafe(self._tasks.put_nowait, None)
            except RuntimeError:
                return

        if threading.current_thread() is self._thread:
            return
        self._thread.join(timeout=self._join_timeout)
        if not self._thread.is_alive():
            return
        try:
            loop.call_soon_threadsafe(loop.stop)
        except RuntimeError:
            return
        self._thread.join(timeout=5.0)

    def _run(self) -> None:
        try:
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            self._loop = loop
            loop.create_task(self._consume(loop))
            self._started.set()
            loop.run_forever()
        except BaseException as exc:
            self._startup_error = exc
            self._started.set()
        finally:
            running_loop = self._loop
            if running_loop is not None and not running_loop.is_closed():
                pending = [
                    task for task in asyncio.all_tasks(running_loop) if not task.done()
                ]
                for task in pending:
                    task.cancel()
                if pending:
                    running_loop.run_until_complete(
                        asyncio.gather(*pending, return_exceptions=True)
                    )
                running_loop.close()

    def _enqueue(self, coro: Coroutine[Any, Any, None], future: Future[None]) -> None:
        self._tasks.put_nowait((coro, future))

    async def _consume(self, loop: asyncio.AbstractEventLoop) -> None:
        while True:
            item = await self._tasks.get()
            if item is None:
                loop.stop()
                return
            coro, future = item
            if not future.set_running_or_notify_cancel():
                coro.close()
                continue
            try:
                await coro
            except asyncio.CancelledError:
                future.cancel()
                raise
            except Exception as exc:
                future.set_exception(exc)
            else:
                future.set_result(None)


def _log_failed_task(future: Future[None]) -> None:
    if future.cancelled():
        return
    error = future.exception()
    if error is not None:
        logger.error("工作流任务失败 error_type=%s", type(error).__name__)
