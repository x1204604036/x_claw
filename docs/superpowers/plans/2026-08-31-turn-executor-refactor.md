# Turn Executor Refactor Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 用结构化请求、Hook 和运行选项替代 `execute_turn()` 的参数爆炸，并让 ConversationService 显式注入稳定依赖。

**Architecture:** 新增应用层 `TurnRequest`、`TurnHooks`、`RunLineage`、`BudgetScope` 和 `TurnOptions`；`TurnExecutor` 构造注入存储与配置，执行方法只接收三个结构化对象。ConversationService 直接调用 TurnExecutor；多 Agent Worker 使用同一执行器；旧 `execute_turn` 仅保留为兼容适配器。

**Tech Stack:** Python 3.12+、dataclasses、asyncio、unittest、FastAPI、SQLite

**Spec:** `docs/superpowers/specs/2026-08-31-turn-executor-refactor-design.md`

## Global Constraints

- 不改变现有 Run、Message、Event、日志、Memory、Skill、Tool、fallback、Inbox 和 SSE 行为。
- 不引入新的第三方依赖。
- 不覆盖当前工作区中的既有未提交改动。
- 新生产代码不得通过 `ConversationTurn` 逐项透传参数。
- 兼容入口 `execute_turn` 在本次重构后仍可被现有测试调用。

---

### Task 1: 定义结构化执行契约

**Files:**
- Create: `src/x_claw/application/turn_models.py`
- Modify: `src/x_claw/application/__init__.py`
- Test: `tests/test_webapp_architecture.py`

**Interfaces:**
- Produces: `TurnRequest`, `TurnHooks`, `RunLineage`, `BudgetScope`, `TurnOptions`
- `TurnRequest` 保存一次已解析的业务输入。
- `TurnHooks` 保存外部交互回调。
- `TurnOptions` 保存可选的 lineage、budget 和测试策略覆盖。

- [ ] **Step 1: 写失败的契约测试**

```python
def test_turn_contract_groups_input_hooks_and_options(self):
    from x_claw.application import TurnHooks, TurnOptions, TurnRequest
    self.assertTrue(dataclasses.is_dataclass(TurnRequest))
    self.assertTrue(dataclasses.is_dataclass(TurnHooks))
    self.assertTrue(dataclasses.is_dataclass(TurnOptions))
```

- [ ] **Step 2: 运行测试并确认因类型不存在而失败**

Run: `.venv/bin/python -m unittest tests.test_webapp_architecture.ApplicationBoundaryTest.test_turn_contract_groups_input_hooks_and_options -v`

- [ ] **Step 3: 实现最小类型并导出**

实现冻结、slots dataclass，使用明确类型而不是 `dict` 或 `Any` 容器。

- [ ] **Step 4: 运行契约测试并确认通过**

Run: `.venv/bin/python -m unittest tests.test_webapp_architecture.ApplicationBoundaryTest.test_turn_contract_groups_input_hooks_and_options -v`

### Task 2: 引入构造注入的 TurnExecutor

**Files:**
- Modify: `src/x_claw/application/turn.py`
- Test: `tests/test_webapp_architecture.py`
- Test: `tests/test_multiturn.py`

**Interfaces:**
- Consumes: Task 1 的结构化类型。
- Produces: `TurnExecutor.__init__(config, sessions, runs, memories, summaries, tools, memory_extractor=None)` 和 `TurnExecutor.execute(request, *, hooks=None, options=None)`。

- [ ] **Step 1: 写失败测试，使用三对象接口完成两轮对话**

测试构造真实临时 Store、FakeProvider、AgentSpec 和 TurnExecutor，断言第二轮仍能读取第一轮消息。

- [ ] **Step 2: 运行测试并确认 TurnExecutor 不存在而失败**

Run: `.venv/bin/python -m unittest tests.test_webapp_architecture.TurnExecutorTest -v`

- [ ] **Step 3: 将 execute_turn 主体迁入 TurnExecutor.execute**

把稳定服务替换为 `self.*`，把业务输入替换为 `request.*`，把回调替换为 `hooks.*`，把层级和预算替换为 `options.*`。

