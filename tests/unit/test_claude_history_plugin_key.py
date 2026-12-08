"""Claude Code history is filed under the account the Claude Code plugin signs in as (its key), never a second owner.

The plugin's hooks mirror every session live under its key's account (Arman's Macs: the Matrx Agents service
account). ``chat.coding_session`` is unique per owner, so an importer that filed the same session under the signed-in
person would create it twice. Drives the real importer and capture reconciler against a recording stand-in server.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from matrx_coding_history.importer import _conversation_id
from matrx_coding_history.plugin_identity import HELD_BY_OTHER_OWNER, PluginKeyUnusable

from app.services.coding_sessions.history_ports import PersonInventoryUnavailable

from app.services.coding_sessions.capture_reconciler import (
    CaptureReconcileBlocked,
    ClaudeCaptureReconciler,
)
from app.services.coding_sessions.claude_history import (
    ClaudeHistoryImporter,
    ClaudeHistoryImportRequest,
    _AccountSnapshot,
)
from app.services.coding_sessions.service import CodingSessionBridgeOutbox
from app.services.local_db.database import LocalDatabase

SERVER = "https://server.test"
KEY = "mxk_test_plugin_key_" + "k" * 32
KEY_USER = "d0000000-0000-4000-8000-0000000000dd"
KEY_ORG = "44444444-4444-4444-8444-444444444444"
PERSON_USER = "00000000-0000-4000-8000-000000000001"
PERSON_JWT = "eyJhbGciOiJub25lIn0.eyJzdWIiOiIwMDAwMDAwMC0wMDAwLTQwMDAtODAwMC0wMDAwMDAwMDAwMDEiLCJleHAiOjQxMDI0NDQ4MDB9.signature"


async def _account() -> _AccountSnapshot:
    return _AccountSnapshot(
        True, "a" * 64, "a" * 12, "2.1.228", None, account_label="person@example.test"
    )


class _Server:
    """Answers each caller's identity list with that caller's own sessions; acknowledges every bridge envelope."""

    def __init__(self, by_jwt: dict[str, list[str]]) -> None:
        self._by_jwt = by_jwt
        self.calls: list[tuple[str, str, str | None, str | None]] = []
        self.bodies: list[dict[str, Any]] = []

    async def get(
        self,
        path: str,
        jwt: str | None = None,
        *,
        headers: dict[str, str] | None = None,
    ) -> Any:
        self.calls.append(
            ("GET", path.split("?")[0], jwt, (headers or {}).get("X-Organization-Id"))
        )
        rows = [
            {"provider_session_id": pid, "last_seen_at": "2026-01-01T00:00:00+00:00"}
            for pid in self._by_jwt.get(str(jwt), [])
        ]
        return {
            "schema_version": 2,
            "provider": "claude_code",
            "sessions": rows,
            "total_count": len(rows),
            "page_count": len(rows),
            "has_more": False,
            "complete": True,
            "next_cursor": None,
        }

    async def post(
        self,
        path: str,
        payload: dict[str, Any],
        *,
        jwt: str | None = None,
        timeout: float = 0,
        headers: dict[str, str] | None = None,
    ) -> Any:
        self.calls.append(("POST", path, jwt, (headers or {}).get("X-Organization-Id")))
        self.bodies.append(payload)
        entries = payload.get("entries") or []
        return {
            "schema_version": 1,
            "action": payload["action"],
            "provider": payload["provider"],
            "session_id": str(uuid4()),
            "conversation_id": str(uuid4()),
            "fidelity": "native",
            "accepted": len(entries) or 1,
            "duplicates": 0,
            "conflicts": 0,
        }


@pytest.fixture
async def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db = LocalDatabase(tmp_path / "matrx.db")
    await db.connect()
    try:
        from app.services import sync_client
        from app.services.coding_sessions import history_ports

        class _Daemon:
            async def access_grant(self) -> tuple[str, str]:
                return PERSON_JWT, PERSON_USER

        monkeypatch.setattr(sync_client, "get_sync_client", _Daemon)
        monkeypatch.setattr(history_ports, "get_aidream_server_url", lambda: SERVER)
        yield tmp_path, db
    finally:
        await db.close()


def _settings(tmp_path: Path, record: object | None, server: str = SERVER) -> Path:
    key_file = tmp_path / "agents-plugin-key.json"
    if record is not None:
        key_file.write_text(json.dumps(record))
    settings = tmp_path / "claude-plugin-key-file.json"
    settings.write_text(json.dumps({f"{server}/api": {"key_file": str(key_file)}}))
    return settings


def _record() -> dict[str, object]:
    return {"api_key": KEY, "user_id": KEY_USER, "organization_id": KEY_ORG}


def _write_session(config_dir: Path, session_id: str) -> None:
    project = config_dir / "projects" / "-private-project"
    project.mkdir(parents=True, exist_ok=True)
    line = {
        "type": "user",
        "uuid": str(uuid4()),
        "sessionId": session_id,
        "cwd": "/private/project",
        "message": {"role": "user", "content": "hello"},
    }
    (project / f"{session_id}.jsonl").write_bytes(json.dumps(line).encode() + b"\n")


def _importer(
    db: LocalDatabase,
    tmp_path: Path,
    settings: Path | None,
    monkeypatch: pytest.MonkeyPatch,
    server: _Server,
):
    from app.services.aidream import client as client_module

    monkeypatch.setattr(client_module, "get_aidream_client", lambda: server)
    return ClaudeHistoryImporter(
        db=db,
        outbox=CodingSessionBridgeOutbox(db=db, cloud_enabled=False),
        config_dir=tmp_path / ".claude",
        account_reader=_account,
        plugin_key_settings=settings or tmp_path / "no-settings.json",
    )


async def _selection(importer: ClaudeHistoryImporter) -> ClaudeHistoryImportRequest:
    preview = await importer.preview()
    row = preview["sessions"][0]
    return ClaudeHistoryImportRequest.model_validate(
        {
            "provider_account_key": preview["provider_account_key"],
            "sessions": [
                {
                    "session_id": row["session_id"],
                    "provider_project_key": row["project_key"],
                    "source_revision": row["source_revision"],
                }
            ],
        }
    )


@pytest.mark.anyio
async def test_a_chosen_key_files_history_as_the_key_account_straight_to_the_server(
    env, monkeypatch
) -> None:
    tmp_path, db = env
    session_id = str(uuid4())
    _write_session(tmp_path / ".claude", session_id)
    server = _Server({})
    importer = _importer(
        db, tmp_path, _settings(tmp_path, _record()), monkeypatch, server
    )

    result = await importer.import_selected(await _selection(importer))

    assert result["accepted"] is True
    posts = [(jwt, org) for method, _path, jwt, org in server.calls if method == "POST"]
    # Delivered as the key, in the key's organization; the person's token never uploads.
    assert posts and set(posts) == {(KEY, KEY_ORG)}
    # The conversation is minted from the key's account (the one the hook files the live session under).
    body = next(b for b in server.bodies if b["action"] == "append_native")
    assert body["conversation"]["conversation_id"] == _conversation_id(
        KEY_USER, body["provider_session_id"], body["provider_project_key"]
    )
    # Nothing is parked in the person's durable outbox.
    assert await db.fetchall("SELECT 1 FROM coding_session_bridge_outbox") == []


@pytest.mark.anyio
async def test_a_chosen_key_that_names_no_account_stops_and_never_falls_back_to_the_person(
    env, monkeypatch
) -> None:
    tmp_path, db = env
    _write_session(tmp_path / ".claude", str(uuid4()))
    server = _Server({})
    settings = _settings(tmp_path, {"api_key": KEY})  # no user_id, no organization_id
    importer = _importer(db, tmp_path, settings, monkeypatch, server)

    with pytest.raises(PluginKeyUnusable):
        await _selection(importer)
    assert server.calls == []
    assert await db.fetchall("SELECT 1 FROM coding_session_bridge_outbox") == []

    reconciler = ClaudeCaptureReconciler(db=db, importer=importer, client=server)
    with pytest.raises(CaptureReconcileBlocked) as blocked:
        await reconciler._cloud_identities()  # pyright: ignore[reportPrivateUsage]
    assert blocked.value.reason == "plugin_key_unusable"
    assert server.calls == []


@pytest.mark.anyio
async def test_the_inventory_is_the_keys_plus_what_the_person_already_holds(
    env, monkeypatch
) -> None:
    tmp_path, db = env
    held_by_person, held_by_key = str(uuid4()), str(uuid4())
    server = _Server({PERSON_JWT: [held_by_person, held_by_key], KEY: [held_by_key]})
    importer = _importer(
        db, tmp_path, _settings(tmp_path, _record()), monkeypatch, server
    )

    rows = await ClaudeCaptureReconciler(
        db=db, importer=importer, client=server
    )._cloud_identities()  # pyright: ignore[reportPrivateUsage]

    by_id = {row["provider_session_id"]: row["last_seen_at"] for row in rows}
    assert set(by_id) == {held_by_person, held_by_key}
    assert (
        by_id[held_by_person] == HELD_BY_OTHER_OWNER
    )  # never "missing": never filed a second time under the key
    assert by_id[held_by_key] != HELD_BY_OTHER_OWNER
    assert ("GET", "/coding-sessions/sessions", KEY, KEY_ORG) in server.calls
    assert (
        "GET",
        "/coding-sessions/sessions",
        PERSON_JWT,
        None,
    ) in server.calls  # the person only READS


@pytest.mark.anyio
async def test_with_no_key_for_this_server_the_person_files_it(
    env, monkeypatch
) -> None:
    tmp_path, db = env
    _write_session(tmp_path / ".claude", str(uuid4()))
    server = _Server({})
    # A key chosen for ANOTHER server is not this server's.
    importer = _importer(
        db,
        tmp_path,
        _settings(tmp_path, _record(), "https://elsewhere.test"),
        monkeypatch,
        server,
    )

    result = await importer.import_selected(await _selection(importer))

    assert result["accepted"] is True
    assert [
        c for c in server.calls if c[0] == "POST"
    ] == []  # the person's durable outbox, not a direct post
    assert await db.fetchall("SELECT 1 FROM coding_session_bridge_outbox") != []
    rows = await ClaudeCaptureReconciler(
        db=db, importer=importer, client=server
    )._cloud_identities()  # pyright: ignore[reportPrivateUsage]
    assert rows == [] and [c[2] for c in server.calls if c[0] == "GET"] == [PERSON_JWT]


@pytest.mark.anyio
async def test_with_a_key_chosen_and_the_person_signed_out_nothing_is_imported(env, monkeypatch) -> None:
    """Any session missing from the key's list might already be filed under the person; with the person's list
    unreadable there is no telling which, so the pass stops and nothing is sent as the key."""
    from app.services.local_db import repositories

    tmp_path, db = env
    _write_session(tmp_path / ".claude", str(uuid4()))
    server = _Server({KEY: []})
    importer = _importer(db, tmp_path, _settings(tmp_path, _record()), monkeypatch, server)

    async def _signed_out(_self: object) -> None:
        return None

    monkeypatch.setattr(repositories.TokenRepo, "get", _signed_out)

    with pytest.raises(CaptureReconcileBlocked) as blocked:
        await ClaudeCaptureReconciler(db=db, importer=importer, client=server)._cloud_identities()  # pyright: ignore[reportPrivateUsage]
    assert blocked.value.reason == "person_inventory_unavailable"
    with pytest.raises(PersonInventoryUnavailable):
        await importer.import_selected(await _selection(importer))
    assert [c for c in server.calls if c[0] == "POST"] == []


@pytest.mark.anyio
async def test_labels_are_read_and_pushed_as_the_key_account(env, monkeypatch) -> None:
    from app.services.coding_sessions.history_ports import KeyDirectOutbox
    from app.services.coding_sessions.title_sync import ClaudeSessionMetadataReconciler
    from matrx_coding_history.envelopes import session_metadata_request

    tmp_path, db = env
    held_by_key = str(uuid4())
    server = _Server({KEY: [held_by_key], PERSON_JWT: [str(uuid4())]})
    _importer(db, tmp_path, None, monkeypatch, server)  # points get_aidream_client at the stand-in
    from app.services.coding_sessions import history_ports

    monkeypatch.setattr(history_ports, "plugin_key_settings_path", lambda: _settings(tmp_path, _record()))
    reconciler = ClaudeSessionMetadataReconciler(db=db, client=server)

    rows = await reconciler._identities()  # pyright: ignore[reportPrivateUsage]
    assert [r["provider_session_id"] for r in rows] == [held_by_key]
    assert ("GET", "/coding-sessions/sessions", KEY, KEY_ORG) in server.calls
    assert all(c[2] != PERSON_JWT for c in server.calls)

    outbox = reconciler._label_outbox()  # pyright: ignore[reportPrivateUsage]
    assert isinstance(outbox, KeyDirectOutbox)
    receipt = await outbox.enqueue(
        session_metadata_request(provider_session_id=held_by_key, provider_project_key=None, payload={"title": "T"})
    )
    assert receipt.duplicate is False
    assert [(c[2], c[3]) for c in server.calls if c[0] == "POST"] == [(KEY, KEY_ORG)]


@pytest.mark.anyio
async def test_the_cloud_state_reads_the_key_accounts_sessions(env, monkeypatch) -> None:
    from app.services.coding_sessions import cloud_state, history_ports

    tmp_path, db = env
    held_by_key = str(uuid4())
    server = _Server({KEY: [held_by_key], PERSON_JWT: [str(uuid4())]})
    _importer(db, tmp_path, None, monkeypatch, server)
    monkeypatch.setattr(history_ports, "plugin_key_settings_path", lambda: _settings(tmp_path, _record()))
    monkeypatch.setattr(cloud_state, "get_db", lambda: db)

    by_session, meta = await cloud_state._fetch_cloud_inventory()  # pyright: ignore[reportPrivateUsage]

    assert meta["checked"] is True
    assert set(by_session) == {held_by_key}
    assert [(c[2], c[3]) for c in server.calls if c[0] == "GET"] == [(KEY, KEY_ORG)]
