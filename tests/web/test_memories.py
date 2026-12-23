"""Memory management over HTTP, including deletion from recall."""
import asyncio
import tempfile
from dataclasses import replace
from pathlib import Path

import httpx

from tests.config.loader import load_test_settings
from x_claw.web.app import create_app


async def check_memories_api() -> None:
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        base = load_test_settings({"DEFAULT_MODEL": "ollama"})
        settings = replace(base, database=root / "sessions.db", tool_root=root / "tools", log_file=root / "app.log", model_io_log_file=root / "model.log", request_flow_log_file=root / "flow.log")
        app = create_app(settings)
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                added = await client.post("/api/memories", json={"category": "preference", "key": "language", "content": "Prefer Python"})
                assert added.status_code == 200, added.text
                memory_id = added.json()["id"]
                assert len((await client.get("/api/memories")).json()) == 1
                changed = await client.patch(f"/api/memories/{memory_id}", json={"content": "Prefer Rust"})
                assert changed.status_code == 200 and changed.json()["content"] == "Prefer Rust"
                assert (await client.delete(f"/api/memories/{memory_id}")).status_code == 200
                assert (await client.get("/api/memories")).json() == []
                deleted_rows = (await client.get("/api/memories?include_deleted=true")).json()
                assert len(deleted_rows) == 1 and deleted_rows[0]["id"] == memory_id
                assert deleted_rows[0]["deleted"] == 1 and deleted_rows[0]["content"] == ""
                assert (await client.delete(f"/api/memories/{memory_id}")).status_code == 404
                pinned = await client.post("/api/memories", json={"category": "preference", "key": "回答长度", "content": "回答简洁", "scope": "global"})
                assert pinned.status_code == 200 and pinned.json()["manual"] == 1
                assert pinned.json()["scope"] == "global"
                assert (await client.post("/api/memories", json={"key": "名字", "content": "小明", "scope": "global"})).status_code == 422
                assert (await client.get("/api/memories/jobs")).json() == []
                assert (await client.get("/api/memories/jobs/00000000-0000-0000-0000-000000000001")).status_code == 404
    print("memories/api: ok")


if __name__ == "__main__":
    asyncio.run(check_memories_api())
