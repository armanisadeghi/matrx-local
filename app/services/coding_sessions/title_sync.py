"""Two-way sync of one label: Claude Code's session title and AI Matrx's.

Arman's ruling (2026-08-16): *"Those labels cannot be different. They must be
exactly the same, and they must remain in sync."* and *"when our conversations
go to Claude Code, or if I update this, then the Claude Code value should be
updated to match."*

The join is exact. aidream answers ``GET /coding-sessions/sessions`` with the
owner's Claude bindings; Claude's desktop session index answers with the label
it shows for each ``cliSessionId``. One pass reconciles both directions:

1. **Inbound — Claude Code → AI Matrx.** For every bound session whose Claude
   labels changed, enqueue a ``SessionMetadata`` observation. The platform
   title tracks a rename made in Claude Code on the next sync pass.
2. **Outbound — AI Matrx → Claude Code.** For every bound session the server
   reports as ``title_source="user"`` whose AI Matrx title differs from
   Claude's, write that title into Claude Code's own index records (see
   :mod:`app.services.coding_sessions.claude_label_writer`) and then re-observe
   it with ``title_origin="ai_matrx_user"`` so the server records the user tier
   AND converges ``applied_title`` on the label both sides now show.

**The conflict rule is last-writer-wins by observed value, and it falls out of
that second half.** Both sides agree on a label only when the server's
``applied_title`` equals it. A rename on either side breaks that agreement in
exactly one place, and the side that moved is the side that wins:

- Renamed in AI Matrx → the conversation title no longer equals
  ``applied_title``, the server reports ``title_source="user"``, and the
  outbound leg pushes it down.
- Renamed in Claude Code → the index title no longer equals ``applied_title``,
  and the server's ladder accepts the provider title because the conversation
  still shows the last agreed one.
- Renamed on BOTH sides between two passes → Claude Code wins. The server's
  ``claude_title`` is the label it last heard from Claude, so an index title
  that no longer equals it proves Claude moved; the outbound leg stands down
  and lets the inbound value settle first.
- If Claude Code overwrites a title we wrote, nothing is lost: the next inbound
  pass simply pulls Claude's value back.

Deliberate boundaries:

- **Only already-mirrored sessions.** Labels of local sessions the user never
  mirrored never leave this machine, and a session AI Matrx does not own is
  never written to on disk. The server list is the allowlist for BOTH
  directions.
- **Metadata plane only.** ``SessionMetadata`` updates a binding's labels; it
  never mints a binding and never appends a transcript entry.
- **Idempotent both ways.** The exact payload last cloud-acknowledged and the exact title
  last written down are recorded locally, so an unchanged label costs zero
  network work and zero writes into another application's files.
"""

from __future__ import annotations

import asyncio
import inspect

from app.services.local_db.write_gate import write_gate
import base64
import hashlib
import json
import os
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

from app.common.system_logger import get_logger
from app.services.aidream.client import AIDreamClient, get_aidream_client
from app.services.coding_sessions.claude_label_writer import (
    MAX_TITLE_CHARS,
    ClaudeSessionIndexWriter,
)
from app.services.coding_sessions.claude_session_index import (
    MAX_INDEX_FILES,
    ClaudeSessionIndexEntry,
)
from app.services.coding_sessions.claude_overview import (
    index_facts,
    read_session_index_async,
)
from app.services.coding_sessions.history_ports import (
    KeyDirectOutbox,
    history_owner_key,
)
from app.services.coding_sessions.identity_client import (
    IdentityInventoryBlocked,
    fetch_complete_identity_inventory,
)
from matrx_coding_history.plugin_identity import PluginIdentity, PluginKeyUnusable
from matrx_coding_history.envelopes import (
    payload_digest,
    session_metadata_request,
)
from app.services.coding_sessions.service import (
    CodingSessionBridgeOutbox,
    get_coding_session_bridge_outbox,
)
from app.services.cloud_sync.settings_sync import get_settings_sync
from app.services.local_db.database import LocalDatabase, get_db
from app.services.local_db.repositories import SyncMetaRepo, TokenRepo
from app.services.session_freshness import session_blocker

logger = get_logger()

_CLAUDE_SDK_PREFIX = "claude-sdk:"

# The ladder tier the server reports when the AI Matrx title was typed by the
# user. It is the ONLY tier that travels back down into Claude Code's index —
# a provider or first-prompt title came from Claude in the first place.
TITLE_SOURCE_USER = "user"
# Marks the observation sent right after a write-down, so the server records
# the user tier instead of demoting the label to `provider`.
TITLE_ORIGIN_AI_MATRX_USER = "ai_matrx_user"


# --------------------------------------------------------------------------
# The background loop's two knobs.
#
# Until 2026-09-12 this reconciler ran ONLY when the Coding Sessions page
# called `POST /coding-session/claude/labels/sync`. Nothing looked broken while
# a pin sat four days stale, because nothing was scheduled to notice. The loop
# below closes that hole; both of its behavioural choices are user settings
# (Opinions become knobs), read fresh on every tick through the SAME
# `~/.matrx/settings.json` + cloud-settings store every other gate uses — see
# `is_broadcast_enabled` in app/api/extension_broadcast.py. No engine restart
# is needed to toggle either one.
# --------------------------------------------------------------------------
AUTO_LABEL_SYNC_ENABLED_SETTING = "claude_label_sync_auto_enabled"
AUTO_LABEL_SYNC_INTERVAL_SETTING = "claude_label_sync_interval_minutes"
AUTO_LABEL_SYNC_DEFAULT_ENABLED = True
AUTO_LABEL_SYNC_DEFAULT_INTERVAL_MINUTES = 15
# A pin that is one minute stale is not a defect; a loop that fires every few
# seconds is. Anything outside the band is clamped LOUDLY (see below).
AUTO_LABEL_SYNC_MIN_INTERVAL_MINUTES = 1
AUTO_LABEL_SYNC_MAX_INTERVAL_MINUTES = 24 * 60
# While the pass is blocked on an ordinary desktop state (signed out, offline,
# server unconfigured) the loop retries sooner than the full interval, so the
# first reconcile lands right after the user signs in instead of up to N
# minutes later.
AUTO_LABEL_SYNC_BLOCKED_RETRY_SECONDS = 60.0


def is_auto_label_sync_enabled() -> bool:
    """Live state of the automatic pin/title reconcile loop (default: ON)."""
    return bool(
        get_settings_sync().get(
            AUTO_LABEL_SYNC_ENABLED_SETTING, AUTO_LABEL_SYNC_DEFAULT_ENABLED
        )
    )


def auto_label_sync_interval_seconds() -> float:
    """Live loop interval in seconds, clamped to the supported band.

    A garbage or out-of-band value never silently becomes "some other number":
    it is clamped and announced at WARNING with the remedy.
    """
    raw = get_settings_sync().get(
        AUTO_LABEL_SYNC_INTERVAL_SETTING, AUTO_LABEL_SYNC_DEFAULT_INTERVAL_MINUTES
    )
    try:
        minutes = float(raw)
    except (TypeError, ValueError):
        logger.warning(
            "[title_sync] settings value %s=%r is not a number — falling back to "
            "%d minutes. Set it to a whole number of minutes between %d and %d "
            "in Settings to choose your own interval.",
            AUTO_LABEL_SYNC_INTERVAL_SETTING,
            raw,
            AUTO_LABEL_SYNC_DEFAULT_INTERVAL_MINUTES,
            AUTO_LABEL_SYNC_MIN_INTERVAL_MINUTES,
            AUTO_LABEL_SYNC_MAX_INTERVAL_MINUTES,
        )
        minutes = float(AUTO_LABEL_SYNC_DEFAULT_INTERVAL_MINUTES)
    clamped = min(
        max(minutes, float(AUTO_LABEL_SYNC_MIN_INTERVAL_MINUTES)),
        float(AUTO_LABEL_SYNC_MAX_INTERVAL_MINUTES),
    )
    if clamped != minutes:
        logger.warning(
            "[title_sync] settings value %s=%s is outside the supported %d–%d "
            "minute band — using %s minutes instead. Change it in Settings to a "
            "value inside that band.",
            AUTO_LABEL_SYNC_INTERVAL_SETTING,
            minutes,
            AUTO_LABEL_SYNC_MIN_INTERVAL_MINUTES,
            AUTO_LABEL_SYNC_MAX_INTERVAL_MINUTES,
            clamped,
        )
    return clamped * 60.0


