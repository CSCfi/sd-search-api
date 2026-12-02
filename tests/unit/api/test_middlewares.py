"""Unit tests for search_api.api.middlewares."""

import logging

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.responses import Response

from search_api.api.middlewares import AuditMiddleware, AuthMiddleware
from search_api.exceptions import SystemException
from search_api.services.access_token import InvalidAccessToken, SigningKeysUnavailable
from search_api.services.auth import RefreshRejected, TokenSet
from search_api.utils.log import AUDIT

PROTECTED_PATH = "/protected"
VALID_TOKEN = "valid-access-token"
RENEWED = TokenSet(access_token=VALID_TOKEN, expires_in=3599, refresh_token="new-rt")


class FakeValidator:
    """Accepts `VALID_TOKEN` as user-1, rejects anything else, or raises `error`."""

    def __init__(self, error: Exception | None = None) -> None:
        self.error = error
        self.seen: list[str] = []

    async def validate(self, token: str) -> str:
        self.seen.append(token)
        if self.error:
            raise self.error
        if token != VALID_TOKEN:
            raise InvalidAccessToken("rejected")
        return "user-1"


class FakeAuthService:
    """Renews any refresh token into `renewed`, or raises `error`; records each one."""

    def __init__(
        self, error: Exception | None = None, renewed: TokenSet = RENEWED
    ) -> None:
        self.error = error
        self.renewed = renewed
        self.refreshed: list[str] = []

    async def refresh_shared(self, refresh_token: str) -> TokenSet:
        self.refreshed.append(refresh_token)
        if self.error:
            raise self.error
        return self.renewed

    def set_session_cookies(self, response: Response, tokens: TokenSet) -> None:
        response.set_cookie("access_token", tokens.access_token)
        response.set_cookie("refresh_token", tokens.refresh_token or "")
        response.headers["Cache-Control"] = "no-store"


async def _run(
    path: str,
    headers: list[tuple[bytes, bytes]] | None = None,
    validator: FakeValidator | None = None,
    auth_service: FakeAuthService | None = None,
) -> tuple[int, bytes, dict, bool]:
    """Send one request through the middleware: status, body, scope, downstream ran."""
    status, body, scope, called, _ = await _run_with_headers(
        path, headers, validator, auth_service
    )
    return status, body, scope, called


async def _run_with_headers(
    path: str,
    headers: list[tuple[bytes, bytes]] | None = None,
    validator: FakeValidator | None = None,
    auth_service: FakeAuthService | None = None,
    downstream_status: int = 200,
    downstream_headers: list[tuple[bytes, bytes]] | None = None,
) -> tuple[int, bytes, dict, bool, list[tuple[bytes, bytes]]]:
    """`_run`, also giving the response headers; the downstream answers as told."""
    called = {"value": False}

    async def app(scope, receive, send):
        called["value"] = True
        await send(
            {
                "type": "http.response.start",
                "status": downstream_status,
                "headers": list(downstream_headers or []),
            }
        )
        await send({"type": "http.response.body", "body": b"ok", "more_body": False})

    async def receive() -> dict:
        return {"type": "http.request", "body": b"", "more_body": False}

    sent: list[dict] = []

    async def send(message):
        sent.append(message)

    scope = {"type": "http", "method": "POST", "path": path, "headers": headers or []}
    middleware = AuthMiddleware(
        app,
        validator or FakeValidator(),  # type: ignore[arg-type]
        auth_service or FakeAuthService(),  # type: ignore[arg-type]
    )
    await middleware(scope, receive, send)

    start = next(m for m in sent if m["type"] == "http.response.start")
    body = b"".join(m["body"] for m in sent if m["type"] == "http.response.body")
    return start["status"], body, scope, called["value"], start["headers"]


def _cookie(token: str, others: str = "") -> list[tuple[bytes, bytes]]:
    return [(b"cookie", f"{others}access_token={token}".encode())]


