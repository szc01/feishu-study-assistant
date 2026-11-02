from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.api.health import router as health_router
from app.config import Settings, get_settings
from app.db.engine import create_engine_from_url
from app.db.migrations import get_alembic_head
from app.db.session import Database
from app.logging import configure_logging


def create_app(settings: Settings | None = None) -> FastAPI:
    resolved_settings = settings or get_settings()
    configure_logging(resolved_settings.log_level)
    alembic_head = get_alembic_head()
    database = Database(create_engine_from_url(resolved_settings.database_url))

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        yield
        database.dispose()

    app = FastAPI(title="学习助手 API", version="0.1.0", lifespan=lifespan)
    app.state.settings = resolved_settings
    app.state.alembic_head = alembic_head
    app.state.database = database
    app.include_router(health_router)
    return app
