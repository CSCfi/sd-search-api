"""Unit tests for search_api.utils.log."""

import json
import logging
import sys

from search_api.utils.log import (
    AUDIT,
    AuditFormatter,
    JsonFormatter,
    configure_logging,
)


def _record(message: str, exc_info=None) -> logging.LogRecord:
    record = logging.LogRecord(
        "search_api.x", logging.WARNING, "", 0, message, None, exc_info
    )
    record.created = 0.0
    return record


def test_json_format():
    line = JsonFormatter().format(_record("a\nb"))

    assert "\n" not in line
    assert json.loads(line) == {
        "time": "1970-01-01T00:00:00.000Z",
        "levelname": "WARNING",
        "name": "search_api.x",
        "message": "a\nb",
    }


def test_json_format_exception():
    try:
        raise ValueError("test")
    except ValueError:
        exc_info = sys.exc_info()
    formatter = JsonFormatter()

    line = formatter.format(_record("failed", exc_info))

    assert "\n" not in line
    assert json.loads(line) == {
        "time": "1970-01-01T00:00:00.000Z",
        "levelname": "WARNING",
        "name": "search_api.x",
        "message": "failed",
        # The traceback holds this file's path and line numbers.
        "exc_info": formatter.formatException(exc_info),
    }
    assert "ValueError: test" in json.loads(line)["exc_info"]


# Audit log.
#


def _audit_record(message: str, **audit) -> logging.LogRecord:
    record = logging.LogRecord("audit", logging.INFO, "", 0, message, None, None)
    record.created = 0.0
    record.audit = {"action": "http.request", "user_id": "user-1", **audit}
    return record


def test_audit_text_format():
    line = AuditFormatter().format(_audit_record("GET /x 200", path="/x", status=200))

    assert line == (
        '[1970-01-01T00:00:00.000Z] [AUDIT   ] action="http.request" user_id="user-1"'
        ' path="/x" status=200 message="GET /x 200"'
    )


def test_audit_text_format_escapes_control_characters():
    """A newline in request data cannot start a forged log line."""
    line = AuditFormatter().format(
        _audit_record("GET /x\n[AUDIT] 200", path="/x\n \x9b")
    )

    assert "\n" not in line
    assert " " not in line
    assert "\x9b" not in line


def test_audit_json_format():
    line = AuditFormatter("JSON").format(
        _audit_record("GET /x 200", path="/x", status=200)
    )

    assert json.loads(line) == {
        "time": "1970-01-01T00:00:00.000Z",
        "levelname": "AUDIT",
        "action": "http.request",
        "user_id": "user-1",
        "path": "/x",
        "status": 200,
        "message": "GET /x 200",
    }


def test_configure_logging_sets_audit_format(monkeypatch):
    """configure_logging sets the audit log's format too, since the audit log has its own handler."""
    handler = AUDIT.handlers[0]
    # Do not change the root logger.
    monkeypatch.setattr(logging, "basicConfig", lambda **kwargs: None)
    # Restore the current formatter after the test.
    monkeypatch.setattr(handler, "formatter", handler.formatter)

    # Switch logging to JSON. With basicConfig stubbed, only the audit handler changes.
    configure_logging("INFO", "JSON")

    assert handler.formatter.log_format == "JSON"
