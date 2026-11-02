from __future__ import annotations

import logging
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel

from app.db.session import (
    Database,
    DatabaseUnavailableError,
    SchemaRevisionError,
    get_database,
)

logger = logging.getLogger(__name__)

router = APIRouter(tags=["系统"])


class HealthResponse(BaseModel):
    status: Literal["ok"] = "ok"


@router.get("/healthz", response_model=HealthResponse, summary="健康检查")
def healthz(
    request: Request,
    database: Annotated[Database, Depends(get_database)],
) -> HealthResponse:
    expected_revision = request.app.state.alembic_head
    if not isinstance(expected_revision, str):
        raise RuntimeError("Alembic head 尚未初始化")

    try:
        database.verify_schema(expected_revision)
    except DatabaseUnavailableError:
        logger.warning("健康检查失败：数据库不可用")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="数据库不可用",
        ) from None
    except SchemaRevisionError:
        logger.warning("健康检查失败：数据库架构版本与 Alembic head 不一致")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="数据库架构未就绪",
        ) from None
    return HealthResponse()