def _authorization(value: str) -> list[tuple[bytes, bytes]]:
    return [(b"authorization", value.encode())]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "path",
    [
        "/health",
        "/info",
        "/jwk",
        "/login",
        "/callback",
        "/refresh",
        "/logout",
        "/docs",
        "/openapi.json",
        "/redoc",
        "/",
        "/admin",
        "/admin/snomed/refresh",
    ],
)
async def test_public_paths_pass_through_without_token(path):
    validator = FakeValidator()

    status, _, _, called = await _run(path, validator=validator)

    assert called
    assert status == 200
    assert validator.seen == []


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["/adminx", "/refreshx", "/login/extra", "/info/x"])
async def test_lookalikes_of_public_paths_are_protected(path):
    status, _, _, called = await _run(path)

    assert not called
    assert status == 401


@pytest.mark.asyncio
async def test_protected_path_without_token_returns_401_and_skips_downstream():
    status, body, _, called = await _run(PROTECTED_PATH)

    assert not called
    assert status == 401
    assert body == b'{"detail":"Not authenticated."}'


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "headers",
    [
        _cookie(VALID_TOKEN),
        _cookie(VALID_TOKEN, others="theme=dark; "),
        _authorization(f"Bearer {VALID_TOKEN}"),
        _authorization(f"bearer {VALID_TOKEN}"),
    ],
    ids=["cookie", "cookie-among-others", "bearer", "bearer-lowercase"],
)
async def test_valid_token_authenticates_as_its_subject(headers):
    status, _, scope, called = await _run(PROTECTED_PATH, headers)

    assert called
    assert status == 200
    assert scope["state"]["user_id"] == "user-1"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "others",
    ["a b=c; ", "=; ", 'cc_cookie={"categories":["necessary"]}; ', 'x="unterminated; '],
    ids=["space-in-name", "empty-name", "json-value", "unterminated-quote"],
)
async def test_access_token_is_found_beside_a_malformed_cookie(others):
    # Other cookies on the UI's host are not ours to vet: one the strict parser
    # dislikes must not hide the session, or every request is a 401.
    status, _, scope, _ = await _run(PROTECTED_PATH, _cookie(VALID_TOKEN, others))

    assert status == 200
    assert scope["state"]["user_id"] == "user-1"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "value", [f"Basic {VALID_TOKEN}", "Bearer", f"Bearer {VALID_TOKEN} extra", ""]
)
async def test_malformed_authorization_header_is_not_a_token(value):
    validator = FakeValidator()

    status, _, _, called = await _run(PROTECTED_PATH, _authorization(value), validator)

    assert not called
    assert status == 401
    assert validator.seen == []


@pytest.mark.asyncio
async def test_rejected_token_returns_401():
    validator = FakeValidator()

    status, _, _, called = await _run(
        PROTECTED_PATH, _cookie("expired-or-forged"), validator
    )

    assert not called
    assert status == 401
    assert validator.seen == ["expired-or-forged"]


@pytest.mark.asyncio
async def test_cookie_takes_precedence_over_bearer_header():
    validator = FakeValidator()
    headers = _cookie(VALID_TOKEN) + _authorization("Bearer other-token")

    status, _, _, _ = await _run(PROTECTED_PATH, headers, validator)

    assert status == 200
    assert validator.seen == [VALID_TOKEN]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "error",
    [
        SigningKeysUnavailable("OIDC signing keys unreachable."),
        SystemException("OIDC discovery failed."),
    ],
)
async def test_issuer_unreachable_returns_503(error):
    status, body, _, called = await _run(
        PROTECTED_PATH, _cookie(VALID_TOKEN), FakeValidator(error)
    )

    assert not called
    assert status == 503
    assert body == b'{"detail":"Service error."}'


