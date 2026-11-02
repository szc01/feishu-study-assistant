from __future__ import annotations

import logging
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel

from app.db.session import Database, DatabaseUnavailableError, get_database

logger = logging.getLogger(__name__)

router = APIRouter(tags=["系统"])


class HealthResponse(BaseModel):
    status: Literal["ok"] = "ok"


@router.get("/healthz", response_model=HealthResponse, summary="健康检查")
def healthz(database: Annotated[Database, Depends(get_database)]) -> HealthResponse:
    try:
        database.ping()
    except DatabaseUnavailableError:
        logger.warning("健康检查失败：数据库不可用")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="数据库不可用",
        ) from None
    return HealthResponse()
