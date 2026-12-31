"""Writes the application's log to ``<DATA_DIR>/logs/openrag.log`` as well as the terminal.

Log calls name IDs, counts and error codes only, never titles, text, prompts or keys. The
access log stays out of the file because its URLs contain search terms.
"""

import logging
import os
from collections.abc import Iterator
from contextlib import contextmanager
from logging.handlers import RotatingFileHandler

from app.config import Settings

FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"


@contextmanager
def application_logging(settings: Settings) -> Iterator[None]:
    path = settings.log_file
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    file = RotatingFileHandler(path, maxBytes=2_000_000, backupCount=3, encoding="utf-8")
    os.chmod(path, 0o600)
    terminal = logging.StreamHandler()
    # uvicorn.error is where Uvicorn reports starts, stops and unexpected exceptions; it
    # already prints them to the terminal itself.
    attached: list[tuple[str, logging.Handler]] = [
        ("app", file),
        ("app", terminal),
        ("uvicorn.error", file),
    ]
    for name, handler in attached:
        handler.setFormatter(logging.Formatter(FORMAT))
        logging.getLogger(name).addHandler(handler)
    logging.getLogger("app").setLevel(logging.INFO)
    try:
        yield
    finally:
        for name, handler in attached:
            logging.getLogger(name).removeHandler(handler)
        file.close()
