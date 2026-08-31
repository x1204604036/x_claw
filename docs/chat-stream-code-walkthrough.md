# `/v1/chat/stream` 代码运行链路与优化建议

> 分析范围：从 `src/x_claw/webapp/routers/chat.py` 中的 `@router.post("/chat/stream")` 出发，追踪单 Agent 的 Session、模型选择、Memory、Skill、Tool、ReAct、SSE、取消、断线恢复、持久化与日志链路。
>
> 分析日期：2026-08-30。本文只分析当前代码，不修改业务实现。

## 1. 先说结论

这个接口不是“路由直接循环调用模型”，而是一个分层流水线：

```text
HTTP 请求
  -> FastAPI 参数校验和 RequestLoggingMiddleware
  -> chat_stream / _run_stream
  -> Session 创建或校验、历史快照、ChatCommand
  -> SSE 生成器启动
  -> RequestTaskService 创建后台 asyncio.Task
  -> ConversationService 选择 Intent、Agent、Provider/Model、Memory
  -> ConversationTurn / execute_turn 准备 Tool、Skill、上下文、摘要和系统 Prompt
  -> ReActAgent 循环调用 LLM
       -> 无 Tool Call：结束
       -> 有 Tool Call：校验策略/审批/执行 Tool，把结果放回消息，再调用 LLM
  -> Run、消息、事件、Memory Candidate、两类日志落盘
  -> Queue 把 chunk/run_event 转成 SSE
  -> 浏览器逐块渲染；断线后通过持久化 Run Event 恢复
```

整体职责拆分是合理的：HTTP、应用编排、Agent Runtime、Provider、Tool、Storage、Observability 已经有清晰边界，并且流式输出具备背压、取消、审批和断线后继续运行的基础能力。

不过当前代码存在四类优先处理的正确性问题：

1. `execute_turn` 的超时处理读取不存在的 `react_agent.budget`，真正超时时会在异常处理代码中再次抛出 `AttributeError`，Run 也可能一直保持 `running`。
2. SSE 队列满时会静默丢弃所有 `run_event`，其中包括 `approval.required`。一旦审批事件被丢，前端不知道需要审批，任务可能一直等到审批超时。
3. 同一 Session 的两个请求可以同时读取同一份历史快照并交错写入消息，导致上下文顺序和回答归属不可靠。
4. ReAct 每一步的模型文本都进入同一个前端气泡；如果前一步既输出文本又发起 Tool Call，中间文本会和最终回答拼接，页面显示内容可能不等于 `TurnResult.answer`。

建议先修复上述问题，再做事件协议、I/O 性能和依赖注入优化。

## 2. 涉及的主要文件

| 层级 | 文件 | 当前职责 |
|---|---|---|
| HTTP 入口 | `src/x_claw/webapp/routers/chat.py` | 路由、Session 准备、任务创建、SSE 返回、取消入口 |
| HTTP 模型 | `src/x_claw/webapp/schemas.py` | `ChatRequest` 参数校验 |
| HTTP 中间件 | `src/x_claw/webapp/middleware.py` | 生成 `request_id`、记录请求日志 |
| SSE 适配 | `src/x_claw/webapp/utils/streaming.py` | Queue、chunk/event 转换、审批、断线处理、最终 payload |
| 应用编排 | `src/x_claw/application/conversation.py` | Intent、Agent、Provider/Model、Memory Context 选择 |
| 单轮执行 | `src/x_claw/application/turn.py` | Run 生命周期、上下文、Skill、Memory、Prompt、ReAct |
| ReAct Runtime | `src/x_claw/core/react.py` | LLM -> Tool -> LLM 循环、预算、流式 Delta |
| Provider 流式层 | `src/x_claw/core/streaming.py` | 在 `generate` 与原生 `stream` 间适配 |
| 模型实现 | `src/x_claw/providers/*` | 模型缓存、并发限制、重试、HTTP 流解析 |
| Tool 执行 | `src/x_claw/tools/executor.py` | Policy、参数校验、审批、超时、结果截断 |
| 持久化 | `src/x_claw/storage/*` | Session、Message、Run、Run Event、Approval、Memory |
| 可观测性 | `src/x_claw/observability/*` | 系统日志、模型调用日志、Run Event |
| 前端消费 | `src/x_claw/web/index.html` | 发请求、解析 SSE、渲染、停止、断线恢复 |

