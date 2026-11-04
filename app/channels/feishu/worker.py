from __future__ import annotations

import asyncio
import logging
import signal
import threading
from collections.abc import Callable
from typing import Any, Protocol

from lark_oapi.core.enum import LogLevel
from lark_oapi.event.dispatcher_handler import EventDispatcherHandler
from lark_oapi.ws import Client as LarkWsClient

from app.ai.base import CardGenerator
from app.ai.factory import create_card_generator
from app.channels.feishu.client import create_feishu_client
from app.channels.feishu.errors import FeishuEventParseError, FeishuWorkerError
from app.channels.feishu.events import extract_event_id, parse_message_receive_event
from app.channels.feishu.executor import AsyncWorkflowExecutor, WorkflowExecutor
from app.channels.feishu.handler import FeishuMessageHandler
from app.config import Settings, get_settings
from app.db.engine import create_engine_from_url
from app.db.migrations import get_alembic_head
from app.db.session import Database, DatabaseUnavailableError, SchemaRevisionError
from app.logging import configure_logging
from app.scheduling.reminders import ReminderScheduler, ReminderService
from app.services.review_service import ReviewService
from app.services.review_session_service import ReviewSessionService
from app.services.study_workflow import StudyWorkflowService

logger = logging.getLogger("app.channels.feishu.worker")

_GENERATOR_CLOSE_TIMEOUT = 10.0

_shutdown_signal_received = False


class WorkerShutdownRequested(KeyboardInterrupt):
    """绕过 SDK 的 except Exception，并由 asyncio 在 Task 边界重新抛出。"""


class FeishuRuntime(Protocol):
    def start(self) -> None: ...

    def close(self) -> None: ...


class WsClient(Protocol):
    def start(self) -> None: ...


class ReminderSchedulerLike(Protocol):
    def start(self) -> None: ...

    def stop(self) -> None: ...


class LarkLongConnectionRuntime:
    def __init__(self, ws_client: WsClient) -> None:
        self._ws_client = ws_client

    def start(self) -> None:
        self._ws_client.start()

    def close(self) -> None:
        """lark-oapi 1.7.5 未提供公开的停止或关闭长连接 API。"""


RuntimeFactory = Callable[[FeishuMessageHandler, Settings], FeishuRuntime]
WsClientFactory = Callable[..., WsClient]
GeneratorFactory = Callable[[Settings], CardGenerator]
ExecutorFactory = Callable[[], WorkflowExecutor]
ReminderSchedulerFactory = Callable[[ReminderService], ReminderSchedulerLike]


def dispatch_message_event(payload: object, handler: FeishuMessageHandler) -> None:
    try:
        message = parse_message_receive_event(payload)
    except FeishuEventParseError:
        logger.warning(
            "飞书事件解析失败 event_id=%s error_type=FeishuEventParseError",
            extract_event_id(payload),
        )
        return
    except Exception as exc:
        logger.warning(
            "飞书事件解析失败 event_id=%s error_type=%s",
            extract_event_id(payload),
            type(exc).__name__,
        )
        return

    if message is None:
        return

    try:
        submitted = handler.handle(message)
    except Exception as exc:
        logger.error(
            "飞书事件处理失败 event_id=%s error_type=%s",
            message.event_id,
            type(exc).__name__,
        )
        return
    if not submitted:
        return
    logger.info("飞书事件已入队 event_id=%s", message.event_id)


def build_event_dispatcher(handler: FeishuMessageHandler) -> Any:
    def on_message(payload: object) -> None:
        dispatch_message_event(payload, handler)

    return (
        EventDispatcherHandler.builder("", "")
        .register_p2_im_message_receive_v1(on_message)
        .build()
    )


def create_long_connection_runtime(
    handler: FeishuMessageHandler,
    settings: Settings,
    *,
    ws_client_factory: WsClientFactory | None = None,
) -> FeishuRuntime:
    app_id = settings.feishu_app_id
    app_secret = settings.feishu_app_secret
    if app_id is None or app_secret is None:
        raise FeishuWorkerError("飞书配置不完整")

    dispatcher = build_event_dispatcher(handler)
    factory = ws_client_factory or LarkWsClient
    ws_client = factory(
        app_id=app_id,
        app_secret=app_secret.get_secret_value(),
        event_handler=dispatcher,
        log_level=LogLevel.WARNING,
        auto_reconnect=True,
    )
    return LarkLongConnectionRuntime(ws_client)


def _handle_sigterm(_signum: int, _frame: object) -> None:
    global _shutdown_signal_received
    if _shutdown_signal_received:
        return
    _shutdown_signal_received = True
    raise WorkerShutdownRequested


def install_sigterm_handler() -> bool:
    global _shutdown_signal_received
    if threading.current_thread() is not threading.main_thread():
        return False
    if not hasattr(signal, "SIGTERM"):
        return False
    _shutdown_signal_received = False
    signal.signal(signal.SIGTERM, _handle_sigterm)
    return True