class ClaudeTitleSyncBlocked(RuntimeError):
    """The sync cannot run yet — sign-in, configuration, or connectivity."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def raw_session_id(provider_session_id: str) -> str | None:
    """The Claude CLI session UUID behind either bound identity form.

    Event-mirror bindings store Claude's raw session UUID. Explicit local
    imports store the deterministic ``claude-sdk:<project digest>:<b64 id>``
    composite the Claude Agent SDK SessionStore uses; its last segment decodes
    back to the same UUID.
    """
    candidate = provider_session_id
    if candidate.startswith(_CLAUDE_SDK_PREFIX):
        parts = candidate.split(":")
        if len(parts) != 3:
            return None
        encoded = parts[2]
        padding = "=" * (-len(encoded) % 4)
        try:
            candidate = base64.urlsafe_b64decode(encoded + padding).decode("utf-8")
        except (ValueError, UnicodeDecodeError):
            return None
    try:
        UUID(candidate)
    except ValueError:
        return None
    return candidate


def title_sha256(title: str) -> str:
    return hashlib.sha256(title.encode("utf-8")).hexdigest()


def _utc_now() -> str:
    """Canonical wire/storage UTC; never emit offset-equivalent variants."""
    return datetime.now(tz=UTC).isoformat().replace("+00:00", "Z")


_DETAIL_FIELDS = (
    "title",
    "project_name",
    "git_branch",
    "worktree_name",
    "is_archived",
    "is_pinned",
    "pinned_rank",
    "category",
)
# WHICH SERVER FIELD IS THE TRUTH FOR EACH LOCAL FIELD.
#
# Most of the identity row's `claude_*` fields are the server's ECHO of what
# this Mac last reported — useful for "what did we last say?", useless for
# "what does AI Matrx hold?". Comparing a local value against its own echo can
# only ever report agreement, which is how the pin convergence shipped looking
# right and doing nothing: a zero-authorship verifier found binding
# `claude-sdk:31cc02c5…` with `provider_pinned = true` (the echo) while the
# owner's real favourite was `false`, and the pass saw agreement and said
# nothing.
#
# So the pin compares against `ai_matrx_is_favorite` — the real
# `platform.user_entity_state.is_favorite`, the same row every star clicked in
# AI Matrx reads and writes. The field is additive on the identity list (its
# schema_version is deliberately unchanged, because this client fails CLOSED
# on a version it does not know), so an older server simply omits it and the
# pin reads as UNKNOWN rather than as agreement.
_CLOUD_DETAIL_KEYS = {
    "title": "claude_title",
    "project_name": "claude_project_name",
    "git_branch": "claude_git_branch",
    "worktree_name": "claude_worktree_name",
    "is_archived": "claude_is_archived",
    "is_pinned": "ai_matrx_is_favorite",
    # STILL ECHOES, and therefore still unable to heal a server-side
    # difference. `pinned_rank` has no other truth — the order is the
    # provider's alone. `category` does: it is applied to the conversation's
    # own metadata under `coding_session_bridge.category`, and until the
    # identity row carries THAT, a category changed in AI Matrx will not be
    # corrected. Documented here rather than left to be rediscovered.
    "pinned_rank": "claude_pinned_rank",
    "category": "claude_category",
}
#: The provider's own last-reported pin, kept for "what did we last say?" and
#: for the screen — never for deciding whether AI Matrx is out of step.
PROVIDER_PIN_ECHO_KEY = "claude_is_pinned"


def _session_ref(provider_session_id: str) -> str:
    return hashlib.sha256(provider_session_id.encode("utf-8")).hexdigest()[:12]


def _operation_cursor(session_ref: str, provider_session_id: str) -> str:
    payload = json.dumps(
        [session_ref, provider_session_id], separators=(",", ":")
    ).encode("utf-8")
    return base64.urlsafe_b64encode(payload).decode("ascii").rstrip("=")


def _decode_operation_cursor(value: str) -> tuple[str, str]:
    try:
        padding = "=" * (-len(value) % 4)
        decoded = json.loads(base64.urlsafe_b64decode(value + padding).decode("utf-8"))
    except (ValueError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ClaudeTitleSyncBlocked("invalid_operation_cursor") from exc
    if (
        not isinstance(decoded, list)
        or len(decoded) != 2
        or not all(isinstance(item, str) and item for item in decoded)
    ):
        raise ClaudeTitleSyncBlocked("invalid_operation_cursor")
    return decoded[0], decoded[1]


def _cloud_detail_values(identity: dict[str, Any]) -> dict[str, Any]:
    """Provider metadata last proved by AI Matrx; missing keys stay unknown."""
    values: dict[str, Any] = {}
    for field, cloud_key in _CLOUD_DETAIL_KEYS.items():
        if cloud_key in identity:
            values[field] = identity.get(cloud_key)
    return values


def _field_comparisons(
    local: dict[str, Any], cloud: dict[str, Any]
) -> list[dict[str, Any]]:
    return [
        {
            "field": field,
            "local": local.get(field),
            "ai_matrx": cloud.get(field),
            "local_observed": field in local,
            "ai_matrx_observed": field in cloud,
            "equal": (
                field in local
                and field in cloud
                and local.get(field) == cloud.get(field)
            ),
        }
        for field in _DETAIL_FIELDS
    ]


#: A blocked pass is journalled with status ``failed`` and the blocked reason
#: in ``error_message``. These are the sentences a person can act on; an
#: unrecognised reason is shown as itself rather than swallowed.
_BLOCKED_SENTENCES: dict[str, str] = {
    "no_active_user_jwt": (
        "this Mac is not signed in to AI Matrx, so the last check could not "
        "ask what AI Matrx holds"
    ),
    "plugin_key_unusable": (
        "the Claude Code plugin's key cannot be used, so the last check "
        "stopped rather than act as another account"
    ),
    "aidream_unreachable": "AI Matrx could not be reached on the last check",
    "aidream_server_unconfigured": (
        "this Mac has no AI Matrx server configured, so the last check could "
        "not run"
    ),
    "claude_index_incomplete": (
        "Claude Code's own session index could not be read completely, so the "
        "last check stopped rather than act on a partial picture"
    ),
    "identity_list_completeness_unavailable": (
        "AI Matrx could not confirm it had listed every conversation, so the "
        "last check stopped rather than act on a partial list"
    ),
    "identity_list_malformed": (
        "AI Matrx's list of conversations could not be read on the last check"
    ),
    "identity_list_provider_mismatch": (
        "AI Matrx answered about the wrong coding tool on the last check"
    ),
}


def blocked_sentence(reason: object) -> str:
    """One English sentence for why a pass could not compare anything."""
    if not isinstance(reason, str) or not reason.strip():
        return "the last check did not finish, and it recorded no reason"
    key = reason.strip()
    known = _BLOCKED_SENTENCES.get(key)
    if known:
        return known
    if key.startswith("aidream_error:"):
        return f"AI Matrx returned an error on the last check ({key[14:]})"
    return f"the last check did not finish ({key})"


def cloud_disagrees(local: dict[str, Any], cloud: dict[str, Any]) -> list[str]:
    """Fields AI Matrx demonstrably holds differently from this Mac.

    WHY THIS EXISTS. The pass used to decide "is there anything to say?" by
    comparing the local payload against the digest of the payload it last
    SENT. That is local-to-local: once a payload has left this Mac the pass is
    permanently satisfied, whatever the server ended up holding. Measured on
    the live database 2026-09-18 by a zero-authorship verifier: Claude's real
    pinned set was 218, the server held 160 distinct favourites — 116 pinned
    here and not favourite there, 58 favourite there and not pinned here — and
    no ``is_favorite`` anywhere had moved since 2026-09-15 18:49 UTC while the
    same bindings were being updated every few minutes. The engine believed it
    had already told the server, so it never said it again, and the divergence
    could not heal by itself no matter how many passes ran.

    A field counts as disagreeing only when BOTH sides have observed it and
    the values differ. A field AI Matrx has never observed is not a
    difference, and neither is one this Mac cannot speak to — unknown is never
    false, here as everywhere in this module.
    """
    return [
        field
        for field in _DETAIL_FIELDS
        if field in local and field in cloud and local.get(field) != cloud.get(field)
    ]


def _record_paths_writable(entries: dict[str, ClaudeSessionIndexEntry]) -> bool:
    """Prove each known copy can be opened for writing without changing bytes."""
    paths = {path for entry in entries.values() for path in entry.record_paths}
    if not paths:
        return False
    for path in paths:
        try:
            descriptor = os.open(path, os.O_WRONLY)
        except OSError:
            return False
        else:
            os.close(descriptor)
    return True


def _index_truncated(totals: dict[str, int]) -> bool:
    """Accept an exact reader signal, conservatively fence older readers."""
    return bool(totals.get("truncated", totals.get("files", 0) >= MAX_INDEX_FILES))


def _index_incomplete(totals: dict[str, int]) -> bool:
    return _index_truncated(totals) or int(totals.get("unreadable", 0)) > 0


class ClaudeSessionMetadataReconciler:
    """Keeps one label identical in Claude Code and AI Matrx, both directions."""

    def __init__(
        self,
        *,
        db: LocalDatabase | None = None,
        outbox: CodingSessionBridgeOutbox | None = None,
        client: AIDreamClient | None = None,
        index_reader: Any | None = None,
        writer: ClaudeSessionIndexWriter | None = None,
    ) -> None:
        self._db = db or get_db()
        self._outbox = outbox
        self._client = client
        # The complete desktop index can contain tens of thousands of JSON
        # files.  Its canonical reader isolates that scan in a helper process;
        # never call the synchronous parser in this engine task.
        self._index_reader = index_reader or read_session_index_async
        self._writer = writer or ClaudeSessionIndexWriter()
        self._tokens = TokenRepo(self._db)
        self._sync_meta = SyncMetaRepo(self._db)
        self._sync_lock = asyncio.Lock()
        self._recovery_checked = False
        self._task: asyncio.Task[None] | None = None
        self._stopping = False

    async def _read_index(
        self,
    ) -> tuple[dict[str, ClaudeSessionIndexEntry], dict[str, int]]:
        """Use the async production reader while retaining synchronous test seams."""
        result = await asyncio.to_thread(self._index_reader)
        if inspect.isawaitable(result):
            return await result
        return result

    async def _sent_digests(self) -> dict[str, str]:
        rows = await self._db.fetchall(
            "SELECT provider_session_id, payload_sha256 FROM claude_session_metadata_sent"
        )
        return {
            str(row["provider_session_id"]): str(row["payload_sha256"]) for row in rows
        }

    async def _pushed_titles(self) -> dict[str, str]:
        rows = await self._db.fetchall(
            "SELECT provider_session_id, title_sha256 FROM claude_session_title_pushed"
        )
        return {
            str(row["provider_session_id"]): str(row["title_sha256"]) for row in rows
        }

    async def _record_pushed(self, provider_session_id: str, digest: str) -> None:
        async with write_gate():
            await self._db.execute(
                """INSERT INTO claude_session_title_pushed
                       (provider_session_id, title_sha256, updated_at)
                   VALUES (?, ?, datetime('now'))
                   ON CONFLICT(provider_session_id) DO UPDATE SET
                       title_sha256 = excluded.title_sha256,
                       updated_at = excluded.updated_at""",
                (provider_session_id, digest),
            )
            await self._db.commit()

    def _owner_key(self) -> PluginIdentity | None:
        """The plugin key labels are read and pushed as, else None (the person). Unusable: the pass stops."""
        try:
            return history_owner_key()
        except PluginKeyUnusable as exc:
            raise ClaudeTitleSyncBlocked("plugin_key_unusable") from exc

    def _label_outbox(self) -> Any:
        """Where label envelopes go: straight to the server as the key, else the person's durable outbox."""
        key = self._owner_key()
        if key is None:
            return self._outbox or get_coding_session_bridge_outbox()
        client = self._client or get_aidream_client()
        if client is None:
            raise ClaudeTitleSyncBlocked("aidream_server_unconfigured")
        return KeyDirectOutbox(key, client)

    async def _identities(self) -> list[dict[str, Any]]:
        key = self._owner_key()
        if key is not None:
            client = self._client or get_aidream_client()
            if client is None:
                raise ClaudeTitleSyncBlocked("aidream_server_unconfigured")
            try:
                return await fetch_complete_identity_inventory(
                    client=client,
                    jwt=key.access_token,
                    provider="claude_code",
                    organization_id=key.organization_id,
                )
            except IdentityInventoryBlocked as exc:
                raise ClaudeTitleSyncBlocked(exc.reason) from exc
        token_row = await self._tokens.get()
        if (
            not token_row
            or not token_row.get("access_token")
            or not token_row.get("user_id")
            or self._tokens.is_expired(token_row)
        ):
            raise ClaudeTitleSyncBlocked("no_active_user_jwt")
        client = self._client or get_aidream_client()
        if client is None:
            raise ClaudeTitleSyncBlocked("aidream_server_unconfigured")
        try:
            return await fetch_complete_identity_inventory(
                client=client,
                jwt=str(token_row["access_token"]),
                provider="claude_code",
            )
        except IdentityInventoryBlocked as exc:
            raise ClaudeTitleSyncBlocked(exc.reason) from exc

    async def _start_operation(
        self, *, mode: str, parent_operation_id: str | None = None
    ) -> str:
        operation_id = str(uuid4())
        # The bridge commits every hook on its own BEGIN IMMEDIATE connection.
        # Racing it here is what made this exact write die with "database is
        # locked" and hand the UI a bare "Load failed"; take the gate instead.
        async with write_gate():
            await self._db.execute(
                """INSERT INTO coding_session_metadata_sync_operations (
                       operation_id, mode, status, started_at, parent_operation_id
                   ) VALUES (?, ?, 'running', ?, ?)""",
                (
                    operation_id,
                    mode,
                    _utc_now(),
                    parent_operation_id,
                ),
            )
            await self._db.commit()
        return operation_id

    async def _recover_interrupted_operations(self) -> int:
        """Close journals abandoned by a process exit without guessing effects.

        A pre-write intent may have been persisted immediately before a crash,
        so it remains individually retryable.  We mark that ambiguity loudly
        instead of claiming the operation is still running forever.
        """
        if getattr(self, "_recovery_checked", False):
            return 0
        self._recovery_checked = True
        now = _utc_now()
        async with write_gate():
            cursor = await self._db.execute(
                """UPDATE coding_session_metadata_sync_operations
                   SET status='failed', completed_at=?,
                       error_message=COALESCE(error_message, 'engine_interrupted_before_completion')
                   WHERE status='running'""",
                (now,),
            )
            recovered = max(0, int(cursor.rowcount or 0))
            if recovered:
                intents = await self._db.fetchall(
                    """SELECT intents.*
                       FROM coding_session_title_push_intents AS intents
                       JOIN coding_session_metadata_sync_operations AS operations
                         ON operations.operation_id = intents.operation_id
                       WHERE operations.status='failed'
                         AND operations.error_message='engine_interrupted_before_completion'
                         AND intents.status IN ('planned', 'local_write_succeeded')"""
                )
                for intent in intents:
                    previous_status = str(intent["status"])
                    error = (
                        "write_outcome_unknown_after_restart"
                        if previous_status == "planned"
                        else "enqueue_state_unknown_after_restart"
                    )
                    await self._db.execute(
                        """UPDATE coding_session_title_push_intents
                           SET status='recovery_required',
                               error_message=COALESCE(error_message, ?), updated_at=?
                           WHERE intent_id=?""",
                        (error, now, intent["intent_id"]),
                    )
                    existing = await self._db.fetchone(
                        """SELECT 1 FROM coding_session_metadata_sync_rows
                           WHERE operation_id=? AND provider_session_id=?""",
                        (intent["operation_id"], intent["provider_session_id"]),
                    )
                    if existing is None:
                        desired = json.loads(str(intent["desired_payload_json"]))
                        copy_outcome = (
                            json.loads(str(intent["copy_outcomes_json"]))
                            if intent["copy_outcomes_json"] is not None
                            else None
                        )
                        await self._record_operation_row(
                            operation_id=str(intent["operation_id"]),
                            provider_session_id=str(intent["provider_session_id"]),
                            local_values={},
                            cloud_values={},
                            chosen_values=desired,
                            direction="ai_matrx_to_claude",
                            action="retry_write_and_observe",
                            reason="engine_interrupted_before_completion",
                            state="recovery_required",
                            receipt_id=(
                                int(intent["receipt_id"])
                                if intent["receipt_id"] is not None
                                else None
                            ),
                            write_intent_id=str(intent["intent_id"]),
                            outcome=copy_outcome,
                        )
                await self._db.execute(
                    """UPDATE coding_session_metadata_sync_operations
                       SET bound_sessions = MAX(bound_sessions, (
                               SELECT count(*) FROM coding_session_metadata_sync_rows AS rows
                               WHERE rows.operation_id = coding_session_metadata_sync_operations.operation_id
                           )),
                           compared_sessions = MAX(compared_sessions, (
                               SELECT count(*) FROM coding_session_metadata_sync_rows AS rows
                               WHERE rows.operation_id = coding_session_metadata_sync_operations.operation_id
                           )),
                           failed_sessions = MAX(failed_sessions, (
                               SELECT count(*) FROM coding_session_metadata_sync_rows AS rows
                               WHERE rows.operation_id = coding_session_metadata_sync_operations.operation_id
                                 AND rows.state IN ('failed', 'blocked', 'recovery_required')
                           ))
                       WHERE status='failed'
                         AND error_message='engine_interrupted_before_completion'"""
                )
                await self._db.commit()
        return recovered

    async def _record_operation_row(
        self,
        *,
        operation_id: str,
        provider_session_id: str,
        local_values: dict[str, Any],
        cloud_values: dict[str, Any],
        chosen_values: dict[str, Any],
        direction: str,
        action: str,
        reason: str,
        state: str,
        receipt_id: int | None = None,
        write_intent_id: str | None = None,
        outcome: dict[str, Any] | None = None,
    ) -> None:
        await self._db.execute(
            """INSERT OR REPLACE INTO coding_session_metadata_sync_rows (
                   operation_id, provider_session_id, session_ref,
                   local_values_json, cloud_values_json, chosen_values_json,
                   direction, action, reason, state, receipt_id,
                   write_intent_id, outcome_json
               ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                operation_id,
                provider_session_id,
                _session_ref(provider_session_id),
                json.dumps(local_values, sort_keys=True),
                json.dumps(cloud_values, sort_keys=True),
                json.dumps(chosen_values, sort_keys=True),
                direction,
                action,
                reason,
                state,
                receipt_id,
                write_intent_id,
                json.dumps(outcome, sort_keys=True) if outcome is not None else None,
            ),
        )

    async def _finish_operation(
        self,
        operation_id: str,
        *,
        status: str,
        bound_sessions: int,
        compared_sessions: int,
        detected_sessions: int,
        enqueued_sessions: int,
        acknowledged_sessions: int,
        verified_sessions: int,
        failed_sessions: int,
        index_totals: dict[str, int],
        index_writable: bool | None,
        error_message: str | None = None,
    ) -> None:
        async with write_gate():
            await self._db.execute(
                """UPDATE coding_session_metadata_sync_operations SET
                       status=?, completed_at=?, bound_sessions=?,
                       compared_sessions=?, detected_sessions=?,
                       enqueued_sessions=?, acknowledged_sessions=?,
                       verified_sessions=?, failed_sessions=?, index_files=?,
                       index_records=?, index_unreadable=?, index_truncated=?,
                       index_writable=?, index_writable_probed=?,
                       error_message=?
                   WHERE operation_id=?""",
                (
                    status,
                    _utc_now(),
                    bound_sessions,
                    compared_sessions,
                    detected_sessions,
                    enqueued_sessions,
                    acknowledged_sessions,
                    verified_sessions,
                    failed_sessions,
                    int(index_totals.get("files", 0)),
                    int(index_totals.get("records", 0)),
                    int(index_totals.get("unreadable", 0)),
                    int(_index_truncated(index_totals)),
                    # None = the probe never ran (a pass blocked before it
                    # could). The column is NOT NULL, so the value is 0 AND
                    # ``index_writable_probed`` is 0, which is how a reader
                    # tells "not measured" from "measured false".
                    int(bool(index_writable)),
                    int(index_writable is not None),
                    error_message,
                    operation_id,
                ),
            )
            await self._db.commit()

    async def operation(
        self,
        operation_id: str,
        *,
        limit: int = 200,
        after_session_ref: str | None = None,
    ) -> dict[str, Any]:
        await self._recover_interrupted_operations()
        operation = await self._db.fetchone(
            """SELECT * FROM coding_session_metadata_sync_operations
               WHERE operation_id=?""",
            (operation_id,),
        )
        if operation is None:
            raise ClaudeTitleSyncBlocked("unknown_operation")
        count_row = await self._db.fetchone(
            """SELECT count(*) AS n FROM coding_session_metadata_sync_rows
               WHERE operation_id=?""",
            (operation_id,),
        )
        params: list[Any] = [operation_id]
        cursor = ""
        if after_session_ref is not None:
            cursor_ref, cursor_provider_id = _decode_operation_cursor(after_session_ref)
            cursor = " AND (session_ref > ? OR (session_ref = ? AND provider_session_id > ?))"
            params.extend([cursor_ref, cursor_ref, cursor_provider_id])
        rows = await self._db.fetchall(
            f"""SELECT * FROM coding_session_metadata_sync_rows
                WHERE operation_id=?{cursor}
                ORDER BY session_ref, provider_session_id LIMIT ?""",
            tuple([*params, limit + 1]),
        )
        has_more = len(rows) > limit
        page = rows[:limit]
        items = []
        for row in page:
            local_values = json.loads(str(row["local_values_json"]))
            cloud_values = json.loads(str(row["cloud_values_json"]))
            items.append(
                {
                    "session_ref": str(row["session_ref"]),
                    "local": local_values,
                    "ai_matrx": cloud_values,
                    "comparisons": _field_comparisons(local_values, cloud_values),
                    "chosen": json.loads(str(row["chosen_values_json"])),
                    "direction": str(row["direction"]),
                    "action": str(row["action"]),
                    "reason": str(row["reason"]),
                    "state": str(row["state"]),
                    "receipt_id": row["receipt_id"],
                    "write_intent_id": row["write_intent_id"],
                    "outcome": (
                        json.loads(str(row["outcome_json"]))
                        if row["outcome_json"] is not None
                        else None
                    ),
                }
            )
        summary = dict(operation)
        total_count = int(count_row["n"]) if count_row is not None else 0
        return {
            "schema_version": 1,
            "operation": summary,
            "items": items,
            "total_count": total_count,
            "page_count": len(items),
            "has_more": has_more,
            "complete": str(operation["status"]) != "running" and not has_more,
            "next_cursor": (
                _operation_cursor(
                    str(page[-1]["session_ref"]),
                    str(page[-1]["provider_session_id"]),
                )
                if has_more and page
                else None
            ),
        }

    async def sync(self, *, dry_run: bool = False) -> dict[str, Any]:
        """Serialize one preview/apply operation through the shared service."""
        async with self._sync_lock:
            await self._recover_interrupted_operations()
            return await self._sync_once(dry_run=dry_run)

    async def _sync_once(self, *, dry_run: bool = False) -> dict[str, Any]:
        """Plan every bound row, then optionally execute the exact plan."""
        mode = "preview" if dry_run else "apply"
        operation_id = await self._start_operation(mode=mode)
        identities: list[dict[str, Any]] = []
        index: dict[str, ClaudeSessionIndexEntry] = {}
        index_totals = {"files": 0, "records": 0, "unreadable": 0}
        # NOT False. The probe runs only after the identity inventory is in
        # hand, so a pass blocked before that point has not measured anything
        # — and journalling False made the status endpoint report Claude's
        # records as unwritable while all 198 sampled files were writable.
        index_writable: bool | None = None
        matched = no_labels = unchanged = queued = already_queued = 0
        # The pin divergence, counted over the WHOLE ledger this pass walked —
        # not only the sessions whose labels changed recently. These are what
        # the Sessions screen says out loud, so the divergence can never again
        # sit at 116/58 unseen for three days.
        pins_local = pins_cloud = pins_to_add = pins_to_remove = 0
        # How many identities AI Matrx actually stated a favourite for. An
        # older server does not send the field at all, and then a count of 0
        # favourites is not a measurement — it is silence, and it must not
        # render as "0 in AI Matrx · they agree".
        pins_cloud_known = 0
        out_of_step = 0
        out_of_step_fields: dict[str, int] = {}
        unreadable_identity = failed = acknowledged = 0
        unmatched: list[str] = []
        titles: list[dict[str, str]] = []
        detected = written = refused = deferred = 0
        push_candidates = push_identical = 0
        push_samples: list[dict[str, str]] = []
        refusal_reasons: dict[str, int] = {}
        try:
            identities = await self._identities()
            index, index_totals = await self._read_index()
            index_writable = await asyncio.to_thread(_record_paths_writable, index)
            if not dry_run and _index_incomplete(index_totals):
                raise ClaudeTitleSyncBlocked("claude_index_incomplete")
            sent = await self._sent_digests()
            pushed_titles = await self._pushed_titles()
            outbox = self._label_outbox()

            for identity in identities:
                provider_session_id = identity.get("provider_session_id")
                if not isinstance(provider_session_id, str) or not provider_session_id:
                    unreadable_identity += 1
                    continue
                native_id = raw_session_id(provider_session_id)
                entry = index.get(native_id) if native_id else None
                cloud_values = _cloud_detail_values(identity)
                if entry is None:
                    unmatched.append(provider_session_id)
                    failed += 1
                    async with write_gate():
                        await self._record_operation_row(
                            operation_id=operation_id,
                            provider_session_id=provider_session_id,
                            local_values={},
                            cloud_values=cloud_values,
                            chosen_values=cloud_values,
                            direction="blocked",
                            action="none",
                            reason="local_session_not_found",
                            state="blocked",
                        )
                        await self._db.commit()
                    continue

                matched += 1
                local_values = entry.metadata_payload()
                if not local_values:
                    no_labels += 1
                digest = payload_digest(local_values)
                project_key = identity.get("provider_project_key")
                project_key = project_key if isinstance(project_key, str) else None
                target_title_raw = identity.get("conversation_title")
                target_title = (
                    " ".join(target_title_raw.split()).strip()
                    if isinstance(target_title_raw, str)
                    else ""
                )
                user_title_candidate = bool(
                    identity.get("title_source") == TITLE_SOURCE_USER
                    and target_title
                    and entry.title != target_title
                )
                if user_title_candidate:
                    push_candidates += 1
                    if len(push_samples) < 25:
                        push_samples.append(
                            {
                                "session_ref": _session_ref(provider_session_id),
                                "title": target_title,
                            }
                        )
                elif (
                    identity.get("title_source") == TITLE_SOURCE_USER
                    and target_title
                    and entry.title == target_title
                ):
                    push_identical += 1
                outbound = bool(
                    user_title_candidate
                    and entry.title == identity.get("claude_title")
                    and pushed_titles.get(provider_session_id)
                    != title_sha256(target_title)
                )
                disagreeing = cloud_disagrees(local_values, cloud_values)
                if disagreeing:
                    out_of_step += 1
                    for field in disagreeing:
                        out_of_step_fields[field] = (
                            out_of_step_fields.get(field, 0) + 1
                        )
                if local_values.get("is_pinned") is True:
                    pins_local += 1
                if "is_pinned" in cloud_values:
                    pins_cloud_known += 1
                    if cloud_values.get("is_pinned") is True:
                        pins_cloud += 1
                if (
                    "is_pinned" in local_values
                    and "is_pinned" in cloud_values
                    and local_values.get("is_pinned")
                    != cloud_values.get("is_pinned")
                ):
                    if local_values.get("is_pinned") is True:
                        pins_to_add += 1
                    else:
                        pins_to_remove += 1
                chosen_values = dict(local_values)
                direction = "none"
                action = "none"
                reason = "already_acknowledged"
                state = "acknowledged"
                receipt_id: int | None = None
                intent_id: str | None = None
                outcome: dict[str, Any] | None = None

                if outbound and len(target_title) > MAX_TITLE_CHARS:
                    direction = "blocked"
                    action = "none"
                    reason = "title_exceeds_claude_limit"
                    state = "blocked"
                    refused += 1
                    failed += 1
                    refusal_reasons[reason] = refusal_reasons.get(reason, 0) + 1
                elif outbound:
                    chosen_values["title"] = target_title
                    direction = "ai_matrx_to_claude"
                    action = "write_local_then_observe"
                    reason = "user_title_changed_in_ai_matrx"
                    state = "detected"
                    detected += 1
                    if dry_run:
                        deferred += 0
                    else:
                        intent_id = str(uuid4())
                        intent_error: str | None = None
                        desired_payload = {
                            "title": target_title,
                            "title_origin": TITLE_ORIGIN_AI_MATRX_USER,
                        }
                        now = _utc_now()
                        async with write_gate():
                            await self._db.execute(
                                """INSERT INTO coding_session_title_push_intents (
                                       intent_id, operation_id, provider_session_id,
                                       cli_session_id, desired_title,
                                       desired_payload_json, status, created_at, updated_at
                                   ) VALUES (?, ?, ?, ?, ?, ?, 'planned', ?, ?)""",
                                (
                                    intent_id,
                                    operation_id,
                                    provider_session_id,
                                    entry.cli_session_id,
                                    target_title,
                                    json.dumps(desired_payload, sort_keys=True),
                                    now,
                                    now,
                                ),
                            )
                            await self._db.commit()  # intent exists before file access
                        result = self._writer.write_title(
                            cli_session_id=entry.cli_session_id,
                            title=target_title,
                            record_paths=entry.record_paths,
                        )
                        outcome = {
                            **result.summary(),
                            "copies": [
                                {"status": item.status, "detail": item.detail}
                                for item in result.outcomes
                            ],
                        }
                        if result.applied:
                            written += 1
                            # The file outcome is durable before the enqueue.
                            # If enqueue fails or the process exits, retry can
                            # safely re-fence/rewrite and re-enqueue without a
                            # false claim that convergence was queued.
                            async with write_gate():
                                await self._db.execute(
                                    """UPDATE coding_session_title_push_intents SET
                                           status='local_write_succeeded',
                                           copy_outcomes_json=?, error_message=NULL,
                                           updated_at=? WHERE intent_id=?""",
                                    (
                                        json.dumps(outcome, sort_keys=True),
                                        _utc_now(),
                                        intent_id,
                                    ),
                                )
                                await self._db.commit()
                            request = session_metadata_request(
                                provider_session_id=provider_session_id,
                                provider_project_key=project_key,
                                payload=desired_payload,
                            )
                            try:
                                receipt = await outbox.enqueue(request)
                            except Exception as exc:
                                intent_error = str(exc)
                                failed += 1
                                state = "failed"
                                reason = "local_write_succeeded_enqueue_failed"
                                intent_status = "enqueue_failed"
                                async with write_gate():
                                    await self._db.execute(
                                        """UPDATE coding_session_title_push_intents SET
                                               status=?, receipt_id=NULL,
                                               copy_outcomes_json=?, error_message=?,
                                               updated_at=? WHERE intent_id=?""",
                                        (
                                            intent_status,
                                            json.dumps(outcome, sort_keys=True),
                                            intent_error,
                                            _utc_now(),
                                            intent_id,
                                        ),
                                    )
                                    await self._db.commit()
                            else:
                                receipt_id = receipt.receipt_id
                                queued += int(not receipt.duplicate)
                                already_queued += int(receipt.duplicate)
                                state = "enqueued"
                                intent_status = "convergence_queued"
                                await self._record_pushed(
                                    provider_session_id, title_sha256(target_title)
                                )
                        else:
                            refused += 1
                            failed += 1
                            state = "failed"
                            intent_status = "partial" if result.written else "refused"
                            for refusal in result.summary()["refusal_reasons"]:
                                refusal_reasons[refusal] = (
                                    refusal_reasons.get(refusal, 0) + 1
                                )
                        async with write_gate():
                            await self._db.execute(
                                """UPDATE coding_session_title_push_intents SET
                                       status=?, receipt_id=?, copy_outcomes_json=?,
                                       error_message=?, updated_at=? WHERE intent_id=?""",
                                (
                                    intent_status,
                                    receipt_id,
                                    json.dumps(outcome, sort_keys=True),
                                    intent_error
                                    if result.applied
                                    else "one_or_more_copies_refused",
                                    _utc_now(),
                                    intent_id,
                                ),
                            )
                            await self._db.commit()
                elif user_title_candidate:
                    # Claude moved too, or moved after an earlier write-down.
                    # Its local value wins and travels upward this pass.
                    deferred += 1
                    direction = "claude_to_ai_matrx"
                    action = "observe_ai_matrx"
                    reason = "claude_changed_since_last_agreement"
                    state = "detected"
                    detected += 1
                    if not dry_run:
                        request = session_metadata_request(
                            provider_session_id=provider_session_id,
                            provider_project_key=project_key,
                            payload=local_values,
                        )
                        try:
                            receipt = await outbox.enqueue(request)
                        except Exception as exc:
                            failed += 1
                            state = "failed"
                            reason = "observation_enqueue_failed"
                            outcome = {"enqueue_error": str(exc)}
                        else:
                            receipt_id = receipt.receipt_id
                            queued += int(not receipt.duplicate)
                            already_queued += int(receipt.duplicate)
                            state = "enqueued"
                elif sent.get(provider_session_id) != digest or disagreeing:
                    direction = "claude_to_ai_matrx"
                    action = "observe_ai_matrx"
                    # Two different reasons to speak, and the screen must be
                    # able to tell them apart: either this Mac's labels moved,
                    # or AI Matrx is holding something different from what this
                    # Mac holds and one pass has to close it.
                    reason = (
                        "provider_details_changed"
                        if sent.get(provider_session_id) != digest
                        else "ai_matrx_out_of_step"
                    )
                    state = "detected"
                    detected += 1
                    if not dry_run:
                        request = session_metadata_request(
                            provider_session_id=provider_session_id,
                            provider_project_key=project_key,
                            payload=local_values,
                        )
                        try:
                            receipt = await outbox.enqueue(request)
                        except Exception as exc:
                            failed += 1
                            state = "failed"
                            reason = "observation_enqueue_failed"
                            outcome = {"enqueue_error": str(exc)}
                        else:
                            receipt_id = receipt.receipt_id
                            queued += int(not receipt.duplicate)
                            already_queued += int(receipt.duplicate)
                            state = "enqueued"
                else:
                    unchanged += 1
                    acknowledged += 1

                if entry.title and len(titles) < 25:
                    titles.append(
                        {
                            "session_ref": _session_ref(provider_session_id),
                            "title": entry.title,
                        }
                    )
                async with write_gate():
                    await self._record_operation_row(
                        operation_id=operation_id,
                        provider_session_id=provider_session_id,
                        local_values=local_values,
                        cloud_values=cloud_values,
                        chosen_values=chosen_values,
                        direction=direction,
                        action=action,
                        reason=reason,
                        state=state,
                        receipt_id=receipt_id,
                        write_intent_id=intent_id,
                        outcome=outcome,
                    )
                    await self._db.commit()

            if not dry_run:
                await self._sync_meta.set_last_sync(
                    "claude_session_metadata",
                    status="queued" if queued or already_queued else "current",
                )
                if queued or already_queued:
                    outbox.wake()
            operation_status = "partial" if failed else "completed"
            await self._finish_operation(
                operation_id,
                status=operation_status,
                bound_sessions=len(identities),
                compared_sessions=matched,
                detected_sessions=detected,
                enqueued_sessions=queued + already_queued,
                acknowledged_sessions=acknowledged,
                verified_sessions=0,
                failed_sessions=failed,
                index_totals=index_totals,
                index_writable=index_writable,
            )
        except Exception as exc:
            await self._finish_operation(
                operation_id,
                status="failed",
                bound_sessions=len(identities),
                compared_sessions=matched,
                detected_sessions=detected,
                enqueued_sessions=queued + already_queued,
                acknowledged_sessions=acknowledged,
                verified_sessions=0,
                failed_sessions=max(1, failed),
                index_totals=index_totals,
                index_writable=index_writable,
                error_message=str(exc),
            )
            raise

        detail = await self.operation(operation_id)
        return {
            "schema_version": 3,
            "source": "claude_desktop_session_index",
            "operation_id": operation_id,
            "operation": detail["operation"],
            "comparisons": detail["items"],
            "comparisons_truncated": detail["has_more"],
            "comparisons_next_cursor": detail["next_cursor"],
            "dry_run": dry_run,
            "bound_sessions": len(identities),
            "index_files": index_totals["files"],
            "index_records": index_totals["records"],
            "index_unreadable": index_totals.get("unreadable", 0),
            "index_limit_reached": _index_truncated(index_totals),
            "index_writable": index_writable,
            "matched": matched,
            "unmatched": len(unmatched),
            "unmatched_session_ids": unmatched[:50],
            "unmatched_session_refs": [_session_ref(value) for value in unmatched[:50]],
            "matched_without_labels": no_labels,
            "unchanged": unchanged,
            "detected": detected,
            "ai_matrx_out_of_step": out_of_step,
            "ai_matrx_out_of_step_fields": out_of_step_fields,
            "pins": {
                "local": pins_local,
                "ai_matrx": pins_cloud if pins_cloud_known else None,
                "ai_matrx_known": pins_cloud_known,
                "to_pin": pins_to_add,
                "to_unpin": pins_to_remove,
                "to_reconcile": pins_to_add + pins_to_remove,
            },
            "queued": queued,
            "already_queued": already_queued,
            "acknowledged": acknowledged,
            "verified": 0,
            "unreadable_identities": unreadable_identity,
            "sample_titles": titles,
            "push_down": {
                "user_titled_sessions": push_candidates,
                "written": written,
                "already_identical": push_identical,
                "deferred_to_claude": deferred,
                "refused": refused,
                "refusal_reasons": refusal_reasons,
                "sample_titles": push_samples,
            },
        }

    async def verify(self, operation_id: str) -> dict[str, Any]:
        """Refetch AI Matrx and reread Claude, then prove each prior outcome."""
        async with self._sync_lock:
            await self._recover_interrupted_operations()
            source = await self._db.fetchone(
                """SELECT operation_id FROM coding_session_metadata_sync_operations
                   WHERE operation_id=?""",
                (operation_id,),
            )
            if source is None:
                raise ClaudeTitleSyncBlocked("unknown_operation")
            identities = await self._identities()
            by_id = {
                str(item["provider_session_id"]): item
                for item in identities
                if isinstance(item.get("provider_session_id"), str)
            }
            index, index_totals = await self._read_index()
            index_writable = await asyncio.to_thread(_record_paths_writable, index)
            if _index_incomplete(index_totals):
                raise ClaudeTitleSyncBlocked("claude_index_incomplete")
            sent = await self._sent_digests()
            previous = await self._db.fetchall(
                """SELECT * FROM coding_session_metadata_sync_rows
                   WHERE operation_id=? ORDER BY session_ref""",
                (operation_id,),
            )
            verification_id = await self._start_operation(
                mode="verify", parent_operation_id=operation_id
            )
            verified = acknowledged = pending = failed = 0
            for prior in previous:
                provider_session_id = str(prior["provider_session_id"])
                identity = by_id.get(provider_session_id)
                native_id = raw_session_id(provider_session_id)
                entry = index.get(native_id) if native_id else None
                current_local = entry.metadata_payload() if entry else {}
                current_cloud = _cloud_detail_values(identity) if identity else {}
                chosen = json.loads(str(prior["chosen_values_json"]))
                action = str(prior["action"])
                state = "failed"
                reason = "session_missing_during_verification"
                receipt_id = prior["receipt_id"]
                intent_id = prior["write_intent_id"]
                outcome: dict[str, Any] = {
                    "local_matches_chosen": all(
                        current_local.get(field) == value
                        for field, value in chosen.items()
                    ),
                    "ai_matrx_fields_observed": sorted(current_cloud),
                }
                expected_digest: str | None = None
                if action == "write_local_then_observe" and intent_id is not None:
                    intent = await self._db.fetchone(
                        """SELECT desired_payload_json FROM coding_session_title_push_intents
                           WHERE intent_id=?""",
                        (intent_id,),
                    )
                    if intent is not None:
                        desired_payload = json.loads(
                            str(intent["desired_payload_json"])
                        )
                        expected_digest = payload_digest(desired_payload)
                        desired_title = desired_payload.get("title")
                        cloud_converged = bool(
                            identity
                            and identity.get("claude_title") == desired_title
                            and identity.get("conversation_title") == desired_title
                        )
                        local_converged = current_local.get("title") == desired_title
                        acked = sent.get(provider_session_id) == expected_digest
                        outcome.update(
                            {
                                "local_converged": local_converged,
                                "ai_matrx_converged": cloud_converged,
                                "acknowledged": acked,
                            }
                        )
                        if local_converged and acked and cloud_converged:
                            state, reason = "verified", "both_sides_reread_equal"
                            verified += 1
                        elif local_converged and acked:
                            state, reason = "acknowledged", "awaiting_ai_matrx_reread"
                            acknowledged += 1
                        elif local_converged:
                            state, reason = "enqueued", "awaiting_acknowledgement"
                            pending += 1
                        else:
                            failed += 1
                elif entry is not None:
                    expected_digest = payload_digest(current_local)
                    acked = sent.get(provider_session_id) == expected_digest
                    observed_local_fields = set(current_local).intersection(
                        _DETAIL_FIELDS
                    )
                    exposed_equal = bool(observed_local_fields) and all(
                        field in current_cloud
                        and current_cloud.get(field) == current_local.get(field)
                        for field in observed_local_fields
                    )
                    outcome.update(
                        {
                            "acknowledged": acked,
                            "observed_fields_equal": exposed_equal,
                        }
                    )
                    if acked and exposed_equal:
                        state, reason = "verified", "reread_fields_equal"
                        verified += 1
                    elif acked:
                        state, reason = "acknowledged", "cloud_detail_not_yet_exposed"
                        acknowledged += 1
                    else:
                        state = "enqueued" if receipt_id is not None else "detected"
                        reason = "awaiting_acknowledgement"
                        pending += 1
                else:
                    failed += 1

                async with write_gate():
                    await self._record_operation_row(
                        operation_id=verification_id,
                        provider_session_id=provider_session_id,
                        local_values=current_local,
                        cloud_values=current_cloud,
                        chosen_values=chosen,
                        direction=str(prior["direction"]),
                        action="verify",
                        reason=reason,
                        state=state,
                        receipt_id=receipt_id,
                        write_intent_id=intent_id,
                        outcome=outcome,
                    )
                    if intent_id is not None and state in {"verified", "acknowledged"}:
                        await self._db.execute(
                            """UPDATE coding_session_title_push_intents
                               SET status=?, updated_at=? WHERE intent_id=?""",
                            (state, _utc_now(), intent_id),
                        )
                    await self._db.commit()

            await self._finish_operation(
                verification_id,
                status="partial" if failed else "completed",
                bound_sessions=len(previous),
                compared_sessions=len(previous),
                detected_sessions=0,
                enqueued_sessions=pending,
                acknowledged_sessions=acknowledged,
                verified_sessions=verified,
                failed_sessions=failed,
                index_totals=index_totals,
                index_writable=index_writable,
            )
            return await self.operation(verification_id)

    async def retry_push_intent(self, intent_id: str) -> dict[str, Any]:
        """Retry one durable write/convergence intent with fresh local fences."""
        async with self._sync_lock:
            await self._recover_interrupted_operations()
            intent = await self._db.fetchone(
                """SELECT * FROM coding_session_title_push_intents WHERE intent_id=?""",
                (intent_id,),
            )
            if intent is None:
                raise ClaudeTitleSyncBlocked("unknown_push_intent")
            if str(intent["status"]) == "verified":
                proof = await self._db.fetchone(
                    """SELECT rows.operation_id
                       FROM coding_session_metadata_sync_rows AS rows
                       JOIN coding_session_metadata_sync_operations AS operations
                         ON operations.operation_id = rows.operation_id
                       WHERE rows.write_intent_id=? AND rows.state='verified'
                       ORDER BY operations.started_at DESC LIMIT 1""",
                    (intent_id,),
                )
                if proof is not None:
                    return await self.operation(str(proof["operation_id"]))
                raise ClaudeTitleSyncBlocked("push_intent_already_verified")
            identities = await self._identities()
            identity = next(
                (
                    item
                    for item in identities
                    if item.get("provider_session_id") == intent["provider_session_id"]
                ),
                None,
            )
            if identity is None:
                raise ClaudeTitleSyncBlocked("binding_no_longer_available")
            index, index_totals = await self._read_index()
            index_writable = await asyncio.to_thread(_record_paths_writable, index)
            if _index_incomplete(index_totals):
                raise ClaudeTitleSyncBlocked("claude_index_incomplete")
            entry = index.get(str(intent["cli_session_id"]))
            if entry is None:
                raise ClaudeTitleSyncBlocked("local_session_not_found")
            title = str(intent["desired_title"])
            if len(title) > MAX_TITLE_CHARS:
                raise ClaudeTitleSyncBlocked("title_exceeds_claude_limit")
            retry_id = await self._start_operation(
                mode="retry", parent_operation_id=str(intent["operation_id"])
            )
            result = self._writer.write_title(
                cli_session_id=entry.cli_session_id,
                title=title,
                record_paths=entry.record_paths,
            )
            payload = json.loads(str(intent["desired_payload_json"]))
            receipt_id: int | None = None
            state = "failed"
            enqueue_error: str | None = None
            if result.applied:
                outcome = {
                    **result.summary(),
                    "copies": [
                        {"status": item.status, "detail": item.detail}
                        for item in result.outcomes
                    ],
                }
                async with write_gate():
                    await self._db.execute(
                        """UPDATE coding_session_title_push_intents SET
                               status='local_write_succeeded',
                               copy_outcomes_json=?, error_message=NULL,
                               updated_at=? WHERE intent_id=?""",
                        (json.dumps(outcome, sort_keys=True), _utc_now(), intent_id),
                    )
                    await self._db.commit()
                request = session_metadata_request(
                    provider_session_id=str(intent["provider_session_id"]),
                    provider_project_key=(
                        str(identity["provider_project_key"])
                        if identity.get("provider_project_key") is not None
                        else None
                    ),
                    payload=payload,
                )
                try:
                    receipt = await self._label_outbox().enqueue(request)
                except Exception as exc:
                    enqueue_error = str(exc)
                    state = "failed"
                else:
                    receipt_id = receipt.receipt_id
                    state = "enqueued"
                    await self._record_pushed(
                        str(intent["provider_session_id"]), title_sha256(title)
                    )
            else:
                outcome = {
                    **result.summary(),
                    "copies": [
                        {"status": item.status, "detail": item.detail}
                        for item in result.outcomes
                    ],
                }
            async with write_gate():
                await self._db.execute(
                    """UPDATE coding_session_title_push_intents SET
                           status=?, receipt_id=?, copy_outcomes_json=?,
                           error_message=?, updated_at=? WHERE intent_id=?""",
                    (
                        (
                            "convergence_queued"
                            if result.applied and enqueue_error is None
                            else "enqueue_failed"
                            if result.applied
                            else "refused"
                        ),
                        receipt_id,
                        json.dumps(outcome, sort_keys=True),
                        enqueue_error if result.applied else "one_or_more_copies_refused",
                        _utc_now(),
                        intent_id,
                    ),
                )
                await self._record_operation_row(
                    operation_id=retry_id,
                    provider_session_id=str(intent["provider_session_id"]),
                    local_values=entry.metadata_payload(),
                    cloud_values=_cloud_detail_values(identity),
                    chosen_values={**entry.metadata_payload(), "title": title},
                    direction="ai_matrx_to_claude",
                    action="retry_write_and_observe",
                    reason="user_retried_push_intent",
                    state=state,
                    receipt_id=receipt_id,
                    write_intent_id=intent_id,
                    outcome=outcome,
                )
                await self._db.commit()
            await self._finish_operation(
                retry_id,
                status="completed" if state == "enqueued" else "partial",
                bound_sessions=1,
                compared_sessions=1,
                detected_sessions=1,
                enqueued_sessions=int(state == "enqueued"),
                acknowledged_sessions=0,
                verified_sessions=0,
                failed_sessions=int(state != "enqueued"),
                index_totals=index_totals,
                index_writable=index_writable,
            )
            return await self.operation(retry_id)

    # ---------------------------------------------------------- loop lifecycle

    @property
    def active(self) -> bool:
        """True while the background reconcile loop is running."""
        return self._task is not None and not self._task.done()

    async def start_background(self) -> None:
        """Start the periodic reconcile loop (no-op when the knob is off)."""
        if self.active:
            return
        if not is_auto_label_sync_enabled():
            logger.info(
                "[title_sync] automatic pin/title reconcile is OFF — Claude Code "
                "pins, titles and archive state will only reach AI Matrx when "
                "someone presses Sync on the Coding Sessions page. Turn %s back "
                "on in Settings to restore the %d-minute loop.",
                AUTO_LABEL_SYNC_ENABLED_SETTING,
                AUTO_LABEL_SYNC_DEFAULT_INTERVAL_MINUTES,
            )
            return
        self._stopping = False
        self._task = asyncio.create_task(
            self._loop(), name="claude_session_metadata_reconciler"
        )

    async def stop(self) -> None:
        self._stopping = True
        task = self._task
        self._task = None
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass

    async def _loop(self) -> None:
        """One reconcile per tick, serialized against every UI-triggered sync."""
        while not self._stopping:
            delay = auto_label_sync_interval_seconds()
            if not is_auto_label_sync_enabled():
                # The knob is read fresh every tick, so turning it off takes
                # effect without a restart — and turning it back on resumes.
                logger.debug(
                    "[title_sync] tick skipped — %s is off in Settings; turn it "
                    "on to resume automatic pin/title reconciliation.",
                    AUTO_LABEL_SYNC_ENABLED_SETTING,
                )
            elif self._sync_lock.locked():
                # A Coding Sessions page click owns the reconciler right now.
                # Overlapping the two is exactly what the operation lock exists
                # to prevent, so this tick stands down; the next one picks it up.
                logger.debug(
                    "[title_sync] tick skipped — a sync started from the Coding "
                    "Sessions page is still running; retrying in %.0fs.",
                    delay,
                )
            else:
                try:
                    await self.sync()
                except ClaudeTitleSyncBlocked as exc:
                    # Signed out, offline, or unconfigured are ordinary desktop
                    # states, never ERRORs. They are also why the retry is
                    # short: the first pass should land right after sign-in.
                    delay = min(delay, AUTO_LABEL_SYNC_BLOCKED_RETRY_SECONDS)
                    if exc.reason == "no_active_user_jwt":
                        logger.info(
                            "[title_sync] pass skipped: %s",
                            session_blocker(lane="claude_label_sync"),
                        )
                    else:
                        logger.debug(
                            "[title_sync] pass skipped: %s — retrying in %.0fs.",
                            exc.reason,
                            delay,
                        )
                except asyncio.CancelledError:
                    raise
                except Exception:  # noqa: BLE001
                    # A real failure. The operation record the Coding Sessions
                    # page reads already carries the per-pass evidence; this is
                    # the loud copy so it is never only visible in the UI.
                    logger.error(
                        "[title_sync] automatic pin/title reconcile pass FAILED — "
                        "Claude Code pins, titles and archive state are NOT "
                        "reaching AI Matrx. Open the Coding Sessions page and "
                        "press Sync to see the failing operation.",
                        exc_info=True,
                    )
            try:
                await asyncio.sleep(delay)
            except asyncio.CancelledError:
                raise

    async def pin_divergence(self) -> dict[str, Any]:
        """What the last full pass found about pins, for the screen to say.

        Read back from that pass's own per-session rows rather than counted
        again here: those rows already hold this Mac's payload AND what AI
        Matrx was holding for every identity the pass walked, so the number on
        the screen is the same number the comparison list can be opened on —
        never a second, differently-computed one.

        This exists because the divergence was invisible. On 2026-09-18 the
        server held 116 of Claude's 218 pins as not-favourite and 58
        favourites that were not pinned, and nothing on any screen said so;
        the last ``is_favorite`` write had been three days earlier.
        ``checked`` is false when no pass has completed, and then the counts
        are None rather than 0 — an unread divergence is not a converged one.
        """
        # Only a pass that actually COMPARED something may be believed. This
        # used to key on ``completed_at IS NOT NULL`` alone, and on a fresh
        # engine home the last apply pass is blocked before it compares
        # anything — measured 2026-09-18 on a temp-home engine: blocked
        # ``no_active_user_jwt``, journalled status ``failed`` with
        # ``compared_sessions`` 0 — so this returned ``checked: true`` with
        # every count 0 and the screen said the pins AGREE. That converged
        # zero is exactly the lie this payload exists to prevent.
        row = await self._db.fetchone(
            """SELECT operation_id, completed_at, status
                 FROM coding_session_metadata_sync_operations
                WHERE completed_at IS NOT NULL AND mode = 'apply'
                  AND status IN ('completed', 'partial')
                  AND compared_sessions > 0
             ORDER BY completed_at DESC LIMIT 1"""
        )
        if row is None:
            # Nothing trustworthy. Say WHY, from the last attempt if there was
            # one, so the screen carries a remedy instead of a shrug.
            attempt = await self._db.fetchone(
                """SELECT status, error_message, compared_sessions, completed_at
                     FROM coding_session_metadata_sync_operations
                    WHERE completed_at IS NOT NULL AND mode = 'apply'
                 ORDER BY completed_at DESC LIMIT 1"""
            )
            if attempt is None:
                why = (
                    "no reconcile pass has finished on this Mac yet, so the "
                    "difference between this Mac's pins and AI Matrx's is "
                    "not known"
                )
            elif not int(attempt["compared_sessions"] or 0):
                # The blocked sentence already explains that no comparison
                # happened, so it stands alone — a second clause saying the
                # same thing is noise on a one-row status line.
                why = blocked_sentence(attempt["error_message"])
            else:
                why = (
                    "the last reconcile pass compared no conversations, so "
                    "the difference between this Mac's pins and AI Matrx's "
                    "is not known"
                )
            return {
                "checked": False,
                "reason": why,
                "last_attempt_at": attempt["completed_at"] if attempt else None,
                "last_attempt_status": attempt["status"] if attempt else None,
                "local": None,
                "ai_matrx": None,
                "to_pin": None,
                "to_unpin": None,
                "to_reconcile": None,
                "last_pass_at": None,
                "last_pass_status": None,
            }
        rows = await self._db.fetchall(
            """SELECT local_values_json, cloud_values_json
                 FROM coding_session_metadata_sync_rows
                WHERE operation_id = ?""",
            (str(row["operation_id"]),),
        )
        local_pins = cloud_pins = to_pin = to_unpin = 0
        # Identities AI Matrx actually stated a favourite for. Zero means the
        # server never said — an older aidream omits the field — and silence
        # must not render as "0 in AI Matrx, they agree".
        cloud_known = 0
        for item in rows:
            try:
                local = json.loads(str(item["local_values_json"]))
                cloud = json.loads(str(item["cloud_values_json"]))
            except (TypeError, ValueError):
                continue
            if not isinstance(local, dict) or not isinstance(cloud, dict):
                continue
            if local.get("is_pinned") is True:
                local_pins += 1
            if "is_pinned" in cloud:
                cloud_known += 1
                if cloud.get("is_pinned") is True:
                    cloud_pins += 1
            if (
                "is_pinned" in local
                and "is_pinned" in cloud
                and local.get("is_pinned") != cloud.get("is_pinned")
            ):
                if local.get("is_pinned") is True:
                    to_pin += 1
                else:
                    to_unpin += 1
        if not cloud_known and rows:
            return {
                "checked": False,
                "reason": (
                    "AI Matrx did not report whether these conversations are "
                    "favourites, so the difference between this Mac's pins "
                    "and AI Matrx's is not known — this Mac's AI Matrx server "
                    "may predate the change that reports it"
                ),
                "local": None,
                "ai_matrx": None,
                "to_pin": None,
                "to_unpin": None,
                "to_reconcile": None,
                "last_pass_at": None,
                "last_pass_status": None,
                "last_attempt_at": row["completed_at"],
                "last_attempt_status": row["status"],
                "sessions_walked": len(rows),
            }
        return {
            "checked": True,
            "reason": None,
            "local": local_pins,
            "ai_matrx": cloud_pins,
            "to_pin": to_pin,
            "to_unpin": to_unpin,
            "to_reconcile": to_pin + to_unpin,
            "last_pass_at": row["completed_at"],
            "last_pass_status": row["status"],
            "last_attempt_at": row["completed_at"],
            "last_attempt_status": row["status"],
            # Rows the pass WALKED, which is every identity it was given —
            # deliberately not called ``compared_sessions``, because the
            # operation row already uses that word for the ones it MATCHED
            # (measured on a real pass: 17 walked, 9 matched, and both
            # numbers were right under one name).
            "sessions_walked": len(rows),
        }

    async def status(self) -> dict[str, Any]:
        """Everything the Sessions screen needs, from persisted state only.

        STATUS IS A READ. It used to call :meth:`_read_index`, which REFRESHES
        the whole index before reading it, and then probed every record path
        for writability. Measured on this Mac's 79,206 record files
        (2026-09-18): the refresh alone is 69.5 s cold and 7.8 s warm, and the
        writability probe another 7.2 s — so the endpoint took 15 s warm and
        ~77 s cold, past the desktop client's 60 s timeout. The new "Pins: …"
        row therefore showed its honest "could not read" variant instead of
        numbers nearly every time, which is a screen telling the truth about a
        fact it should never have had to wait for.

        The same persisted snapshot the overview endpoint reads answers in
        **0.2 s**. Refreshing is owned by the background pass and by
        ``warm_index_cache`` at engine start — never by a poll.
        """
        await self._recover_interrupted_operations()
        # Counts and the scope only — never the 1,960 materialised entries and
        # every transcript stamp, which is what made the FIRST call after a
        # process start take a measured 173-1,552 ms on a 79,206-file index.
        facts = await index_facts()
        index_totals = facts.get("totals") or {
            "files": 0,
            "records": 0,
            "unreadable": 0,
        }
        # The writability of Claude's own records is a capability probe that
        # opens every one of 79,206 files, so it is not re-run per poll: the
        # sync pass already measures it in full and journals it, and this
        # reports that measurement with its age. None = never measured, which
        # is not the same as "not writable" and must not render as one.
        writable_row = await self._db.fetchone(
            """SELECT index_writable, started_at
                 FROM coding_session_metadata_sync_operations
                WHERE completed_at IS NOT NULL AND index_writable_probed = 1
             ORDER BY completed_at DESC LIMIT 1"""
        )
        index_writable = (
            bool(writable_row["index_writable"]) if writable_row is not None else None
        )
        index_writable_measured_at = (
            writable_row["started_at"] if writable_row is not None else None
        )
        sync = await self._sync_meta.get_last_sync("claude_session_metadata")
        row = await self._db.fetchone(
            "SELECT count(*) AS n FROM claude_session_metadata_sent"
        )
        pushed = await self._db.fetchone(
            "SELECT count(*) AS n FROM claude_session_title_pushed"
        )
        latest = await self._db.fetchone(
            """SELECT * FROM coding_session_metadata_sync_operations
               ORDER BY started_at DESC LIMIT 1"""
        )
        intents = await self._db.fetchall(
            """SELECT status, count(*) AS count
               FROM coding_session_title_push_intents GROUP BY status"""
        )
        return {
            "schema_version": 3,
            "source": "claude_desktop_session_index",
            # Additive (no version bump): the background loop's live state, so
            # the Coding Sessions page can say plainly whether pins reconcile
            # on their own and how often.
            "auto_sync_enabled": is_auto_label_sync_enabled(),
            "auto_sync_running": self.active,
            "auto_sync_interval_seconds": auto_label_sync_interval_seconds(),
            "index_writable": index_writable,
            "index_writable_measured_at": index_writable_measured_at,
            "index_writable_reason": (
                None
                if index_writable is not None
                else (
                    "no reconcile pass has probed Claude Code's records for "
                    "writability yet — a pass blocked before it could (for "
                    "example when this Mac is not signed in to AI Matrx) does "
                    "not measure it, and an unmeasured probe is not a verdict"
                )
            ),
            "pushed_sessions": int(pushed["n"]) if pushed else 0,
            "index_available": index_totals["files"] > 0,
            "index_files": index_totals["files"],
            "index_records": index_totals["records"],
            "index_unreadable": index_totals.get("unreadable", 0),
            "index_limit": MAX_INDEX_FILES,
            "index_limit_reached": _index_truncated(index_totals),
            "synced_sessions": int(row["n"]) if row else 0,
            "acknowledged_sessions": int(row["n"]) if row else 0,
            "latest_operation": dict(latest) if latest is not None else None,
            # The pin divergence the Sessions screen states out loud: how many
            # pins this Mac holds, how many AI Matrx holds, how many one pass
            # would still have to move, and when the last pass finished.
            "pin_divergence": await self.pin_divergence(),
            # Which account+org the pins were read from, and why. Absent scope
            # = the pins are UNKNOWN and every ledger pin stands.
            "pin_scope": facts.get("active_scope"),
            "pin_scope_reason": facts.get("active_scope_reason"),
            "push_intents_by_state": {
                str(item["status"]): int(item["count"]) for item in intents
            },
            "last_sync": sync,
        }


_reconciler: ClaudeSessionMetadataReconciler | None = None


def get_claude_session_metadata_reconciler() -> ClaudeSessionMetadataReconciler:
    """One engine-owned reconciler: its lock serializes every HTTP operation."""
    global _reconciler
    if _reconciler is None:
        _reconciler = ClaudeSessionMetadataReconciler()
    return _reconciler


__all__ = [
    "AUTO_LABEL_SYNC_BLOCKED_RETRY_SECONDS",
    "AUTO_LABEL_SYNC_DEFAULT_ENABLED",
    "AUTO_LABEL_SYNC_DEFAULT_INTERVAL_MINUTES",
    "AUTO_LABEL_SYNC_ENABLED_SETTING",
    "AUTO_LABEL_SYNC_INTERVAL_SETTING",
    "AUTO_LABEL_SYNC_MAX_INTERVAL_MINUTES",
    "AUTO_LABEL_SYNC_MIN_INTERVAL_MINUTES",
    "ClaudeSessionMetadataReconciler",
    "ClaudeTitleSyncBlocked",
    "auto_label_sync_interval_seconds",
    "get_claude_session_metadata_reconciler",
    "is_auto_label_sync_enabled",
    "payload_digest",
    "raw_session_id",
    "session_metadata_request",
]