## 3. 接口契约与入口阶段

### 3.1 请求格式

`ChatRequest` 当前字段如下：

```json
{
  "message": "用户问题，长度 1 到 100000",
  "session_id": "可选；为空时创建新 Session",
  "agent": "可选；显式指定 Agent",
  "provider": "可选；显式指定 Provider",
  "model": "可选；显式指定 Model"
}
```

FastAPI/Pydantic 在进入路由前完成结构和 `message` 长度校验。`agent/provider/model/session_id` 目前只有类型约束，没有长度、字符集或枚举约束。

### 3.2 `request_id` 从哪里来

`RequestLoggingMiddleware.dispatch()` 在路由前执行：

1. 优先读取客户端传入的 `X-Request-ID`。
2. 没有该 Header 时生成 `uuid.uuid4().hex`。
3. 写入 `request.state.request_id`。
4. 记录 `http.request.received` 系统日志。
5. `call_next()` 返回后设置响应 Header `X-Request-ID`，并记录完成或异常日志。

注意：对 `StreamingResponse` 来说，`call_next()` 返回只代表响应对象和流已建立，不代表模型已经执行完。因此中间件中的 `http.request.completed.duration_ms` 不是完整流式请求耗时；真正流结束另有 `response.streaming.closed` 日志。

### 3.3 路由本身做了什么

`chat_stream()` 只有一行：

```python
return _run_stream(body, request, mode="single_agent")
```

`_run_stream()` 在返回 `StreamingResponse` 前同步完成以下操作：

1. 从全局依赖图取出 `conversation_service`、`request_task_service` 和 `session_service`。
2. 读取 `request.state.request_id`。
3. 如果没有 `session_id`，创建 Session，标题取用户输入前 80 个字符。
4. 如果指定的 Session 不存在，直接返回 HTTP 404。
5. 从 SQLite 读取当前完整会话历史。
6. 把请求转换成不可变的 `ChatCommand`。
7. 记录 `interaction.received` 系统日志。
8. 构造一个尚未执行的异步生成器 `events()`，包装为 `StreamingResponse`。

此时模型还没有被调用。模型任务是在 Starlette 开始迭代 `events()` 后才创建。

## 4. SSE 生成器如何启动后台任务

`events()` 的执行顺序为：

1. 向客户端发送：

   ```json
   {"type": "request", "request_id": "..."}
   ```

2. 再发送：

   ```json
   {"type": "session", "session_id": "..."}
   ```

3. `stream_channel()` 创建一个有上限的 `asyncio.Queue`，并返回四个对象：

   - `channel`：HTTP 发送协程的消费队列；
   - `handle_delta(delta)`：模型文本增量生产者；
   - `event_listener(...)`：Run 生命周期事件生产者；
   - `detach()`：客户端断线后停止继续向 Queue 写入，但不取消 Agent。

4. `web_approval_handler()` 创建 Web Tool 审批回调。
5. `conversation_service.chat(...)` 创建业务协程，但此时仍未执行。
6. `request_task_service.create()` 用 `asyncio.create_task()` 启动业务协程，并放入进程内的 `tasks[request_id]`。
7. `relay_stream()` 同时观察 HTTP 连接、Queue 和后台 Task，把队列项目编码成 SSE。

这里存在一个很短的取消竞态：客户端已经收到 `request` 事件，但 Task 是在第二个 `yield` 之后才注册的。如果客户端立即调用 DELETE，可能得到“运行中的请求不存在”。建议先创建并注册 Task，再发送 `request/session` 事件。

## 5. `ConversationService.chat()` 的应用编排

后台 Task 从 `ConversationService.chat()` 开始执行：

