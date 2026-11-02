from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.ai.base import CardGenerator
from app.ai.factory import create_card_generator
from app.api.health import router as health_router
from app.config import Settings, get_settings
from app.db.engine import create_engine_from_url
from app.db.migrations import get_alembic_head
from app.db.session import Database
from app.logging import configure_logging


def create_app(
    settings: Settings | None = None,
    *,
    card_generator: CardGenerator | None = None,
) -> FastAPI:
    """创建应用；传入或创建的卡片生成器均由应用生命周期负责关闭。"""
    resolved_settings = settings or get_settings()
    configure_logging(resolved_settings.log_level)
    alembic_head = get_alembic_head()
    database = Database(create_engine_from_url(resolved_settings.database_url))
    resolved_card_generator = card_generator or create_card_generator(resolved_settings)

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        try:
            yield
        finally:
            try:
                await resolved_card_generator.close()
            finally:
                database.dispose()

    app = FastAPI(title="学习助手 API", version="0.1.0", lifespan=lifespan)
    app.state.settings = resolved_settings
    app.state.alembic_head = alembic_head
    app.state.database = database
    app.state.card_generator = resolved_card_generator
    app.include_router(health_router)
    return app
