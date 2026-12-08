"""Whose account Claude Code's history is filed under: the Claude Code plugin's, when it signs in with a key.

The matrx Claude Code plugin mirrors every session live (its hooks) under the identity it signs in as. On a Mac
where it signs in with a key file (``/matrx:login --key-file``; Arman's Macs use the Matrx Agents service account),
the history the importer files must land under that SAME identity, or one Claude Code session is filed twice, once
per owner (``chat.coding_session`` is unique per ``created_by``). The signed-in person's own token is used only when
the plugin chose no key for this server.

The plugin remembers only the key file's PATH, per API base (``~/.matrx/claude-plugin-key-file.json``:
``{"<server>/api": {"key_file": "<path>"}}``); the key file is JSON ``{"api_key", "user_id", "organization_id", ...}``.
This module reads the key and never logs or returns any part of it except inside the identity it hands back.

The same rules run in Matrx Local and Matrx 2 (Matrx 2: ``matrx_coding.plugin_identity``).
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

from matrx_coding_history.importer import ClaudeHistoryConflict

#: Last-seen stamp given to a session another owner on this computer already holds: never missing, never behind.
HELD_BY_OTHER_OWNER = "9999-12-31T00:00:00+00:00"

_UUID = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.IGNORECASE
)


class PluginKeyUnusable(ClaudeHistoryConflict):
    """The plugin chose a key for this server, but it cannot be used. Never taken to mean "use the person":
    that would file the plugin's sessions under a second owner. The message names the file, never the key."""


@dataclass(frozen=True)
class PluginIdentity:
    """The plugin key's account: the token to send, the account it is, the organization it files in."""

    access_token: str
    user_id: str
    organization_id: str

    def __repr__(self) -> str:  # never print the key
        return f"PluginIdentity(user_id={self.user_id!r}, organization_id={self.organization_id!r})"


def _read_json(path: Path) -> Any:
    text = path.read_text(encoding="utf-8")
    return json.loads(text) if text.strip() else None


def plugin_key_identity(
    settings: Path | None, server_url: str
) -> PluginIdentity | None:
    """The plugin's key identity for ``server_url``, or None when no key is chosen for it (the person files).

    Raises PluginKeyUnusable when a key is chosen but unreadable or not a full identity."""
    if settings is None:
        return None
    try:
        chosen = _read_json(settings)
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        raise PluginKeyUnusable(
            f"the plugin's key settings {settings} cannot be read ({type(exc).__name__})"
        ) from None
    if chosen is None:
        return None  # blank: no key chosen (the plugin's own rule)
    if not isinstance(chosen, dict):
        raise PluginKeyUnusable(
            f"the plugin's key settings {settings} cannot be read (unexpected contents)"
        )
    api_base = server_url.rstrip("/") + "/api"
    entry = cast(dict[str, object], chosen).get(api_base)
    if entry is None:
        return None  # the plugin signs in to this server through the browser, as a person: theirs
    key_file = (
        cast(dict[str, object], entry).get("key_file")
        if isinstance(entry, dict)
        else None
    )
    if not isinstance(key_file, str) or not key_file:
        raise PluginKeyUnusable(
            f"the plugin's key settings {settings} name no key file for {api_base}"
        )
    try:
        record = _read_json(Path(key_file).expanduser())
    except (OSError, ValueError) as exc:
        raise PluginKeyUnusable(
            f"the plugin's key file {key_file} cannot be read ({type(exc).__name__})"
        ) from None
    if not isinstance(record, dict):
        raise PluginKeyUnusable(
            f"the plugin's key file {key_file} names no account (user_id)"
        )
    fields = cast(dict[str, object], record)
    key = fields.get("api_key")
    user_id = fields.get("user_id")
    organization_id = fields.get("organization_id")
    if not isinstance(key, str) or len(key) < 16 or any(c.isspace() for c in key):
        raise PluginKeyUnusable(f"the plugin's key file {key_file} holds no key")
    if not isinstance(user_id, str) or not _UUID.match(user_id):
        raise PluginKeyUnusable(
            f"the plugin's key file {key_file} names no account (user_id)"
        )
    if not isinstance(organization_id, str) or not _UUID.match(organization_id):
        # Never the person's organization: the key's account may not belong to it.
        raise PluginKeyUnusable(
            f"the plugin's key file {key_file} names no organization (organization_id)"
        )
    return PluginIdentity(
        access_token=key, user_id=user_id, organization_id=organization_id
    )


def with_held_by_person(
    key_rows: list[dict[str, Any]], person_rows: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """The key's inventory plus a never-missing row for every session the person already holds under their own
    account (and the key does not), so one Claude Code session is never filed under a second owner."""
    own = {
        pid
        for row in key_rows
        if isinstance(pid := row.get("provider_session_id"), str)
    }
    held = [
        {"provider_session_id": pid, "last_seen_at": HELD_BY_OTHER_OWNER}
        for row in person_rows
        if isinstance(pid := row.get("provider_session_id"), str) and pid not in own
    ]
    return key_rows + held


__all__ = [
    "HELD_BY_OTHER_OWNER",
    "PluginIdentity",
    "PluginKeyUnusable",
    "plugin_key_identity",
    "with_held_by_person",
]
