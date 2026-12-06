"""HTTP + WebSocket routes for the matrx-extend Chrome extension.

  * `POST /extension/rpc` — synchronous request/response RPC. Used for
    health, version, capabilities, single tool dispatch.
  * `WS   /extension/ws`  — persistent reverse-push channel. Engine
    sends `extension.invoke` envelopes; extension responds with
    `extension.result`. Heartbeats (`ping`/`pong`) maintain liveness
    and carry the engine's tool-catalog hash so the extension can
    detect catalog drift.

The WS route is dedicated to the extension and SEPARATE from the
existing `/ws` endpoint (which serves the engine's primary tool UI).
This keeps extension session state isolated from the primary UI session
manager — each side can evolve without breaking the other.

Auth: same Bearer-token gate as `/extension/rpc`. Browsers can't set
custom headers on a WS upgrade, so the token rides in the
`bearer.<token>` subprotocol entry beside `matrx.v1` (never `?token=`;
see app/api/bearer.py). Loopback-only enforcement is upstream.
"""

from __future__ import annotations

import json
import time
import uuid
from typing import Any, Dict, Optional
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, Request, WebSocket
from pydantic import BaseModel, Field
from starlette.websockets import WebSocketDisconnect

from app.api.bearer import ws_accept_subprotocol
from app.api.extension_auth import (
    ExtensionPrincipal,
    validate_extension_principal,
    validate_extension_principal_ws,
)
from app.api.extension_bridge_routes import publish_event
from app.api.extension_handlers import HANDLERS
from app.api.extension_metrics import record as record_metric
from app.api.extension_ws_manager import (
    get_registry,
    register_local_browser_session,
    resolve_local_browser_result,
    register_session,
    resolve_pending_future,
    send_to_extension_session,
    unregister_session,
)
from app.services.local_browser_transport import (
    valid_local_browser_document_id,
    valid_terminal_receipt,
)
from app.api.routes import _APP_VERSION
from app.common.system_logger import get_logger
from app.tools.dispatcher import tool_catalog_hash

logger = get_logger()
router = APIRouter(prefix="/extension", tags=["extension"])


class DesktopRpcRequest(BaseModel):
    command: str
    args: Optional[Dict[str, Any]] = Field(default_factory=dict)


class DesktopRpcResponse(BaseModel):
    ok: bool
    data: Optional[Any] = None
    error: Optional[str] = None


@router.post("/rpc", response_model=DesktopRpcResponse)
async def handle_rpc(
    request: DesktopRpcRequest,
    req: Request,
    principal: ExtensionPrincipal = Depends(validate_extension_principal),
) -> DesktopRpcResponse:
    """
    Handle RPC requests from the matrx-extend Chrome extension.

    Dispatches to a handler registered in `app.api.extension_handlers.HANDLERS`.
    Handlers return a JSON-serializable dict that becomes the `data` field of
    the outer envelope on success. Unhandled exceptions inside a handler are
    caught here and surfaced as `ok=False`, with the exception class name
    carried in `data.error_type` for the extension's UX.

    Auth: the upstream `AuthMiddleware` checks Bearer-token presence; this
    route layers on cryptographic Supabase JWT validation via
    `validate_extension_principal`. Missing / invalid / expired tokens
    short-circuit with HTTP 401 before the handler runs.
    """
    logger.info(
        "[extension_routes] Received RPC command: %s (user=%s verified=%s)",
        request.command,
        principal.user_id or "<unverified>",
        principal.verified,
    )
    publish_event("rpc.in", "in", {"command": request.command})

    # Stamp the entry time so we can record latency on every exit branch
    # below — unknown command, handler exception, or success.
    t0 = time.perf_counter()

    handler = HANDLERS.get(request.command)
    if handler is None:
        latency_ms = (time.perf_counter() - t0) * 1000.0
        await record_metric(
            request.command,
            latency_ms,
            ok=False,
            error=f"Unknown command: {request.command}",
        )
        publish_event(
            "rpc.out",
            "out",
            {"command": request.command, "ok": False, "error": "Unknown command"},
        )
        return DesktopRpcResponse(
            ok=False,
            error=f"Unknown command: {request.command}",
        )

    try:
        data = await handler(request.args or {}, req)
        latency_ms = (time.perf_counter() - t0) * 1000.0
        await record_metric(request.command, latency_ms, ok=True)
        publish_event(
            "rpc.out",
            "out",
            {"command": request.command, "ok": True},
        )
        return DesktopRpcResponse(ok=True, data=data)
    except Exception as e:
        latency_ms = (time.perf_counter() - t0) * 1000.0
        await record_metric(
            request.command,
            latency_ms,
            ok=False,
            error=f"{type(e).__name__}: {e}",
        )
        logger.error(
            "[extension_routes] handler %r failed: %s",
            request.command,
            e,
            exc_info=True,
        )
        publish_event(
            "rpc.out",
            "out",
            {
                "command": request.command,
                "ok": False,
                "error": str(e),
                "error_type": type(e).__name__,
            },
        )
        return DesktopRpcResponse(
            ok=False,
            error=str(e),
            data={"error_type": type(e).__name__},
        )


