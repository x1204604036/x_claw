"""Manage skills over HTTP and preserve optimistic version checks."""
import asyncio
import tempfile
from dataclasses import replace
from pathlib import Path

import httpx

from tests.config.loader import load_test_settings
from tests.skills.fixtures import listing_skill
from x_claw.web.app import create_app


async def check_skills_api():
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        settings = replace(load_test_settings({}), database=root / "sessions.db", tool_root=root / "tools", log_file=root / "app.log", model_io_log_file=root / "model.log", request_flow_log_file=root / "flow.log")
        app = create_app(settings)
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                created = await client.post("/api/skills", json={"definition": listing_skill(), "status": "active"})
                assert created.status_code == 200, created.text
                row = created.json()
                identity = row["id"]
                assert row["manual"] and row["validation"]["schema_valid"]
                assert len((await client.get("/api/skills")).json()) == 1
                assert (await client.get("/skills")).status_code == 200
                assert (await client.get("/api/skills/catalog")).json()["tools"]["list_files"]["read_only"]
                assert (await client.post("/api/skills", json={"definition": listing_skill()})).status_code == 409
                changed = await client.patch(f"/api/skills/{identity}", json={"expected_version": 1, "status": "disabled"})
                assert changed.status_code == 200 and changed.json()["version"] == 2
                stale = await client.patch(f"/api/skills/{identity}", json={"expected_version": 1, "status": "active"})
                assert stale.status_code == 409
                versions = (await client.get(f"/api/skills/{identity}/versions")).json()
                assert len(versions) == 2
                restored = await client.post(f"/api/skills/{identity}/restore", json={"version": 1, "expected_version": 2})
                assert restored.status_code == 200 and restored.json()["version"] == 3 and restored.json()["status"] == "candidate"
                assert (await client.patch(f"/api/skills/{identity}", json={"expected_version": 3, "status": "active"})).status_code == 200
                bad = {**listing_skill(), "name": "missing", "required_tools": ["get_weather"]}
                assert (await client.post("/api/skills", json={"definition": bad})).status_code == 422
                assert (await client.get("/api/skills/jobs")).json() == []
                assert (await client.get("/api/skills/experiences")).json() == []
                assert (await client.delete(f"/api/skills/{identity}")).status_code == 200
                assert (await client.get("/api/skills")).json() == []
                assert (await client.get(f"/api/skills/{identity}")).status_code == 404
                assert (await client.get(f"/api/skills/{identity}/versions")).status_code == 404
                tombstone = (await client.get("/api/skills?include_deleted=true")).json()[0]
                assert tombstone["deleted"] and tombstone["definition"] is None
                assert (await client.post("/api/skills", json={"definition": listing_skill(), "status": "active"})).status_code == 200
    print("skills/api: ok")


if __name__ == "__main__":
    asyncio.run(check_skills_api())
