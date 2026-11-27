"""Structured logging: one JSON object per line on stdout (stdlib only).

Fields passed with ``extra=`` (order_id, event_id, detail_type, ...) become
top-level keys, so log pipelines can filter on them without parsing text.
"""

import json
import logging
import sys
from datetime import UTC, datetime

# Attributes every LogRecord has; anything else came from `extra=`.
_STANDARD = set(vars(logging.LogRecord("", 0, "", 0, "", None, None))) | {"message", "asctime", "taskName", "color_message"}  # color_message: uvicorn's ANSI duplicate


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        out = {
            "ts": datetime.fromtimestamp(record.created, UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        for key, value in vars(record).items():
            if key not in _STANDARD and not key.startswith("_"):
                out[key] = value
        if record.exc_info:
            out["exc_info"] = self.formatException(record.exc_info)
        return json.dumps(out, default=str)


def setup_logging(level: str = "INFO") -> None:
    """Idempotent. Under uvicorn, app/log_config.json (--log-config) already
    installs the JSON handler from the first line; this covers other entry
    points (tests, python -m) and applies LOG_LEVEL."""
    root = logging.getLogger()
    if not any(isinstance(h.formatter, JsonFormatter) for h in root.handlers):
        handler = logging.StreamHandler(sys.stdout)
        handler.setFormatter(JsonFormatter())
        root.addHandler(handler)  # leave other handlers alone, e.g. pytest's caplog
    root.setLevel(level.upper())
    # Route uvicorn's own loggers through the JSON handler too.
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        lg = logging.getLogger(name)
        lg.handlers.clear()
        lg.propagate = True
    logging.getLogger("botocore").setLevel(logging.WARNING)
