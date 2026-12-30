"""Run all direct module checks."""
import asyncio
import tempfile
from pathlib import Path

from tests.config.test_config import check_config
from tests.models.test_models import check_models
from tests.tools.test_tools import check_tools
from tests.tools.test_registry import check_registry
from tests.tools.test_search import check_search
from tests.agent.test_agent import check_agent
from tests.agent.test_reflection import check_reflection
from tests.agent.test_task_controller import check_task_controller
from tests.agent.test_task_planner import check_task_planner
from tests.agent.test_task_runtime import check_task_runtime
from tests.agent.test_task_scenarios import check_task_scenarios
from tests.agent.test_task_search_budget import check_task_search_budget
from tests.web.test_api import check_api
from tests.memory.test_memory import check_memory
from tests.memory.test_service import check_service
from tests.memory.test_long_term import check_long_term
from tests.memory.test_long_term_integration import check_long_term_integration
from tests.memory.test_extractor import check_extractor
from tests.memory.test_memory_guards import check_memory_guards
from tests.memory.test_memory_jobs import check_memory_jobs
from tests.memory.test_semantic import check_semantic
from tests.memory.test_embedding_retry import check_embedding_retry
from tests.web.test_lifecycle import check_lifecycle
from tests.web.test_schedules import check_schedules
from tests.context.test_context import check_context
from tests.context.test_budget import check_budget
from tests.web.test_sessions import check_sessions
from tests.web.test_memories import check_memories_api
from tests.prompts.test_prompts import check_prompts
from tests.observability.test_tracing import check_tracing
from tests.evals.test_evals import check_evals
from tests.evals.test_phase_one import check_phase_one
from tests.evals.test_phase_two import check_phase_two
from tests.agent.test_runtime import check_runtime
from tests.web.test_run_controls import check_run_controls
from tests.agent.test_acceptance import check_acceptance
from tests.models.test_accounting import check_accounting
from tests.web.test_governance import check_governance
from tests.test_operations import check_operations
from tests.evals.test_live_cases import check_live_cases

from tests.skills.test_filesystem import check_file_skills
from tests.skills.test_learning import check_learning
from tests.skills.test_learning_integration import check_learning_integration
from tests.persona.test_store import check_persona_store
from tests.persona.test_learning import check_persona_learning
from tests.persona.test_runtime import check_persona_runtime
from tests.persona.test_api import check_persona_api
from tests.persona.test_guards import check_persona_guards
from tests.persona.test_recovery import check_persona_recovery
from tests.memory.test_unified import check_unified
from tests.evals.test_persona import check_persona_evals
from tests.evals.test_workflow import check_workflow
from tests.knowledge.test_knowledge import check_knowledge

async def main() -> None:
    await check_knowledge()
    await check_schedules()
    await check_lifecycle()
    await check_embedding_retry()
    check_task_controller()
    await check_task_planner()
    await check_task_runtime()
    await check_task_scenarios()
    await check_task_search_budget()
    await check_workflow()
    await check_persona_evals()
    await check_acceptance()
    await check_accounting()
    await check_governance()
    await check_operations()
    await check_live_cases()
    await check_runtime()
    await check_run_controls()
    await check_phase_two()
    await check_unified()
    await check_persona_store()
    await check_persona_learning()
    await check_persona_runtime()
    await check_persona_api()
    await check_persona_guards()
    await check_persona_recovery()
    await check_file_skills()
    await check_learning()
    await check_learning_integration()
    await check_registry()
    await check_search()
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
    await check_budget()
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        await check_tools(root / "tools")
        await check_agent(root / "agent")
        await check_reflection()
        await check_api(root / "api")
    await check_sessions()
    await check_memories_api()
    await check_tracing()
    await check_evals()
    await check_phase_one()
    print("all checks passed")


if __name__ == "__main__":
    asyncio.run(main())
