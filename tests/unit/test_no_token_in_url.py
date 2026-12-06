"""A session token in a URL is never accepted (CASA AL1 2.1.1).

A query string lands in access logs, proxy logs, browser history and Referer
headers, so the engine reads a bearer ONLY from the Authorization header (HTTP
and SSE) or, for a browser WebSocket upgrade, from the `bearer.<token>`
subprotocol entry beside `matrx.v1` (app/api/bearer.py). These tests fail if
any surface starts accepting `?token=` again, and prove the header doors the
moved callers use still authenticate.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

TOKEN = "test-session-token"
# An authenticated, cheap, non-public route behind AuthMiddleware.
HTTP_ROUTE = "/logs/access"


@pytest.fixture(scope="module")
def client() -> TestClient:
    from app.main import app

    # No context manager: lifespan must not start engine services.
    return TestClient(app)


def test_http_query_token_is_refused(client: TestClient) -> None:
    r = client.get(f"{HTTP_ROUTE}?token={TOKEN}")
    assert r.status_code == 401, r.text[:200]


def test_http_header_bearer_still_authenticates(client: TestClient) -> None:
    r = client.get(HTTP_ROUTE, headers={"Authorization": f"Bearer {TOKEN}"})
    assert r.status_code == 200, r.text[:200]


def test_sse_query_token_is_refused(client: TestClient) -> None:
    # The SSE routes the desktop used to open with EventSource(url?token=).
    for path in ("/logs/stream", "/logs/access/stream", "/downloads/stream"):
        r = client.get(f"{path}?token={TOKEN}")
        assert r.status_code == 401, (path, r.status_code)


def test_ai_stream_ignores_query_token() -> None:
    import inspect

    import app.api.ai_routes as ai_routes

    assert 'query_params.get("token")' not in inspect.getsource(ai_routes)


def test_ws_query_token_is_refused(client: TestClient) -> None:
    for path in ("/ws", "/extension/ws", "/extension/bridge-events"):
        with pytest.raises(WebSocketDisconnect) as exc:
            with client.websocket_connect(f"{path}?token={TOKEN}") as ws:
                ws.receive_text()
        assert exc.value.code == 1008, (path, exc.value.code)


def test_ws_bearer_subprotocol_authenticates_and_echoes_only_matrx_v1(
    client: TestClient,
) -> None:
    with client.websocket_connect(
        "/ws", subprotocols=["matrx.v1", f"bearer.{TOKEN}"]
    ) as ws:
        assert ws.accepted_subprotocol == "matrx.v1"


def test_ws_authorization_header_still_authenticates(client: TestClient) -> None:
    with client.websocket_connect(
        "/ws", headers={"Authorization": f"Bearer {TOKEN}"}
    ) as ws:
        assert ws.accepted_subprotocol is None


def test_bearer_helpers() -> None:
    from starlette.datastructures import Headers

    from app.api.bearer import bearer_from_headers

    assert bearer_from_headers(Headers({"authorization": "Bearer abc"})) == "abc"
    assert bearer_from_headers(Headers({})) is None


def test_no_engine_code_reads_a_token_from_the_query_string() -> None:
    app_dir = Path(__file__).resolve().parents[2] / "app"
    pattern = re.compile(
        r"query_params(\.get\(|\[)\s*['\"](token|access_token|jwt|bearer)['\"]"
    )
    offenders = [
        str(p.relative_to(app_dir.parent))
        for p in app_dir.rglob("*.py")
        if pattern.search(p.read_text(encoding="utf-8", errors="ignore"))
    ]
    assert offenders == [], offenders