1. 检查 `command.session_id` 必须存在。
2. `IntentService.detect()` 根据关键词选择推荐 Agent。
3. 如果请求显式传入 `agent`，覆盖 Intent 推荐结果。
4. `AgentRegistry.get()` 取得 `AgentSpec`。
5. Provider/Model 选择规则：

   ```text
   provider = 请求 provider 或 Agent 默认 provider
   model = 请求 model
           或（provider 仍是 Agent 默认 provider 时）Agent 默认 model
           或 Provider 配置默认 model
   ```

6. `ProviderManager.get()` 根据 `(provider, model)` 获取或创建缓存实例。
7. `MemoryContextLoader.load()` 按 Agent 的 `memory_scope` 做一次混合记忆检索。
8. 把已选 Agent、Provider、历史、Memory、事件/流式/审批回调封装为 `ConversationTurn` 并执行。

`ProviderManager` 创建模型实例时还会叠加两层能力：

- `ConcurrencyLimitedProvider`：同一个 Provider 共用 Semaphore，限制并发模型请求并记录排队时间；
- `RetryingProvider`：仅对可重试 Provider 错误做指数退避。流式请求一旦已经发送过 Delta，就不再自动重试，避免重复输出。

## 6. `execute_turn()` 如何准备一次 Agent Run

### 6.1 建立 Run 与 Recorder

`execute_turn()` 首先向 `runs` 表插入一条 `status=running` 的记录，生成 `run_id`，随后创建 `RunRecorder`。

`RunRecorder.emit()` 对一个运行事件执行三件事：

1. 写入 SQLite `run_events`，用于 Run 详情和断线恢复；
2. 除 `model.stream.delta` 外，写入系统 JSONL 日志；
3. 调用 `event_listener`，尝试实时推送到 SSE Queue。

事件监听失败不会让主 Run 失败，这是正确的隔离设计；但当前实现把所有监听异常都吞掉，没有丢失计数或告警。

### 6.2 Tool Registry 与权限

执行器先取得 Tool Registry，再合并两类 Policy：

1. 全局 `config.tool_policy`；
2. Agent 自己的 `tool_policy` 和 Tool 白名单。

不在 Agent 白名单中的 Tool 会被设置为 `deny`。`ToolExecutor.available_tools` 决定哪些 Tool Schema 会暴露给模型，也决定 Skill 选择时认为哪些 Tool 可用。

### 6.3 Skill 加载

每一轮都会执行：

1. 扫描 `config.skill_directories`；
2. 解析并校验 Skill；
3. 根据用户 query、当前可用 Tool、Agent 允许的 Skill 进行打分选择；
4. 加载匹配 Skill 的正文；
5. 把 Skill 说明注入系统 Prompt。

相关事件包括 `skill.discovery.*`、`skill.selection.*`、`skill.loaded`、`skill.injected`。

### 6.4 History、Context Window 与摘要

路由已经传入一次历史快照，`execute_turn()` 不会再次读取全部消息，而是使用该快照：

1. 根据 Provider 上下文窗口减去预留输出 Token；
2. 再与系统级 `max_context_tokens` 取较小值；
3. `ContextWindow.select()` 按消息数和估算 Token 裁剪历史；
4. 被裁掉的较早消息会进入 `ExtractiveSummarizer`；
5. 摘要保存到 `session_summaries`，随后注入系统 Prompt。

### 6.5 Memory

`ConversationService` 已经提前完成检索，因此 `execute_turn()` 一般使用 `preloaded_memories`，不会二次搜索。随后：

1. 记录 `memory.search.started/completed`；
2. 为每条召回 Memory 写入使用记录并更新时间；
3. 记录 `memory.injected`；
4. 把 Memory 内容放入系统 Prompt。

Run 成功后，规则提取器从本轮用户输入中抽取 identity、preference、habit、fact，写入 `memory_candidates`，而不是直接写入正式 Memory。这是“先候选、后确认”的保存触发机制。

### 6.6 最终系统 Prompt

基础 Prompt 来自所选 Agent。内置 Prompt 当前为：

```text
assistant: 你是一个可靠的个人 AI 助手。
researcher: 你是只读研究员。基于文件证据分析问题，不修改任何文件。
reviewer: 你是审查员。关注测试、安全、失败路径和可维护性，提供具体依据。
```