# ---------------------------------------------------------------------------
# /extension/pair — loopback-only pairing bootstrap
# ---------------------------------------------------------------------------


class PairResponse(BaseModel):
    pair_token: str
    engine_version: str
    service: str = "matrx-local"


@router.api_route("/pair", methods=["GET", "POST"], response_model=PairResponse)
async def extension_pair(req: Request) -> PairResponse:
    """Hand the engine's pairing token to a caller on direct loopback.

    This is the zero-touch pairing path for the Chrome extension (and the
    read path for the desktop UI's "pair code" display). No bearer is
    required — the caller may not have any credential yet, and the loopback
    socket is the trust boundary (AuthMiddleware lists this path as
    local-bootstrap). Handing out the token grants nothing that loopback
    presence doesn't already grant; its purpose is to let the extension
    authenticate WITHOUT ever transmitting the user's Supabase JWT
    (matrx-extend audit P1-5).

    Over the Cloudflare tunnel this endpoint is HARD-REJECTED regardless of
    auth: the token must never be fetchable remotely. Remote pairing is a
    manual copy of the code shown in the desktop app's Settings.
    """
    from app.api.remote_auth import headers_indicate_tunnel
    from app.services.pairing import get_or_create_pair_token

    if headers_indicate_tunnel(req.headers):
        await record_metric("pair", 0.0, ok=False, error="rejected over tunnel")
        raise HTTPException(
            status_code=403,
            detail="Pairing is only available on the local machine",
        )

    token = get_or_create_pair_token()
    await record_metric("pair", 0.0, ok=True)
    publish_event("pair", "in", {"method": req.method})
    logger.info(
        "[extension_routes] pairing token issued over loopback (%s)", req.method
    )
    return PairResponse(pair_token=token, engine_version=_APP_VERSION)


# ---------------------------------------------------------------------------
# /extension/ws — persistent reverse-push channel
# ---------------------------------------------------------------------------


def _now_ms() -> int:
    return int(time.time() * 1000)


