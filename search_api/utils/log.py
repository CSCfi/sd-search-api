"""Log formats, chosen by LOG_FORMAT, and the audit log.

The audit log is ported from metadata-submitter (`metadata_backend/helpers/logger.py`)
at commit `fdcc8244`, keeping its line formats.
"""

import json
import logging
from datetime import UTC, datetime
from typing import Any, Literal

LogFormat = Literal["TEXT", "JSON"]


def utc_time(record: logging.LogRecord) -> str:
    """Return the record's time in UTC as ISO 8601 with milliseconds, e.g. '2026-10-26T17:42:31.123Z'.

    :param record: The log record.
    :returns: The time.
    """
    utc = datetime.fromtimestamp(record.created, UTC)
    return utc.isoformat(timespec="milliseconds").replace("+00:00", "Z")


class JsonFormatter(logging.Formatter):
    """Format a record as one JSON object, which escapes control characters in its values."""

    def format(self, record: logging.LogRecord) -> str:
        fields: dict[str, Any] = {
            "time": utc_time(record),
            "levelname": record.levelname,
            "name": record.name,
            "message": record.getMessage(),
        }
        if record.exc_info:
            fields["exc_info"] = self.formatException(record.exc_info)
        if record.stack_info:
            fields["stack_info"] = self.formatStack(record.stack_info)
        return json.dumps(fields, default=str)


class AuditFormatter(logging.Formatter):
    """Format an audit record, with the level 'AUDIT', in the text or the JSON format.

    A text line has the fields as key value pairs:

        [2026-10-23T12:46:45.123Z] [AUDIT   ] action="http.request" user_id="user1"
        method="POST" path="/datasets" route="/datasets" status=200 message="POST /datasets 200"

    The example is one line, wrapped here to fit. The values are quoted as JSON, which escapes control
    characters, so request data such as a path cannot start a forged log line. The
    message can contain request data that looks like a field, so it is written last.
    """

    def __init__(self, log_format: LogFormat = "TEXT") -> None:
        super().__init__()
        self.log_format = log_format

    def format(self, record: logging.LogRecord) -> str:
        fields: dict[str, Any] = {
            **record.__dict__.get("audit", {}),
            "message": record.getMessage(),
        }
        if self.log_format == "JSON":
            return json.dumps(
                {"time": utc_time(record), "levelname": "AUDIT", **fields}, default=str
            )
        pairs = " ".join(
            f"{key}={json.dumps(value, default=str)}" for key, value in fields.items()
        )
        return f"[{utc_time(record)}] [AUDIT   ] {pairs}"


# The audit log is always written: its level is fixed, and it does not propagate to the root
# logger, so neither LOG_LEVEL nor the root logger's configuration affects it.
AUDIT = logging.getLogger("audit")
AUDIT.setLevel(logging.INFO)
AUDIT.propagate = False
_audit_handler = logging.StreamHandler()
_audit_handler.setFormatter(AuditFormatter())
AUDIT.addHandler(_audit_handler)


def configure_logging(level: str, log_format: LogFormat) -> None:
    """Configure the root logger, which writes every log but the audit log, and the audit log's format.

    :param level: The level of the root logger.
    :param log_format: 'TEXT', logging's default format, or 'JSON'.
    """
    if log_format == "JSON":
        handler = logging.StreamHandler()
        handler.setFormatter(JsonFormatter())
        logging.basicConfig(level=level, handlers=[handler])
    else:
        logging.basicConfig(level=level)
    _audit_handler.setFormatter(AuditFormatter(log_format))
