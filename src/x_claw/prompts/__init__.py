"""Central definitions and builders for messages sent to language models."""

from .agents import (
    ASSISTANT_SYSTEM_PROMPT,
    RESEARCHER_SYSTEM_PROMPT,
    REVIEWER_SYSTEM_PROMPT,
    SUPERVISOR_SYSTEM_PROMPT,
)
from .context import (
    PromptAssembly,
    PromptSection,
    assemble_system_prompt,
    build_augmented_system_prompt,
)
from .multi_agent import (
    PLANNING_SYSTEM_PROMPT,
    SYNTHESIS_SYSTEM_PROMPT,
    build_planning_messages,
    build_synthesis_messages,
)

__all__ = [
    "ASSISTANT_SYSTEM_PROMPT",
    "RESEARCHER_SYSTEM_PROMPT",
    "REVIEWER_SYSTEM_PROMPT",
    "SUPERVISOR_SYSTEM_PROMPT",
    "PLANNING_SYSTEM_PROMPT",
    "SYNTHESIS_SYSTEM_PROMPT",
    "build_augmented_system_prompt",
    "assemble_system_prompt",
    "PromptAssembly",
    "PromptSection",
    "build_planning_messages",
    "build_synthesis_messages",
]
