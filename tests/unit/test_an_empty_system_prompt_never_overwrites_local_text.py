"""A pulled conversation row with no system prompt never writes that emptiness over the mirror's text."""

from __future__ import annotations

import asyncio
from pathlib import Path

from app.services.chat_sync.engine import ChatSyncEngine
from app.services.local_db import database as database_module
from app.services.local_db.database import LocalDatabase

CONV = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaa01"


def _remote(stamp: str, text: str | None):
    return {"id": CONV, "title": "t", "updated_at": stamp, "created_at": stamp, "system_instruction": text}


def test_a_newer_row_without_text_keeps_the_local_text(tmp_path: Path) -> None:
    async def main() -> None:
        db = LocalDatabase(tmp_path / "matrx.db")
        await db.connect()
        old, database_module._instance = database_module._instance, db
        try:
            engine = ChatSyncEngine()
            await engine._apply_remote_row("conversation", _remote("2026-12-01T00:00:00+00:00", "my text"), source="pull")
            await engine._apply_remote_row("conversation", _remote("2026-12-02T00:00:00+00:00", None), source="pull")
            row = await db.fetchone('SELECT system_instruction AS s FROM "chat"."conversation" WHERE id=?', (CONV,))
            assert row["s"] == "my text"
        finally:
            database_module._instance = old
            await db.close()

    asyncio.run(main())
