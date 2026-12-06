"""The one place the engine reads a caller's bearer credential.

A credential never rides in a URL (CASA AL1 2.1.1): a query string lands in
access logs, proxy logs, browser history and Referer headers. So:

* HTTP (including SSE): only the ``Authorization: Bearer <token>`` header.
  Clients stream SSE with ``fetch`` + headers (the generated ``@ai-matrx/api``
  SSE operations), never ``EventSource(url?token=)``.
* WebSocket: the ``Authorization`` header (non-browser clients), or — because a
  browser cannot set headers on an upgrade — the platform's subprotocol pair
  from ``@ai-matrx/desktop-protocol`` (``wire.ts``): the client offers
  ``["matrx.v1", "bearer.<token>"]`` and the server echoes only ``matrx.v1``
  (:func:`ws_accept_subprotocol`). The ``Sec-WebSocket-Protocol`` header is a
  request header, so it never appears in a URL.

A ``?token=`` query parameter is ignored everywhere; a request carrying only
that is unauthenticated.
"""

from __future__ import annotations

from typing import Mapping, Optional

from starlette.websockets import WebSocket

#: The platform WebSocket subprotocol (``@ai-matrx/desktop-protocol`` SUBPROTOCOL).
SUBPROTOCOL = "matrx.v1"
#: Prefix of the subprotocol entry that carries the bearer (``BEARER_PREFIX``).
BEARER_PREFIX = "bearer."


def bearer_from_headers(headers: Mapping[str, str]) -> Optional[str]:
    """The token from ``Authorization: Bearer <token>``, else ``None``."""
    auth = headers.get("authorization", "") or ""
    if auth.lower().startswith("bearer "):
        return auth[7:].strip() or None
    return None


def _offered_subprotocols(websocket: WebSocket) -> list[str]:
    raw = websocket.headers.get("sec-websocket-protocol", "") or ""
    return [p.strip() for p in raw.split(",") if p.strip()]


def bearer_from_websocket(websocket: WebSocket) -> Optional[str]:
    """The token from the ``Authorization`` header, else from a
    ``bearer.<token>`` subprotocol entry, else ``None``."""
    header = bearer_from_headers(websocket.headers)
    if header:
        return header
    for proto in _offered_subprotocols(websocket):
        if proto.startswith(BEARER_PREFIX):
            token = proto[len(BEARER_PREFIX):].strip()
            if token:
                return token
    return None


def ws_accept_subprotocol(websocket: WebSocket) -> Optional[str]:
    """The subprotocol to echo on ``accept()``: ``matrx.v1`` when the client
    offered it (a browser drops the connection if an offered subprotocol is
    not echoed), else ``None``. The bearer entry is never echoed."""
    return SUBPROTOCOL if SUBPROTOCOL in _offered_subprotocols(websocket) else None
