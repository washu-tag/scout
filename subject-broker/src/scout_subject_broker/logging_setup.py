"""JSON logging to stdout. Log lines must never carry a PatientID."""

import json
import logging
import sys
import traceback
from datetime import UTC, datetime

_SERVICE_LABEL = "scout-subject-broker"

_STD_KEYS = frozenset(vars(logging.LogRecord("", 0, "", 0, "", None, None))) | {
    "message",
    "taskName",
}


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload: dict = {
            "ts": datetime.fromtimestamp(record.created, tz=UTC)
            .isoformat()
            .replace("+00:00", "Z"),
            "level": record.levelname,
            "logger": record.name,
            "service": _SERVICE_LABEL,
            "message": record.getMessage(),
        }
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        for key, value in record.__dict__.items():
            if key in _STD_KEYS or key.startswith("_") or key in payload:
                continue
            try:
                json.dumps(value)
            except (TypeError, ValueError):
                value = repr(value)
            payload[key] = value
        return json.dumps(payload, separators=(",", ":"))


def log_failure(log: logging.Logger, message: str, exc: BaseException) -> None:
    """Log an exception's type and stack but not its message, which may quote a
    PatientID (a database key conflict, a Trino error echoing a parameter)."""
    cause = exc.__cause__ or exc
    log.error(
        message,
        extra={
            "error_type": type(cause).__name__,
            "error_name": getattr(cause, "error_name", None),
            "stack": "".join(traceback.format_tb(cause.__traceback__)),
        },
    )


def configure() -> None:
    handler = logging.StreamHandler(stream=sys.stdout)
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger()
    for existing in list(root.handlers):
        root.removeHandler(existing)
    root.addHandler(handler)
    root.setLevel(logging.INFO)
    for name in ("uvicorn", "uvicorn.access", "uvicorn.error"):
        ulog = logging.getLogger(name)
        ulog.handlers.clear()
        ulog.propagate = True