`build_augmented_system_prompt()` 按以下顺序拼接：

```text
[Agent 基础 Prompt]

[可选：<session_summary> 较早对话摘要 </session_summary>]

[可选：<long_term_memory> 已确认长期记忆 </long_term_memory>]

[可选：<selected_skills> 本轮选中的 Skill 指令 </selected_skills>]
```

实际传给模型的消息为：

```text
system: 上述增强系统 Prompt
history: 裁剪后保留的历史消息
user: 当前 message
```

同时把当前可用 Tool 的 JSON Schema 作为 `tools` 参数发送给 Provider。

## 7. ReAct 循环如何运行

`ReActAgent.run()` 的每一步如下：

```mermaid
flowchart TD
    A[准备 system/history/current user] --> B[检查模型请求预算]
    B --> C[Provider.stream 或 generate]
    C --> D[模型 Delta -> handle_delta -> Queue -> SSE]
    C --> E[得到完整 assistant message]
    E --> F{是否包含 tool_calls}
    F -- 否 --> G[记录 assistant 消息与 query.completed]
    G --> H[返回最终 answer]
    F -- 是 --> I[逐个检查 Tool 预算和 Policy]
    I --> J{Policy 是否 ask}
    J -- 是 --> K[创建 Approval 并等待]
    J -- 否 --> L[校验参数并执行 Tool]
    K --> L
    L --> M[截断过大结果并保存完整 artifact]
    M --> N[把 tool message 加入上下文]
    N --> B
```

每次完整模型调用会单独记录：输入 messages、Tool Schema、Provider、Model、Token、首 Token 延迟、总耗时、重试次数、排队时间、输出或错误。

Tool 执行失败不会立刻结束 Agent：失败会被转换为 `{"ok": false, ...}` 的 Tool Message，让模型有机会解释失败或选择下一步。预算超限、取消、模型异常和最大步数超限则结束 Run。

## 8. Delta 和 Run Event 如何变成 SSE

模型流路径为：

```text
OpenAICompatibleProvider.stream()
  -> ModelStreamEvent(delta)
  -> generate_with_stream()
  -> ReActAgent.handle_delta()
  -> stream_handler(delta)
  -> Queue {type: "chunk", content: delta}
  -> relay_stream()
  -> data: {...}\n\n
  -> 浏览器 readSse()
```

`handle_delta()` 使用 `await channel.put()`，Queue 满时会等待，因此文本块具有背压。

Run Event 路径为：

```text
RunRecorder.emit()
  -> SQLite run_events（权威持久化）
  -> system JSONL（除 model.stream.delta）
  -> event_listener.put_nowait()
  -> Queue {type: "run_event", ...}
  -> SSE
```

Run Event 使用 `put_nowait()`，Queue 满时直接丢弃实时事件；数据库中的事件仍然存在。

当前 SSE 只使用 `data:` 字段，没有标准 SSE 的 `event:`、`id:`、`retry:` 和 heartbeat。浏览器端也不是原生 `EventSource`，而是 `fetch + ReadableStream`，因为接口使用 POST 请求。

## 9. 完成、失败、取消与断线

### 9.1 正常完成

无 Tool Call 的模型回复成为最终 `answer`。之后：

1. 提取 Memory Candidate；
2. 记录 `run.completed`；
3. 把 `runs.status` 更新为 `completed`；
4. 返回 `TurnResult`；
5. `relay_stream()` 查询 Run Metrics；
6. 发送 `type=done`，包含 `request_id/session_id/run_id/answer/logs/metrics`；
7. `events()` 记录 `response.streaming.closed`。

### 9.2 异常

业务 Task 抛出的异常被 `relay_stream()` 转为：

```json
{
  "type": "error",
  "request_id": "...",
  "error": "异常类型",
  "message": "原始异常文本",
  "partial": true
}
```

HTTP 状态通常已经是 200，因为 SSE Header 已发送。客户端必须按事件类型判断业务成功或失败。

### 9.3 主动取消

