from __future__ import annotations

import asyncio
import json
import logging
import signal
import threading
from collections.abc import Iterator
from concurrent.futures import Future
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from alembic import command
from alembic.config import Config
from lark_oapi.api.im.v1 import P2ImMessageReceiveV1
from lark_oapi.core.enum import LogLevel
from sqlalchemy import select

from app.channels.base import OutgoingText
from app.channels.feishu.errors import FeishuWorkerError
from app.channels.feishu.executor import AsyncWorkflowExecutor
from app.channels.feishu.handler import FeishuMessageHandler
from app.channels.feishu.worker import (
    LarkLongConnectionRuntime,
    WorkerShutdownRequested,
    _close_generator,
    _handle_sigterm,
    _run_cli,
    create_long_connection_runtime,
    dispatch_message_event,
    install_sigterm_handler,
    main,
)
from app.config import Settings
from app.db.engine import create_engine_from_url
from app.db.models import ProcessedEvent
from app.db.session import Database
from app.scheduling.reminders import ReminderService


def _settings(**overrides: object) -> Settings:
    values: dict[str, object] = {
        "database_url": "sqlite:///worker-test.db",
        "feishu_enabled": True,
        "feishu_app_id": "cli_test",
        "feishu_app_secret": "worker-secret",
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)


def _payload(
    *,
    event_id: str = "evt-1",
    text: str = "/ping",
    chat_type: str = "p2p",
    message_type: str = "text",
    sender_type: str = "user",
) -> dict[str, Any]:
    return {
        "header": {
            "event_id": event_id,
            "event_type": "im.message.receive_v1",
        },
        "event": {
            "sender": {
                "sender_id": {"open_id": "ou_1"},
                "sender_type": sender_type,
            },
            "message": {
                "message_id": "om_1",
                "chat_id": "oc_1",
                "chat_type": chat_type,
                "message_type": message_type,
                "content": json.dumps({"text": text}),
            },
        },
    }


@pytest.fixture(autouse=True)
def _reset_shutdown_signal_state() -> Iterator[None]:
    from app.channels.feishu import worker

    worker._shutdown_signal_received = False
    yield
    worker._shutdown_signal_received = False


@dataclass
class FakeRuntime:
    order: list[str] | None = None
    error: BaseException | None = None
    close_error: BaseException | None = None
    started: int = 0
    closed: int = 0

    def start(self) -> None:
        self.started += 1
        if self.order is not None:
            self.order.append("runtime-start")
        if self.error is not None:
            raise self.error

    def close(self) -> None:
        self.closed += 1
        if self.order is not None:
            self.order.append("runtime")
        if self.close_error is not None:
            raise self.close_error


@dataclass
class FakeGenerator:
    order: list[str] | None = None
    close_error: BaseException | None = None
    closed: int = 0

    async def generate(self, request: Any) -> Any:
        raise AssertionError("generate must not be called in worker lifecycle tests")

    async def close(self) -> None:
        self.closed += 1
        if self.order is not None:
            self.order.append("generator")
        if self.close_error is not None:
            raise self.close_error


class LoopAwareGenerator:
    def __init__(self) -> None:
        self.generate_thread: int | None = None
        self.generate_loop: asyncio.AbstractEventLoop | None = None
        self.close_thread: int | None = None
        self.close_loop: asyncio.AbstractEventLoop | None = None
        self.closed = 0

    async def generate(self, request: Any) -> None:
        del request
        self.generate_thread = threading.get_ident()
        self.generate_loop = asyncio.get_running_loop()

    async def close(self) -> None:
        self.closed += 1
        self.close_thread = threading.get_ident()
        self.close_loop = asyncio.get_running_loop()


@dataclass
class FakeExecutor:
    order: list[str] | None = None
    close_error: BaseException | None = None
    closed: int = 0

    def submit(self, coro: Any) -> Future[None]:
        future: Future[None] = Future()
        try:
            asyncio.run(coro)
        except Exception as exc:
            future.set_exception(exc)
        else:
            future.set_result(None)
        return future

    def close(self) -> None:
        self.closed += 1
        if self.order is not None:
            self.order.append("executor")
        if self.close_error is not None:
            raise self.close_error


@dataclass
class FakeScheduler:
    order: list[str] | None = None
    start_error: BaseException | None = None
    close_error: BaseException | None = None
    started: int = 0
    stopped: int = 0

    def start(self) -> None:
        self.started += 1
        if self.order is not None:
            self.order.append("scheduler-start")
        if self.start_error is not None:
            raise self.start_error

    def stop(self) -> None:
        self.stopped += 1
        if self.order is not None:
            self.order.append("scheduler")
        if self.close_error is not None:
            raise self.close_error


@dataclass
class FakeHandler:
    results: list[bool] = field(default_factory=list)
    error: Exception | None = None
    messages: list[Any] = field(default_factory=list)

    def handle(self, message: Any) -> bool:
        self.messages.append(message)
        if self.error is not None:
            raise self.error
        if self.results:
            return self.results.pop(0)
        return True


