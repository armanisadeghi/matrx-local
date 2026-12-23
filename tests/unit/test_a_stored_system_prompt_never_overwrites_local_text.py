"""The cloud may hold a conversation's system prompt once and send ``system_prompt_id`` with no text.

The mirror must never write that empty value over its own copy, and fetches the text through the
access-checked lookup when it has none.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

from app.services.chat_sync.engine import ChatSyncEngine
from app.services.local_db import database as database_module
from app.services.local_db.database import LocalDatabase

CONV = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaa01"


class _Cloud:
    def __init__(self) -> None:
        self.asked: list[str] = []

    async def rpc(self, function, args):
        self.asked.append(args["p_conversation_id"])
        return "the stored prompt"


def _remote(stamp: str, **over):
    return {"id": CONV, "title": "t", "updated_at": stamp, "created_at": stamp, "system_instruction": None,
            "system_prompt_id": "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbb01", **over}


def test_a_pulled_reference_keeps_or_fetches_the_text(tmp_path: Path) -> None:
    async def main() -> None:
        db = LocalDatabase(tmp_path / "matrx.db")
        await db.connect()
        old, database_module._instance = database_module._instance, db
        try:
            engine = ChatSyncEngine()
            engine._client = cloud = _Cloud()

            async def text() -> str | None:
                row = await db.fetchone('SELECT system_instruction AS s FROM "chat"."conversation" WHERE id=?', (CONV,))
                return row["s"]

            await engine._apply_remote_row("conversation", _remote("2026-12-01T00:00:00+00:00"), source="pull")
            assert await text() == "the stored prompt"
            assert cloud.asked == [CONV]

            await db.execute('UPDATE "chat"."conversation" SET system_instruction=? WHERE id=?', ("my own copy", CONV))
            await engine._apply_remote_row("conversation", _remote("2026-12-02T00:00:00+00:00"), source="pull")
            assert await text() == "my own copy"
            assert cloud.asked == [CONV], "a text already held is not fetched again"
        finally:
            database_module._instance = old
            await db.close()

    asyncio.run(main())
