# AgentRunState Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 把 AgentLoop 单次执行期间的消息、预算、Step、计时和 fallback 状态收敛到类型化 `AgentRunState`，消除跨运行状态污染并降低内部函数传参数量。

**Architecture:** 新增 `core/agent_state.py`，只保存一次 Agent 运行中会变化的数据；`AgentLoop` 继续拥有稳定依赖与运行策略。`run()` 创建状态，模型与 Tool 阶段消费该状态，但模型调用、Tool 调度、Hook 和事件协议仍由现有组件负责。

**Tech Stack:** Python 3.12+、dataclasses、asyncio、unittest

**Spec:** `docs/superpowers/specs/2026-09-01-agent-run-state-design.md`

## Global Constraints

- 保持 `AgentLoop.run(user_input, history, system_prompt, observer, stream_handler)` 的公开签名与返回值不变。
- 保持 ReAct、流式事件、Tool 顺序、Hook 顺序和日志字段不变。
- `AgentRunState` 只保存一次运行会变化的状态，不持有 Invoker、Dispatcher、Hooks 或 Tool Registry。
- 每次 `run()` 必须从 primary provider、fallback 下标 0 和新预算开始。
- 所有生产代码修改遵循 failing test → minimal implementation → regression verification。

---

### Task 1: 定义 AgentRunState 生命周期

**Files:**
- Create: `src/x_claw/core/agent_state.py`
- Modify: `src/x_claw/core/__init__.py`
- Create: `tests/test_agent_run_state.py`

**Interfaces:**
- Produces: `AgentRunState.start(...) -> AgentRunState`
- Produces: `AgentRunState.begin_step(step: int) -> None`
- Produces: `AgentRunState.append(message: Message) -> None`
- Produces: `AgentRunState.next_fallback(*, retryable: bool) -> LLMProvider | None`

- [x] **Step 1: 写状态初始化失败测试**

```python
state = AgentRunState.start(
    user_input="new question",
    history=[Message(role="assistant", content="old answer")],
    system_prompt="system",
    observer=NullObserver(),
    budget_limits=BudgetLimits(max_model_requests=3),
    primary_provider=primary,
    fallback_providers=(fallback,),
)
self.assertEqual([message.role for message in state.messages], ["system", "assistant", "user"])
self.assertIs(state.active_provider, primary)
self.assertEqual(state.fallback_index, 0)
self.assertEqual(state.budget.limits.max_model_requests, 3)
```

- [x] **Step 2: 运行测试并确认因模块不存在而失败**

Run: `PYTHONPATH=src .venv/bin/python -m unittest tests.test_agent_run_state -v`

Expected: FAIL with `ModuleNotFoundError: x_claw.core.agent_state`。

- [x] **Step 3: 最小实现状态类型**

```python
@dataclass(slots=True)
class AgentRunState:
    messages: list[Message]
    observer: RuntimeObserver
    budget: BudgetTracker
    primary_provider: LLMProvider
    fallback_providers: tuple[LLMProvider, ...]
    turn_started_at: float
    active_provider: LLMProvider
    fallback_index: int = 0
    step: int = 0
    step_started_at: float | None = None

    @classmethod
    def start(...): ...

    def begin_step(self, step: int) -> None:
        self.step = step
        self.step_started_at = time.monotonic()

    def append(self, message: Message) -> None:
        self.messages.append(message)
```

- [x] **Step 4: 增加 fallback 推进测试与实现**

测试 retryable 错误按顺序返回 fallback、推进游标；非 retryable 错误和链耗尽返回 `None`。

- [x] **Step 5: 运行状态测试并提交**

Run: `PYTHONPATH=src .venv/bin/python -m unittest tests.test_agent_run_state -v`

Commit: `refactor: add agent run state`

### Task 2: 让 AgentLoop 使用独立运行状态并收敛模型请求参数

**Files:**
- Modify: `src/x_claw/core/react.py`
- Modify: `tests/test_agent_loop.py`

**Interfaces:**
- Consumes: `AgentRunState.start()`、`begin_step()`、`append()`、`next_fallback()`
- Preserves: `AgentLoop.run(...) -> tuple[str, list[Message]]`
- Produces: `AgentLoop._request_model(state, tool_schemas, stream_handler) -> tuple[ModelResponse, float]`

- [ ] **Step 1: 写跨运行 fallback 污染的失败测试**

```python
loop = ReActAgent(primary_that_always_fails, ToolRegistry(), fallback_providers=(fallback,))
first, _ = await loop.run("first")
second, _ = await loop.run("second")
self.assertEqual(primary_that_always_fails.calls, 2)
self.assertEqual([first, second], ["fallback one", "fallback two"])
self.assertIs(loop.provider, primary_that_always_fails)
```

- [ ] **Step 2: 运行测试，确认旧实现只调用一次 primary 或耗尽 fallback**

Run: `PYTHONPATH=src .venv/bin/python -m unittest tests.test_agent_loop.AgentLoopTest.test_reused_loop_resets_fallback_state -v`

- [ ] **Step 3: 在 run() 创建并推进 AgentRunState**

用 `state.messages`、`state.observer`、`state.budget`、`state.step`、
`state.step_started_at` 和 `state.turn_started_at` 替换分散局部变量；删除实例字段
`_fallback_index`，不再在 fallback 时替换 `self.provider`。同时把模型请求收敛为：

```python
async def _request_model(
    self,
    state: AgentRunState,
    tool_schemas: Sequence[dict[str, Any]],
    stream_handler: StreamHandler | None,
) -> tuple[ModelResponse, float]:
    ...
```

所有 provider 名称、模型、预算、Step、上下文压缩和错误终态都从 `state` 读取；fallback
通过 `state.next_fallback(retryable=error.retryable)` 推进。

- [ ] **Step 4: 运行 AgentLoop、ToolDispatcher 与预算回归测试**

Run: `PYTHONPATH=src .venv/bin/python -m unittest tests.test_agent_loop tests.test_tool_call_dispatcher tests.test_budget tests.test_events tests.test_persistence_and_logging -v`

- [ ] **Step 5: 提交运行状态接入**

Commit: `refactor: drive agent loop with run state`

### Task 3: 文档与完整验证

**Files:**
- Modify: `docs/architecture-review-2026-08-31.md`
- Modify: `docs/codebase-guide.md`

**Interfaces:**
- Documents: `AgentRunState` 文件边界、运行状态生命周期和下一项架构工作。

- [ ] **Step 1: 更新架构实施状态与代码导读**

将阶段 A 的 `AgentRunState` 标记为完成，说明 `AgentLoop`、`AgentRunState`、
`ModelInvoker` 和 `ToolCallDispatcher` 的协作边界；下一项指向显式 Container。

- [ ] **Step 2: 运行完整测试**

Run: `PYTHONPATH=src PYTHONDONTWRITEBYTECODE=1 /Users/xionglinhu/code/x_claw/.venv/bin/python -m unittest discover -s tests -v`

Expected: 0 failures, 0 errors。

- [ ] **Step 3: 运行编译与差异检查**

Run: `PYTHONPYCACHEPREFIX=/tmp/x-claw-agent-state /Users/xionglinhu/code/x_claw/.venv/bin/python -m compileall -q src tests`

Run: `git diff --check`

- [ ] **Step 4: 审阅最终差异并提交文档**

Run: `git status --short && git diff main...HEAD --stat`

Commit: `docs: document agent run state`