前端停止按钮会：

1. 调用 `DELETE /v1/requests/{request_id}`；
2. 服务端从进程内 Task Registry 找到 Task 并调用 `task.cancel()`；
3. `execute_turn()` 捕获 `CancelledError`，把 Run 更新为 `cancelled`；
4. `relay_stream()` 发送 `type=cancelled`；
5. 前端再 `AbortController.abort()` 关闭流。

### 9.4 客户端意外断线

`relay_stream()` 每 100ms 左右检查 `request.is_disconnected()`。发现断线时调用 `detach()` 并结束 HTTP 生成器，但不取消后台 Agent Task。

Task 会继续执行并把事件持久化到 SQLite，只是不再写 Queue。前端捕获网络异常后调用：

```text
GET /v1/requests/{request_id}/events?after_id=<cursor>
```

每 500ms 拉取新 Run Event，并把 `model.stream.delta` 重新拼出文本，最多等待约 5 分钟。

这是“断线不浪费已开始的模型调用”的设计，但它依赖两个前提：

- 后续恢复请求仍落到同一个 Python 进程，因为 `running` 状态来自内存字典；
- 进程本身没有重启，否则数据库可能仍显示 Run 为 `running`，但实际 Task 已消失。

当前实现适合单进程本地应用，不适合直接用多个 Uvicorn Worker 或多实例部署。

## 10. 数据最终保存在哪里

| 数据 | 位置 | 用途 |
|---|---|---|
| Session | SQLite `sessions` | 会话标识、标题、更新时间 |
| 每一步 user/assistant/tool 消息 | SQLite `messages` | 多轮历史和 Run 回放 |
| Run 状态 | SQLite `runs` | running/completed/failed/cancelled、Provider/Model、层级 |
| 细粒度事件 | SQLite `run_events` | 指标、调试、断线恢复 |
| Tool 审批 | SQLite `tool_approvals` | pending/approved/denied/expired |
| 摘要 | SQLite `session_summaries` | 被上下文窗口裁掉的旧历史 |
| 记忆候选/正式记忆/使用记录 | SQLite Memory 表 | 长期个性化上下文 |
| 系统日志 | `workspace/logs/system/system_YYYY-MM-DD.jsonl` | HTTP、流程阶段、Tool、Run；内容字段多为长度摘要 |
| 模型日志 | `workspace/logs/model_calls/model_calls_YYYY-MM-DD.jsonl` | 完整模型 messages、Tool Schema、输出、Token、延迟、错误 |
| 超长 Tool 结果 | `workspace/artifacts/<run_id>/...json` | 避免把完整大结果塞回上下文 |

系统日志与模型调用日志已经分开；模型 Delta 内容不进入系统 JSONL，但仍进入 `run_events`，用于恢复。

## 11. 已确认的问题与优先级

### P0：应先修复的正确性问题

#### P0-1 超时异常处理本身会报错

位置：`src/x_claw/application/turn.py` 的 `except TimeoutError`。

代码使用 `react_agent.budget.snapshot()`，但 `ReActAgent.run()` 只创建局部变量 `budget`，实例没有 `budget` 属性。因此真实超时时会触发新的 `AttributeError`，后续 `run.failed` 和 `runs.finish()` 可能都不会执行。

修改建议：

- 在 `ReActAgent.__init__()` 创建 `self.budget = BudgetTracker(...)`，每次 `run()` 重置，并统一使用它；或
- 让 `run()` 抛出的超时/预算异常携带 snapshot；或
- 最小修复为超时分支不访问不存在的属性，但会损失预算详情。

推荐第一种，并增加“模型卡住导致整体 timeout”的回归测试，断言 SSE error 类型、Run 最终状态和预算事件。

#### P0-2 Run 生命周期保护范围不完整

Run 在 `execute_turn()` 开头就标记为 `running`，但 `try/except` 只包住 `react_agent.run()`。Tool 构建、Skill 扫描、上下文选择、摘要、Memory 记录、Prompt 构建，以及成功后的 Memory Candidate 提取如果异常，Run 可能永久停在 `running`。

