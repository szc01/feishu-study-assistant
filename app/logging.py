from __future__ import annotations

import logging


def configure_logging(level: str) -> None:
    logging.getLogger("app").setLevel(level)
    if not logging.getLogger().handlers:
        logging.basicConfig(level=level)
