from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[1]

_DOCKERIGNORE_ENTRIES = {
    ".git",
    ".env",
    ".venv",
    "data",
    "backups",
    "backup.log",
    ".edge-*",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    "tests",
    ".coverage",
    "*.db",
    "*.db-wal",
    "*.db-shm",
}


def _read(relative_path: str) -> str:
    return (PROJECT_ROOT / relative_path).read_text(encoding="utf-8")


def _compose_service(name: str) -> str:
    lines = _read("docker-compose.yml").splitlines()
    start = next(
        index for index, line in enumerate(lines) if line == f"  {name}:"
    )
    block = [lines[start]]
    for line in lines[start + 1 :]:
        if line.strip() and len(line) - len(line.lstrip()) <= 2:
            break
        block.append(line)
    return "\n".join(block)


def _unit_value(text: str, key: str) -> str:
    for line in text.splitlines():
        if line.startswith(f"{key}="):
            return line.split("=", 1)[1]
    raise AssertionError(f"missing {key}")


def _tracked_files() -> set[str]:
    result = subprocess.run(
        ["git", "ls-files"],
        cwd=PROJECT_ROOT,
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    return set(result.stdout.splitlines())


def test_compose_has_no_obsolete_version_field() -> None:
    lines = _read("docker-compose.yml").splitlines()

    assert not any(line.strip().startswith("version:") for line in lines)


def test_compose_shares_one_env_file_and_named_volume() -> None:
    compose = _read("docker-compose.yml")

    assert compose.count("env_file:") == 1
    assert "${APP_ENV_FILE:-.env}" in compose
    assert "required: false" in compose
    assert compose.count("study-data:/app/data") == 1


def test_compose_image_uses_explicit_tag_not_latest() -> None:
    compose = _read("docker-compose.yml")

    assert "${APP_IMAGE:-weixin-study-assistant:local}" in compose
    assert ":latest" not in compose


def test_migrate_service_runs_alembic_once() -> None:
    block = _compose_service("migrate")

    assert "alembic" in block
    assert "upgrade" in block
    assert "head" in block
    assert 'restart: "no"' in block


def test_migrate_service_tightens_existing_database_permissions() -> None:
    block = _compose_service("migrate")

    assert "alembic upgrade head" in block
    assert "chmod 600 /app/data/study.db" in block


def test_api_service_is_single_worker_and_has_healthcheck() -> None:
    block = _compose_service("api")

    assert "--workers" in block
    assert '"1"' in block
    assert "0.0.0.0" in block
    assert '"8000:8000"' in block
    assert "service_completed_successfully" in block
    assert "urllib.request.urlopen" in block
    assert "curl" not in block
    assert "restart: unless-stopped" in block


def test_worker_service_has_no_ports_and_one_replica() -> None:
    block = _compose_service("worker")

    assert "app.channels.feishu.worker" in block
    assert "python" in block
    assert "ports:" not in block
    assert "stop_grace_period: 90s" in block
    assert "restart: unless-stopped" in block
    assert "replicas" not in _read("docker-compose.yml")
    assert "container_name" not in _read("docker-compose.yml")


def test_dockerfile_uses_slim_python_and_non_root_user() -> None:
    dockerfile = _read("Dockerfile")

    assert "FROM python:3.12-slim" in dockerfile
    assert "USER appuser" in dockerfile
    assert "USER root" not in dockerfile
    assert "COPY . ." not in dockerfile
    assert ".env" not in dockerfile
    assert ":latest" not in dockerfile


def test_dockerfile_uses_private_umask_entrypoint() -> None:
    dockerfile = _read("Dockerfile")
    entrypoint = next(
        line for line in dockerfile.splitlines() if line.startswith("ENTRYPOINT ")
    )

    assert json.loads(entrypoint.removeprefix("ENTRYPOINT ")) == [
        "/bin/sh",
        "-c",
        'umask 077; exec "$@"',
        "study-assistant",
    ]
    assert "PIP_INDEX_URL" not in dockerfile


def test_dockerfile_installs_runtime_dependencies_only() -> None:
    dockerfile = _read("Dockerfile")

    assert "pip install --no-cache-dir ." in dockerfile
    assert "[dev]" not in dockerfile


def test_dockerfile_copies_runtime_and_migration_files() -> None:
    dockerfile = _read("Dockerfile")

    for expected in (
        "COPY pyproject.toml README.md ./",
        "COPY app ./app",
        "COPY alembic.ini ./",
        "COPY alembic ./alembic",
        "COPY scripts ./scripts",
        "mkdir -p /app/data",
        "chown -R appuser:appuser /app",
    ):
        assert expected in dockerfile, expected


def test_dockerignore_excludes_secrets_runtime_data_and_caches() -> None:
    entries = {
        line.strip()
        for line in _read(".dockerignore").splitlines()
        if line.strip() and not line.strip().startswith("#")
    }

    assert _DOCKERIGNORE_ENTRIES.issubset(entries)


def _read_env_example() -> dict[str, str]:
    values: dict[str, str] = {}
    for line in _read("deploy/production.env.example").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        key, value = stripped.split("=", 1)
        values[key] = value
    return values


def test_production_env_example_contains_required_values() -> None:
    values = _read_env_example()

    assert values["APP_ENV"] == "production"
    assert values["DATABASE_URL"] == "sqlite:///data/study.db"
    assert values["CARD_GENERATOR_PROVIDER"] == "llm"
    assert values["FEISHU_ENABLED"] == "true"
    assert values["LOG_LEVEL"] == "INFO"
    for key in ("LLM_BASE_URL", "LLM_API_KEY", "LLM_MODEL", "FEISHU_APP_ID"):
        assert values[key]
    assert values["FEISHU_APP_SECRET"]


def test_production_env_example_uses_placeholders_only() -> None:
    text = _read("deploy/production.env.example")
    values = _read_env_example()

    assert values["LLM_BASE_URL"] == "https://llm.example.com/v1"
    assert values["LLM_API_KEY"].startswith("replace-with-")
    assert values["LLM_MODEL"].startswith("replace-with-")
    assert values["FEISHU_APP_ID"].startswith("cli_replace_")
    assert values["FEISHU_APP_SECRET"].startswith("replace-with-")
    assert not re.search(r"sk-[A-Za-z0-9]{16,}", text)


def test_api_systemd_unit_uses_required_paths_and_single_worker() -> None:
    text = _read("deploy/systemd/study-assistant-api.service")
    exec_start = _unit_value(text, "ExecStart")

    assert _unit_value(text, "EnvironmentFile") == (
        "/etc/weixin-study-assistant.env"
    )
    assert _unit_value(text, "WorkingDirectory") == "/opt/weixin-study-assistant"
    assert _unit_value(text, "Restart") == "on-failure"
    assert ".venv/bin/uvicorn" in exec_start
    assert "--workers 1" in exec_start


def test_worker_systemd_unit_has_graceful_stop_window() -> None:
    text = _read("deploy/systemd/study-assistant-worker.service")
    exec_start = _unit_value(text, "ExecStart")
    timeout_stop = _unit_value(text, "TimeoutStopSec")

    assert _unit_value(text, "EnvironmentFile") == (
        "/etc/weixin-study-assistant.env"
    )
    assert _unit_value(text, "WorkingDirectory") == "/opt/weixin-study-assistant"
    assert _unit_value(text, "Restart") == "on-failure"
    assert ".venv/bin/python" in exec_start
    assert "-m app.channels.feishu.worker" in exec_start
    assert timeout_stop.endswith("s")
    assert int(timeout_stop.removesuffix("s")) >= 60


def test_backup_systemd_service_runs_backup_script() -> None:
    text = _read("deploy/systemd/study-assistant-backup.service")
    exec_start = _unit_value(text, "ExecStart")

    assert _unit_value(text, "Type") == "oneshot"
    assert "scripts.backup_sqlite" in exec_start
    assert "--source" in exec_start
    assert "--backup-dir" in exec_start


def test_backup_timer_is_daily_and_persistent() -> None:
    text = _read("deploy/systemd/study-assistant-backup.timer")

    assert _unit_value(text, "OnCalendar").startswith("*-*-*")
    assert _unit_value(text, "Persistent") == "true"
    assert _unit_value(text, "Unit") == "study-assistant-backup.service"
    assert _unit_value(text, "WantedBy") == "timers.target"


def test_worker_systemd_unit_requests_sigterm_shutdown() -> None:
    text = _read("deploy/systemd/study-assistant-worker.service")

    assert _unit_value(text, "KillSignal") == "SIGTERM"
    assert int(_unit_value(text, "TimeoutStopSec").removesuffix("s")) >= 60


def test_docs_require_compose_minimum_version() -> None:
    for path in ("README.md", "deploy/README.md"):
        text = _read(path)
        assert "Docker Compose 2.24.0" in text, path
        assert "或更高" in text, path


def test_docs_describe_single_stage_build_and_cache_tradeoff() -> None:
    combined = "\n".join((_read("README.md"), _read("deploy/README.md")))

    assert "单阶段" in combined
    assert "缓存" in combined
    assert "不影响正确性" in combined


def test_docs_describe_sigterm_graceful_shutdown() -> None:
    combined = "\n".join((_read("README.md"), _read("deploy/README.md")))

    assert "SIGTERM" in combined
    assert "退出码 0" in combined
    assert "130" in combined


def test_docs_describe_database_write_preflight() -> None:
    combined = "\n".join((_read("README.md"), _read("deploy/README.md")))

    assert "数据库可写" in combined
    assert "BEGIN IMMEDIATE" in combined


def test_docs_require_private_backup_permissions() -> None:
    combined = "\n".join((_read("README.md"), _read("deploy/README.md")))

    assert "mkdir -m 700 -p backups" in combined
    assert "chmod 700 backups" in combined
    assert "0600" in combined
    assert "0700" in combined


def test_docs_restore_procedures_set_database_permissions_to_0600() -> None:
    deploy = _read("deploy/README.md")
    docker_restore = deploy.split("### 恢复（Docker Compose）", 1)[1].split(
        "### 恢复（systemd）", 1
    )[0]
    systemd_restore = deploy.split("### 恢复（systemd）", 1)[1].split("### 回滚", 1)[0]

    assert "os.chmod(target, 0o600)" in docker_restore
    assert "chmod 600 /opt/weixin-study-assistant/data/study.db" in systemd_restore
    assert "os.chmod(target, 0o600)" in _read("README.md")


def test_docs_describe_sdk_reconnect_and_shutdown_semantics() -> None:
    for path in ("README.md", "deploy/README.md"):
        text = _read(path)
        assert "auto_reconnect=True" in text, path
        assert "auto_reconnect=False" not in text, path
        assert "WorkerShutdownRequested" in text, path
        assert "KeyboardInterrupt" in text, path
        assert "Task 边界" in text, path
        assert "ClientException" in text, path
        assert "Restart=on-failure" in text, path
        assert "restart: unless-stopped" in text, path


def test_systemd_units_do_not_embed_secrets() -> None:
    units = "\n".join(
        _read(f"deploy/systemd/{name}")
        for name in (
            "study-assistant-api.service",
            "study-assistant-worker.service",
            "study-assistant-backup.service",
            "study-assistant-backup.timer",
        )
    )

    assert "FEISHU_APP_SECRET=" not in units
    assert "LLM_API_KEY=" not in units
    assert "sk-" not in units


_DOC_TOPICS = [
    (
        "docker first deploy",
        (
            "Docker Compose 首次部署",
            "docker compose build",
            "docker compose run --rm migrate",
            "docker compose up -d api worker",
        ),
    ),
    (
        "env copy and permissions",
        (
            "deploy/production.env.example .env",
            "chmod 600 .env",
        ),
    ),
    ("migration", ("alembic upgrade head",)),
    ("start processes", ("up -d api worker",)),
    ("logs", ("docker compose logs",)),
    ("health", ("/healthz", '{"status":"ok"}')),
    (
        "stop restart upgrade",
        (
            "docker compose stop api worker",
            "docker compose restart api worker",
            "升级",
        ),
    ),
    (
        "backup before rollback",
        (
            "升级前必须备份",
            "downgrade",
        ),
    ),
    (
        "named volume and backup command",
        (
            "weixin-study-assistant_study-data",
            "docker volume inspect",
            "backup_sqlite",
        ),
    ),
    (
        "backup timer",
        (
            "systemctl enable --now study-assistant-backup.timer",
            "systemctl list-timers study-assistant-backup.timer",
        ),
    ),
    (
        "systemd alternative",
        (
            "二选一",
            "systemd",
            "不能同时运行两套",
        ),
    ),
    (
        "single worker constraint",
        (
            "一个 FastAPI 进程",
            "一个飞书 worker 进程",
            "--workers 1",
        ),
    ),
    (
        "feishu app setup",
        (
            "im.message.receive_v1",
            "长连接",
            "权限",
            "应用安装",
            "私聊",
        ),
    ),
    (
        "real feishu integration commands",
        (
            "/ping",
            "/help",
            "/pending",
            "/accept",
            "/review",
            "/answer",
            "/3",
            "/stop",
            "/retry",
        ),
    ),
    (
        "troubleshooting",
        (
            "FEISHU_ENABLED=false",
            "数据库架构",
            "LLM_BASE_URL",
            "重复 worker",
            "长连接没有收到任何事件",
            "database is locked",
        ),
    ),
    (
        "log rotation",
        (
            "json-file",
            "max-size",
            "logrotate",
            "SystemMaxUse",
        ),
    ),
    (
        "restore flow",
        (
            "docker compose stop api worker",
            "study.db-wal",
            "study.db-shm",
            "alembic current",
            "冒烟",
        ),
    ),
    (
        "privacy and security",
        (
            "600",
            "700",
            "open_id",
            "命名卷",
            "密钥",
            "永不提交",
        ),
    ),
]


@pytest.mark.parametrize(("topic", "snippets"), _DOC_TOPICS)
def test_docs_cover_required_topics(
    topic: str,
    snippets: tuple[str, ...],
) -> None:
    combined = "\n".join(
        (
            _read("README.md"),
            _read("deploy/README.md"),
            _read("deploy/feishu-smoke-test.md"),
        )
    )
    missing = [snippet for snippet in snippets if snippet not in combined]

    assert not missing, f"{topic} missing: {missing}"


def test_smoke_test_lists_console_confirmations_and_log_scope() -> None:
    text = _read("deploy/feishu-smoke-test.md")

    for snippet in ("控制台", "机器人", "事件订阅", "权限", "应用安装"):
        assert snippet in text
    assert "event_id" in text
    assert "error_type" in text


def test_git_does_not_track_env_or_runtime_database() -> None:
    tracked = _tracked_files()

    assert ".env" not in tracked
    assert "deploy/production.env" not in tracked
    assert not any(path.startswith("data/") for path in tracked)
    assert not any(path.endswith((".db", ".db-wal", ".db-shm")) for path in tracked)


def test_gitignore_covers_secrets_runtime_data_and_caches() -> None:
    entries = {
        line.strip()
        for line in _read(".gitignore").splitlines()
        if line.strip() and not line.strip().startswith("#")
    }

    for expected in (".env", "data/", "*.db", "*.db-wal", "*.db-shm", ".venv/", ".edge-*"):
        assert expected in entries


def test_operational_scripts_are_runnable_as_modules() -> None:
    for relative_path in ("scripts/preflight.py", "scripts/backup_sqlite.py"):
        text = _read(relative_path)
        assert 'if __name__ == "__main__":' in text
        assert "raise SystemExit(main())" in text
    assert (PROJECT_ROOT / "scripts" / "__init__.py").is_file()