def main(
    settings: Settings | None = None,
    *,
    runtime_factory: RuntimeFactory | None = None,
    generator_factory: GeneratorFactory | None = None,
    executor_factory: ExecutorFactory | None = None,
    reminder_scheduler_factory: ReminderSchedulerFactory | None = None,
) -> None:
    resolved_settings = settings or get_settings()
    configure_logging(resolved_settings.log_level)
    if not resolved_settings.feishu_enabled:
        raise FeishuWorkerError("飞书机器人未启用（FEISHU_ENABLED=false）")

    app_id = resolved_settings.feishu_app_id
    app_secret = resolved_settings.feishu_app_secret
    if app_id is None or app_secret is None:
        raise FeishuWorkerError("飞书配置不完整")

    database = Database(create_engine_from_url(resolved_settings.database_url))
    runtime: FeishuRuntime | None = None
    generator: CardGenerator | None = None
    executor: WorkflowExecutor | None = None
    reminder_scheduler: ReminderSchedulerLike | None = None
    try:
        try:
            database.verify_schema(get_alembic_head())
        except DatabaseUnavailableError:
            raise FeishuWorkerError("数据库不可用") from None
        except SchemaRevisionError:
            raise FeishuWorkerError("数据库架构未就绪") from None

        generator = (generator_factory or create_card_generator)(resolved_settings)
        executor = (executor_factory or AsyncWorkflowExecutor)()
        sender = create_feishu_client(
            app_id=app_id,
            app_secret=app_secret.get_secret_value(),
        )
        review_service = ReviewService()
        review_session_service = ReviewSessionService(
            database=database,
            review_service=review_service,
        )
        workflow = StudyWorkflowService(
            database=database,
            generator=generator,
            review_service=review_service,
            review_session_service=review_session_service,
        )
        handler = FeishuMessageHandler(
            database=database,
            sender=sender,
            workflow=workflow,
            executor=executor,
        )
        try:
            recovered_count = handler.recover_pending_events()
        except Exception as exc:
            logger.error("飞书事件恢复失败 error_type=%s", type(exc).__name__)
            raise FeishuWorkerError("事件恢复失败") from None
        logger.info("飞书事件恢复完成 recovered=%s", recovered_count)
        reminder_service = ReminderService(database=database, sender=sender)
        reminder_scheduler = (reminder_scheduler_factory or ReminderScheduler)(
            reminder_service
        )
        factory = runtime_factory or create_long_connection_runtime
        runtime = factory(handler, resolved_settings)
        logger.info("飞书 worker 启动")
        reminder_scheduler.start()
        try:
            runtime.start()
        except WorkerShutdownRequested:
            logger.info("飞书 worker 收到停止信号，准备关闭")
        except KeyboardInterrupt:
            logger.info("飞书 worker 收到中断信号，准备关闭")
    finally:
        _close_reminder_scheduler(reminder_scheduler)
        _close_runtime(runtime)
        _close_generator(generator, executor)
        _close_executor(executor)
        _close_database(database)
    logger.info("飞书 worker 已关闭")


def _close_reminder_scheduler(scheduler: ReminderSchedulerLike | None) -> None:
    if scheduler is None:
        return
    try:
        scheduler.stop()
    except Exception as exc:
        logger.warning("提醒调度器关闭失败 error_type=%s", type(exc).__name__)


def _close_runtime(runtime: FeishuRuntime | None) -> None:
    if runtime is None:
        return
    try:
        runtime.close()
    except Exception as exc:
        logger.warning("飞书长连接关闭失败 error_type=%s", type(exc).__name__)


def _close_executor(executor: WorkflowExecutor | None) -> None:
    if executor is None:
        return
    try:
        executor.close()
    except Exception as exc:
        logger.warning("工作流执行器关闭失败 error_type=%s", type(exc).__name__)


def _close_generator(
    generator: CardGenerator | None,
    executor: WorkflowExecutor | None,
) -> None:
    if generator is None:
        return
    if executor is not None:
        try:
            close_future = executor.submit(generator.close())
        except Exception as exc:
            logger.warning(
                "卡片生成器关闭提交失败 error_type=%s", type(exc).__name__
            )
            _close_generator_with_asyncio(generator)
            return
        try:
            close_future.result(timeout=_GENERATOR_CLOSE_TIMEOUT)
        except Exception as exc:
            logger.warning("卡片生成器关闭失败 error_type=%s", type(exc).__name__)
        return
    _close_generator_with_asyncio(generator)


def _close_generator_with_asyncio(generator: CardGenerator) -> None:
    try:
        asyncio.run(generator.close())
    except Exception as exc:
        logger.warning("卡片生成器关闭失败 error_type=%s", type(exc).__name__)


def _close_database(database: Database) -> None:
    try:
        database.dispose()
    except Exception as exc:
        logger.warning("数据库连接释放失败 error_type=%s", type(exc).__name__)


def _run() -> int:
    try:
        main()
    except WorkerShutdownRequested:
        logger.info("飞书 worker 已按停止信号退出")
        return 0
    except FeishuWorkerError as exc:
        logger.error("飞书 worker 启动失败：%s", exc)
        return 1
    except KeyboardInterrupt:
        return 130
    except Exception as exc:
        logger.error("飞书 worker 运行失败 error_type=%s", type(exc).__name__)
        return 1
    return 0


def _run_cli() -> int:
    install_sigterm_handler()
    return _run()


if __name__ == "__main__":
    raise SystemExit(_run_cli())
