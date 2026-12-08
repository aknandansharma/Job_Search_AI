"""Console + rotating file logging with secrets masked."""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Iterable
from logging.handlers import RotatingFileHandler

from app.config import LOGS_DIR, Settings

LOG_FORMAT = "%(asctime)s | %(levelname)-8s | %(name)s | %(message)s"

# Catch secrets even if they were not passed in explicitly.
_BOT_TOKEN_RE = re.compile(r"\d{6,}:[A-Za-z0-9_-]{30,}")
_MONGO_CREDS_RE = re.compile(r"(mongodb(?:\+srv)?://[^:/\s@]+:)[^@\s]+@")

# Libraries that log request URLs (the Telegram URL contains the bot token) or are very chatty.
_NOISY_LOGGERS = (
    "httpx", "httpcore", "httpx2", "httpcore2", "openai", "pymongo", "pdfminer", "apscheduler", "uvicorn",
)


def mask_secrets(text: str, secrets: Iterable[str]) -> str:
    for secret in sorted(set(secrets), key=len, reverse=True):
        if len(secret) >= 4:
            text = text.replace(secret, "***")
    text = _BOT_TOKEN_RE.sub("***", text)
    return _MONGO_CREDS_RE.sub(r"\1***@", text)


class SecretMaskingFormatter(logging.Formatter):
    """Masks secrets in the fully formatted record, including tracebacks."""

    def __init__(self, fmt: str, secrets: Iterable[str]) -> None:
        super().__init__(fmt)
        self._secrets = list(secrets)

    def format(self, record: logging.LogRecord) -> str:
        return mask_secrets(super().format(record), self._secrets)


class JsonFormatter(SecretMaskingFormatter):
    """One JSON object per line (LOG_FORMAT=json), for Docker and log tools. Secrets are masked too."""

    def __init__(self, secrets: Iterable[str]) -> None:
        super().__init__(LOG_FORMAT, secrets)

    def format(self, record: logging.LogRecord) -> str:
        entry = {
            "time": self.formatTime(record, "%Y-%m-%dT%H:%M:%S%z"),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        if record.exc_info:
            entry["exception"] = self.formatException(record.exc_info)
        return json.dumps({k: mask_secrets(v, self._secrets) for k, v in entry.items()}, ensure_ascii=False)


def setup_logging(settings: Settings) -> None:
    LOGS_DIR.mkdir(parents=True, exist_ok=True)
    secrets = settings.secret_values()
    formatter = JsonFormatter(secrets) if settings.log_format == "json" else SecretMaskingFormatter(LOG_FORMAT, secrets)

    file_handler = RotatingFileHandler(
        LOGS_DIR / "app.log", maxBytes=1_000_000, backupCount=5, encoding="utf-8"
    )
    file_handler.setFormatter(formatter)

    root = logging.getLogger()
    root.handlers.clear()
    root.setLevel(settings.log_level)
    root.addHandler(file_handler)
    if settings.log_console:
        console = logging.StreamHandler()
        console.setFormatter(formatter)
        root.addHandler(console)

    for name in _NOISY_LOGGERS:
        logging.getLogger(name).setLevel(logging.WARNING)