@pytest.mark.asyncio
async def test_unexpected_validation_error_is_not_turned_into_401():
    # A bug must surface, not send the client round /refresh and /login.
    with pytest.raises(RuntimeError):
        await _run(
            PROTECTED_PATH, _cookie(VALID_TOKEN), FakeValidator(RuntimeError("bug"))
        )


@pytest.mark.asyncio
async def test_non_http_scope_passes_through():
    called = {"value": False}

    async def app(scope, receive, send):
        called["value"] = True

    validator = FakeValidator()
    auth_service = FakeAuthService()
    await AuthMiddleware(app, validator, auth_service)({"type": "lifespan"}, None, None)  # type: ignore[arg-type]

    assert called["value"]
    assert validator.seen == []
    assert auth_service.refreshed == []


def _set_cookies(headers: list[tuple[bytes, bytes]]) -> list[str]:
    return [value.decode() for name, value in headers if name == b"set-cookie"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "cookie",
    ["refresh_token=old-rt", "access_token=expired; refresh_token=old-rt"],
    ids=["no-access-token", "invalid-access-token"],
)
async def test_session_is_renewed_inline_from_the_refresh_cookie(cookie):
    validator = FakeValidator()
    auth_service = FakeAuthService()

    status, _, scope, called, headers = await _run_with_headers(
        PROTECTED_PATH, [(b"cookie", cookie.encode())], validator, auth_service
    )

    assert called
    assert status == 200
    assert scope["state"]["user_id"] == "user-1"
    assert auth_service.refreshed == ["old-rt"]
    assert validator.seen[-1] == VALID_TOKEN  # the renewed token, validated
    cookies = _set_cookies(headers)
    assert any(c.startswith(f"access_token={VALID_TOKEN};") for c in cookies)
    assert any(c.startswith("refresh_token=new-rt;") for c in cookies)
    assert (b"cache-control", b"no-store") in headers


@pytest.mark.asyncio
async def test_renewed_cookies_are_set_whatever_the_response():
    # The refresh token the request came with is spent: the new one must reach the
    # browser even on an error, beside the response's own cookies.
    _, _, _, _, headers = await _run_with_headers(
        PROTECTED_PATH,
        [(b"cookie", b"refresh_token=old-rt")],
        downstream_status=404,
        downstream_headers=[
            (b"cache-control", b"max-age=60"),
            (b"set-cookie", b"theme=dark"),
        ],
    )

    cookies = _set_cookies(headers)
    assert "theme=dark" in cookies
    assert any(c.startswith("refresh_token=new-rt;") for c in cookies)
    assert [v for k, v in headers if k == b"cache-control"] == [b"no-store"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "headers",
    [[], _cookie("expired"), _authorization("Bearer expired")],
    ids=["no-token", "invalid-cookie", "invalid-bearer"],
)
async def test_without_a_refresh_cookie_there_is_no_renewal(headers):
    auth_service = FakeAuthService()

    status, _, _, called = await _run(PROTECTED_PATH, headers, None, auth_service)

    assert not called
    assert status == 401
    assert auth_service.refreshed == []


@pytest.mark.asyncio
async def test_valid_access_token_is_not_renewed():
    auth_service = FakeAuthService()
    cookie = [(b"cookie", f"access_token={VALID_TOKEN}; refresh_token=rt".encode())]

    status, _, _, _, headers = await _run_with_headers(
        PROTECTED_PATH, cookie, None, auth_service
    )

    assert status == 200
    assert auth_service.refreshed == []
    assert _set_cookies(headers) == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("auth_service", "expected"),
    [
        (FakeAuthService(RefreshRejected("invalid_grant")), 401),
        (FakeAuthService(renewed=TokenSet("not-accepted", 60, "new-rt")), 401),
        (FakeAuthService(SystemException("unreachable")), 503),
    ],
    ids=["refresh-rejected", "renewed-token-rejected", "provider-unreachable"],
)
async def test_failed_renewal_leaves_the_cookies_alone(auth_service, expected):
    # Another tab may just have been given new cookies: none are set or cleared.
    status, _, _, called, headers = await _run_with_headers(
        PROTECTED_PATH, [(b"cookie", b"refresh_token=rt")], None, auth_service
    )

    assert not called
    assert status == expected
    assert _set_cookies(headers) == []