def _canonical_uuid(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = str(uuid.UUID(value))
    except ValueError:
        return None
    return parsed if parsed == value else None


def _local_browser_result_diagnostic(stage: str) -> None:
    """Emit only a fixed ingress-stage label; result material is private."""
    logger.warning("[extension_routes] local_browser_result stage=%s", stage)


def _build_pong(client_timestamp: Any) -> Dict[str, Any]:
    """Construct the pong envelope.

    Includes the engine version and the current tool-catalog hash so the
    extension can detect catalog drift across reconnects without an
    extra `capabilities` round-trip.
    """
    return {
        "type": "pong",
        "timestamp": _now_ms(),
        "client_timestamp": client_timestamp
        if isinstance(client_timestamp, (int, float))
        else None,
        "engine_version": _APP_VERSION,
        "tool_catalog_hash": tool_catalog_hash(),
    }


@router.websocket("/ws")
async def extension_websocket(websocket: WebSocket) -> None:
    """Engine → extension reverse-push channel.

    Lifecycle:

      1. Validate the Bearer token from the `bearer.<token>` subprotocol
         entry (browsers cannot set Authorization headers on a WS
         upgrade) or the Authorization header. The token's Supabase
         JWT signature + expiry are verified inline before `accept()` —
         missing / invalid / expired tokens close with 1008. When the
         engine is running without a JWT secret AND without
         `SUPABASE_URL`, validation gracefully degrades to a Bearer-
         presence check (loud one-time WARNING) so the loopback-only
         happy path keeps working.
      2. Accept upgrade. Register a session in
         `extension_ws_manager`; the registry mints a UUID `session_id`.
      3. Send a `hello` envelope so the client can confirm connection
         and learn its session_id (useful for diagnostics / multi-tab
         scenarios where one user has multiple offscreen documents).
      4. Read messages forever. Dispatch by `type`:
            - "extension.result" => resolve the matching callId Future
            - "ping"              => respond with `pong`
            - other               => log warning, do not disconnect
      5. On any disconnect (clean or abrupt), unregister the session —
         the registry cancels every pending Future for that session
         with a ConnectionError so awaiting `invoke_extension_tool`
         callers don't hang forever.
    """
    principal = await validate_extension_principal_ws(websocket)
    if principal is None:
        # validate_extension_principal_ws already closed the socket
        # with code 1008 on missing / invalid / expired token.
        return
    token = principal.raw_token

    await websocket.accept(subprotocol=ws_accept_subprotocol(websocket))
    session = register_session(websocket, user_token=token)
    # Track connection start so disconnect can record total duration as a
    # "latency" — gives the metrics page a useful "how long are sessions
    # staying alive?" signal.
    connection_started = time.perf_counter()
    await record_metric("ws:connect", 0.0, ok=True)
    publish_event(
        "ws.open",
        "in",
        {"session_id": session.session_id},
    )

    # Send the hello envelope. Failure here means the socket died during
    # accept — bail out without entering the read loop.
    hello_sent = await session.send(
        {
            "type": "hello",
            "session_id": session.session_id,
            "engine_version": _APP_VERSION,
            "tool_catalog_hash": tool_catalog_hash(),
            "timestamp": _now_ms(),
        }
    )
    if not hello_sent:
        unregister_session(session.session_id)
        return

    try:
        while True:
            raw = await websocket.receive_text()
            try:
                msg = json.loads(raw)
            except json.JSONDecodeError as exc:
                logger.warning(
                    "[extension_ws] invalid JSON session=%s err=%s",
                    session.session_id,
                    exc,
                )
                await record_metric(
                    "ws:message",
                    0.0,
                    ok=False,
                    error=f"invalid JSON: {exc}",
                )
                continue

            msg_t0 = time.perf_counter()
            try:
                keep_open = await _handle_extension_message(session.session_id, msg)
                msg_latency_ms = (time.perf_counter() - msg_t0) * 1000.0
                await record_metric("ws:message", msg_latency_ms, ok=True)
                if not keep_open:
                    # A heartbeat write proved the peer is gone. Leave the
                    # loop so finally unregisters instead of reading a socket
                    # Starlette has already marked disconnected.
                    break
            except Exception as msg_exc:
                msg_latency_ms = (time.perf_counter() - msg_t0) * 1000.0
                await record_metric(
                    "ws:message",
                    msg_latency_ms,
                    ok=False,
                    error=f"{type(msg_exc).__name__}: {msg_exc}",
                )
                raise
    except WebSocketDisconnect as exc:
        # Same classifier as every other WS route in this engine, so one close
        # code can never mean two severities in two log files.
        from app.api.ws_close import classify_ws_close

        close = classify_ws_close(exc.code, exc.reason)
        getattr(logger, close.level)(
            "[extension_ws] session=%s %s", session.session_id, close.summary
        )
    except Exception as exc:
        logger.error(
            "[extension_ws] session=%s read loop crashed: %s",
            session.session_id,
            exc,
            exc_info=True,
        )
    finally:
        connection_duration_ms = (time.perf_counter() - connection_started) * 1000.0
        await record_metric(
            "ws:disconnect",
            connection_duration_ms,
            ok=True,
        )
        unregister_session(session.session_id)
        publish_event(
            "ws.close",
            "in",
            {"session_id": session.session_id, "by": "client-or-error"},
        )


async def _handle_extension_message(session_id: str, msg: Dict[str, Any]) -> bool:
    """Dispatch a single inbound envelope by `type`."""
    msg_type = msg.get("type")

    if msg_type == "local_browser.ready":
        if (
            set(msg) != {"type", "version"}
            or type(msg.get("version")) is not int
            or msg.get("version") != 1
        ):
            return True
        session = get_registry().get(session_id)
        if session is None:
            return False
        from app.services.local_browser_context import get_local_browser_context

        fresh = await get_local_browser_context().refresh()
        if fresh is None or fresh.context.organization_id is None:
            await session.send(
                {
                    "type": "local_browser.register_required",
                    "version": 1,
                    "status": "refused",
                    "reason": "context_unavailable",
                }
            )
            return True
        # A delayed ready cannot advertise a subsequently retired context.
        final = await get_local_browser_context().refresh()
        if (
            final is None
            or final.context != fresh.context
            or final.owner != fresh.owner
        ):
            return True
        return await session.send(
            {
                "type": "local_browser.register_required",
                "version": 1,
                "engine_boot_id": final.context.engine_boot_id,
                "revision": final.context.revision,
            }
        )

    if msg_type == "local_browser.register":
        required = {
            "type",
            "version",
            "engine_boot_id",
            "expected_revision",
            "extension_generation",
            "connection_id",
        }
        engine_boot_id = _canonical_uuid(msg.get("engine_boot_id"))
        expected_revision = msg.get("expected_revision")
        if (
            set(msg) != required
            or type(msg.get("version")) is not int
            or msg.get("version") != 1
            or engine_boot_id is None
            or type(expected_revision) is not int
            or expected_revision < 0
            or expected_revision > 9007199254740991
        ):
            return True
        extension_generation = _canonical_uuid(msg.get("extension_generation"))
        connection_id = _canonical_uuid(msg.get("connection_id"))
        if extension_generation is None or connection_id is None:
            return True
        reply_fields = {
            "engine_boot_id": engine_boot_id,
            "expected_revision": expected_revision,
            "extension_generation": extension_generation,
            "connection_id": connection_id,
        }

        async def reply(*, accepted: bool) -> bool:
            session = get_registry().get(session_id)
            if session is None:
                return False
            return await session.send(
                {
                    "type": "local_browser.registration",
                    "version": 1,
                    "status": "acknowledged" if accepted else "refused",
                    **reply_fields,
                    **({} if accepted else {"reason": "registration_unavailable"}),
                }
            )

        from app.services.cloud_sync.instance_manager import get_instance_manager
        from app.services.local_browser_context import get_local_browser_context

        registry = get_registry()
        original_session = registry.get(session_id)
        authority_revision = registry.local_authority_revision
        first = await get_local_browser_context().refresh()
        if first is None or first.context.organization_id is None:
            return await reply(accepted=False)
        identity = await get_instance_manager().registered_device_identity()
        final = await get_local_browser_context().refresh()
        verified_identity = await get_instance_manager().registered_device_identity()
        freshest = await get_local_browser_context().refresh()
        if (
            registry.local_authority_revision != authority_revision
            or registry.get(session_id) is not original_session
            or original_session is None
            or identity is None
            or verified_identity is None
            or verified_identity != identity
            or final is None
            or freshest is None
            or final.context != first.context
            or final.owner != first.owner
            or freshest.context != first.context
            or freshest.owner != first.owner
            or engine_boot_id != freshest.context.engine_boot_id
            or expected_revision != freshest.context.revision
        ):
            return await reply(accepted=False)
        accepted = register_local_browser_session(
            session_id,
            engine_boot_id=freshest.context.engine_boot_id,
            revision=freshest.context.revision,
            owner=freshest.owner,
            organization_id=freshest.context.organization_id,
            device_id=verified_identity.app_instance_id,
            extension_generation=extension_generation,
            connection_id=connection_id,
        )
        return await reply(accepted=accepted)

    if msg_type == "local_browser.result":
        operation = msg.get("operation")
        status = msg.get("status")
        required = {"type", "version", "call_id", "operation", "status"}
        if status == "acknowledged" and operation == "approve":
            required.add("terminal_receipt")
            if "document" in msg:
                required.add("document")
            receipt = msg.get("terminal_receipt")
            document = msg.get("document")
            receipt_ok = valid_terminal_receipt(receipt)
            if document is not None:
                parsed = (
                    urlsplit(document.get("url", ""))
                    if isinstance(document, dict)
                    else None
                )
                receipt_ok = bool(
                    receipt_ok
                    and isinstance(document, dict)
                    and set(document) == {"url", "document_id"}
                    and isinstance(document.get("url"), str)
                    and valid_local_browser_document_id(document.get("document_id"))
                    and parsed is not None
                    and parsed.scheme in {"http", "https"}
                    and parsed.netloc
                    and not parsed.username
                    and not parsed.password
                    and not parsed.query
                    and not parsed.fragment
                )
        elif status == "acknowledged":
            required.add("receipt")
            valid = {
                "discover": {"accepted"},
                "admit": {"created", "cancelled", "failed"},
                "renew": {"accepted"},
                "cleanup": {"closed", "already_absent", "unconfirmed"},
            }
            receipt_ok = msg.get("receipt") in valid.get(
                operation if isinstance(operation, str) else "", set()
            )
        elif status == "refused":
            required.add("reason")
            receipt_ok = isinstance(msg.get("reason"), str) and msg["reason"] in {
                "context_unavailable",
                "registration_unavailable",
                "authority_refused",
                "rate_limited",
                "transport_unavailable",
                "binding_changed",
                "invalid_request",
                "retry_conflict",
                "discovery_refresh_required",
            }
        else:
            receipt_ok = False
        max_size = (
            8 * 1024 if operation == "approve" and "document" in msg else 4 * 1024
        )
        try:
            encoded = json.dumps(msg, separators=(",", ":"), ensure_ascii=False).encode(
                "utf-8"
            )
        except (TypeError, ValueError, UnicodeError):
            _local_browser_result_diagnostic("invalid_envelope")
            return True
        if len(encoded) > max_size:
            _local_browser_result_diagnostic("oversize")
            return True
        if (
            set(msg) != required
            or type(msg.get("version")) is not int
            or msg.get("version") != 1
            or _canonical_uuid(msg.get("call_id")) is None
            or operation not in {"discover", "admit", "approve", "renew", "cleanup"}
            or not receipt_ok
        ):
            _local_browser_result_diagnostic("invalid_envelope")
            return True
        session = get_registry().get(session_id)
        if session is None:
            _local_browser_result_diagnostic("no_waiter_or_wrong_socket")
            return False
        # The envelope authenticates and correlates this WebSocket reply; transport
        # receipt validators consume only the already-validated result payload.
        result_payload = {
            key: value
            for key, value in msg.items()
            if key not in {"type", "version", "call_id"}
        }
        resolved = resolve_local_browser_result(
            session_id, session.websocket, msg["call_id"], result_payload
        )
        if not resolved:
            _local_browser_result_diagnostic("no_waiter_or_wrong_socket")
        return True

    if msg_type == "extension.result":
        call_id = msg.get("callId")
        if not isinstance(call_id, str):
            logger.warning(
                "[extension_ws] extension.result missing callId session=%s",
                session_id,
            )
            return True
        resolved = resolve_pending_future(call_id, msg)
        publish_event(
            "ws.extension.result",
            "in",
            {
                "session_id": session_id,
                "call_id": call_id,
                "ok": msg.get("ok"),
                "resolved": resolved,
            },
        )
        if not resolved:
            logger.warning(
                "[extension_ws] extension.result for unknown/late callId=%s session=%s",
                call_id,
                session_id,
            )
        return True

    if msg_type == "ping":
        # Heartbeat — respond inline. The send goes through the same
        # session lock as engine-initiated invocations, so frame
        # interleaving is impossible.
        from app.api.extension_ws_manager import touch_session

        session = get_registry().get(session_id)
        if session is None:
            return False
        touch_session(session_id)
        publish_event("ws.ping", "in", {"session_id": session_id})
        return await send_to_extension_session(
            session_id, _build_pong(msg.get("timestamp"))
        )

    if msg_type == "extension.identify":
        from app.api.extension_ws_manager import identify_session

        extension_id = msg.get("extension_id")
        extension_version = msg.get("extension_version")
        extension_name = msg.get("extension_name")
        if not all(
            isinstance(value, str) and 0 < len(value) <= 256
            for value in (extension_id, extension_version, extension_name)
        ):
            logger.warning(
                "[extension_ws] invalid extension.identify session=%s", session_id
            )
            return True
        assert isinstance(extension_id, str)
        assert isinstance(extension_version, str)
        assert isinstance(extension_name, str)
        identified = identify_session(
            session_id,
            extension_id=extension_id,
            extension_version=extension_version,
            extension_name=extension_name,
        )
        publish_event(
            "ws.identify",
            "in",
            {
                "session_id": session_id,
                "extension_id": extension_id,
                "extension_version": extension_version,
                "identified": identified,
            },
        )
        return True

    logger.warning(
        "[extension_ws] unknown message type=%r session=%s",
        msg_type,
        session_id,
    )
    return True
