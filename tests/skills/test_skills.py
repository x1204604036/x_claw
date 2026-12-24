"""Versioning, dependency validation and protection against stale learning."""
import asyncio
import tempfile
from pathlib import Path

from tests.skills.fixtures import listing_skill
from x_claw.memory.store import SessionStore
from x_claw.tools.files import FileTools


async def check_skills():
    from x_claw.skills.store import SkillStore
    from x_claw.skills.validator import validate_definition
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        sessions = SessionStore(root / "sessions.db")
        await sessions.initialize()
        store = SkillStore(sessions)
        tools = FileTools(root / "tools")
        definition = listing_skill()
        assert validate_definition(definition, tools)["read_only"] is True
        missing = {**definition, "required_tools": ["get_weather"]}
        try:
            validate_definition(missing, tools)
        except ValueError:
            pass
        else:
            raise AssertionError("missing dependency accepted")
        invalid = {**definition, "inputs": {"type": "object", "required": "path"}}
        try:
            validate_definition(invalid, tools)
        except ValueError:
            pass
        else:
            raise AssertionError("invalid input schema accepted")
        one = await store.save(definition, status="active", manual=True)
        assert one["version"] == 1 and one["manual"]
        definition["description"] = "changed outside the store"
        assert (await store.get(one["id"]))["definition"]["description"] == "查看目录里的文件列表"
        two = await store.save({**listing_skill(), "fallback": "询问正确的目录"}, skill_id=one["id"], expected_version=1, status="active", manual=True)
        assert two["version"] == 2
        try:
            await store.save(listing_skill(), skill_id=one["id"], expected_version=1, manual=True)
        except ValueError:
            pass
        else:
            raise AssertionError("stale edit replaced a current version")
        restored = await store.restore(one["id"], 1, expected_version=2)
        assert restored["version"] == 3 and restored["definition"]["fallback"] == "目录不存在时说明错误，不编造文件。"
        assert len(await store.versions(one["id"])) == 3
        assert await store.save(listing_skill(), manual=False, status="active") is None, "automatic learning overwrote a manual skill"
        assert await store.delete(one["id"])
        assert await store.list() == []
        tombstone = (await store.list(include_deleted=True))[0]
        assert tombstone["definition"] is None and tombstone["deleted"]
        assert await store.versions(one["id"]) == [], "deleted versions still contain instructions"
        assert await store.save(listing_skill(), manual=False, status="active") is None
        assert len(await store.list(include_deleted=True)) == 1
        revived = await store.save(listing_skill(), manual=True, status="active")
        assert revived["id"] == one["id"] and not revived["deleted"]
        second_store = SkillStore(SessionStore(root / "sessions.db"))
        assert (await second_store.get(one["id"]))["status"] == "active"
        assert tools.catalog["write_file"]["read_only"] is False
    print("skills/store: ok")


if __name__ == "__main__":
    asyncio.run(check_skills())