@pytest.mark.asyncio
async def test_issuer_unreachable_is_503_without_renewal():
    # A renewed token could not be validated either.
    auth_service = FakeAuthService()
    cookie = [(b"cookie", b"access_token=some-token; refresh_token=rt")]

    status, _, _, _ = await _run(
        PROTECTED_PATH,
        cookie,
        FakeValidator(SigningKeysUnavailable("unreachable")),
        auth_service,
    )

    assert status == 503
    assert auth_service.refreshed == []


# Audit.
#


@pytest.fixture
def audit_records():
    """Collect the audit records written during the test."""
    records: list[logging.LogRecord] = []

    class _Collect(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            records.append(record)

    handler = _Collect()
    AUDIT.addHandler(handler)
    yield records
    AUDIT.removeHandler(handler)


def _fields(record: logging.LogRecord) -> dict:
    return {**record.audit, "message": record.getMessage()}


@pytest.fixture
def audited_client() -> TestClient:
    """A client with the audit and authentication middleware, added as main.py adds them."""
    app = FastAPI()
    app.add_middleware(
        AuthMiddleware, validator=FakeValidator(), auth_service=FakeAuthService()
    )
    app.add_middleware(AuditMiddleware)

    @app.get("/items/{item_id}")
    async def get_item(item_id: str) -> dict:
        return {"item_id": item_id}

    @app.get("/fail")
    async def fail() -> dict:
        raise RuntimeError("unexpected")

    @app.get("/health")
    async def health() -> dict:
        return {}

    return TestClient(app, raise_server_exceptions=False)


def test_audit_authenticated_request(audited_client, audit_records):
    response = audited_client.get(
        "/items/item1?q=secret-query",
        headers={"Authorization": f"Bearer {VALID_TOKEN}"},
    )

    assert response.status_code == 200
    [record] = audit_records
    assert _fields(record) == {
        "action": "http.request",
        "user_id": "user-1",
        "message": "GET /items/item1 200",
        "method": "GET",
        "path": "/items/item1",
        "route": "/items/{item_id}",
        "status": 200,
    }


def test_audit_renewed_session(audited_client, audit_records):
    response = audited_client.get(
        "/items/item1", headers={"Cookie": "refresh_token=old-rt"}
    )

    assert response.status_code == 200
    [record] = audit_records
    assert _fields(record) == {
        "action": "http.request",
        "user_id": "user-1",
        "message": "GET /items/item1 200",
        "method": "GET",
        "path": "/items/item1",
        "route": "/items/{item_id}",
        "status": 200,
    }


def test_audit_unauthenticated_request(audited_client, audit_records):
    """A request that fails authentication is audited without a user or a route."""
    response = audited_client.get("/items/item1")

    assert response.status_code == 401
    [record] = audit_records
    assert _fields(record) == {
        "action": "http.request",
        "user_id": None,
        "message": "GET /items/item1 401",
        "method": "GET",
        "path": "/items/item1",
        "route": None,
        "status": 401,
    }


def test_audit_unexpected_error(audited_client, audit_records):
    """A request that raises is audited with the 500 Starlette's error middleware sends."""
    response = audited_client.get(
        "/fail", headers={"Authorization": f"Bearer {VALID_TOKEN}"}
    )

    assert response.status_code == 500
    [record] = audit_records
    assert _fields(record) == {
        "action": "http.request",
        "user_id": "user-1",
        "message": "GET /fail 500",
        "method": "GET",
        "path": "/fail",
        "route": "/fail",
        "status": 500,
    }


def test_audit_skips_health(audited_client, audit_records):
    assert audited_client.get("/health").status_code == 200
    assert audit_records == []
