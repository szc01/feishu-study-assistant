from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient

from app.config import Settings
from app.factory import create_app


@pytest.fixture
def client(migrated_database: tuple[str, Path]) -> Iterator[TestClient]:
    database_url, _ = migrated_database
    application = create_app(Settings(_env_file=None, database_url=database_url))
    with TestClient(application) as test_client:
        yield test_client


def test_healthz_returns_ok(client: TestClient) -> None:
    response = client.get("/healthz")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_healthz_returns_503_when_database_is_unavailable(temp_directory: Path) -> None:
    database_url = f"sqlite:///{temp_directory.as_posix()}"
    application = create_app(Settings(_env_file=None, database_url=database_url))

    with TestClient(application) as client:
        response = client.get("/healthz")

    assert response.status_code == 503
    assert response.json() == {"detail": "数据库不可用"}
    assert temp_directory.as_posix() not in response.text
    assert "OperationalError" not in response.text
    assert "unable to open" not in response.text


def test_healthz_returns_503_when_schema_is_unmigrated(temp_directory: Path) -> None:
    database_path = temp_directory / "unmigrated.db"
    database_url = f"sqlite:///{database_path.as_posix()}"
    application = create_app(Settings(_env_file=None, database_url=database_url))

    with TestClient(application) as client:
        response = client.get("/healthz")

    assert response.status_code == 503
    assert response.json() == {"detail": "数据库架构未就绪"}
    assert database_path.as_posix() not in response.text
    assert database_url not in response.text
    assert "alembic_version" not in response.text
    assert "OperationalError" not in response.text


def test_healthz_returns_503_when_schema_revision_is_stale(
    sqlite_database: tuple[str, Path],
    alembic_config: Config,
) -> None:
    database_url, database_path = sqlite_database
    command.upgrade(alembic_config, "0001")
    application = create_app(Settings(_env_file=None, database_url=database_url))

    with TestClient(application) as client:
        response = client.get("/healthz")

    assert response.status_code == 503
    assert response.json() == {"detail": "数据库架构未就绪"}
    assert database_path.as_posix() not in response.text
    assert database_url not in response.text
