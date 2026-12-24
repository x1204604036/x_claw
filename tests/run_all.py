"""Run all direct module checks."""
import asyncio
import tempfile
from pathlib import Path

from tests.config.test_config import check_config
from tests.models.test_models import check_models
from tests.tools.test_tools import check_tools
from tests.tools.test_registry import check_registry
from tests.agent.test_agent import check_agent
from tests.web.test_api import check_api
from tests.memory.test_memory import check_memory
from tests.memory.test_service import check_service
from tests.memory.test_long_term import check_long_term
from tests.memory.test_long_term_integration import check_long_term_integration
from tests.memory.test_extractor import check_extractor
from tests.memory.test_memory_guards import check_memory_guards
from tests.memory.test_memory_jobs import check_memory_jobs
from tests.memory.test_semantic import check_semantic
from tests.context.test_context import check_context
from tests.web.test_sessions import check_sessions
from tests.web.test_memories import check_memories_api
from tests.prompts.test_prompts import check_prompts
from tests.observability.test_tracing import check_tracing
from tests.evals.test_evals import check_evals
from tests.evals.test_phase_one import check_phase_one
from tests.skills.test_skills import check_skills
from tests.skills.test_integration import check_skill_integration
from tests.skills.test_learning import check_skill_learning
from tests.skills.test_end_to_end import check_skill_end_to_end
from tests.skills.test_guards import check_skill_guards
from tests.skills.test_selection import check_skill_selection
from tests.skills.test_review_regressions import check_skill_review_regressions
from tests.skills.test_switches import check_skill_switches
from tests.web.test_skills import check_skills_api

async def main() -> None:
    await check_registry()
    await check_config()
    await check_prompts()
    await check_models()
    await check_memory()
    await check_long_term()
    await check_memory_guards()
    await check_memory_jobs()
    await check_semantic()
    await check_extractor()
    await check_service()
    await check_long_term_integration()
    await check_context()
    await check_skills()
    await check_skill_integration()
    await check_skill_learning()
    await check_skill_end_to_end()
    await check_skill_guards()
    await check_skill_selection()
    await check_skill_review_regressions()
    await check_skill_switches()
    await check_skills_api()
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        await check_tools(root / "tools")
        await check_agent(root / "agent")
        await check_api(root / "api")
    await check_sessions()
    await check_memories_api()
    await check_tracing()
    await check_evals()
    await check_phase_one()
    print("all checks passed")


if __name__ == "__main__":
    asyncio.run(main())
