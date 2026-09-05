"""Read-only routes for configuration and available capabilities."""

from __future__ import annotations

import os
from typing import Any

from fastapi import APIRouter, HTTPException

from ...agents.runtime import get_runtime as get_agent_runtime
from ...application.runtime import get_runtime as get_application_runtime
from ...runtime.config import get_config as load_config
from ...skills import SkillRegistry
from ...tools import ToolPolicy
from ...tools.runtime import get_runtime as get_tool_runtime


def build_catalog_router() -> APIRouter:
    config = load_config()
    agents = get_agent_runtime().agents
    request_tasks = get_application_runtime().request_tasks
    tools = get_tool_runtime().tools
    router = APIRouter(tags=["catalog"])

    @router.get("/health")
    async def health() -> dict[str, Any]:
        provider = config.providers.get(config.default_provider)
        return {
            "status": "ok",
            "default_provider": config.default_provider,
            "default_model": provider.model if provider else None,
            "default_agent": config.default_agent,
            "active_requests": len(request_tasks.tasks),
        }

    @router.get("/v1/models")
    async def list_models() -> dict[str, Any]:
        provider = config.providers.get(config.default_provider)
        return {
            "default_provider": config.default_provider,
            "default_model": provider.model if provider else None,
            "providers": [
                {
                    "name": name,
                    "default_model": item.model,
                    "models": list(item.models),
                }
                for name, item in config.providers.items()
            ],
        }

    @router.get("/v1/agents")
    async def list_agents() -> dict[str, Any]:
        return {
            "default": config.default_agent,
            "agents": [
                {
                    "name": item.name,
                    "description": item.description,
                    "provider": item.provider,
                    "model": item.model,
                    "memory_scope": item.memory_scope,
                    "tools": item.tools,
                    "skills": item.skills,
                }
                for item in agents.list()
            ],
        }

    @router.get("/v1/tools")
    async def list_tools() -> dict[str, Any]:
        policy = ToolPolicy(config.tool_policy)
        return {
            "tools": [
                {
                    "name": schema["name"],
                    "description": schema["description"],
                    "policy": policy.action_for(schema["name"]),
                }
                for schema in tools.schemas()
            ]
        }

    @router.get("/v1/skills")
    async def list_skills() -> dict[str, Any]:
        registry = _skills(config.skill_directories)
        return {
            "directories": [str(path) for path in config.skill_directories],
            "skills": [
                {
                    "name": item.metadata.name,
                    "description": item.metadata.description,
                    "version": item.metadata.version,
                    "required_tools": list(item.metadata.required_tools),
                    "keywords": list(item.metadata.keywords),
                    "path": str(item.path),
                }
                for item in registry.list()
            ],
            "issues": [
                {"path": str(issue.path), "message": issue.message}
                for issue in registry.issues
            ],
        }

    @router.get("/v1/skills/{name}")
    async def get_skill(name: str) -> dict[str, Any]:
        try:
            content = _skills(config.skill_directories).load(name)
        except KeyError as exc:
            raise HTTPException(404, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        metadata = content.descriptor.metadata
        return {
            "name": metadata.name,
            "description": metadata.description,
            "version": metadata.version,
            "required_tools": list(metadata.required_tools),
            "keywords": list(metadata.keywords),
            "instructions": content.instructions,
            "content_hash": content.content_hash,
        }

    @router.get("/v1/config")
    async def get_config() -> dict[str, Any]:
        return {
            "default_provider": config.default_provider,
            "default_agent": config.default_agent,
            "workspace": str(config.workspace),
            "tool_workspace": str(config.tool_workspace),
            "context": {
                "max_messages": config.max_context_messages,
                "max_tokens": config.max_context_tokens,
                "max_selected_skills": config.max_selected_skills,
                "memory_search_limit": config.memory_search_limit,
            },
            "retrieval": {
                "enabled": config.retrieval.enabled,
                "chunk_size": config.retrieval.chunk_size,
                "chunk_overlap": config.retrieval.chunk_overlap,
                "top_k": config.retrieval.top_k,
                "max_context_chars": config.retrieval.max_context_chars,
                "embedding_dimensions": config.retrieval.embedding_dimensions,
                "keyword_weight": config.retrieval.keyword_weight,
                "vector_weight": config.retrieval.vector_weight,
                "min_score": config.retrieval.min_score,
            },
            "limits": {
                "max_steps": config.max_steps,
                "run_timeout_seconds": config.run_timeout_seconds,
                "max_model_requests": config.max_model_requests_per_run,
                "max_tool_calls": config.max_tool_calls_per_run,
                "max_total_tokens": config.max_total_tokens_per_run,
                "max_worker_tasks": config.max_worker_tasks,
                "max_worker_concurrency": config.max_worker_concurrency,
            },
            "providers": [
                {
                    "name": name,
                    "base_url": item.base_url,
                    "default_model": item.model,
                    "models": list(item.models),
                    "api_key_env": item.api_key_env,
                    "api_key_configured": bool(
                        item.api_key_env and os.getenv(item.api_key_env)
                    ),
                }
                for name, item in config.providers.items()
            ],
        }

    return router


def _skills(skill_directories) -> SkillRegistry:
    registry = SkillRegistry()
    registry.discover(skill_directories)
    return registry
