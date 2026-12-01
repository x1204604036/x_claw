"""读取真实配置，逐项打印 Tool 注册、权限和安全调用结果。

运行：.venv/bin/python tests/tools/test_tool_loading.py
可通过 X_CLAW_CONFIG 指向其他配置文件。
"""

import asyncio
import json
import os
from pathlib import Path

from x_claw.config import AppConfig
from x_claw.core.events import NullObserver
from x_claw.core.models import ToolCall
from x_claw.retrieval.embedding import FeatureHashEmbedder
from x_claw.retrieval.query import KnowledgeRetriever
from x_claw.retrieval.repository import KnowledgeRepository
from x_claw.storage.database import Database
from x_claw.tools.context import ToolContext
from x_claw.tools.executor import ToolPipeline
from x_claw.tools.factory import build_tool_registry
from x_claw.tools.policy import ToolPolicy


def print_result(title: str, data: object) -> None:
    print(f"\n=== {title} ===")
    print(json.dumps(data, ensure_ascii=False, indent=2, default=str))


def test_load_tools(config: AppConfig):
    # 仅构造依赖，不初始化或查询数据库，也不请求 Web 服务。
    retriever = KnowledgeRetriever(
        KnowledgeRepository(Database(config.workspace / "x_claw.db")),
        FeatureHashEmbedder(config.retrieval.embedding_dimensions),
        config.retrieval,
    )
    registry = build_tool_registry(config, knowledge_retriever=retriever)
    print_result(
        "加载 Tool",
        {
            "config": str(Path(os.getenv("X_CLAW_CONFIG", "config.toml")).resolve()),
            "web_enabled": config.web.enabled,
            "retrieval_enabled": config.retrieval.enabled,
            "tool_names": sorted(registry.names()),
        },
    )
    return registry


def test_list_schemas(registry) -> None:
    print_result("Tool 名称、描述和参数 Schema", registry.schemas())


def test_agent_permissions(config: AppConfig, registry) -> None:
    details = {}
    for agent in config.agents.values():
        rules = dict(config.tool_policy)
        rules.update(agent.tool_policy)
        for name in registry.names() - set(agent.tools):
            rules[name] = "deny"
        policy = ToolPolicy(rules)
        details[agent.name] = {
            "visible_tools": sorted(policy.visible_tools(registry.names())),
            "actions": {name: policy.action_for(name) for name in sorted(registry.names())},
        }
    print_result("各 Agent 的 Tool 权限", details)


async def test_execute_calculator(config: AppConfig, registry) -> None:
    # 只执行无网络、无文件写入的计算器调用。
    context = ToolContext(
        session_id="tool-inspection",
        run_id="tool-inspection",
        workspace=config.tool_workspace,
        artifact_dir=config.workspace / "artifacts",
    )
    pipeline = ToolPipeline(registry, ToolPolicy(config.tool_policy), context)
    if "calculator" not in pipeline.available_tools:
        print_result("执行 calculator", {"status": "不可用", "reason": "Tool Policy 禁止"})
        return
    outcome = await pipeline.execute(
        ToolCall(id="calculator-demo", name="calculator", arguments={"expression": "(12 + 9) * 2"}),
        NullObserver(),
        step=1,
    )
    print_result(
        "执行 calculator",
        {"name": outcome.name, "success": outcome.success, "result": outcome.model_content},
    )


def main() -> None:
    config = AppConfig.load()
    registry = test_load_tools(config)
    test_list_schemas(registry)
    test_agent_permissions(config, registry)
    asyncio.run(test_execute_calculator(config, registry))


if __name__ == "__main__":
    main()
