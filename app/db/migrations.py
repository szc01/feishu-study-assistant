from __future__ import annotations

from pathlib import Path

from alembic.config import Config
from alembic.script import ScriptDirectory

ALEMBIC_DIRECTORY = Path(__file__).resolve().parents[2] / "alembic"


def get_alembic_head() -> str:
    config = Config()
    config.set_main_option("script_location", str(ALEMBIC_DIRECTORY))
    heads = ScriptDirectory.from_config(config).get_heads()
    if len(heads) != 1:
        raise RuntimeError("Alembic 迁移头必须唯一")
    return heads[0]