- [ ] **Step 4: 运行 TurnExecutor 与多轮测试**

Run: `.venv/bin/python -m unittest tests.test_webapp_architecture.TurnExecutorTest tests.test_multiturn -v`

### Task 3: 构造注入 ConversationService 并移除透传层

**Files:**
- Modify: `src/x_claw/application/conversation.py`
- Modify: `src/x_claw/dependencies.py`
- Modify: `src/x_claw/agents/context.py`
- Test: `tests/test_webapp_architecture.py`

**Interfaces:**
- Consumes: `TurnExecutor`、`TurnRequest`、`TurnHooks`。
- Produces: 显式构造的 `ConversationService(config, agents, intents, models, inbox, turn_executor)`。

- [ ] **Step 1: 写失败的架构测试**

验证 `ConversationService.__init__` 保存显式依赖，`conversation.py` 不再导入或实例化 `ConversationTurn`，`turn.py` 不再包含 `class ConversationTurn`。

- [ ] **Step 2: 运行测试并确认旧结构失败**

Run: `.venv/bin/python -m unittest tests.test_webapp_architecture.ApplicationBoundaryTest -v`

- [ ] **Step 3: 迁移 ConversationService 和依赖初始化**

ConversationService 解析 Intent、Agent、Model/Fallback、Followup，构造 TurnRequest；Memory 检索交给 TurnExecutor；dependencies 初始化一个共享 TurnExecutor 后注入 ConversationService。

- [ ] **Step 4: 运行架构和 API 测试**

Run: `.venv/bin/python -m unittest tests.test_webapp_architecture tests.test_api -v`

### Task 4: 迁移多 Agent 和兼容入口

**Files:**
- Modify: `src/x_claw/application/multi_agent.py`
- Modify: `src/x_claw/application/turn.py`
- Modify: `src/x_claw/application/__init__.py`
- Modify: `src/x_claw/cli.py`
- Test: `tests/test_multi_agent.py`
- Test: `tests/test_cli_multi_agent.py`

**Interfaces:**
- Consumes: 共享 `TurnExecutor` 和 `TurnOptions`。
- Produces: Multi-Agent Worker 的结构化 TurnRequest；旧 `execute_turn(...)` 兼容适配器。

- [ ] **Step 1: 写或调整测试，断言 Worker 使用共享执行器仍保存 lineage 和 aggregate budget**

- [ ] **Step 2: 运行多 Agent 测试并确认旧调用契约不满足新断言**

Run: `.venv/bin/python -m unittest tests.test_multi_agent tests.test_cli_multi_agent -v`

- [ ] **Step 3: 迁移 Worker 调用并实现兼容适配器**

兼容函数构造 TurnExecutor、TurnRequest、TurnHooks、TurnOptions 后委托执行，不复制主流程。

- [ ] **Step 4: 运行多 Agent、Memory、Skill 和 Tool 集成测试**

Run: `.venv/bin/python -m unittest tests.test_multi_agent tests.test_cli_multi_agent tests.test_memory tests.test_skills tests.test_tool_runtime_integration tests.test_web_tools -v`

### Task 5: 全量回归与静态审查

**Files:**
- Review: `src/x_claw/application/`
- Review: `src/x_claw/dependencies.py`
- Test: `tests/`

**Interfaces:**
- Verifies: 所有旧功能与新结构化接口。

- [ ] **Step 1: 搜索遗留生产调用**

Run: `rg -n 'ConversationTurn|execute_turn\\(' src/x_claw/application src/x_claw/webapp`

预期：生产代码没有 ConversationTurn；execute_turn 仅兼容定义或明确兼容入口。

- [ ] **Step 2: 编译应用包**

Run: `.venv/bin/python -m compileall -q src/x_claw`

- [ ] **Step 3: 运行完整测试**

Run: `.venv/bin/python -m unittest discover -s tests -v`

Expected: 149 tests pass，live provider tests 维持条件跳过。

- [ ] **Step 4: 审查差异与工作区范围**

Run: `git diff --check`，并检查 `git diff` 仅包含本重构涉及的文件和用户已有改动。
