"""Bidirectional sync engine for the chat.* canonical mirror.

One sync spine, same shape as the notes engine (documents/sync_engine.py):
an engine-owned background loop asks the sync daemon for credentials
every tick, pushes the sync_queue outbox, then pulls
incremental changes per table with checkpoints in sync_meta.

Doctrine (docs/SYNC_CONTRACT.md):
- Chat rows are append-mostly. Pulls use timestamp LWW, while pushes use
  optimistic concurrency on the cloud ``version`` column.  A stale desktop
  can update only explicitly desktop-authored columns and never blind-upserts
  a whole cloud row. Message rows are never destroyed — deletions travel as
  ``deleted_at`` tombstones in both directions.
- Loud failures: a permission/404 error from the cloud is an ERROR naming the
  table, never a silent skip.
- Every organization-scoped write carries ``organization_id`` explicitly.
  Child rows copy the authoritatively loaded conversation org into the final
  payload before HTTP; a missing parent or org is dead-lettered locally.
- The cloud stamps actor/version columns (created_by, updated_by, version);
  pushes strip those cloud-owned fields.

Checkpoints: sync_meta rows keyed ``chat.<table>``; the keyset cursor
(cursor timestamp + pk of the last applied row) is stored as JSON in
``sync_meta.last_hash``.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
from datetime import datetime, timezone
from typing import Any

from app.common.system_logger import get_logger
from app.services.chat_sync.client import ChatSyncHTTPError, SupabaseChatClient
from app.services.local_db.database import get_db
from app.services.local_db.mirror_codec import decode_remote_row, encode_local_row
from app.services.local_db.mirror_schema import MIRROR_TABLES, WITHHELD_MIRROR_COLUMNS
from app.services.local_db.repositories import SyncMetaRepo, TokenRepo

logger = get_logger()

_SCHEMA = "chat"

# Defense in depth beyond generate_mirror_schema.py: these owner-only raw
# provider ledgers may contain secrets and must never be pulled or pushed by
# generic chat sync even if somebody checks in a malformed generated mirror.
_OWNER_ONLY_RAW_TABLES = frozenset({"coding_session", "coding_session_entry"})

# Parents before children — RLS on child tables authorizes through the
# conversation row, so it must exist in the cloud first.
_PUSH_ORDER = [
    "conversation",
    "user_request",
    "message",
    "request",
    "tool_call",
    "media",
    "artifact",
]

# Explicit desktop-authoring boundary.  Pulling a column into SQLite does not
# grant the desktop permission to publish it back.  This is deliberately an
# allowlist (not a denylist) so newly-added server ledger columns remain
# cloud-only until a local writer intentionally adopts them.
#
# ``organization_id`` is tenant identity, not an actor/audit column.  It must
# appear on every organization-scoped payload.  ``user_id`` was the legacy
# owner on the chat component tables and is being dropped; its canonical
# replacement ``created_by`` is stamped cloud-side by ``platform._stamp_actor``
# on insert, so publishing either one is a legacy write.  Same for
# ``project_id``: a feature table may not carry a project FK.
_PUSH_COLUMNS: dict[str, frozenset[str]] = {
    "conversation": frozenset(
        {
            "id", "title", "system_instruction", "config", "status",
            "message_count", "forked_from_id", "forked_at_position",
            "created_at", "deleted_at", "metadata", "last_model_id",
            "parent_conversation_id", "variables", "overrides", "description",
            "keywords", "task_id", "source_app", "source_feature",
            "organization_id",
            "is_ephemeral", "initial_agent_id", "initial_agent_version_id",
            "is_favorite", "cache_state", "last_context_breakdown",
            "last_request_status", "last_request_id", "exclude_from_kg",
            "conversation_type",
        }
    ),
    "user_request": frozenset(
        {
            "id", "status", "source_app", "source_feature",
            "metadata", "error", "finish_reason", "agent_id", "agent_version_id",
            "created_at", "completed_at", "last_activity_at", "deleted_at",
            "api_duration_ms", "tool_duration_ms", "total_duration_ms",
            "total_input_tokens", "total_output_tokens", "total_cached_tokens",
            "total_tokens", "total_cost", "iterations", "total_tool_calls",
            "organization_id",
        }
    ),
    "message": frozenset(
        {
            "id", "conversation_id", "role", "position", "status", "content",
            "content_history", "user_content", "metadata", "model_context",
            "error", "source", "is_visible_to_user", "is_visible_to_model",
            "content_chars", "tool_results_chars", "agent_id", "voice",
            "created_at", "deleted_at", "organization_id",
        }
    ),
    "request": frozenset(
        {
            "id", "user_request_id", "conversation_id", "provider", "iteration",
            "input_tokens", "output_tokens", "cached_tokens", "total_tokens",
            "cost", "api_duration_ms", "tool_duration_ms", "total_duration_ms",
            "tool_calls_count", "tool_calls_details", "finish_reason",
            "response_id", "metadata", "ai_model_id", "raw_usage",
            "trim_summary", "status", "error", "execution_kind", "execution_id",
            "created_at", "deleted_at", "organization_id",
        }
    ),
    "tool_call": frozenset(
        {
            "id", "conversation_id", "user_request_id", "message_id",
            "tool_name", "tool_name_as_called", "tool_type", "call_id", "arguments",
            "status", "success", "is_error", "output", "output_preview",
            "output_type", "output_chars", "error_message", "error_type",
            "started_at", "completed_at", "duration_ms", "cost_usd", "input_tokens",
            "output_tokens", "total_tokens", "iteration", "parent_call_id",
            "retry_count", "execution_events", "metadata", "is_client_delegated",
            "fault_domain", "file_path", "runtime_execution_id", "persist_key",
            "value_ref_key", "model_stub_at", "created_at", "deleted_at",
            "organization_id",
        }
    ),
    "media": frozenset(
        {
            "id", "conversation_id", "kind", "url", "file_uri",
            "mime_type", "file_size_bytes", "metadata", "created_at", "deleted_at",
            "organization_id",
        }
    ),
    "artifact": frozenset(
        {
            "id", "message_id", "conversation_id",
            "task_id", "artifact_type", "status", "external_system", "external_id",
            "external_url", "title", "description", "thumbnail_url", "metadata",
            "canvas_item_id", "source_system", "source_id", "artifact_index",
            "created_at", "deleted_at", "organization_id",
        }
    ),
}

_CONVERSATION_ORG_CHILDREN = frozenset(
    {"user_request", "message", "request", "tool_call", "media", "artifact"}
)

DEFAULT_INTERVAL = int(os.getenv("MATRX_CHAT_SYNC_INTERVAL", "300"))
# Cloud columns this build cannot store, reported ONCE per (table, column).
#
# 🚨 A PER-ROW WARNING IS NOT AN ALERT (SR-10, 2026-09-11 → 09-14). This line
# fired 8,566 times in 72 hours — 5,682 for chat.request_snapshot and 2,884 for
# chat.tool_trace — and every one of them said the same five column names. The
# volume did not make it louder, it made it invisible: it buried the rest of
# system.log and still nothing outside the log file ever knew that real cloud
# values were being dropped. So: state it once, at ERROR (values ARE being
# lost, that is not a warning), name the remedy, and count the rest.
_reported_snapshot_drift: dict[str, set[str]] = {}
_snapshot_drift_rows: dict[str, int] = {}
_reported_hydration_missing: dict[str, set[str]] = {}


def snapshot_drift_state() -> dict[str, dict[str, object]]:
    """What this engine run has dropped, for /admin/status and diagnostics.

    Nothing fails silently: the count keeps accruing after the one ERROR, so a
    status surface can say "8,566 rows, five columns" instead of nothing.
    """
    return {
        table: {"columns": sorted(cols), "rows": _snapshot_drift_rows.get(table, 0)}
        for table, cols in _reported_snapshot_drift.items()
    }


def _report_snapshot_drift(table: str, unknown: list[str]) -> None:
    seen = _reported_snapshot_drift.setdefault(table, set())
    _snapshot_drift_rows[table] = _snapshot_drift_rows.get(table, 0) + 1
    fresh = sorted(set(unknown) - seen)
    if not fresh:
        return
    seen.update(fresh)
    logger.error(
        "[chat_sync] chat.%s: the cloud sends %s and this build has no column for "
        "them, so those values are NOT being stored locally (every pulled row of "
        "this table, silently, until fixed). WHAT TO DO: refresh "
        "schema_mirror/description/ (scripts/refresh_mirror_snapshot.py), run "
        "scripts/generate_mirror_schema.py, and ship it — "
        "scripts/check_mirror_snapshot_drift.py finds this before release. "
        "Reported once per column; the row count keeps accruing in "
        "chat_sync.snapshot_drift_state().",
        table, fresh,
    )


def _report_hydration_missing(table: str, columns: list[str]) -> None:
    """Say once when a marked field is absent from a purported cloud row."""
    seen = _reported_hydration_missing.setdefault(table, set())
    fresh = sorted(set(columns) - seen)
    if not fresh:
        return
    seen.update(fresh)
    logger.error(
        "[chat_sync] hydration for chat.%s could not recover %s because the cloud "
        "row omitted them; preserving the marker until the canonical snapshot/cloud "
        "contract is corrected",
        table,
        fresh,
    )


_PULL_PAGE_SIZE = 500
_MAX_PAGES_PER_TABLE = 20
_PUSH_BATCH = 50
_PUSH_LIMIT_PER_CYCLE = 1000

_HYDRATION_MARKER_PREFIX = "column_hydration:"
_HYDRATION_CURSOR_PREFIX = "column_hydration_cursor:"


_DEAD_LETTER_ATTEMPTS = 5

_UUID_RE = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)


def _looks_like_uuid(value: str) -> bool:
    return bool(_UUID_RE.match(value or ""))


def _parse_ts(value: Any) -> datetime | None:
    if not value or not isinstance(value, str):
        return None
    try:
        raw = value.replace("Z", "+00:00").replace(" ", "T", 1)
        dt = datetime.fromisoformat(raw)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except ValueError:
        return None


_CREDENTIAL_METADATA_KEYS = frozenset(
    {
        "access_token",
        "refresh_token",
        "authorization",
        "bearer_token",
        "id_token",
        "jwt",
    }
)


def _scrub_credentials(value: Any) -> tuple[Any, int]:
    if isinstance(value, dict):
        cleaned: dict[Any, Any] = {}
        removed = 0
        for key, item in value.items():
            if str(key).lower() in _CREDENTIAL_METADATA_KEYS:
                removed += 1
                continue
            cleaned_item, child_removed = _scrub_credentials(item)
            cleaned[key] = cleaned_item
            removed += child_removed
        return cleaned, removed
    if isinstance(value, list):
        cleaned_list: list[Any] = []
        removed = 0
        for item in value:
            cleaned_item, child_removed = _scrub_credentials(item)
            cleaned_list.append(cleaned_item)
            removed += child_removed
        return cleaned_list, removed
    return value, 0


def _normalize_outbound_payload(
    table: str,
    payload: dict[str, Any],
) -> dict[str, Any]:
    """Repair legacy local vocabulary and enforce the cloud metadata boundary."""
    normalized = dict(payload)
    if table == "conversation":
        # The row access column is never pushed (access-ladder T-13): chat.conversation is
        # a Private table, so the cloud carries no row control for it at all.
        normalized.pop("visibility", None)
        if normalized.get("source_app") == "matrx_local":
            normalized["source_app"] = "matrx-local"

    if "metadata" in normalized:
        cleaned, removed = _scrub_credentials(normalized["metadata"])
        normalized["metadata"] = cleaned
        if removed:
            logger.warning(
                "[chat_sync] removed %d credential field(s) from outbound "
                "chat.%s metadata",
                removed,
                table,
            )
    return normalized


def _shape_compatible_batches(
    payloads: list[tuple[dict[str, Any], dict[str, Any], int | None]],
    batch_size: int,
) -> list[list[tuple[dict[str, Any], dict[str, Any], int | None]]]:
    """Group PostgREST upserts by identical object keys.

    PostgREST rejects a JSON array when its objects have different key sets
    (PGRST102). Mirror encoding intentionally omits ``None`` values, so rows
    from the same table routinely have different shapes. Grouping retains the
    merge semantics without turning every healthy push into an error/retry
    cycle.
    """
    by_shape: dict[
        tuple[str, ...], list[tuple[dict[str, Any], dict[str, Any], int | None]]
    ] = {}
    for item in payloads:
        shape = tuple(sorted(item[1]))
        by_shape.setdefault(shape, []).append(item)

    batches: list[list[tuple[dict[str, Any], dict[str, Any], int | None]]] = []
    for items in by_shape.values():
        for index in range(0, len(items), batch_size):
            batches.append(items[index : index + batch_size])
    return batches


class _ChatSyncConflict(ChatSyncHTTPError):
    """A guarded push found a different cloud row; carries its preserved copy."""

    def __init__(
        self, table: str, row_id: str, remote: dict[str, Any]
    ) -> None:
        self.remote = remote
        super().__init__(
            "PATCH",
            table,
            409,
            f"optimistic-concurrency conflict for {row_id}",
        )


class ChatSyncEngine:
    """Push the outbox, pull incremental changes, keep the mirror converged."""

    def __init__(self) -> None:
        self._client = SupabaseChatClient()
        self._meta = SyncMetaRepo()
        self._user_id: str | None = None
        self._sync_lock = asyncio.Lock()
        self._auto_task: asyncio.Task | None = None
        self._auto_stop = asyncio.Event()
        self._auto_last_skip_reason: str | None = None
        self._interval = DEFAULT_INTERVAL
        self._last_cycle: dict[str, Any] = {}
        self._warned_no_cursor: dict[str, bool] = {}

    # ------------------------------------------------------------------
    # Configuration
    # ------------------------------------------------------------------

    def configure(self, user_id: str, jwt: str) -> None:
        self._user_id = user_id
        self._client.set_jwt(jwt)

    @property
    def is_configured(self) -> bool:
        return bool(self._user_id and self._client.available)

    # ------------------------------------------------------------------
    # Full cycle
    # ------------------------------------------------------------------

    async def sync_cycle(self) -> dict[str, Any]:
        """One push + pull pass. Returns a summary dict."""
        if not self.is_configured:
            raise RuntimeError("chat sync engine not configured (no user/JWT)")
        async with self._sync_lock:
            # PULL FIRST. Push is an unconditional upsert (the cloud has no
            # row-version predicate), so the only LWW the cloud gets is what
            # we enforce here: learn the cloud's newer rows first — the apply
            # guard keeps genuinely-newer local pending edits — and only then
            # push what is still pending. Push-first would let a device that
            # was offline for a week blindly clobber a week of cloud edits.
            pulled = await self._pull_changes()
            pushed = await self._push_pending()
        summary = {
            "pushed": pushed,
            "pulled": pulled,
            "at": datetime.now(timezone.utc).isoformat(),
        }
        self._last_cycle = summary
        return summary

    async def configure_from_persisted_token(self) -> bool:
        """Refresh sync credentials from the desktop's durable auth token."""
        repo = TokenRepo()
        row = await repo.get()
        if not row or not row.get("access_token") or not row.get("user_id"):
            return False
        if repo.is_expired(row):
            return False
        self.configure(str(row["user_id"]), str(row["access_token"]))
        return True

    async def flush_pending(self) -> dict[str, Any]:
        """Push local chat writes immediately without waiting for the timer.

        AI turns use this before their terminal completion event so the web
        route can resolve the new canonical conversation as soon as it promotes
        from ``/chat/new`` to ``/chat/{id}``.
        """
        if not await self.configure_from_persisted_token():
            raise RuntimeError("chat sync engine not configured (no valid user/JWT)")
        async with self._sync_lock:
            pushed = await self._push_pending()
        return pushed

    async def hydrate_conversation(self, conversation_id: str) -> bool:
        """Pull one cloud conversation and its history into the local mirror.

        The periodic keyset pull is intentionally eventual. An interactive
        continuation cannot wait up to five minutes, and a cursor may already
        be past an older conversation, so this lookup is exact and RLS-scoped.
        """
        if not _looks_like_uuid(conversation_id):
            return False
        if not await self.configure_from_persisted_token():
            raise RuntimeError("chat sync engine not configured (no valid user/JWT)")

        async with self._sync_lock:
            rows = await self._client.get_rows(
                "conversation",
                params={"id": f"eq.{conversation_id}", "limit": "1"},
            )
            if not rows:
                return False

            await self._apply_remote_row("conversation", rows[0], source="pull")
            messages = await self._client.get_rows(
                "message",
                params={
                    "conversation_id": f"eq.{conversation_id}",
                    "order": "position.asc,created_at.asc,id.asc",
                    "limit": "5000",
                },
            )
            for row in messages:
                await self._apply_remote_row("message", row, source="pull")
            await get_db().commit()

        logger.info(
            "[chat_sync] targeted hydration complete conversation=%s messages=%d",
            conversation_id,
            len(messages),
        )
        return True

    # ------------------------------------------------------------------
    # Outbound — drain the outbox
    # ------------------------------------------------------------------

    async def _push_pending(self) -> dict[str, Any]:
        db = get_db()
        rows = await db.fetchall(
            "SELECT id, entity_type, entity_id, attempts FROM sync_queue "
            "WHERE entity_type LIKE 'chat.%' AND action = 'upsert' "
            "ORDER BY created_at LIMIT ?",
            (_PUSH_LIMIT_PER_CYCLE,),
        )
        if not rows:
            return {"sent": 0, "failed": 0}

        by_table: dict[str, list[dict[str, Any]]] = {}
        for r in rows:
            table = r["entity_type"].split(".", 1)[1]
            by_table.setdefault(table, []).append(dict(r))

        known = set(MIRROR_TABLES[_SCHEMA]) - _OWNER_ONLY_RAW_TABLES
        ordered = [t for t in _PUSH_ORDER if t in by_table] + sorted(
            t for t in by_table if t not in _PUSH_ORDER
        )

        sent = failed = 0
        for table in ordered:
            entries = by_table[table]
            if table not in known:
                logger.error(
                    "[chat_sync] outbox references unknown table chat.%s (%d rows) — "
                    "snapshot stale? Entries left in queue.",
                    table, len(entries),
                )
                failed += len(entries)
                continue
            try:
                s, f = await self._push_table(table, entries)
                sent += s
                failed += f
            except ChatSyncHTTPError as exc:
                if exc.is_auth:
                    logger.error(
                        "[chat_sync] PUSH ABORTED — cloud rejected our JWT on chat.%s "
                        "(HTTP %s). Waiting for a fresh token.",
                        table, exc.status_code,
                    )
                    failed += len(entries)
                    break
                logger.error("[chat_sync] push chat.%s failed: %s", table, exc)
                failed += len(entries)
        return {"sent": sent, "failed": failed}

    async def _push_table(self, table: str, entries: list[dict[str, Any]]) -> tuple[int, int]:
        db = get_db()
        spec = MIRROR_TABLES[_SCHEMA][table]
        pk = spec["pk"][0]

        sent = failed = 0
        allowed = _PUSH_COLUMNS.get(table)
        if allowed is None:
            logger.error(
                "[chat_sync] chat.%s has no desktop push-column contract — "
                "entries left queued instead of risking a blind write",
                table,
            )
            return 0, len(entries)

        payloads: list[
            tuple[dict[str, Any], dict[str, Any], int | None]
        ] = []  # (queue_row, projected payload, expected cloud version)
        for entry in entries:
            entity_id = entry["entity_id"]
            if not _looks_like_uuid(entity_id):
                # Legacy localStorage-era ids (`<epoch>-<rand>`) can never
                # land in a uuid-typed cloud column — dead-letter instead of
                # retrying a guaranteed 22P02 forever. The row stays local.
                logger.error(
                    "[chat_sync] chat.%s id %r is not a UUID — cloud cannot store "
                    "it; DEAD-LETTERED (row remains local-only)",
                    table, entity_id,
                )
                await self._dead_letter(entry["id"])
                failed += 1
                continue
            local = await db.fetchone(
                f'SELECT * FROM "{_SCHEMA}"."{table}" WHERE "{pk}" = ?',
                (entity_id,),
            )
            if local is None:
                logger.warning(
                    "[chat_sync] outbox row for chat.%s %s has no local row — dropping",
                    table, entity_id,
                )
                await self._meta.remove_from_queue(entry["id"])
                continue
            local_row = dict(local)
            # Never push rows attributed to a DIFFERENT user (shared rows
            # pulled under this user's RLS, or rows from a previous account
            # on this machine). Pushing them either RLS-403s forever or, on
            # insert, re-attributes another user's content to this account.
            owner = local_row.get("created_by")
            if owner and self._user_id and owner != self._user_id:
                logger.error(
                    "[chat_sync] chat.%s %s belongs to user %s (signed in: %s) — "
                    "DEAD-LETTERED, not pushed. Local edits to other users' rows "
                    "do not sync from this device.",
                    table, entity_id, owner, self._user_id,
                )
                await self._dead_letter(entry["id"])
                failed += 1
                continue
            strip = frozenset(spec["columns"]) - allowed
            payload = encode_local_row(_SCHEMA, table, local_row, strip=strip)
            payload = _normalize_outbound_payload(table, payload)
            org_error = await self._apply_authoritative_organization(
                table, local_row, payload
            )
            if org_error is not None:
                logger.error(
                    "[chat_sync] REFUSED outbound chat.%s id=%s — %s; "
                    "DEAD-LETTERED before HTTP",
                    table,
                    entity_id,
                    org_error,
                )
                await self._dead_letter(entry["id"])
                failed += 1
                continue
            if not payload.get(pk):
                logger.error(
                    "[chat_sync] chat.%s %s projection omitted its primary key — "
                    "entries left queued",
                    table,
                    entity_id,
                )
                failed += 1
                continue
            raw_version = local_row.get("version")
            expected_version = (
                int(raw_version) if raw_version is not None and "version" in spec["columns"] else None
            )
            payloads.append((entry, payload, expected_version))

        for batch in _shape_compatible_batches(payloads, _PUSH_BATCH):
            batch_insert_failed = False
            try:
                # Most pending rows are newly-created messages/tool calls. A
                # batched insert-ignore keeps that hot path efficient while
                # guaranteeing an existing cloud row is never modified.
                inserted = await self._client.insert_rows_if_absent(
                    table, [payload for _, payload, _ in batch], pk_col=pk
                )
            except ChatSyncHTTPError as exc:
                if exc.is_auth:
                    raise
                batch_insert_failed = True
                inserted = []
                logger.error(
                    "[chat_sync] batch push to chat.%s failed (HTTP %s) — retrying "
                    "rows individually: %s",
                    table, exc.status_code, exc.body,
                )

            inserted_by_id = {str(row.get(pk)): row for row in inserted}
            for entry, payload, expected_version in batch:
                try:
                    row_id = str(payload[pk])
                    returned = inserted_by_id.get(row_id)
                    if returned is None:
                        if batch_insert_failed:
                            returned = await self._write_one_row(
                                table,
                                pk,
                                payload,
                                expected_version,
                            )
                        else:
                            returned = await self._update_existing_row(
                                table,
                                pk,
                                row_id,
                                payload,
                                expected_version,
                            )
                    await self._accept_push_success(table, entry, returned)
                    sent += 1
                except ChatSyncHTTPError as row_exc:
                    if row_exc.is_auth:
                        raise
                    failed += 1
                    attempts = entry["attempts"] + 1
                    await self._meta.increment_attempts(entry["id"])
                    if isinstance(row_exc, _ChatSyncConflict):
                        await self._preserve_push_conflict(
                            entry["id"], payload, row_exc.remote
                        )
                    logger.error(
                        "[chat_sync] PUSH FAILED chat.%s id=%s attempts=%d "
                        "HTTP %s: %s",
                        table, entry["entity_id"], attempts,
                        row_exc.status_code, row_exc.body,
                    )
                    # Permanent payload errors eventually dead-letter. Generic
                    # 409s remain retryable; only a proven two-copy conflict
                    # is frozen above.
                    if row_exc.is_permanent and row_exc.status_code != 409 and attempts >= _DEAD_LETTER_ATTEMPTS:
                        logger.error(
                            "[chat_sync] chat.%s id=%s DEAD-LETTERED after %d "
                            "permanent failures — inspect via /chat/mirror/status",
                            table, entry["entity_id"], attempts,
                        )
                        await self._dead_letter(entry["id"])
        if failed:
            await self._meta.set_last_sync(
                f"{_SCHEMA}.{table}",
                status="error",
                last_hash=await self._current_cursor_json(f"{_SCHEMA}.{table}"),
                error_message=f"push: {failed} row(s) failed this cycle",
            )
        return sent, failed

    async def _apply_authoritative_organization(
        self,
        table: str,
        local_row: dict[str, Any],
        payload: dict[str, Any],
    ) -> str | None:
        """Put authoritative org provenance on the final outbound payload.

        Conversations already carry the request-selected organization.  The
        six locally-authored child families derive their organization from
        that exact conversation row before HTTP.  This is deliberately a
        fail-closed projection boundary: the database is never asked to infer
        tenant identity from a parent or actor.
        """
        if table == "conversation":
            organization_id = payload.get("organization_id")
            if not isinstance(organization_id, str) or not _looks_like_uuid(
                organization_id
            ):
                return "conversation has no valid explicit organization_id"
            return None

        if table not in _CONVERSATION_ORG_CHILDREN:
            return None

        conversation_id = await self._conversation_id_for_child(table, local_row)
        if not conversation_id or not _looks_like_uuid(conversation_id):
            return "child has no valid authoritative conversation parent"

        db = get_db()
        conversation = await db.fetchone(
            "SELECT organization_id FROM chat.conversation WHERE id = ?",
            (conversation_id,),
        )
        if conversation is None:
            return f"authoritative conversation {conversation_id} is missing locally"

        organization_id = conversation["organization_id"]
        if not isinstance(organization_id, str) or not _looks_like_uuid(
            organization_id
        ):
            return (
                f"authoritative conversation {conversation_id} has no valid "
                "organization_id"
            )

        payload["organization_id"] = organization_id
        return None

    async def _conversation_id_for_child(
        self,
        table: str,
        local_row: dict[str, Any],
    ) -> str | None:
        direct = local_row.get("conversation_id")
        if isinstance(direct, str) and direct:
            return direct

        if table == "user_request":
            metadata = local_row.get("metadata")
            if isinstance(metadata, str):
                try:
                    metadata = json.loads(metadata)
                except (TypeError, ValueError):
                    return None
            if isinstance(metadata, dict):
                value = metadata.get("conversation_id")
                return value if isinstance(value, str) and value else None

        if table == "artifact" and local_row.get("message_id"):
            message = await get_db().fetchone(
                "SELECT conversation_id FROM chat.message WHERE id = ?",
                (local_row["message_id"],),
            )
            if message is not None:
                value = message["conversation_id"]
                return value if isinstance(value, str) and value else None

        return None

    async def _write_one_row(
        self,
        table: str,
        pk: str,
        payload: dict[str, Any],
        expected_version: int | None,
    ) -> dict[str, Any]:
        inserted = await self._client.insert_rows_if_absent(
            table, [payload], pk_col=pk
        )
        if inserted:
            return inserted[0]
        return await self._update_existing_row(
            table,
            pk,
            str(payload[pk]),
            payload,
            expected_version,
        )

    async def _update_existing_row(
        self,
        table: str,
        pk: str,
        row_id: str,
        payload: dict[str, Any],
        expected_version: int | None,
    ) -> dict[str, Any]:
        """CAS-update an existing row without discarding either side."""
        spec = MIRROR_TABLES[_SCHEMA][table]
        if "version" not in spec["columns"]:
            # A mirrored table with no `version` column cannot be CAS-updated.
            # Existing rows there are cloud-authoritative; treating them as
            # insert-only is safer than an unguarded PATCH. (chat.media was the
            # original case; it gained `version` in the canonical base-contract
            # pass, so it now takes the CAS path below.)
            current = await self._client.get_rows(
                table, params={pk: f"eq.{row_id}", "limit": "1"}
            )
            if current:
                if self._payload_matches_remote(table, payload, current[0]):
                    return current[0]
                raise _ChatSyncConflict(table, row_id, current[0])
            # The row disappeared between insert-ignore and read; let the
            # next cycle retry rather than issuing an unguarded update.
            raise ChatSyncHTTPError(
                "POST", table, 409, f"row {row_id} disappeared during safe insert"
            )

        if expected_version is not None:
            updated = await self._client.update_row_if_version(
                table,
                payload,
                pk_col=pk,
                pk_value=row_id,
                expected_version=expected_version,
            )
            if updated:
                return updated[0]

        current = await self._client.get_rows(
            table, params={pk: f"eq.{row_id}", "limit": "1"}
        )
        if not current:
            # Race: the row was removed after insert-ignore. A second safe
            # insert may now succeed; it still cannot overwrite anything.
            inserted = await self._client.insert_rows_if_absent(
                table, [payload], pk_col=pk
            )
            if inserted:
                return inserted[0]
            raise ChatSyncHTTPError(
                "POST", table, 409, f"row {row_id} changed during safe insert"
            )

        if expected_version is None and self._payload_matches_remote(
            table, payload, current[0]
        ):
            # Idempotent recovery when the insert committed in the cloud but
            # the desktop lost the response before applying its echo.
            return current[0]
        raise _ChatSyncConflict(table, row_id, current[0])

    @staticmethod
    def _payload_matches_remote(
        table: str, payload: dict[str, Any], remote: dict[str, Any]
    ) -> bool:
        pg_types = MIRROR_TABLES[_SCHEMA][table]["pg_types"]
        for key, value in payload.items():
            remote_value = remote.get(key)
            if pg_types.get(key) in {"timestamp", "timestamptz"}:
                local_dt = _parse_ts(value)
                remote_dt = _parse_ts(remote_value)
                if local_dt is not None and remote_dt is not None:
                    if local_dt != remote_dt:
                        return False
                    continue
            if remote_value != value:
                return False
        return True

    async def _preserve_push_conflict(
        self,
        queue_id: int,
        local_payload: dict[str, Any],
        remote: dict[str, Any] | None,
    ) -> None:
        """Freeze a conflict with both copies; never retry it destructively."""
        conflict = {
            "kind": "optimistic_concurrency",
            "detected_at": datetime.now(timezone.utc).isoformat(),
            "local": local_payload,
            "remote": remote,
        }
        db = get_db()
        await db.execute(
            "UPDATE sync_queue SET action='conflict', payload=? WHERE id=?",
            (json.dumps(conflict, ensure_ascii=False, default=str), queue_id),
        )
        await db.commit()

    async def _accept_push_success(
        self,
        table: str,
        entry: dict[str, Any],
        returned: dict[str, Any],
    ) -> None:
        # Remove the drained queue row BEFORE applying the echo: a mid-push
        # local edit re-enqueues under a fresh queue id, so "still pending"
        # precisely means "changed again since we read it".
        await self._meta.remove_from_queue(entry["id"])
        await self._apply_cloud_echo(table, [returned])

    async def _dead_letter(self, queue_id: int) -> None:
        db = get_db()
        await db.execute(
            "UPDATE sync_queue SET action='dead', attempts=attempts+1 WHERE id = ?",
            (queue_id,),
        )
        await db.commit()

    async def _apply_cloud_echo(self, table: str, returned: list[dict[str, Any]]) -> None:
        """Write cloud-stamped rows (trigger-filled columns, cloud updated_at)
        back into the mirror WITHOUT enqueueing, so the next pull doesn't see
        our own push as a foreign change. Rows with a NEW pending outbox entry
        (user edited mid-push) are left alone — their change wins locally
        until the next push."""
        for row in returned:
            await self._apply_remote_row(table, row, source="echo")
        await get_db().commit()

    # ------------------------------------------------------------------
    # Inbound — incremental pull per table
    # ------------------------------------------------------------------

    async def _pull_changes(self) -> dict[str, Any]:
        results: dict[str, Any] = {}
        for table, spec in MIRROR_TABLES[_SCHEMA].items():
            if table in _OWNER_ONLY_RAW_TABLES:
                logger.error(
                    "[chat_sync] SECURITY GUARD: refusing generic mirror pull for "
                    "owner-only raw table chat.%s; regenerate the mirror with its "
                    "exclusion policy",
                    table,
                )
                results[table] = {"skipped": "owner_only_raw_ledger"}
                continue
            cursor_col = spec["cursor_col"]
            if cursor_col is None:
                if not self._warned_no_cursor.get(table):
                    logger.warning(
                        "[chat_sync] chat.%s has no updated_at/created_at column — "
                        "NOT pulled (no incremental cursor possible)",
                        table,
                    )
                    self._warned_no_cursor[table] = True
                results[table] = {"skipped": "no_cursor_column"}
                continue
            entity = f"{_SCHEMA}.{table}"
            try:
                applied = await self._pull_table(table, spec, cursor_col, entity)
                results[table] = applied
                await self._meta.set_last_sync(
                    entity,
                    status="success",
                    last_hash=await self._current_cursor_json(entity),
                )
                await self._hydrate_marked_columns(table, spec, cursor_col)
            except ChatSyncHTTPError as exc:
                logger.error(
                    "[chat_sync] PULL FAILED for %s — HTTP %s: %s",
                    entity, exc.status_code, exc.body,
                )
                await self._meta.set_last_sync(
                    entity, status="error", last_hash=await self._current_cursor_json(entity),
                    error_message=f"HTTP {exc.status_code}: {exc.body}",
                )
                results[table] = {"error": exc.status_code}
                if exc.is_auth:
                    break
        return results

    async def _current_cursor_json(self, entity: str) -> str | None:
        return self._cursors.get(entity)

    # In-memory copy of the per-entity cursor JSON, flushed to sync_meta after
    # each table completes (and re-hydrated from sync_meta on first use).
    @property
    def _cursors(self) -> dict[str, str]:
        if not hasattr(self, "_cursor_cache"):
            self._cursor_cache: dict[str, str] = {}
        return self._cursor_cache

    async def _load_cursor(self, entity: str) -> tuple[str | None, str | None]:
        if entity not in self._cursors:
            meta = await self._meta.get_last_sync(entity)
            self._cursors[entity] = (meta or {}).get("last_hash") or ""
        raw = self._cursors.get(entity) or ""
        try:
            data = json.loads(raw) if raw else {}
        except json.JSONDecodeError:
            data = {}
        return data.get("ts"), data.get("id")

    async def _pull_table(
        self, table: str, spec: dict[str, Any], cursor_col: str, entity: str
    ) -> dict[str, int]:
        pk = spec["pk"][0]
        cursor_ts, cursor_id = await self._load_cursor(entity)
        db = get_db()
        applied = skipped = pages = 0

        while pages < _MAX_PAGES_PER_TABLE:
            rows = await self._client.get_rows_since(
                table,
                cursor_col=cursor_col,
                pk_col=pk,
                cursor_ts=cursor_ts,
                cursor_id=cursor_id,
                limit=_PULL_PAGE_SIZE,
            )
            if not rows:
                break
            pages += 1
            for row in rows:
                changed = await self._apply_remote_row(table, row, source="pull")
                if changed:
                    applied += 1
                else:
                    skipped += 1
            await db.commit()
            last = rows[-1]
            cursor_ts = last.get(cursor_col) or cursor_ts
            cursor_id = str(last.get(pk)) if last.get(pk) is not None else cursor_id
            self._cursors[entity] = json.dumps({"ts": cursor_ts, "id": cursor_id})
            if len(rows) < _PULL_PAGE_SIZE:
                break
        if pages >= _MAX_PAGES_PER_TABLE:
            logger.warning(
                "[chat_sync] pull for %s hit the %d-page cap this cycle — more rows "
                "remain; the next cycle continues from the checkpoint",
                entity, _MAX_PAGES_PER_TABLE,
            )
        return {"applied": applied, "skipped": skipped, "pages": pages}

    async def _hydrate_marked_columns(
        self, table: str, spec: dict[str, Any], cursor_col: str
    ) -> None:
        """Fill columns added after existing mirror rows were first pulled.

        Normal pulls intentionally require a strictly newer timestamp.  That
        protects local work, but cannot fill a newly added field on an existing
        row whose cloud timestamp is unchanged.  This separate, marked pass
        only writes those new fields and retains the same pending-outbox guard.
        """
        db = get_db()
        marker_key = f"{_HYDRATION_MARKER_PREFIX}{table}"
        row = await db.fetchone(
            'SELECT value FROM "chat"._mirror_meta WHERE key=?', (marker_key,)
        )
        if row is None:
            return
        try:
            marker = json.loads(row["value"])
        except (TypeError, json.JSONDecodeError):
            logger.error("[chat_sync] invalid hydration marker for chat.%s", table)
            return
        raw_columns = marker.get("columns", []) if isinstance(marker, dict) else []
        pk = spec["pk"][0]
        columns = sorted(
            {
                column
                for column in raw_columns
                if isinstance(column, str)
                and column in spec["columns"]
                and column not in {pk, "updated_at"}
            }
        )
        if not columns:
            await db.execute('DELETE FROM "chat"._mirror_meta WHERE key=?', (marker_key,))
            await db.execute(
                'DELETE FROM "chat"._mirror_meta WHERE key=?',
                (f"{_HYDRATION_CURSOR_PREFIX}{table}",),
            )
            await db.commit()
            return
        cursor_key = f"{_HYDRATION_CURSOR_PREFIX}{table}"
        cursor_row = await db.fetchone(
            'SELECT value FROM "chat"._mirror_meta WHERE key=?', (cursor_key,)
        )
        try:
            cursor = json.loads(cursor_row["value"]) if cursor_row else {}
        except (TypeError, json.JSONDecodeError):
            cursor = {}
        cursor_ts = cursor.get("ts") if isinstance(cursor, dict) else None
        cursor_id = cursor.get("id") if isinstance(cursor, dict) else None
        deferred = bool(marker.get("deferred"))
        # A missing-field scan restarts from the beginning next cycle. Its old
        # error must not make a later complete scan retry forever.
        missing = bool(marker.get("missing")) if cursor_row else False
        pages = 0

        while pages < _MAX_PAGES_PER_TABLE:
            rows = await self._client.get_rows_since(
                table,
                cursor_col=cursor_col,
                pk_col=pk,
                cursor_ts=cursor_ts,
                cursor_id=cursor_id,
                limit=_PULL_PAGE_SIZE,
            )
            if not rows:
                await self._finish_hydration_pass(
                    table,
                    columns,
                    deferred=deferred,
                    missing=missing,
                    cursor_key=cursor_key,
                )
                return

            pages += 1
            for remote in rows:
                outcome = await self._hydrate_remote_row(table, spec, columns, remote)
                if outcome == "deferred":
                    deferred = True
                elif outcome == "missing":
                    missing = True
            last = rows[-1]
            cursor_ts = last.get(cursor_col) or cursor_ts
            cursor_id = str(last.get(pk)) if last.get(pk) is not None else cursor_id
            await db.execute(
                'INSERT INTO "chat"._mirror_meta (key, value) VALUES (?, ?) '
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (cursor_key, json.dumps({"ts": cursor_ts, "id": cursor_id})),
            )
            await db.execute(
                'INSERT INTO "chat"._mirror_meta (key, value) VALUES (?, ?) '
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (
                    marker_key,
                    json.dumps(
                        {"columns": columns, "deferred": deferred, "missing": missing}
                    ),
                ),
            )
            await db.commit()
            if len(rows) < _PULL_PAGE_SIZE:
                await self._finish_hydration_pass(
                    table,
                    columns,
                    deferred=deferred,
                    missing=missing,
                    cursor_key=cursor_key,
                )
                return

        logger.warning(
            "[chat_sync] hydration for chat.%s hit the %d-page cap; continuing next cycle",
            table,
            _MAX_PAGES_PER_TABLE,
        )

    async def _finish_hydration_pass(
        self,
        table: str,
        columns: list[str],
        *,
        deferred: bool,
        missing: bool,
        cursor_key: str,
    ) -> None:
        """Complete a scan, or restart it when a pending local row was skipped."""
        db = get_db()
        marker_key = f"{_HYDRATION_MARKER_PREFIX}{table}"
        if deferred:
            # Revisit from the start after the outbox drains; a skipped row has
            # no sentinel value because NULL is a legitimate cloud value.
            await db.execute('DELETE FROM "chat"._mirror_meta WHERE key=?', (cursor_key,))
            await db.execute(
                'INSERT INTO "chat"._mirror_meta (key, value) VALUES (?, ?) '
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (
                    marker_key,
                    json.dumps({"columns": columns, "deferred": False, "missing": missing}),
                ),
            )
        elif missing:
            # The cloud may begin returning this field without a local schema
            # change. Restart next cycle; the error is deduplicated per field.
            await db.execute('DELETE FROM "chat"._mirror_meta WHERE key=?', (cursor_key,))
            await db.execute(
                'INSERT INTO "chat"._mirror_meta (key, value) VALUES (?, ?) '
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (marker_key, json.dumps({"columns": columns, "missing": False})),
            )
        else:
            await db.execute('DELETE FROM "chat"._mirror_meta WHERE key=?', (marker_key,))
            await db.execute('DELETE FROM "chat"._mirror_meta WHERE key=?', (cursor_key,))
        await db.commit()

    async def _hydrate_remote_row(
        self, table: str, spec: dict[str, Any], columns: list[str], remote: dict[str, Any]
    ) -> str:
        """Return ``applied``, ``deferred``, ``missing``, or ``skipped``."""
        decoded = decode_remote_row(_SCHEMA, table, remote)
        pk = spec["pk"][0]
        row_id = decoded.get(pk)
        remote_updated_at = decoded.get("updated_at")
        missing = [column for column in columns if column not in remote]
        if missing:
            _report_hydration_missing(table, missing)
            return "missing"
        values = [column for column in columns if column in decoded]
        if row_id is None or len(values) != len(columns):
            return "skipped"
        if "updated_at" in spec["columns"] and remote_updated_at is None:
            return "skipped"

        db = get_db()
        entity_type = f"{_SCHEMA}.{table}"
        pending_sql = (
            "EXISTS (SELECT 1 FROM main.sync_queue q "
            "WHERE q.entity_type=? AND q.entity_id=?)"
        )
        assignments = ", ".join(f'"{column}"=?' for column in values)
        timestamp_guard = ""
        timestamp_params: tuple[Any, ...] = ()
        if "updated_at" in spec["columns"]:
            timestamp_guard = (
                " AND replace(COALESCE(\"updated_at\", ''), 'Z', '+00:00') <= "
                "replace(COALESCE(?, ''), 'Z', '+00:00')"
            )
            timestamp_params = (remote_updated_at,)
        cursor = await db.execute(
            f'UPDATE "{_SCHEMA}"."{table}" SET {assignments} '
            f'WHERE "{pk}"=? AND NOT ({pending_sql}){timestamp_guard}',
            tuple(decoded[column] for column in values)
            + (str(row_id), entity_type, str(row_id))
            + timestamp_params,
        )
        if cursor.rowcount > 0:
            return "applied"
        local_columns = '"updated_at"' if "updated_at" in spec["columns"] else "1"
        local = await db.fetchone(
            f'SELECT {local_columns} FROM "{_SCHEMA}"."{table}" WHERE "{pk}"=?',
            (str(row_id),),
        )
        if local is None:
            return "skipped"
        if "updated_at" not in spec["columns"]:
            return "deferred"
        local_ts = str(local["updated_at"] or "").replace("Z", "+00:00")
        remote_ts = str(remote_updated_at).replace("Z", "+00:00")
        return "deferred" if local_ts <= remote_ts else "skipped"

    async def _with_stored_prompt(self, remote: dict[str, Any]) -> dict[str, Any]:
        """A conversation row whose prompt the cloud stores once (``system_prompt_id``, no text).

        The mirror keeps the text itself: its own copy when it has one, else the
        cloud's access-checked lookup. It never writes the empty value over text.
        A failed lookup raises, so the pull retries the page.
        """
        remote = dict(remote)
        prompt_id = remote.pop("system_prompt_id", None)
        if not prompt_id or remote.get("system_instruction") is not None:
            return remote
        local = await get_db().fetchone(
            f'SELECT system_instruction FROM "{_SCHEMA}"."conversation" WHERE id=?',
            (str(remote.get("id")),),
        )
        text = local["system_instruction"] if local is not None else None
        if text is None:
            text = await self._client.rpc(
                "conversation_system_instruction",
                {"p_conversation_id": str(remote.get("id"))},
            )
        if text is None:
            del remote["system_instruction"]
        else:
            remote["system_instruction"] = text
        return remote

    async def _apply_remote_row(
        self, table: str, remote: dict[str, Any], *, source: str
    ) -> bool:
        """Upsert one cloud row into the mirror (never enqueues).

        LWW guard: a row with a pending outbox entry keeps its local state
        unless the remote version is strictly newer. Nothing is ever
        hard-deleted here — tombstones arrive as deleted_at values.
        """
        spec = MIRROR_TABLES[_SCHEMA][table]
        pk = spec["pk"][0]
        db = get_db()
        if table == "conversation":
            remote = await self._with_stored_prompt(remote)
        decoded = decode_remote_row(_SCHEMA, table, remote)
        row_id = decoded.get(pk)
        if row_id is None:
            logger.error(
                "[chat_sync] %s row from cloud is missing its primary key %r — skipped",
                table, pk,
            )
            return False

        withheld = WITHHELD_MIRROR_COLUMNS.get(_SCHEMA, {}).get(table, ())
        unknown = [c for c in remote if c not in spec["pg_types"] and c not in withheld]
        if unknown:
            _report_snapshot_drift(table, unknown)

        entity_type = f"{_SCHEMA}.{table}"
        pending = None
        if source == "pull":
            pending = await db.fetchone(
                "SELECT id FROM main.sync_queue "
                "WHERE entity_type=? AND entity_id=? AND action='upsert'",
                (entity_type, str(row_id)),
            )
        if pending is not None:
            local = await db.fetchone(
                f'SELECT * FROM "{_SCHEMA}"."{table}" WHERE "{pk}"=?',
                (str(row_id),),
            )
            allowed = _PUSH_COLUMNS.get(table)
            if local is not None and allowed is not None:
                local_row = dict(local)
                local_payload = encode_local_row(
                    _SCHEMA,
                    table,
                    local_row,
                    strip=frozenset(spec["columns"]) - allowed,
                )
                if self._payload_matches_remote(table, local_payload, remote):
                    # Recovery from a lost push response: the cloud already
                    # contains every desktop-authored value. Drain the stale
                    # intent and let this row apply as its authoritative echo.
                    await self._meta.remove_from_queue(pending["id"])
                    source = "echo"
                else:
                    remote_version = remote.get("version")
                    local_version = local_row.get("version")
                    remote_ts = _parse_ts(remote.get("updated_at"))
                    local_ts = _parse_ts(local_row.get("updated_at"))
                    cloud_changed = (
                        remote_version is not None
                        and local_version is not None
                        and int(remote_version) != int(local_version)
                    ) or (
                        remote_ts is not None
                        and local_ts is not None
                        and remote_ts > local_ts
                    )
                    if cloud_changed:
                        await self._preserve_push_conflict(
                            pending["id"], local_payload, remote
                        )
                        logger.warning(
                            "[chat_sync] preserved divergent local/cloud copies "
                            "for chat.%s %s; pull did not overwrite local work",
                            table,
                            row_id,
                        )
                        return False

        # The pending-outbox / LWW decision lives INSIDE the upsert statement.
        # A separate check-then-write pair leaves an event-loop-yield-wide
        # window in which a request handler can commit a fresh local edit that
        # this write would then silently overwrite (and the next push would
        # publish the overwritten state — permanent loss). One SQL statement
        # is atomic on the shared connection; no interleave is possible.
        #
        # Guard semantics:
        #   echo: apply unless the row changed again locally mid-push (a
        #         fresh outbox entry exists) — the new local change wins.
        #   pull: apply only if the remote row is strictly newer than the
        #         local one (timestamps normalized: local uses ...Z, cloud
        #         uses ...+00:00 — same instant must compare equal).
        no_pending_sql = (
            "NOT EXISTS (SELECT 1 FROM main.sync_queue q "
            "WHERE q.entity_type = ? AND q.entity_id = ?)"
        )
        if source == "echo":
            guard_sql = no_pending_sql
            guard_params: tuple[Any, ...] = (entity_type, str(row_id))
        elif "updated_at" in spec["columns"]:
            newer_sql = (
                f"replace(COALESCE(excluded.updated_at, ''), 'Z', '+00:00') > "
                f'replace(COALESCE("{table}".updated_at, \'\'), \'Z\', \'+00:00\')'
            )
            # Keep the pending check in this exact statement. A local edit can
            # enqueue after the preflight check; timestamp-only LWW here would
            # otherwise overwrite it in the final event-loop window.
            guard_sql = f"({no_pending_sql}) AND ({newer_sql})"
            guard_params = (entity_type, str(row_id))
        else:
            # Append-only tables (created_at cursor): apply unless a local
            # pending change exists for the same row.
            guard_sql = no_pending_sql
            guard_params = (entity_type, str(row_id))

        cols = list(decoded.keys())
        col_sql = ", ".join(f'"{c}"' for c in cols)
        placeholders = ", ".join("?" for _ in cols)
        update_sql = ", ".join(f'"{c}" = excluded."{c}"' for c in cols if c != pk)
        cursor = await db.execute(
            f'INSERT INTO "{_SCHEMA}"."{table}" ({col_sql}) VALUES ({placeholders}) '
            f'ON CONFLICT("{pk}") DO UPDATE SET {update_sql} WHERE {guard_sql}',
            tuple(decoded[c] for c in cols) + guard_params,
        )
        # Cursor-local rowcount is immune to unrelated writes interleaving on
        # the shared connection; connection.total_changes is not.
        return cursor.rowcount > 0

    # ------------------------------------------------------------------
    # Background loop — engine-owned, creds from the persisted token row
    # ------------------------------------------------------------------

    @property
    def auto_sync_active(self) -> bool:
        return self._auto_task is not None and not self._auto_task.done()

    async def start_background_sync(self, interval_seconds: int | None = None) -> None:
        if self.auto_sync_active:
            return
        self._interval = interval_seconds or DEFAULT_INTERVAL
        self._auto_stop.clear()
        self._auto_task = asyncio.create_task(
            self._auto_sync_loop(self._interval), name="chat-auto-sync"
        )
        logger.info("[chat_sync] auto-sync started (interval=%ss)", self._interval)

    async def stop_background_sync(self) -> None:
        self._auto_stop.set()
        if self._auto_task:
            self._auto_task.cancel()
            try:
                await self._auto_task
            except asyncio.CancelledError:
                pass
            self._auto_task = None
        logger.info("[chat_sync] auto-sync stopped")

    async def _auto_sync_loop(self, interval_seconds: int) -> None:
        while not self._auto_stop.is_set():
            try:
                await self._auto_sync_tick()
            except Exception:
                logger.warning("[chat_sync] auto-sync tick crashed", exc_info=True)
            try:
                await asyncio.wait_for(self._auto_stop.wait(), timeout=interval_seconds)
            except asyncio.TimeoutError:
                continue

    async def _auto_sync_tick(self) -> None:
        repo = TokenRepo()
        row = await repo.get()
        if not row or not row.get("access_token") or not row.get("user_id"):
            if self._auto_last_skip_reason != "no_token":
                logger.info("[chat_sync] idle — no signed-in user (will retry each tick)")
                self._auto_last_skip_reason = "no_token"
            return
        if repo.is_expired(row):
            if self._auto_last_skip_reason != "expired":
                from app.services.session_freshness import session_blocker

                blocker = session_blocker(lane="chat_sync")
                logger.warning(
                    "[chat_sync] idle — stored JWT is expired; %s",
                    blocker["remedy"] or blocker["message"],
                )
                self._auto_last_skip_reason = "expired"
            return
        self._auto_last_skip_reason = None
        self.configure(row["user_id"], row["access_token"])
        await self.sync_cycle()

    # ------------------------------------------------------------------
    # Status
    # ------------------------------------------------------------------

    async def get_status(self) -> dict[str, Any]:
        db = get_db()
        pending = await db.fetchone(
            "SELECT COUNT(*) AS cnt FROM sync_queue "
            "WHERE entity_type LIKE 'chat.%' AND action = 'upsert'"
        )
        conflicts = await db.fetchone(
            "SELECT COUNT(*) AS cnt FROM sync_queue "
            "WHERE entity_type LIKE 'chat.%' AND action = 'conflict'"
        )
        dead = await db.fetchone(
            "SELECT COUNT(*) AS cnt FROM sync_queue "
            "WHERE entity_type LIKE 'chat.%' AND action = 'dead'"
        )
        tables: dict[str, Any] = {}
        for meta in await self._meta.get_all_sync_status():
            entity = meta.get("entity_type") or ""
            if entity.startswith("chat."):
                tables[entity] = {
                    "last_synced_at": meta.get("last_synced_at"),
                    "status": meta.get("status"),
                    "error": meta.get("error_message"),
                    "cursor": meta.get("last_hash"),
                }
        return {
            "configured": self.is_configured,
            "auto_sync_active": self.auto_sync_active,
            "interval_seconds": self._interval,
            "pending_outbox": pending["cnt"] if pending else 0,
            "conflicts": conflicts["cnt"] if conflicts else 0,
            "dead_letter": dead["cnt"] if dead else 0,
            "last_cycle": self._last_cycle,
            "tables": tables,
        }


_ENGINE: ChatSyncEngine | None = None


def get_chat_sync_engine() -> ChatSyncEngine:
    global _ENGINE
    if _ENGINE is None:
        _ENGINE = ChatSyncEngine()
    return _ENGINE