class DummySender:
    def reply_text(self, message_id: str, text: str) -> None:
        pass

    def send_text(self, chat_id: str, text: str) -> None:
        pass

    def reply_card(self, message_id: str, card: dict[str, Any]) -> None:
        pass

    def send_card(self, chat_id: str, card: dict[str, Any]) -> None:
        pass


class DummyWorkflow:
    async def handle_message(
        self,
        user_id: str,
        chat_id: str,
        message_id: str,
        text: str,
    ) -> OutgoingText:
        return OutgoingText(text="ok")


def test_main_rejects_disabled_feishu() -> None:
    settings = _settings(feishu_enabled=False)
    runtime = FakeRuntime()

    with pytest.raises(FeishuWorkerError, match="FEISHU_ENABLED=false"):
        main(settings, runtime_factory=lambda handler, resolved: runtime)

    assert runtime.started == 0
    assert runtime.closed == 0


def test_main_constructs_handler_and_closes_everything_in_order(
    migrated_database: tuple[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    database_url, _ = migrated_database
    settings = _settings(database_url=database_url)
    order: list[str] = []
    runtime = FakeRuntime(order=order)
    generator = FakeGenerator(order=order)
    executor = FakeExecutor(order=order)
    scheduler = FakeScheduler(order=order)
    captured: dict[str, Any] = {}
    original_dispose = Database.dispose

    def recording_dispose(database: Database) -> None:
        order.append("database")
        original_dispose(database)

    monkeypatch.setattr(Database, "dispose", recording_dispose)

    def runtime_factory(
        handler: FeishuMessageHandler,
        resolved: Settings,
    ) -> FakeRuntime:
        captured["handler"] = handler
        captured["settings"] = resolved
        return runtime

    def scheduler_factory(service: ReminderService) -> FakeScheduler:
        captured["reminder_service"] = service
        return scheduler

    with caplog.at_level(logging.INFO, logger="app.channels.feishu.worker"):
        main(
            settings,
            runtime_factory=runtime_factory,
            generator_factory=lambda resolved: generator,
            executor_factory=lambda: executor,
            reminder_scheduler_factory=scheduler_factory,
        )

    assert isinstance(captured["handler"], FeishuMessageHandler)
    assert isinstance(captured["reminder_service"], ReminderService)
    assert captured["settings"] is settings
    assert runtime.started == 1
    assert runtime.closed == 1
    assert scheduler.started == 1
    assert scheduler.stopped == 1
    assert generator.closed == 1
    assert executor.closed == 1
    assert order == [
        "scheduler-start",
        "runtime-start",
        "scheduler",
        "runtime",
        "generator",
        "executor",
        "database",
    ]
    assert "飞书 worker 启动" in caplog.text
    assert "飞书 worker 已关闭" in caplog.text
    assert "worker-secret" not in caplog.text


def test_main_recovers_pending_events_before_scheduler_and_runtime(
    migrated_database: tuple[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    database_url, _ = migrated_database
    settings = _settings(database_url=database_url)
    order: list[str] = []
    runtime = FakeRuntime(order=order)
    generator = FakeGenerator(order=order)
    executor = FakeExecutor(order=order)
    scheduler = FakeScheduler(order=order)
    recovery_limits: list[int] = []

    def fake_recover(self: FeishuMessageHandler, *, limit: int = 50) -> int:
        recovery_limits.append(limit)
        order.append("recovery")
        return 2

    def runtime_factory(
        handler: FeishuMessageHandler,
        resolved: Settings,
    ) -> FakeRuntime:
        order.append("runtime-factory")
        return runtime

    monkeypatch.setattr(FeishuMessageHandler, "recover_pending_events", fake_recover)

    with caplog.at_level(logging.INFO, logger="app.channels.feishu.worker"):
        main(
            settings,
            runtime_factory=runtime_factory,
            generator_factory=lambda resolved: generator,
            executor_factory=lambda: executor,
            reminder_scheduler_factory=lambda service: scheduler,
        )

    assert recovery_limits == [50]
    assert order[:4] == [
        "recovery",
        "runtime-factory",
        "scheduler-start",
        "runtime-start",
    ]
    assert scheduler.started == 1
    assert runtime.started == 1
    assert "飞书事件恢复完成 recovered=2" in caplog.text


def test_main_wraps_recovery_failure_without_leaking_details(
    migrated_database: tuple[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    database_url, _ = migrated_database
    settings = _settings(database_url=database_url)
    runtime = FakeRuntime()
    generator = FakeGenerator()
    executor = FakeExecutor()
    scheduler = FakeScheduler()

    def fail_recover(self: FeishuMessageHandler, *, limit: int = 50) -> int:
        raise RuntimeError("SECRET-RECOVERY-SQL-AND-MESSAGE")

    monkeypatch.setattr(FeishuMessageHandler, "recover_pending_events", fail_recover)

    with (
        caplog.at_level(logging.ERROR, logger="app.channels.feishu.worker"),
        pytest.raises(FeishuWorkerError, match="事件恢复失败"),
    ):
        main(
            settings,
            runtime_factory=lambda handler, resolved: runtime,
            generator_factory=lambda resolved: generator,
            executor_factory=lambda: executor,
            reminder_scheduler_factory=lambda service: scheduler,
        )

    assert runtime.started == 0
    assert runtime.closed == 0
    assert scheduler.started == 0
    assert scheduler.stopped == 0
    assert generator.closed == 1
    assert executor.closed == 1
    assert "RuntimeError" in caplog.text
    assert "SECRET-RECOVERY-SQL-AND-MESSAGE" not in caplog.text


def test_generator_generate_and_close_share_executor_thread_and_loop() -> None:
    executor = AsyncWorkflowExecutor()
    generator = LoopAwareGenerator()
    try:
        executor.submit(generator.generate(None)).result(timeout=5.0)
        _close_generator(generator, executor)
    finally:
        executor.close()

    assert generator.generate_thread == generator.close_thread
    assert generator.generate_thread != threading.get_ident()
    assert generator.generate_loop is generator.close_loop
    assert generator.closed == 1


class FailingSubmitExecutor:
    def submit(self, coro: Any) -> Future[None]:
        coro.close()
        raise RuntimeError("executor submit failed")

    def close(self) -> None:
        pass


def test_generator_close_falls_back_when_executor_submit_fails(
    caplog: pytest.LogCaptureFixture,
) -> None:
    generator = FakeGenerator()

    with caplog.at_level(logging.WARNING, logger="app.channels.feishu.worker"):
        _close_generator(generator, FailingSubmitExecutor())

    assert generator.closed == 1
    assert "RuntimeError" in caplog.text


def test_main_closes_runtime_after_keyboard_interrupt(
    migrated_database: tuple[str, Any],
) -> None:
    database_url, _ = migrated_database
    settings = _settings(database_url=database_url)
    runtime = FakeRuntime(error=KeyboardInterrupt())
    scheduler = FakeScheduler()

    main(
        settings,
        runtime_factory=lambda handler, resolved: runtime,
        generator_factory=lambda resolved: FakeGenerator(),
        executor_factory=lambda: FakeExecutor(),
        reminder_scheduler_factory=lambda service: scheduler,
    )

    assert runtime.started == 1
    assert runtime.closed == 1
    assert scheduler.started == 1
    assert scheduler.stopped == 1


def test_sigterm_handler_raises_shutdown_request() -> None:
    from app.channels.feishu import worker

    with pytest.raises(WorkerShutdownRequested):
        _handle_sigterm(signal.SIGTERM, None)

    assert worker._shutdown_signal_received is True


def test_sigterm_handler_is_idempotent_during_cleanup() -> None:
    from app.channels.feishu import worker

    with pytest.raises(WorkerShutdownRequested):
        _handle_sigterm(signal.SIGTERM, None)

    assert _handle_sigterm(signal.SIGTERM, None) is None
    assert worker._shutdown_signal_received is True


def test_main_closes_resources_after_shutdown_request(
    migrated_database: tuple[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    database_url, _ = migrated_database
    settings = _settings(database_url=database_url)
    order: list[str] = []
    runtime = FakeRuntime(order=order, error=WorkerShutdownRequested())
    generator = FakeGenerator(order=order)
    executor = FakeExecutor(order=order)
    scheduler = FakeScheduler(order=order)
    original_dispose = Database.dispose

    def recording_dispose(database: Database) -> None:
        order.append("database")
        original_dispose(database)

    monkeypatch.setattr(Database, "dispose", recording_dispose)

    with caplog.at_level(logging.INFO, logger="app.channels.feishu.worker"):
        main(
            settings,
            runtime_factory=lambda handler, resolved: runtime,
            generator_factory=lambda resolved: generator,
            executor_factory=lambda: executor,
            reminder_scheduler_factory=lambda service: scheduler,
        )

    assert order == [
        "scheduler-start",
        "runtime-start",
        "scheduler",
        "runtime",
        "generator",
        "executor",
        "database",
    ]
    assert scheduler.stopped == 1
    assert runtime.closed == 1
    assert generator.closed == 1
    assert executor.closed == 1
    assert "收到停止信号" in caplog.text


def test_install_sigterm_handler_registers_sigterm(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.channels.feishu import worker

    calls: list[tuple[int, object]] = []

    def recording_signal(signum: int, handler: object) -> object:
        calls.append((signum, handler))
        return handler

    monkeypatch.setattr(worker.signal, "signal", recording_signal)
    worker._shutdown_signal_received = True

    assert install_sigterm_handler() is True
    assert worker._shutdown_signal_received is False
    assert calls == [(signal.SIGTERM, _handle_sigterm)]


def test_install_sigterm_handler_skips_non_main_thread(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.channels.feishu import worker

    calls: list[tuple[int, object]] = []
    results: list[bool] = []

    def recording_signal(signum: int, handler: object) -> object:
        calls.append((signum, handler))
        return handler

    monkeypatch.setattr(worker.signal, "signal", recording_signal)

    thread = threading.Thread(
        target=lambda: results.append(install_sigterm_handler()),
    )
    thread.start()
    thread.join(timeout=5.0)

    assert results == [False]
    assert calls == []


def test_install_sigterm_handler_skips_when_platform_lacks_signal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace

    from app.channels.feishu import worker

    monkeypatch.setattr(worker, "signal", SimpleNamespace())

    assert install_sigterm_handler() is False


def test_run_cli_installs_sigterm_handler_before_running(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.channels.feishu import worker

    order: list[str] = []
    monkeypatch.setattr(
        worker,
        "install_sigterm_handler",
        lambda: order.append("install"),
    )
    monkeypatch.setattr(worker, "_run", lambda: order.append("run") or 0)

    assert _run_cli() == 0
    assert order == ["install", "run"]


def test_main_closes_runtime_when_start_fails(
    migrated_database: tuple[str, Any],
) -> None:
    database_url, _ = migrated_database
    settings = _settings(database_url=database_url)
    runtime = FakeRuntime(error=RuntimeError("sdk failure"))
    generator = FakeGenerator()
    executor = FakeExecutor()
    scheduler = FakeScheduler()

    with pytest.raises(RuntimeError, match="sdk failure"):
        main(
            settings,
            runtime_factory=lambda handler, resolved: runtime,
            generator_factory=lambda resolved: generator,
            executor_factory=lambda: executor,
            reminder_scheduler_factory=lambda service: scheduler,
        )

    assert runtime.closed == 1
    assert scheduler.started == 1
    assert scheduler.stopped == 1
    assert generator.closed == 1
    assert executor.closed == 1


def test_main_rejects_missing_credentials_without_starting_runtime() -> None:
    settings = _settings()
    settings.feishu_app_secret = None
    runtime = FakeRuntime()

    with pytest.raises(FeishuWorkerError, match="配置不完整"):
        main(settings, runtime_factory=lambda handler, resolved: runtime)

    assert runtime.started == 0


def test_main_rejects_unmigrated_database(
    sqlite_database: tuple[str, Path],
) -> None:
    database_url, _ = sqlite_database
    settings = _settings(database_url=database_url)
    runtime = FakeRuntime()
    generator_calls: list[Settings] = []
    executor_calls: list[bool] = []
    runtime_calls: list[FeishuMessageHandler] = []
    scheduler_calls: list[ReminderService] = []

    def runtime_factory(
        handler: FeishuMessageHandler,
        resolved: Settings,
    ) -> FakeRuntime:
        runtime_calls.append(handler)
        return runtime

    def generator_factory(resolved: Settings) -> FakeGenerator:
        generator_calls.append(resolved)
        return FakeGenerator()

    def executor_factory() -> FakeExecutor:
        executor_calls.append(True)
        return FakeExecutor()

    def scheduler_factory(service: ReminderService) -> FakeScheduler:
        scheduler_calls.append(service)
        return FakeScheduler()

    with pytest.raises(FeishuWorkerError, match="数据库架构未就绪"):
        main(
            settings,
            runtime_factory=runtime_factory,
            generator_factory=generator_factory,
            executor_factory=executor_factory,
            reminder_scheduler_factory=scheduler_factory,
        )

    assert generator_calls == []
    assert executor_calls == []
    assert runtime_calls == []
    assert scheduler_calls == []
    assert runtime.started == 0
    assert runtime.closed == 0


def test_main_rejects_database_stopped_at_old_revision(
    sqlite_database: tuple[str, Path],
    alembic_config: Config,
) -> None:
    command.upgrade(alembic_config, "0001")
    database_url, _ = sqlite_database
    settings = _settings(database_url=database_url)
    runtime = FakeRuntime()

    with pytest.raises(FeishuWorkerError, match="数据库架构未就绪"):
        main(
            settings,
            runtime_factory=lambda handler, resolved: runtime,
            generator_factory=lambda resolved: FakeGenerator(),
            executor_factory=lambda: FakeExecutor(),
            reminder_scheduler_factory=lambda service: FakeScheduler(),
        )

    assert runtime.started == 0


def test_main_rejects_unavailable_database(temp_directory: Path) -> None:
    settings = _settings(database_url=f"sqlite:///{temp_directory.as_posix()}")
    runtime = FakeRuntime()

    with pytest.raises(FeishuWorkerError, match="数据库不可用"):
        main(
            settings,
            runtime_factory=lambda handler, resolved: runtime,
            generator_factory=lambda resolved: FakeGenerator(),
            executor_factory=lambda: FakeExecutor(),
            reminder_scheduler_factory=lambda service: FakeScheduler(),
        )

    assert runtime.started == 0


def test_main_disposes_database_when_schema_check_fails(
    sqlite_database: tuple[str, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    database_url, _ = sqlite_database
    settings = _settings(database_url=database_url)
    runtime = FakeRuntime()
    disposed: list[bool] = []
    original_dispose = Database.dispose

    def recording_dispose(database: Database) -> None:
        disposed.append(True)
        original_dispose(database)

    monkeypatch.setattr(Database, "dispose", recording_dispose)

    with pytest.raises(FeishuWorkerError, match="数据库架构未就绪"):
        main(settings, runtime_factory=lambda handler, resolved: runtime)

    assert disposed == [True]
    assert runtime.started == 0


def test_close_failure_does_not_block_other_resources(
    migrated_database: tuple[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    database_url, _ = migrated_database
    settings = _settings(database_url=database_url)
    order: list[str] = []
    runtime = FakeRuntime(order=order, close_error=RuntimeError("RAW-RUNTIME-DETAIL"))
    generator = FakeGenerator(order=order)
    executor = FakeExecutor(order=order)
    scheduler = FakeScheduler(order=order)
    original_dispose = Database.dispose

    def recording_dispose(database: Database) -> None:
        order.append("database")
        original_dispose(database)

    monkeypatch.setattr(Database, "dispose", recording_dispose)

    with caplog.at_level(logging.WARNING, logger="app.channels.feishu.worker"):
        main(
            settings,
            runtime_factory=lambda handler, resolved: runtime,
            generator_factory=lambda resolved: generator,
            executor_factory=lambda: executor,
            reminder_scheduler_factory=lambda service: scheduler,
        )

    assert order == [
        "scheduler-start",
        "runtime-start",
        "scheduler",
        "runtime",
        "generator",
        "executor",
        "database",
    ]
    assert "RuntimeError" in caplog.text
    assert "RAW-RUNTIME-DETAIL" not in caplog.text


def test_generator_close_failure_does_not_block_database_dispose(
    migrated_database: tuple[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    database_url, _ = migrated_database
    settings = _settings(database_url=database_url)
    order: list[str] = []
    generator = FakeGenerator(order=order, close_error=RuntimeError("RAW-GENERATOR-DETAIL"))
    scheduler = FakeScheduler(order=order)
    disposed: list[bool] = []
    original_dispose = Database.dispose

    def recording_dispose(database: Database) -> None:
        order.append("database")
        disposed.append(True)
        original_dispose(database)

    monkeypatch.setattr(Database, "dispose", recording_dispose)

    with caplog.at_level(logging.WARNING, logger="app.channels.feishu.worker"):
        main(
            settings,
            runtime_factory=lambda handler, resolved: FakeRuntime(order=order),
            generator_factory=lambda resolved: generator,
            executor_factory=lambda: FakeExecutor(order=order),
            reminder_scheduler_factory=lambda service: scheduler,
        )

    assert order == [
        "scheduler-start",
        "runtime-start",
        "scheduler",
        "runtime",
        "generator",
        "executor",
        "database",
    ]
    assert disposed == [True]
    assert generator.closed == 1
    assert "RAW-GENERATOR-DETAIL" not in caplog.text


def test_executor_close_failure_does_not_block_generator_or_database(
    migrated_database: tuple[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    database_url, _ = migrated_database
    settings = _settings(database_url=database_url)
    order: list[str] = []
    generator = FakeGenerator(order=order)
    executor = FakeExecutor(order=order, close_error=RuntimeError("executor close failed"))
    scheduler = FakeScheduler(order=order)
    disposed: list[bool] = []
    original_dispose = Database.dispose

    def recording_dispose(database: Database) -> None:
        order.append("database")
        disposed.append(True)
        original_dispose(database)

    monkeypatch.setattr(Database, "dispose", recording_dispose)

    main(
        settings,
        runtime_factory=lambda handler, resolved: FakeRuntime(order=order),
        generator_factory=lambda resolved: generator,
        executor_factory=lambda: executor,
        reminder_scheduler_factory=lambda service: scheduler,
    )

    assert order == [
        "scheduler-start",
        "runtime-start",
        "scheduler",
        "runtime",
        "generator",
        "executor",
        "database",
    ]
    assert generator.closed == 1
    assert disposed == [True]


def test_scheduler_start_failure_closes_created_resources(
    migrated_database: tuple[str, Any],
    caplog: pytest.LogCaptureFixture,
) -> None:
    database_url, _ = migrated_database
    settings = _settings(database_url=database_url)
    order: list[str] = []
    runtime = FakeRuntime(order=order)
    generator = FakeGenerator(order=order)
    executor = FakeExecutor(order=order)
    scheduler = FakeScheduler(
        order=order,
        start_error=RuntimeError("RAW-SCHEDULER-DETAIL"),
    )

    with (
        caplog.at_level(logging.WARNING, logger="app.channels.feishu.worker"),
        pytest.raises(RuntimeError, match="RAW-SCHEDULER-DETAIL"),
    ):
        main(
            settings,
            runtime_factory=lambda handler, resolved: runtime,
            generator_factory=lambda resolved: generator,
            executor_factory=lambda: executor,
            reminder_scheduler_factory=lambda service: scheduler,
        )

    assert order == [
        "scheduler-start",
        "scheduler",
        "runtime",
        "generator",
        "executor",
    ]
    assert runtime.started == 0
    assert runtime.closed == 1
    assert generator.closed == 1
    assert executor.closed == 1
    assert scheduler.stopped == 1
    assert "RAW-SCHEDULER-DETAIL" not in caplog.text


def test_scheduler_stop_failure_does_not_block_other_resources(
    migrated_database: tuple[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    database_url, _ = migrated_database
    settings = _settings(database_url=database_url)
    order: list[str] = []
    runtime = FakeRuntime(order=order)
    generator = FakeGenerator(order=order)
    executor = FakeExecutor(order=order)
    scheduler = FakeScheduler(
        order=order,
        close_error=RuntimeError("RAW-SCHEDULER-DETAIL"),
    )
    original_dispose = Database.dispose

    def recording_dispose(database: Database) -> None:
        order.append("database")
        original_dispose(database)

    monkeypatch.setattr(Database, "dispose", recording_dispose)

    with caplog.at_level(logging.WARNING, logger="app.channels.feishu.worker"):
        main(
            settings,
            runtime_factory=lambda handler, resolved: runtime,
            generator_factory=lambda resolved: generator,
            executor_factory=lambda: executor,
            reminder_scheduler_factory=lambda service: scheduler,
        )

    assert order == [
        "scheduler-start",
        "runtime-start",
        "scheduler",
        "runtime",
        "generator",
        "executor",
        "database",
    ]
    assert runtime.closed == 1
    assert generator.closed == 1
    assert executor.closed == 1
    assert "RuntimeError" in caplog.text
    assert "RAW-SCHEDULER-DETAIL" not in caplog.text


def test_create_long_connection_runtime_builds_ws_client(
    migrated_database: tuple[str, Any],
) -> None:
    database_url, _ = migrated_database
    database = Database(create_engine_from_url(database_url))
    handler = FeishuMessageHandler(
        database=database,
        sender=DummySender(),
        workflow=DummyWorkflow(),
        executor=FakeExecutor(),
    )
    settings = _settings()
    captured: dict[str, Any] = {}

    class FakeWsClient:
        def __init__(self) -> None:
            self.started = False

        def start(self) -> None:
            self.started = True

    def ws_factory(**kwargs: Any) -> FakeWsClient:
        captured.update(kwargs)
        return FakeWsClient()

    runtime = create_long_connection_runtime(
        handler,
        settings,
        ws_client_factory=ws_factory,
    )

    assert isinstance(runtime, LarkLongConnectionRuntime)
    assert captured["app_id"] == "cli_test"
    assert captured["app_secret"] == "worker-secret"
    assert captured["event_handler"] is not None
    assert captured["log_level"] == LogLevel.WARNING
    assert captured["auto_reconnect"] is True
    runtime.start()
    runtime.close()
    database.dispose()


def test_worker_shutdown_requested_bypasses_exception_handlers() -> None:
    assert issubclass(WorkerShutdownRequested, KeyboardInterrupt)
    assert not issubclass(WorkerShutdownRequested, Exception)


def test_real_sdk_start_propagates_shutdown_from_initial_connect(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from lark_oapi.ws import client as sdk_client

    event_loop = asyncio.new_event_loop()
    created_tasks: list[asyncio.Task[Any]] = []
    disconnect_calls: list[int] = []
    reconnect_calls: list[int] = []
    original_create_task = event_loop.create_task

    def recording_create_task(coro: Any, **kwargs: Any) -> asyncio.Task[Any]:
        task = original_create_task(coro, **kwargs)
        created_tasks.append(task)
        return task

    event_loop.create_task = recording_create_task  # type: ignore[method-assign]
    monkeypatch.setattr(sdk_client, "loop", event_loop)
    client = object.__new__(sdk_client.Client)
    client._auto_reconnect = True

    async def failing_connect() -> None:
        raise WorkerShutdownRequested

    async def recording_disconnect() -> None:
        disconnect_calls.append(1)

    async def recording_reconnect() -> None:
        reconnect_calls.append(1)

    client._connect = failing_connect  # type: ignore[method-assign]
    client._disconnect = recording_disconnect  # type: ignore[method-assign]
    client._reconnect = recording_reconnect  # type: ignore[method-assign]

    try:
        with pytest.raises(WorkerShutdownRequested):
            client.start()
    finally:
        for task in created_tasks:
            if task.done() and not task.cancelled():
                task.exception()
        event_loop.close()

    assert disconnect_calls == []
    assert reconnect_calls == []


def test_background_task_reraises_shutdown_at_task_boundary() -> None:
    event_loop = asyncio.new_event_loop()
    exception_contexts: list[dict[str, Any]] = []
    event_loop.set_exception_handler(
        lambda _loop, context: exception_contexts.append(context)
    )

    async def fail_background() -> None:
        raise WorkerShutdownRequested

    try:
        task = event_loop.create_task(fail_background())

        with pytest.raises(WorkerShutdownRequested):
            event_loop.run_until_complete(task)

        assert task.done()
        assert isinstance(task.exception(), WorkerShutdownRequested)
        assert exception_contexts == []
    finally:
        event_loop.close()


def test_receive_message_loop_reconnects_after_disconnect() -> None:
    from lark_oapi.ws import client as sdk_client

    class BrokenConnection:
        async def recv(self) -> bytes:
            raise ConnectionError("connection lost")

    calls: list[str] = []
    client = object.__new__(sdk_client.Client)
    client._auto_reconnect = True
    client._conn = BrokenConnection()
    client._conn_url = ""
    client._conn_id = ""
    client._service_id = ""

    async def recording_disconnect() -> None:
        calls.append("disconnect")

    async def recording_reconnect() -> None:
        calls.append("reconnect")

    client._disconnect = recording_disconnect  # type: ignore[method-assign]
    client._reconnect = recording_reconnect  # type: ignore[method-assign]

    asyncio.run(client._receive_message_loop())

    assert calls == ["disconnect", "reconnect"]


def test_main_cleans_up_after_real_sdk_shutdown_signal(
    migrated_database: tuple[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    from lark_oapi.ws import client as sdk_client

    database_url, _ = migrated_database
    settings = _settings(database_url=database_url)
    order: list[str] = []
    disconnect_calls: list[int] = []
    reconnect_calls: list[int] = []
    captured: dict[str, Any] = {}
    generator = FakeGenerator(order=order)
    executor = FakeExecutor(order=order)
    scheduler = FakeScheduler(order=order)
    original_dispose = Database.dispose

    def recording_dispose(database: Database) -> None:
        order.append("database")
        original_dispose(database)

    monkeypatch.setattr(Database, "dispose", recording_dispose)

    event_loop = asyncio.new_event_loop()
    created_tasks: list[asyncio.Task[Any]] = []
    original_create_task = event_loop.create_task

    def recording_create_task(coro: Any, **kwargs: Any) -> asyncio.Task[Any]:
        task = original_create_task(coro, **kwargs)
        created_tasks.append(task)
        return task

    event_loop.create_task = recording_create_task  # type: ignore[method-assign]
    monkeypatch.setattr(sdk_client, "loop", event_loop)

    def ws_factory(**kwargs: Any) -> Any:
        captured["auto_reconnect"] = kwargs["auto_reconnect"]
        client = object.__new__(sdk_client.Client)
        client._auto_reconnect = kwargs["auto_reconnect"]
        client._conn = None
        client._conn_url = ""
        client._conn_id = ""
        client._service_id = ""

        async def failing_connect() -> None:
            order.append("sdk-connect")
            raise WorkerShutdownRequested

        async def recording_disconnect() -> None:
            disconnect_calls.append(1)
            order.append("sdk-disconnect")

        async def recording_reconnect() -> None:
            reconnect_calls.append(1)

        client._connect = failing_connect  # type: ignore[method-assign]
        client._disconnect = recording_disconnect  # type: ignore[method-assign]
        client._reconnect = recording_reconnect  # type: ignore[method-assign]
        return client

    def runtime_factory(handler: FeishuMessageHandler, resolved: Settings) -> Any:
        runtime = create_long_connection_runtime(
            handler,
            resolved,
            ws_client_factory=ws_factory,
        )
        original_start = runtime.start
        original_close = runtime.close

        def recording_start() -> None:
            order.append("runtime-start")
            original_start()

        def recording_close() -> None:
            order.append("runtime")
            original_close()

        runtime.start = recording_start  # type: ignore[method-assign]
        runtime.close = recording_close  # type: ignore[method-assign]
        return runtime

    try:
        with caplog.at_level(logging.INFO, logger="app.channels.feishu.worker"):
            main(
                settings,
                runtime_factory=runtime_factory,
                generator_factory=lambda resolved: generator,
                executor_factory=lambda: executor,
                reminder_scheduler_factory=lambda service: scheduler,
            )
    finally:
        for task in created_tasks:
            if task.done() and not task.cancelled():
                task.exception()
        event_loop.close()

    assert captured["auto_reconnect"] is True
    assert disconnect_calls == []
    assert reconnect_calls == []
    assert order == [
        "scheduler-start",
        "runtime-start",
        "sdk-connect",
        "scheduler",
        "runtime",
        "generator",
        "executor",
        "database",
    ]
    assert "收到停止信号" in caplog.text


def test_create_long_connection_runtime_requires_credentials(
    migrated_database: tuple[str, Any],
) -> None:
    database_url, _ = migrated_database
    database = Database(create_engine_from_url(database_url))
    handler = FeishuMessageHandler(
        database=database,
        sender=DummySender(),
        workflow=DummyWorkflow(),
        executor=FakeExecutor(),
    )
    settings = _settings()
    settings.feishu_app_id = None

    with pytest.raises(FeishuWorkerError, match="配置不完整"):
        create_long_connection_runtime(handler, settings)

    database.dispose()


def test_dispatch_parses_and_handles_supported_event() -> None:
    handler = FakeHandler()

    dispatch_message_event(_payload(), handler)

    assert len(handler.messages) == 1
    assert handler.messages[0].event_id == "evt-1"
    assert handler.messages[0].text == "/ping"


def test_dispatch_handles_sdk_event_object() -> None:
    handler = FakeHandler()

    dispatch_message_event(P2ImMessageReceiveV1(_payload()), handler)

    assert len(handler.messages) == 1


@pytest.mark.parametrize(
    "payload",
    [
        _payload(chat_type="group"),
        _payload(message_type="image"),
        _payload(sender_type="app"),
    ],
)
def test_dispatch_ignores_unsupported_events(payload: dict[str, Any]) -> None:
    handler = FakeHandler()

    dispatch_message_event(payload, handler)

    assert handler.messages == []


def test_dispatch_logs_parse_error_without_crashing(
    caplog: pytest.LogCaptureFixture,
) -> None:
    payload = _payload(event_id="evt-bad", text="SECRET-BODY")
    payload["event"]["message"]["content"] = "not-json"
    handler = FakeHandler()

    with caplog.at_level(logging.WARNING, logger="app.channels.feishu.worker"):
        dispatch_message_event(payload, handler)

    assert handler.messages == []
    assert "evt-bad" in caplog.text
    assert "FeishuEventParseError" in caplog.text
    assert "SECRET-BODY" not in caplog.text


def test_dispatch_contains_unexpected_parse_exception(
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.channels.feishu import worker

    def broken_parse(payload: object) -> Any:
        raise RuntimeError("parser detail must not leak")

    monkeypatch.setattr(worker, "parse_message_receive_event", broken_parse)
    handler = FakeHandler()

    with caplog.at_level(logging.WARNING, logger="app.channels.feishu.worker"):
        worker.dispatch_message_event(_payload(event_id="evt-broken"), handler)

    assert handler.messages == []
    assert "evt-broken" in caplog.text
    assert "RuntimeError" in caplog.text
    assert "parser detail must not leak" not in caplog.text


def test_dispatch_logs_error_type_without_message_body(
    caplog: pytest.LogCaptureFixture,
) -> None:
    handler = FakeHandler(error=RuntimeError("secret exception detail"))

    with caplog.at_level(logging.ERROR, logger="app.channels.feishu.worker"):
        dispatch_message_event(_payload(text="TOP-SECRET-BODY"), handler)

    assert "evt-1" in caplog.text
    assert "RuntimeError" in caplog.text
    assert "TOP-SECRET-BODY" not in caplog.text
    assert "secret exception detail" not in caplog.text


def test_dispatch_logs_successful_enqueue_without_completion(
    caplog: pytest.LogCaptureFixture,
) -> None:
    handler = FakeHandler()

    with caplog.at_level(logging.INFO, logger="app.channels.feishu.worker"):
        dispatch_message_event(_payload(), handler)

    assert "evt-1" in caplog.text
    assert "飞书事件已入队" in caplog.text
    assert "飞书事件处理完成" not in caplog.text
    assert "/ping" not in caplog.text


def test_dispatch_does_not_log_enqueue_when_handler_returns_false(
    caplog: pytest.LogCaptureFixture,
) -> None:
    handler = FakeHandler(results=[False])

    with caplog.at_level(logging.INFO, logger="app.channels.feishu.worker"):
        dispatch_message_event(_payload(text="SECRET-BODY"), handler)

    assert len(handler.messages) == 1
    assert "飞书事件已入队" not in caplog.text
    assert "SECRET-BODY" not in caplog.text


def test_dispatch_logs_enqueue_only_for_first_duplicate_delivery(
    caplog: pytest.LogCaptureFixture,
) -> None:
    handler = FakeHandler(results=[True, False])

    with caplog.at_level(logging.INFO, logger="app.channels.feishu.worker"):
        dispatch_message_event(_payload(), handler)
        dispatch_message_event(_payload(), handler)

    assert len(handler.messages) == 2
    assert caplog.text.count("飞书事件已入队") == 1


class RejectingExecutor:
    def submit(self, coro: Any) -> Future[None]:
        raise RuntimeError("SECRET-SUBMIT-DETAIL")

    def close(self) -> None:
        pass


def test_dispatch_submit_failure_logs_failure_without_enqueue_or_secrets(
    migrated_database: tuple[str, Any],
    caplog: pytest.LogCaptureFixture,
) -> None:
    database_url, _ = migrated_database
    database = Database(create_engine_from_url(database_url))
    handler = FeishuMessageHandler(
        database=database,
        sender=DummySender(),
        workflow=DummyWorkflow(),
        executor=RejectingExecutor(),
    )

    try:
        with caplog.at_level(logging.INFO):
            dispatch_message_event(_payload(text="SECRET-MESSAGE-BODY"), handler)

        with database.session() as session:
            event = session.scalar(select(ProcessedEvent))
        assert event is not None
        assert event.claim_token is not None
        assert "飞书事件提交失败" in caplog.text
        assert "飞书事件已入队" not in caplog.text
        assert "SECRET-MESSAGE-BODY" not in caplog.text
        assert event.claim_token not in caplog.text
        assert "SECRET-SUBMIT-DETAIL" not in caplog.text
    finally:
        database.dispose()


def test_run_returns_exit_codes(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.channels.feishu import worker

    monkeypatch.setattr(worker, "main", lambda: None)
    assert worker._run() == 0

    def raise_worker_error() -> None:
        raise FeishuWorkerError("未启用")

    monkeypatch.setattr(worker, "main", raise_worker_error)
    assert worker._run() == 1

    def raise_interrupt() -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(worker, "main", raise_interrupt)
    assert worker._run() == 130

    def raise_shutdown() -> None:
        raise WorkerShutdownRequested

    monkeypatch.setattr(worker, "main", raise_shutdown)
    assert worker._run() == 0


def test_run_sanitizes_unexpected_exception(
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.channels.feishu import worker

    def raise_runtime_error() -> None:
        raise RuntimeError("RAW-SDK-DETAIL")

    monkeypatch.setattr(worker, "main", raise_runtime_error)

    with caplog.at_level(logging.ERROR, logger="app.channels.feishu.worker"):
        result = worker._run()

    assert result == 1
    assert "飞书 worker 运行失败" in caplog.text
    assert "RuntimeError" in caplog.text
    assert "RAW-SDK-DETAIL" not in caplog.text
    assert "Traceback" not in caplog.text