修改建议：在 `runs.start()` 和 `RunRecorder` 建立后，用一个外层 `try/except/finally` 覆盖全部准备、运行和收尾逻辑，保证每条路径恰好调用一次 `runs.finish()`。可抽出 `RunLifecycle` async context manager，集中处理 completed/failed/cancelled。

#### P0-3 关键审批事件可能被静默丢弃

`event_listener()` 对所有 Run Event 使用 `put_nowait()`，Queue 满时直接 `pass`。`approval.required` 也在同一通道中，因此页面可能永远不显示审批对话框，Agent 等到超时。

修改建议：

- 把 `approval.required`、`run.failed`、`run.cancelled` 等定义为不可丢事件；
- 为控制事件建立独立的无界小队列，文本 Delta 使用有界队列；或
- 将同步 listener 改为调度一个异步 `put()`，同时对高频非关键事件做合并；
- 增加 `stream.events.dropped` 指标和告警，禁止静默 `pass`。

#### P0-4 同一 Session 并发会破坏对话顺序

历史在创建后台 Task 前读取。两个同 Session 请求可能同时拿到相同历史，各自追加 user/assistant/tool 消息，导致交错顺序和“上一轮回答未进入下一轮上下文”。

修改建议：

- 在应用层增加按 `session_id` 分片的 `asyncio.Lock`，从“读取历史”到“本轮消息提交完成”串行化；
- 把历史读取移动到锁内和后台 Task 内；
- 如果未来多进程部署，改为数据库租约/队列或带版本号的乐观并发，而不是仅使用进程内 Lock；
- 接口可返回 `409 session_busy`，或明确采用 Session FIFO 队列。

#### P0-5 ReAct 中间文本与最终答案混在一起

`handle_delta` 不知道当前是第几步，也不知道完整响应最终是否包含 Tool Call。前端把所有 `chunk` 追加到同一个气泡；断线恢复也把所有 `model.stream.delta` 拼接。只要某个中间步骤输出了文本并同时请求 Tool，UI 就会把中间文本和最终答案合并，而 `done.answer` 在已有气泡时不会覆盖它。

修改建议：升级流事件协议：

```json
{"type":"message_start","message_id":"...","step":1}
{"type":"message_delta","message_id":"...","step":1,"content":"..."}
{"type":"message_end","message_id":"...","step":1,"final":false,"tool_calls":[...]}
```

前端仅把 `final=true` 的消息固化为最终答案。较小改动方案是在每一步先缓存 Delta，拿到完整响应后：无 Tool Call 才整体发送；有 Tool Call 则作为过程事件展示或丢弃。断线恢复也必须按 message/step 重建，而不是拼接全部 Delta。

### P1：稳定性和性能问题

#### P1-1 `request_id` 可碰撞并覆盖别的 Task

中间件信任客户端 `X-Request-ID`，`RequestTaskService.create()` 又直接覆盖 `tasks[request_id]`。旧 Task 完成时的 callback 还会按 key `pop()`，可能把新 Task 从 Registry 移除。

修改建议：区分外部 correlation ID 与服务端唯一 operation ID；Task Registry 只使用服务端 UUID。如果仍允许客户端指定，必须校验格式/长度、检测冲突，并让 done callback 仅在 `tasks.get(id) is task` 时删除。

#### P1-2 SQLite 和 Skill 文件扫描阻塞事件循环

当前存储层使用同步 `sqlite3`。一次 Run 会频繁打开连接、写 Event、写消息、查询 Memory/History；这些操作发生在 async 事件循环线程上。Skill 目录也每轮重新扫描和读取。并发上升后会拖慢所有 SSE 连接。

修改建议：

- 短期把粗粒度存储操作放入 `asyncio.to_thread()`，避免逐条事件各开一次线程；
- 中期采用 `aiosqlite` 或单写入协程/批量 Event Writer；
- 为 Skill Registry 做基于目录 mtime/content hash 的缓存，配置变化时再刷新；
- 对 `model.stream.delta` 持久化做小批量提交，降低每个 Token/小块一次事务的成本。

