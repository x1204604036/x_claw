# Turn Pipeline + TurnState Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 把单轮执行从一个约 500 行函数拆成显式、类型化、可独立测试的 Turn Pipeline，同时保持现有外部接口和运行行为。

**Architecture:** `TurnExecutor` 继续作为公开用例入口，但只委托给 `TurnPipeline`。`TurnState` 仅保存跨阶段共享的请求、Hook、Options、Run ID 和 Recorder；能力解析与上下文构建分别返回聚焦的阶段结果对象，Pipeline 负责 begin → capabilities → context → agent → memory → finish/fail 状态推进。

**Tech Stack:** Python 3.12+、dataclasses、asyncio、unittest、SQLite

**Spec:** `docs/architecture-review-2026-08-31.md` 的 4.2、7、8 节，以及用户批准的 Turn Pipeline + TurnState 方案

## Global Constraints

- 保持 `TurnExecutor.execute(request, hooks, options)` 与 `execute_turn()` 的公开调用方式不变。
- 不改变正常流程的 Run、Message、Event、模型日志和系统日志顺序。
- 不引入第三方依赖，不修改 Web/CLI 协议。
- `TurnState` 只保存跨阶段共享状态，不成为无边界的依赖容器。
- 所有生产代码修改遵循 failing test → minimal implementation → regression verification。

---

### Task 1: 类型化 TurnState 与全阶段 Run 生命周期

**Files:**
- Modify: `src/x_claw/application/turn_models.py`
- Create: `src/x_claw/application/turn_pipeline.py`
- Modify: `src/x_claw/application/turn.py`
- Modify: `src/x_claw/application/__init__.py`
- Test: `tests/test_webapp_architecture.py`

**Interfaces:**
- Produces: `TurnState(request, hooks, options, run_id, recorder)`。
- Produces: `TurnPipeline.execute(request, hooks, options) -> TurnResult`。
- `TurnExecutor.execute()` 保持原签名并委托 Pipeline。

- [ ] 写失败集成测试：Memory 检索在 Agent 调用前失败时，Run 必须立即进入 `failed`，不能遗留为 `running`。
- [ ] 运行该测试，确认当前 `_execute_resolved_turn()` 因异常发生在 try 块外而失败。
- [ ] 新增 `TurnState`、`TurnResult` 和 `TurnPipeline` 骨架，把 begin/fail/complete 生命周期覆盖到所有阶段。
- [ ] 运行该测试及现有 TurnExecutor 测试，确认生命周期与公开接口通过。

### Task 2: 提取能力解析阶段

**Files:**
- Modify: `src/x_claw/application/turn_pipeline.py`
- Test: `tests/test_webapp_architecture.py`
- Test: `tests/test_tools_security.py`
- Test: `tests/test_budget.py`

**Interfaces:**
- Produces: `_TurnCapabilities(tool_pipeline, context_compactor, agent_loop, context_limits)`。
- `resolve_capabilities(state)` 负责 Tool Policy、ToolPipeline、上下文预算、AgentLoop 与预算装配。

- [ ] 写失败测试：自定义 Agent Tool allowlist 在 Pipeline 执行中仍隐藏未授权 Tool，并能执行授权 Tool。
- [ ] 运行测试，确认测试只因新 Pipeline 尚未接管该阶段而失败。
- [ ] 将 Tool、预算、fallback、steer 和 ContextCompactor 装配迁入 `resolve_capabilities()`。
- [ ] 运行新增测试以及 Tool、Budget、fallback 回归测试。

### Task 3: 提取上下文构建阶段

**Files:**
- Modify: `src/x_claw/application/turn_pipeline.py`
- Test: `tests/test_memory.py`
- Test: `tests/test_skills.py`
- Test: `tests/test_context.py`

**Interfaces:**
- Produces: `_PreparedTurnContext(selection, memory_scope, memory_enabled, system_prompt)`。
- `build_context(state, capabilities)` 负责 Followup、Skill、History 压缩、Summary、Memory 检索与 Prompt 组装。

- [ ] 写失败测试：Pipeline 对 followup、summary、memory 和 skill 形成的最终模型上下文保持既有顺序与单次持久化语义。
- [ ] 运行测试，确认尚未存在独立上下文阶段时失败。
- [ ] 将上下文相关逻辑迁入 `build_context()`，保持现有事件 payload 与顺序。
- [ ] 运行 Memory、Skill、Context 和多轮对话测试。

### Task 4: 提取 Agent、Memory 与终态阶段并删除旧脚本

**Files:**
- Modify: `src/x_claw/application/turn_pipeline.py`
- Modify: `src/x_claw/application/turn.py`
- Test: `tests/test_api.py`
- Test: `tests/test_persistence_and_logging.py`

**Interfaces:**
- `run_agent(state, capabilities, context) -> str` 只运行 AgentLoop。
- `persist_memory(state, context)` 只处理候选记忆触发。
- `complete(state, answer) -> TurnResult` 与 `fail(state, error)` 只处理 Run 终态。

- [ ] 写失败测试：成功、超时、取消和模型异常分别只产生一个正确终态。
- [ ] 运行测试确认当前跨阶段异常路径至少有一个错误终态或遗留状态。
- [ ] 完成阶段迁移，删除 `_execute_resolved_turn()`，让 `turn.py` 只保留公开入口和兼容适配。
- [ ] 运行 API、日志、Memory、Multi-Agent 与 TurnExecutor 回归测试。

### Task 5: 文档与完整验证

**Files:**
- Modify: `docs/codebase-guide.md`
- Modify: `docs/architecture-review-2026-08-31.md`
- Test: `tests/`

**Interfaces:**
- Documents: 新的 Turn Pipeline 文件边界、阶段顺序和错误收尾语义。

- [ ] 更新代码导读与架构评审实施状态。
- [ ] 运行 `PYTHONPATH=src PYTHONDONTWRITEBYTECODE=1 /Users/xionglinhu/code/x_claw/.venv/bin/python -m unittest discover -s tests -v`。
- [ ] 运行 `PYTHONPYCACHEPREFIX=/tmp/x-claw-turn-pipeline /Users/xionglinhu/code/x_claw/.venv/bin/python -m compileall -q src tests`。
- [ ] 运行 `git diff --check`、复杂度统计和 `git status --short`，确认改动范围。
