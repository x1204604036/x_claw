# AgentRunState Design

## 1. 背景

`AgentLoop.run()` 当前同时维护消息列表、单次运行预算、Step 编号、计时、当前模型、
fallback 位置和模型重试阶段。部分状态位于局部变量，部分位于 `AgentLoop` 实例：

- `messages`、`budget`、`started_at` 和 `step` 是局部变量；
- `provider` 和 `_fallback_index` 会在 fallback 时直接修改实例；
- `_request_model()` 需要接收消息、预算、Step 与多个时间参数；
- `ToolDispatchRequest` 又从这些分散变量重新组装一次。

这使运行状态难以整体理解，也导致同一个 `AgentLoop` 连续执行两次时可能继续沿用上一次
fallback 后的 provider 和 fallback 下标。

## 2. 目标与非目标

目标：

1. 用类型化 `AgentRunState` 表达一次 `run()` 生命周期内会变化的状态。
2. 让每次 `run()` 都从 primary provider、fallback 下标 0 和新预算开始。
3. 把 `_request_model()` 的参数收敛到状态对象与真正的调用输入。
4. 保持 ReAct 循环、Tool 顺序执行、Hook 顺序、事件协议和流式输出行为不变。
5. 为后续把循环改造成显式状态节点提供稳定边界，但本次不引入工作流框架。

非目标：

- 不调整 `AgentLoop.run()` 的公开签名或返回值。
- 不修改 `ModelInvoker`、`ToolCallDispatcher` 的职责。
- 不改变多 Agent 调度、Tool Policy、前端 SSE 或日志 JSON 字段。
- 不把所有 `AgentLoop` 依赖塞进一个通用 Context 或字典。

## 3. 方案比较

### 方案 A：类型化运行状态（采用）

新增 `core/agent_state.py`，以 `AgentRunState` 保存消息、预算、Observer、当前 provider、
fallback 游标、Turn/Step 时间和 Step 编号。`AgentLoop` 仍保存不可变依赖和运行策略。

优点是边界清晰、类型可检查、跨运行状态自然隔离，并能显著缩短内部函数参数。

### 方案 B：全部改成 `dict[str, Any]`

表面上传参更少，但字段没有类型约束，调用者无法知道哪些字段必需，也容易演变成 Service
Locator。本方案不采用。

### 方案 C：把状态全部保留在 `AgentLoop` 实例

修改量最小，但无法安全复用一个 Loop，未来并发调用也会共享可变状态。本方案不采用。

## 4. 类型与职责

新增：

```python
@dataclass(slots=True)
class AgentRunState:
    messages: list[Message]
    observer: RuntimeObserver
    budget: BudgetTracker
    primary_provider: LLMProvider
    fallback_providers: tuple[LLMProvider, ...]
    turn_started_at: float
    step: int = 0
    step_started_at: float | None = None
    active_provider: LLMProvider = field(init=False)
    fallback_index: int = 0
```

状态对象只包含一次运行期间会发生变化的数据，并提供聚焦操作：

- `start(...)`：从 history、system prompt 和 user input 创建独立消息与预算状态；
- `begin_step(step)`：记录 Step 与开始时间；
- `next_fallback(error)`：在 retryable 错误下推进本次运行的 fallback；
- `append(message)`：把新消息加入本次运行历史。

`AgentLoop` 继续拥有 provider 配置、Tool Registry、Hooks、Compactor、Invoker、Dispatcher
和预算策略。状态对象不得直接调用模型、Tool、Hook 或发事件。

## 5. 执行流程

`AgentLoop.run()` 首先创建 `AgentRunState`，然后按既有顺序推进：

1. 发出 Turn、Query 与预算初始化事件；
2. `state.begin_step(step)`；
3. 消费 steer，并写入 `state.messages`；
4. 生成 Tool schemas 和模型快照；
5. `_request_model(state, tool_schemas, stream_handler)`；
6. 将 assistant message 写入状态；
7. 无 ToolCall 时完成 Turn；
8. 有 ToolCall 时构造 `ToolDispatchRequest`，将 Tool messages 回填状态；
9. 达到 Step 上限时按原协议失败。

模型 fallback 只修改 `state.active_provider` 与 `state.fallback_index`。`AgentLoop.provider`
始终代表配置的 primary provider，不再因为某次调用失败而变化。

## 6. 错误、取消与兼容性

预算超限、模型异常、取消、上下文溢出压缩和 Step 上限继续使用当前事件及 Hook 顺序。
上下文压缩原地更新 `state.messages`，保证后续请求和最终返回历史一致。

保留 `ReActAgent = AgentLoop`；`AgentLoop.provider` 仍可被外部读取，但不再表示运行中临时
切换后的 provider。运行中的 provider 通过模型事件和日志体现。

## 7. 测试策略

1. 单元测试 `AgentRunState.start()` 的消息、预算和 provider 初始值。
2. 回归测试同一个 `AgentLoop` 连续运行两次，每次都从 primary provider 开始并能独立
   使用 fallback 链。
3. 保留现有 Tool、stream、steer、context overflow、预算和 Hook 顺序测试。
4. 运行完整 `unittest`、`compileall` 和 `git diff --check`。

## 8. 成功标准

- `_request_model()` 不再接收分散的 messages、observer、budget、step 和计时参数。
- `AgentLoop` 不再保存或修改 `_fallback_index`，也不在运行中替换 primary provider。
- 同一 Loop 的连续运行互不污染 provider、fallback 游标、消息和预算。
- 对外协议和完整测试套件保持通过。