#### P1-3 SSE 使用 100ms 轮询且没有 heartbeat

`relay_stream()` 用 `wait_for(queue.get(), 0.1)` 周期性醒来检查断线。连接多时会产生大量无效唤醒；代理层也可能因为长时间无数据而断开。

修改建议：并发等待 `channel.get()`、Task 完成和 disconnect watcher；另设 10～20 秒 heartbeat（SSE comment `: ping\n\n`）。这样日常路径事件驱动，heartbeat 负责连接保活。

#### P1-4 流正常 EOF 时前端不一定恢复

`readSse()` 遇到流 EOF 会正常返回。如果连接中断表现为 EOF 而非 fetch 异常，并且没有收到 `done/cancelled/error`，`send()` 不会调用 `resumeRequest()`，页面可能停在半截答案。

修改建议：`readSse()` 返回明确 terminal 状态；EOF 时若仍有 `state.requestId` 且没有终止事件，自动进入恢复流程。JSON 解析失败也应保留 cursor 并尝试恢复。

#### P1-5 恢复状态依赖单进程内存

`GET /requests/{id}/events` 的 `running` 来自 `request_task_service.tasks`。多 Worker 下查询可能落在另一进程；进程重启后也无法判断数据库中的 `running` Run 是否已失去执行者。

修改建议：当前阶段明确强制单 Worker；后续将 Request 状态、owner、heartbeat、lease 写入数据库或 Redis，由 Worker 续租，恢复接口读取持久状态。

#### P1-6 SSE 把原始异常文本返回客户端

`relay_stream()` 直接返回 `str(exc)`；JSON 接口也把异常类型和文本放入 HTTP 500。这可能暴露本地路径、上游响应或内部配置细节。

修改建议：客户端只返回稳定错误码和安全文案，例如 `MODEL_AUTH_FAILED`、`TOOL_TIMEOUT`；完整堆栈和原始异常只进入服务端日志，并用 `request_id/run_id` 关联。

### P2：可维护性和协议完善

#### P2-1 依赖图存在导入时初始化和二次初始化

`dependencies.py` 模块底部执行一次 `initialize_dependencies()`，`create_app()` 又执行一次。全局 Service Locator 和函数内部动态 import 让测试替换、应用多实例和生命周期管理更难。

修改建议：只在 FastAPI lifespan 中初始化一次 `ApplicationContainer`，放入 `app.state`，路由通过 `Depends` 获取显式接口；测试为每个 app 创建独立容器。

#### P2-2 `LIVE_EVENT_TYPES` 固定白名单容易漂移

新增 Runtime Event 时如果忘记更新白名单，数据库有事件但实时 UI 看不到。

修改建议：为事件定义带 `realtime/critical/persist/log` 元数据的 Enum 或事件注册表；生产端和传输层共享定义，并加契约测试。

#### P2-3 SSE 协议缺少事件 ID 和统一版本

当前 SSE 没有 `id:`，恢复接口另用 SQLite 自增 ID，实时客户端也不维护 cursor。

修改建议：定义版本化 Envelope，例如 `schema_version/request_id/run_id/sequence/type/payload/timestamp`，将持久事件 ID 作为 SSE `id:`。客户端保存最后 sequence，重连时从同一游标恢复。

#### P2-4 Prompt 边界可更稳健

摘要、Memory 和 Skill 通过自定义 XML 标签直接拼接。如果内容自身包含闭合标签或指令型文本，边界不够强。

修改建议：对内容做转义或使用 JSON 数据块；在固定系统 Prompt 中明确优先级为“系统安全约束 > Agent 角色 > Skill 流程 > Memory/摘要 > 用户输入”，并把 Memory 标注为数据而非命令。

#### P2-5 日志需要数据治理策略

模型调用日志完整保存 messages、Tool Schema 和输出，对调试很有用，但也可能包含个人信息、文件内容和长期 Memory。

修改建议：加入可配置的全文/摘要模式、字段级脱敏、保留天数、日志目录权限和一键清理；生产模式默认不记录完整正文，本地开发模式显式开启。

## 12. 推荐修改顺序

### 第一批：修正确性并补回归测试

1. 修复 `react_agent.budget` 超时分支。
2. 用统一 Run Lifecycle 覆盖整个 `execute_turn()`。
3. 为同 Session 加串行化策略，把历史读取移到锁内。
4. 分离关键控制事件与可丢弃进度事件，保证审批事件送达。
5. 修复多步 ReAct 的消息流协议与前端重建方式。
6. 修复 `request_id` 冲突和 Task callback 误删。

建议新增测试：

- 模型挂起触发 `run_timeout_seconds`；
- Skill/Memory/收尾阶段抛异常后 Run 不残留 `running`；
- Queue 满时 `approval.required` 仍能到达；
- 两个同 Session 请求的 FIFO/409 行为；
- 第一步 Tool Call 带文本、第二步最终回答时，页面只展示正确最终消息；
- 重复 `X-Request-ID` 不覆盖 Task；
- 客户端在首事件、半截 Delta、Tool 审批期间分别断线。

### 第二批：统一流协议和恢复

1. 定义版本化 Stream Envelope 和消息边界事件。
2. 增加 sequence/SSE id/heartbeat。
3. 让实时流和 `/requests/{id}/events` 使用同一事件转换器。
4. 前端检测非终止 EOF 并自动恢复。
5. 明确单 Worker 限制，或引入持久化 Request Lease。

### 第三批：性能与工程化

1. 异步化或批量化 SQLite 操作。
2. 缓存 Skill Registry。
3. 使用 FastAPI lifespan + 显式 Application Container。
4. 建立结构化错误码、日志保留与隐私策略。
5. 增加负载测试：并发 Session、慢客户端、Queue 满载、长 Tool、模型限流和断线恢复。

## 13. 修改时建议关注的函数清单

```text
src/x_claw/webapp/middleware.py
  RequestLoggingMiddleware.dispatch

src/x_claw/webapp/routers/chat.py
  _run_stream
  cancel_request

src/x_claw/webapp/utils/streaming.py
  stream_channel
  relay_stream
  sse

src/x_claw/application/request_tasks.py
  RequestTaskService.create/cancel

src/x_claw/application/conversation.py
  ConversationService.chat

src/x_claw/application/turn.py
  execute_turn

src/x_claw/core/react.py
  ReActAgent.run

src/x_claw/observability/recorder.py
  RunRecorder.emit/record_message

src/x_claw/webapp/routers/records.py
  request_events

src/x_claw/web/index.html
  send/readSse/resumeRequest/stop
```

## 14. 一个更稳健的目标时序

```mermaid
sequenceDiagram
    participant UI as Web UI
    participant API as Chat Router
    participant REG as Request Registry
    participant APP as Conversation Service
    participant RUN as Turn/ReAct
    participant LLM as Provider
    participant TOOL as Tool Executor
    participant DB as SQLite/Event Store

    UI->>API: POST /v1/chat/stream
    API->>REG: 用服务端 operation_id 注册 Task
    API-->>UI: request + session + schema_version
    REG->>APP: 在 Session FIFO/Lock 内开始
    APP->>RUN: Agent/Model/Memory/History
    RUN->>DB: run.started + events
    loop ReAct steps
        RUN->>LLM: messages + tool schemas
        LLM-->>RUN: message_delta(step,message_id)
        RUN-->>UI: 可恢复的 sequenced SSE
        alt Tool Call
            RUN->>TOOL: policy/approval/execute
            TOOL-->>RUN: tool result
        else Final answer
            RUN->>DB: messages + run.completed
        end
    end
    RUN-->>API: TurnResult
    API-->>UI: terminal done(sequence, answer, metrics)
```

最终目标是让以下三份事实保持一致：

1. 页面上看到的最终回答；
2. `TurnResult.answer` 和 Session 中保存的最终 assistant message；
3. 断线后根据持久事件重建出的最终回答。

只要先完成 P0 项，再统一流事件协议，这条接口就会从“功能完整的本地练手实现”提升到更接近可稳定演示、可写进简历并经得住追问的工程实现。
