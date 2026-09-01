# x_claw 全项目架构可读性与演进评审

> 评审日期：2026-08-31
> 评审范围：`src/x_claw/`、`tests/`、`README.md`、`docs/`、`pyproject.toml` 和示例配置。
> 本文只给出分析与建议，没有修改任何业务代码。

> 实施状态（2026-09-01）：阶段 A 第 1 项 `ModelInvoker` 已完成。单 Agent 和
> Multi-Agent Supervisor 已共用统一的模型调用生命周期；`Turn Pipeline + TurnState`、
> `ToolCallDispatcher`、`AgentRunState` 与显式 Composition Root 均已完成，本文其余内容
> 仍是后续建议。

## 1. 结论摘要

x_claw 已经不是一个简单的 LLM API 包装器。它具备 Provider 适配、单 Agent ReAct Loop、多 Agent Supervisor/Worker、Memory、Skill、Tool Policy、人工审批、流式 SSE、持久化和可观测性，作为个人练手和简历项目，功能完整度已经较高。

当前最主要的问题不是“功能不够”，而是**运行时核心的职责密度过高**：外围接口已经开始使用 `TurnRequest`、`TurnHooks` 等结构化对象，但内部仍有多个 200～450 行的过程式函数。换言之，前一轮重构解决了“调用者需要传很多参数”的问题，但还没有完全解决“被调用者内部一次做太多事情”的问题。

最值得优先处理的五件事是：

1. ~~把 `AgentLoop` 中的运行状态、模型调用、流式统计和 Tool 调度拆成独立组件。~~（已完成）
2. ~~把 `_execute_resolved_turn()` 拆成显式的 Turn Pipeline，并让中间状态成为类型化 `TurnState`。~~（已完成）
3. ~~移除 `dependencies.py` 的导入时初始化和反向动态导入。~~（已完成）
4. 用 `MultiAgentExecutor + MultiAgentRequest` 收敛 `execute_multi_run()` 的 20 个参数，并复用统一的模型调用组件。
5. 将“用户长期记忆”和“知识库 RAG”明确拆成两个子系统；当前 Memory 混合检索不能等同于完整 RAG。

整体上建议继续保持“自己实现核心运行时”的项目定位，不需要为了模仿成熟框架而直接引入 LangGraph、AutoGen 或 LlamaIndex。更适合的方式是借鉴它们的边界设计，在 x_claw 内部实现一个结构清晰的模块化单体。

## 2. 评审方法与客观数据

本次评审进行了以下检查：

- 阅读 Web、Application、Agent Loop、Supervisor、Memory、Skill、Tool、Provider、Storage 和 Observability 的完整调用链。
- 使用 Python AST 统计函数参数数量、函数长度、类长度和模块依赖。
- 检查兼容层、动态依赖导入、全局状态和文档与代码的一致性。
- 对照 OpenAI Agents SDK、LangGraph/LangChain、Microsoft AutoGen、Haystack 和 LlamaIndex 的官方资料。

### 2.1 复杂度热点

| 位置 | 当前规模 | 主要问题 |
|---|---:|---|
| `core/react.py::AgentLoop` | 约 772 行（实施后） | 已移出运行状态、模型调用与 Tool 调度生命周期，仍负责循环策略、降级、上下文和收尾 |
| `core/react.py::_request_model()` | 240 行、4 个参数（实施后） | 已通过 AgentRunState 收敛参数；fallback 和上下文溢出仍在 Loop，后续可继续下沉策略对象 |
| `application/turn_pipeline.py::TurnPipeline.execute()` | 22 行（实施后） | 只推进 begin、capabilities、context、agent、memory 和终态阶段 |
| `application/turn.py::execute_turn()` | 30 个参数 | 已是兼容层，但仍扩大公开 API 面积和测试迁移成本 |
| `application/multi_agent.py::execute_multi_run()` | 265 行、20 个参数 | 稳定依赖、请求数据、Hooks 和执行策略混在一个入口 |
| `agents/supervisor.py::MultiAgentSupervisor` | 约 502 行（实施后） | 已复用 ModelInvoker，仍同时负责规划、执行协调、合成和预算分配 |
| `agents/supervisor.py::_synthesize()` | 82 行（实施后） | 重复的模型调用、流式和日志流程已移除 |
| `observability/model_calls.py::write()` | 19 个参数 | 日志记录本身缺少稳定的事件对象 |
| `config.py::AppConfig` | 约 259 行 | Runtime、Memory、Tool、Multi-Agent、Provider 等配置聚集在同一个对象 |
| `webapp/routers/records.py::build_records_router()` | 276 行 | 看似零参数，实际通过闭包和全局依赖隐藏了大量耦合 |

参数统计不能单独判断设计好坏。例如 5 个互相独立且稳定的标量有时比一个无语义的 `dict` 更清楚。当前真正的问题是：部分参数属于完全不同的生命周期，却出现在同一个函数中。

### 2.2 静态依赖结果

目前可识别出 3 组循环依赖：

```text
application.conversation
  → application.multi_agent
  → dependencies
  → application.conversation

application.turn
  → dependencies
  → application.turn

observability.loggers
  → observability.system
  → observability.loggers
```

第一、二组循环通过函数内部动态导入暂时避免了模块加载失败，但动态导入只是隐藏循环，并没有消除依赖方向问题。

此外，理论上的 `core` 层仍直接依赖 `prompts`、`providers.errors` 和 `tools`。这说明当前目录名表达的是功能分类，而不是严格的架构边界。

## 3. 当前架构值得保留的部分

在讨论问题前，应明确以下设计是正确且值得保留的：

1. **Provider 协议统一。** `LLMProvider`、`Message`、`ModelResponse` 把厂商响应与运行时隔离，核心代码不直接处理 `choices[0]` 等外部字段。
2. **Tool 安全边界完整。** Tool 注册、JSON Schema 校验、allow/ask/deny、人工审批、超时、结果截断和 artifact 落盘已经形成独立管线。
3. **Prompt 已集中管理。** Agent、上下文和多 Agent Prompt 不再散落在 Web 或 Provider 代码中。
4. **请求级与进程级数据开始分离。** `TurnRequest`、`TurnHooks`、`TurnOptions` 是正确方向，明显优于继续扩展长参数函数。
5. **可观测性覆盖较完整。** Run、模型调用、Tool、Token、首字耗时、取消和父子 Run 均有记录基础。
6. **多 Agent 有明确的根预算和子任务持久化。** 不是简单调用 `asyncio.gather()` 后拼接字符串。
7. **测试覆盖核心失败路径。** Provider 重试、预算、Tool 安全、Memory、多轮对话、SSE 和多 Agent 都有自动化测试。

后续重构应保持这些能力，只改变职责归属与调用边界。

## 4. 主要问题与优化建议

### 4.1 P1：`AgentLoop` 已成为运行时 God Class

证据：

- `AgentLoop.run()` 负责 Turn 状态机、Step 循环、Steer 消费和最终结束；消息、预算、Step、计时与 fallback 游标已收敛到 `AgentRunState`。
- `_request_model()` 又负责 Hook、预算、流式统计、Provider 降级、上下文溢出处理、日志记录和错误分类。
- Tool 调度原本内嵌在 `AgentLoop`，同时负责顺序执行、预算、事件、消息回填和失败转换。

这会导致任何一项能力变化都要修改同一个文件。例如增加结构化输出、模型级 Guardrail、不同 Tool 并发策略或新的重试方式，都可能触碰 1000 行核心类。

建议拆成：

```text
AgentRunner
├── StepController          # 决定继续、结束、超预算
├── ModelInvoker            # 单次模型调用、流式、重试、降级、调用日志
├── ToolCallDispatcher      # ToolCall 执行策略、预算和结果回填
├── ContextWindowManager    # 上下文溢出与裁剪
└── RunObserver             # 统一发出类型化事件
```

建议让 Loop 本身只保留约 80～150 行的状态推进逻辑：

```python
while state.can_continue():
    model_result = await model_invoker.invoke(state.model_request())
    state.apply_model_result(model_result)
    if state.has_tool_calls:
        tool_results = await tool_dispatcher.execute(state.tool_batch())
        state.apply_tool_results(tool_results)
return state.to_result()
```

这里的关键不是减少代码总量，而是让每个类只有一个变化原因。

### 4.2 P1：`TurnExecutor` 只是外部参数收敛，内部仍是 399 行脚本

`TurnExecutor.execute()` 的公开签名已经清楚，但 `_execute_resolved_turn()` 一开始把 `request/hooks/options` 中的字段全部解包成约 30 个局部变量，随后串行完成所有工作。这说明 Parameter Object 已减少调用噪声，但还没有形成真正的运行阶段抽象。

建议引入：

```text
TurnExecutor
  1. begin_run
  2. resolve_capabilities
  3. build_context
  4. run_agent
  5. persist_memory_candidates
  6. complete_run / fail_run
```

对应对象建议为：

- `TurnState`：本轮正在变化的状态，如 run_id、selected_skills、recalled_memories、prompt、answer。
- `TurnContextBuilder`：历史裁剪、摘要、Memory、Skill 和 Prompt 组装。
- `RunLifecycle`：创建 Run、异常映射、取消和终态兜底。
- `CapabilityResolver`：根据 AgentSpec 构建 Tool Policy、ToolPipeline 和预算。

不要把所有中间字段继续塞进新的超大 `TurnContext`。`TurnState` 应只存跨阶段共享的数据，阶段内部临时变量仍留在局部。

### 4.3 P1：依赖装配存在导入副作用、全局可变状态和循环依赖

> 实施状态（2026-09-01）：已采用显式 Composition Root。`bootstrap.py` 只负责构建
> `ApplicationServices`，`create_app()` 将具名服务拆给 Router；Application/Core 不导入
> bootstrap，`dependencies.py` 不再在导入时初始化。该方案不同于旧 `RuntimeServices`
> Service Locator，服务集合不会传入业务用例。

`dependencies.py` 在文件末尾直接执行 `initialize_dependencies()`，而 `create_app()` 又调用一次。导入模块即可加载配置、创建数据库、执行恢复和初始化日志。这会带来：

- 单元测试只想导入类型时也可能访问真实 workspace。
- 同一进程创建两个 App 时，全局服务会被后一次覆盖。
- Router、streaming helper 和 application compatibility helper 依赖全局模块状态。
- 为绕过循环依赖而出现函数内部 import。

建议使用显式 `ApplicationContainer`，但不需要引入 DI 框架：

```python
@dataclass(frozen=True)
class ApplicationContainer:
    config: AppConfig
    conversations: ConversationService
    sessions: SessionStore
    runs: RunStore
    approvals: ApprovalStore
    inbox: AgentInbox
```

```text
create_container(config_path)
  → create_app(container)
  → router factory(container)
```

容器只负责组装，不承载业务逻辑。应用模块不能反向 import 容器；兼容入口如需默认实例，应放在最外层 `bootstrap` 或 `api`，而不是 `application` 内。

### 4.4 P1：多 Agent 入口仍有明显参数爆炸和重复实现

> 实施状态（2026-09-01）：参数收敛已完成。稳定依赖进入
> `MultiAgentDependencies`，请求字段进入 `MultiAgentRequest`，I/O 回调进入
> `MultiAgentHooks`；`bootstrap.py` 构造唯一的 `MultiAgentExecutor` 并注入
> `ConversationService`。本节保留为改造前问题和设计依据。

`execute_multi_run()` 的 20 个参数包含四类数据：

- 稳定依赖：config、stores、registry、executor、provider factory。
- 用户请求：message、session、supervisor、workers、model。
- I/O hooks：stream、event、approval。
- 运行策略：预算、超时、并发、interaction source。

建议改为：

```python
class MultiAgentExecutor:
    def __init__(self, dependencies: MultiAgentDependencies): ...

    async def execute(
        self,
        request: MultiAgentRequest,
        *,
        hooks: RunHooks | None = None,
    ) -> TurnResult: ...
```

同时把 `MultiAgentSupervisor` 中 planning 和 synthesis 的模型调用交给与单 Agent 共用的 `ModelInvoker`。目前 Supervisor 自己重复实现了：请求快照、流式统计、调用日志、预算前后检查、取消记录和失败记录。

多 Agent 当前属于“Supervisor 直接调用 Worker 函数”的集中式 orchestrator-worker 模式，并不是真正的 Agent 消息运行时。这本身没有问题，但应该在文档和命名中明确。若以后要支持 Agent 间持续通信，再引入类型化消息和 mailbox；现在不建议提前实现分布式 Event Bus。

### 4.5 P1：意图识别只能作为演示规则，不能承担稳定路由

> 实施状态（2026-09-01）：分层路由边界已完成。`IntentService` 只产生不含
> Agent 的 `Intent`；`RoutingService` 编排显式路由、`RuleRouter` 和
> `RoutePolicy`，输出不可变 `RoutingDecision`。LLM Router、多标签和会话状态
> 路由仍是后续扩展项。本节保留为改造前问题与后续路线。

当前 `IntentService` 只有两个关键词集合：review 优先于 research，命中后返回一个固定 Agent。缺少：

- 置信度和候选 Intent。
- 多标签或复合任务拆分。
- 关键词冲突解释。
- 基于当前会话状态的路由。
- 未知 Agent、禁用 Agent 或能力不满足时的策略。
- 路由效果评测数据集。

更合适的是分层路由：

```text
RoutingRequest(query, history_summary, available_agents)
        │
        ├─ 1. ExplicitRoute       用户明确选 Agent，直接采用
        ├─ 2. RuleRouter          高精度、低成本规则
        ├─ 3. LLMRouter           仅处理规则不确定项，返回结构化结果
        └─ 4. RoutePolicy         校验 Agent 能力、置信度和 fallback
                  ↓
RoutingDecision(intent, agents, confidence, reason, strategy)
```

建议区分三种概念：

- **Intent**：用户想完成什么，例如 `code_review`、`web_research`。
- **Route**：交给哪个处理器，例如单 Agent、RAG、Web Tool 或 Multi-Agent。
- **Execution Mode**：single、router fan-out、supervisor-worker 或 handoff。

当前代码把 Intent 和 Agent 推荐绑在一个对象里，后续加入 RAG 后会越来越难扩展。

### 4.6 P1：当前 Memory 不是完整 RAG，应拆成两个边界

> 实施状态（2026-09-01）：Memory/RAG 子系统边界已拆分。新增独立
> `retrieval` 包、Document/Chunk/Citation 模型、三张知识表、索引、混合检索、
> 重排、上下文打包、Knowledge API 和 `knowledge_search` Tool。文档 Loader、
> 外部向量库与离线 RAG 评测集仍是后续增强项。

当前 Memory 的目标是保存用户身份、偏好、习惯和事实，并在后续对话中召回。它有关键词、特征哈希向量、重要性和时间衰减混合打分，这是一个合理的个人长期记忆 MVP。

但完整知识库 RAG 还需要：

- 数据源接入和文档身份。
- 清洗、切块、重叠和元数据。
- Embedding 模型版本和批量重建。
- Document/Chunk Store。
- Query rewrite、过滤、混合召回、rerank。
- 上下文打包、引用和来源追踪。
- 检索相关性与回答忠实度评测。

因此建议明确拆分：

```text
memory/                         retrieval/
├── extraction                 ├── ingestion/
├── approval                   │   ├── loaders
├── repository                 │   ├── cleaner
├── retrieval                  │   ├── splitter
└── lifecycle                  │   └── indexer
                                ├── query/
                                │   ├── rewriter
                                │   ├── retriever
                                │   ├── reranker
                                │   └── context_packer
                                └── evaluation/
```

Memory 可以作为 Context Builder 的一个来源；RAG 可以是固定的 2-step pipeline，也可以包装成 `knowledge_search` Tool 供 Agent 决定何时调用。两者的保存触发、数据治理、排序目标和生命周期都不同，不应共用 `MemoryStore`。

当前 `MemoryStore.search()` 还会把所有有效记忆加载到 Python 中逐条计算，规模增长后是 O(N)；`_row_embedding()` 在读取路径中可能回写数据库，也使“查询”包含隐式写操作。建议将 Repository、Embedder 和 Ranker 分离。

### 4.7 P2：Context、Memory、Skill 与 Prompt 缺少统一预算分配

现在的顺序是：裁剪历史 → 生成摘要 → 搜索 Memory → 选择 Skill → 拼接 System Prompt。该流程清楚，但只有历史消息受 `ContextCompactor` 的 token 预算控制；摘要、Memory 和 Skill 主要依靠各自条数或字符数限制。

当 Skill 内容或长期记忆增多后，最终 System Prompt 可能挤占用户历史和 Tool 结果空间。

建议引入 `ContextAssemblyPlan`：

```text
总上下文预算
├── system/agent policy reserve
├── current query reserve
├── tool schema reserve
├── history budget
├── memory budget
├── retrieval budget
└── skills budget
```

每个来源返回统一的 `ContextItem(content, source, priority, token_estimate, provenance)`，Context Packer 根据预算和优先级选择，而不是由 TurnExecutor 手工拼接每一类内容。

### 4.8 P2：Skill 每轮重新扫描目录，选择器与生命周期耦合

`select_skills()` 每一轮都会新建 `SkillRegistry`、扫描目录、解析全部 metadata，再按关键词选择和加载正文。优点是修改文件后立即生效，缺点是：

- 请求延迟随 Skill 数量增长。
- Skill 的发现问题每一轮重复记录。
- Registry 不是稳定依赖，无法统一展示“当前已加载版本”。
- Selector 同时承担权限过滤、工具依赖检查和相关性排序。

建议：

- `SkillRegistry` 在应用启动时发现并缓存 descriptor。
- 提供显式 `refresh()` 或基于 mtime 的开发模式刷新。
- `SkillEligibilityPolicy` 负责 allowed skill 和 required tools。
- `SkillRetriever` 负责相关性排序。
- `SkillLoader` 继续按需加载正文，并校验 content hash。

当前基于关键词的选择对于少量 Skill 足够，不需要立即换成 LLM；先建立离线测试集，确认误召回和漏召回后再决定是否增加 embedding 或模型路由。

### 4.9 P2：Web Router 仍直接操作基础设施，Application 层覆盖不完整

Chat 已经过 `ConversationService`，但 catalog、records 和 streaming helper 仍大量从 `dependencies` 动态导入 store/service。`build_records_router()` 内有二十多个闭包路由，直接完成查询、状态转换和 HTTP 映射。

建议按用例补齐薄 Application Service：

```text
MemoryApplicationService
SessionApplicationService
RunQueryService
ApprovalApplicationService
CatalogQueryService
```

Router 只做：Schema 校验 → 调用用例 → 映射 HTTP 状态和 Response DTO。不要为了追求“每个 endpoint 一个类”而过度拆分；一个资源域一个 Application Service 足够。

### 4.10 P2：存储类混合 Repository、查询投影和统计计算

`RunStore` 既负责 Run CRUD，又在 `metrics()` 中完成 155 行聚合；`MemoryStore` 同时负责候选审批、Embedding、检索、排序和 usage；`database.py` 用一个大 SQL 字符串初始化并通过 `_ensure_column()` 做轻量迁移。

当前规模可以运行，但继续增加 RAG、评测和更多事件后会迅速膨胀。建议：

- `RunRepository`：只维护 Run 和 Event 持久化。
- `RunMetricsQuery`：只做读模型和聚合。
- `MemoryRepository`、`MemoryRetriever`、`MemoryApprovalService` 分离。
- 引入版本化 migration 文件和 `schema_version`，不必立即引入 Alembic。
- 明确事务边界，尤其是候选批准、记忆写入和状态更新。

### 4.11 P2：错误模型不统一

应用层存在 `ValueError`、`KeyError`、`RuntimeError`、`SystemExit` 和 Provider/Tool 自定义错误。Web Chat 对未知异常统一转为 500，但 catalog/records 端点各自映射。

特别是 `application/multi_agent.py` 中抛出 `SystemExit` 不适合 Application 层；它属于 CLI 进程控制语义。

建议建立小而稳定的错误层次：

```text
XClawError
├── ValidationError
├── NotFoundError
├── ConflictError
├── PermissionDeniedError
├── BudgetExceededError
├── ProviderInvocationError
└── RunCancelledError
```

Web、CLI 只在最外层将领域/应用错误映射为 HTTP 或退出码。

### 4.12 P2：日志参数和事件 Schema 仍可能继续膨胀

`ModelCallLogger.write()` 有 19 个参数，`RunRecorder.record_model_call()` 和系统日志函数也有较长参数列表。大量事件名称和 payload 使用自由字符串、自由字典；只有部分 Agent Event 是类型化的。

建议使用：

- `TraceContext(trace_id, request_id, session_id, run_id, parent_run_id, task_id)`。
- `ModelCallRecord`，包含 request、response、usage、timing、status 和 error。
- `SystemEvent` / `RunEvent` 的稳定 envelope。

这既减少参数，也能让日志 Schema 版本化。需要避免把所有日志字段塞进一个 `dict[str, Any]`，否则只是把长参数问题隐藏起来。

### 4.13 P3：兼容层与重复命名增加阅读路径

当前仍存在：

- `execute_turn()` 参数兼容入口（全局 `run_turn()` 已删除）。
- `ReActAgent = AgentLoop` 一类别名。
- `webapp/services/` 对 application service 的兼容导出。
- `ChatService = ConversationService`、`MemoryContextService = MemoryContextLoader`。
- `ConversationService.run_chat = chat`、`run_multi = multi`。
- `MemoryContextLoader` 被装配为 `memory_service`，但实际 Turn 又直接搜索 Memory。

兼容层对于已有外部用户有价值，但这是个人项目，目前更适合设定一个删除窗口。建议建立 `docs/deprecations.md`，列出兼容入口、替代 API 和计划删除版本。没有实际调用者的兼容层应直接删除，避免读者误判“到底哪个才是正式入口”。

### 4.14 P3：配置和文档存在心智模型漂移

`AppConfig` 聚集了大量无关字段，建议拆为嵌套配置：`RuntimeConfig`、`ContextConfig`、`MemoryConfig`、`ToolConfig`、`MultiAgentConfig`、`ObservabilityConfig`。

文档方面：

- README 标题使用 `MiniClaw`，仓库和包名使用 `x_claw`。
- README 同时包含“当前实现”和大量早期“建议目录结构”，容易把设计草案当成真实代码。
- README 提到 Anthropic、Pytest 等内容与当前真实实现不完全一致。
- `codebase-guide.md` 的测试数量已经落后于当前测试数量。

建议让 README 只回答“项目是什么、如何启动、核心能力、架构总览”，把历史设计迁移到 `docs/history/`，真实代码细节只保留在 codebase guide 和架构文档中。

## 5. 经典 Agent/RAG 项目结构对照

### 5.1 OpenAI Agents SDK：Agent 配置与 Runner 生命周期分离

OpenAI Agents SDK 将 Agent 定义为 instructions、tools、handoffs、guardrails、model 等配置，把执行循环、Tool、Handoff 和 Session 交给 Runner。它还明确区分两种多 Agent 结构：manager 将 Agent 当 Tool 调用，以及 handoff 将当前会话控制权交给另一个 Agent。

对 x_claw 的启发：

- `AgentSpec` 继续保持声明式配置。
- `AgentRunner` 负责运行，不要让 AgentSpec 或 Provider 自己承载状态。
- 明确 x_claw 当前是 manager/orchestrator-worker，而不是 handoff。
- 将跨 Agent 上下文过滤设计为显式策略，而不是默认把全部历史传给 Worker。

参考：

- [OpenAI Agents SDK: Agents](https://openai.github.io/openai-agents-python/agents/)
- [OpenAI Agents SDK: Running agents](https://openai.github.io/openai-agents-python/running_agents/)
- [OpenAI Agents SDK: Agent orchestration](https://openai.github.io/openai-agents-python/multi_agent/)
- [OpenAI Agents SDK: Handoffs](https://openai.github.io/openai-agents-python/handoffs/)

### 5.2 LangGraph：显式 State、Node、Edge

LangGraph 将工作流表达为 State、Nodes 和 Edges。Node 只读取状态并返回更新，Edge 决定下一步；并行分支也通过状态更新和 reducer 汇总。

对 x_claw 的启发不是“必须引入图框架”，而是把 Turn 阶段显式化：

```text
prepare → retrieve_context → invoke_model
                         ↘ tool_calls → invoke_model
                         ↘ finish
```

这样 Step 的输入输出、重试边界和可观测性会比 400 行函数更清楚。

参考：

- [LangGraph Graph API overview](https://langchain-ai.github.io/langgraph/how-tos/state-reducers/)
- [LangGraph Workflows and agents](https://docs.langchain.com/oss/python/langgraph/workflows-agents)

### 5.3 LangChain Multi-agent：Router、Subagent 和 Handoff 是不同模式

LangChain 官方文档明确区分：Router 通常是一次分类分发；Subagent 是主 Agent 在持续对话中调用专业 Agent；Handoff 则用持久状态切换当前处理者。

x_claw 当前的关键词 `IntentService` 是简化 Router，多 Agent Supervisor 是 orchestrator-worker。两者不应继续揉成一个“选择 Agent”的概念。

参考：

- [LangChain Router](https://docs.langchain.com/oss/python/langchain/multi-agent/router)
- [LangChain Subagents](https://docs.langchain.com/oss/python/langchain/multi-agent/subagents)
- [LangChain Handoffs](https://docs.langchain.com/oss/python/langchain/multi-agent/handoffs)

### 5.4 AutoGen Core：消息契约与 Agent Runtime

AutoGen Core 把 Agent 间通信限定为可序列化消息；Agent 通过 Runtime 直接发送 request/response 消息，或通过 topic 广播。消息是纯数据，处理逻辑留在 handler 中。

对 x_claw 的启发：如果以后加入 Agent 互相追问、异步任务或跨进程 Worker，应先定义 `TaskAssigned`、`TaskCompleted`、`ClarificationRequested` 等消息契约，再实现 Runtime。当前简单并行 Worker 不需要为了“看起来像多 Agent”而提前引入消息总线。

参考：

- [AutoGen: Message and Communication](https://microsoft.github.io/autogen/stable/user-guide/core-user-guide/framework/message-and-communication.html)
- [AutoGen Core API](https://microsoft.github.io/autogen/stable/reference/python/autogen_core.html)

### 5.5 Haystack/LlamaIndex/LangChain Retrieval：索引与查询是两条管线

成熟 RAG 实现普遍把离线/准实时索引和在线查询分开：

```text
Indexing: source → load → clean → split → embed → store
Query: query → rewrite → retrieve → rerank → pack → generate → cite
```

Haystack 还将 Router 作为可插拔 Pipeline Component；LangChain 将 RAG 分为固定 2-step、Agentic 和 Hybrid；LlamaIndex 将 Retriever、Node Postprocessor 和 Response Synthesizer 分开。

对 x_claw 的启发：优先做独立 `retrieval` 模块，再决定把它作为固定前置步骤还是 Agent Tool，不要直接继续扩充 `MemoryStore`。

参考：

- [LangChain Retrieval and RAG architectures](https://docs.langchain.com/oss/python/langchain/retrieval)
- [Haystack Pipelines](https://docs.haystack.deepset.ai/docs/pipelines)
- [Haystack ConditionalRouter](https://docs.haystack.deepset.ai/docs/conditionalrouter)
- [Haystack Retrievers](https://docs.haystack.deepset.ai/docs/retrievers)
- [LlamaIndex Query Pipeline](https://docs.llamaindex.ai/en/stable/module_guides/querying/pipeline/)
- [LlamaIndex Response Synthesizer](https://docs.llamaindex.ai/en/v0.10.20/module_guides/querying/response_synthesizers/root.html)

## 6. 推荐目标架构

建议保持一个仓库和一个进程，采用模块化单体：

```text
src/x_claw/
├── bootstrap/
│   ├── container.py             # 唯一装配点，无导入副作用
│   └── settings.py
├── domain/
│   ├── messages.py
│   ├── runs.py
│   ├── agents.py
│   └── errors.py
├── application/
│   ├── conversation.py
│   ├── turn_executor.py
│   ├── multi_agent_executor.py
│   ├── commands.py
│   └── queries.py
├── runtime/
│   ├── agent_runner.py
│   ├── state.py
│   ├── model_invoker.py
│   ├── tool_dispatcher.py
│   └── lifecycle.py
├── routing/
│   ├── models.py
│   ├── rule_router.py
│   ├── llm_router.py
│   └── policy.py
├── context/
│   ├── builder.py
│   ├── packer.py
│   ├── history.py
│   └── sources.py
├── memory/
│   ├── service.py
│   ├── extractor.py
│   ├── retriever.py
│   └── repository.py
├── retrieval/
│   ├── ingestion/
│   ├── query/
│   ├── stores/
│   └── evaluation/
├── agents/
│   ├── registry.py
│   ├── supervisor.py
│   └── messages.py
├── providers/
├── tools/
├── skills/
├── infrastructure/
│   ├── sqlite/
│   ├── logging/
│   └── migrations/
└── interfaces/
    ├── web/
    └── cli/
```

这不是要求一次性移动所有文件。目录调整应该发生在职责拆分之后，否则只会造成大规模 import 修改而不改善设计。

推荐依赖方向：

```text
interfaces → application → runtime/domain
bootstrap  → 所有具体实现，仅负责装配
infrastructure → 实现 application/runtime 所需协议
runtime/domain 不反向依赖 interfaces、bootstrap 或具体数据库
```

## 7. 参数收敛的具体方案

| 当前入口 | 建议形式 | 说明 |
|---|---|---|
| `execute_turn(30 params)` | 删除兼容层；统一 `TurnExecutor.execute(request, hooks, options)` | 已具备替代 API，应迁移剩余测试和调用者 |
| `_execute_resolved_turn(executor, request, hooks, options)` | `TurnExecutor` 的多个私有阶段方法 | 参数少但职责仍过多，不能只看签名 |
| `execute_multi_run(20 params)` | `MultiAgentExecutor.execute(MultiAgentRequest, hooks)` | 稳定依赖进入构造器，请求数据进入 request |
| `AgentLoop.__init__(15 params)` | `AgentRunner(deps, policy)` | provider/tools/invoker 是依赖；预算、fallback、step 是运行策略 |
| `_request_model(4 params)` | `AgentRunState + tool schemas + stream handler`（已完成） | messages、observer、budget、step 和计时不再分散传递 |
| `MultiAgentSupervisor.__init__(12 params)` | `Supervisor(deps)` + `run(SupervisorRequest)` | worker 列表、预算、root id 属于单次运行 |
| `ModelCallLogger.write(19 params)` | `write(ModelCallRecord)` | 记录对象应可校验、序列化和版本化 |
| `ConversationService.chat(7 params)` | `chat(ChatCommand, RunHooks)` | history 应由用例自己加载，避免 Router 和 Service 共同拥有 Session 读取职责 |

需要警惕两种“假收敛”：

1. 把所有参数无差别塞进 `dict`。
2. 创建一个包含 30 个字段的 `Context`，然后每层都依赖整个对象。

合理的参数对象必须表达同一生命周期或同一业务概念。

## 8. 推荐实施顺序

### 阶段 A：先降低核心复杂度，不改变功能

1. ~~提取 `ModelInvoker`，让 AgentLoop 和 Supervisor 共用。~~（已完成）
2. ~~提取 `ToolCallDispatcher`。~~（已完成，保持顺序执行语义）
3. ~~引入 `AgentRunState`，把 Loop 改成清晰状态推进。~~（已完成）
4. ~~把 `_execute_resolved_turn()` 拆成 Turn 阶段方法。~~（已完成）
5. 保持所有现有测试通过，不同时调整目录。

### 阶段 B：清理依赖方向

1. ~~新建显式组合根，删除 `dependencies.py` 导入时初始化。~~（已完成）
2. ~~Router factory 显式接收具名 Application Services。~~（已完成）
3. ~~Application 层删除对 `dependencies` 的反向 import。~~（已完成）
4. ~~删除无调用者的 compatibility export。~~（已完成）
5. ~~增加静态架构测试，禁止 Core/Application 反向依赖 Web/Bootstrap。~~（已完成）

### 阶段 C：完善 Router 与多 Agent

1. 定义 `RoutingDecision` 和路由评测样例。
2. 实现 explicit → rule → structured LLM → policy fallback。
3. 引入 `MultiAgentExecutor` 和 `MultiAgentRequest`。
4. 明确 manager、router fan-out、handoff 三种执行语义，先只实现项目真正需要的模式。

### 阶段 D：新增独立 RAG

1. 建立 Document、Chunk、Citation 领域模型。
2. 完成最小 indexing pipeline。
3. 完成 hybrid retrieval + rerank + context packing。
4. 先以 `knowledge_search` Tool 接入 Agent。
5. 加入 retrieval recall、MRR、citation coverage 和 answer faithfulness 评测。

### 阶段 E：工程治理

1. 版本化数据库 migration。
2. 增加 Ruff、类型检查、coverage 和架构依赖检查。
3. 将测试拆为 `unit/`、`integration/`、`e2e/`。
4. 收敛 README，补充 ADR 和 deprecation 清单。

## 9. 不建议现在做的事情

- 不建议立即重写为微服务；当前规模下会增加部署与调试成本。
- 不建议仅为了“经典架构”引入 LangGraph 或 AutoGen；简历价值恰恰在于你能解释自己的 Runner、状态和 Tool 安全边界。
- 不建议先移动全部目录再拆职责；这会产生巨大 diff，但没有降低复杂度。
- 不建议把所有操作都抽象成 Agent。确定性检索、审批、格式化和持久化应继续使用普通代码。
- 不建议为了减少参数而滥用 Service Locator、全局单例或 `dict[str, Any]`。
- 不建议让 RAG 直接复用用户 Memory 表；两者的数据治理和评测目标不同。

## 10. 最终优先级

| 优先级 | 工作 | 收益 | 风险/成本 |
|---|---|---|---|
| P1 | 提取 ModelInvoker（已完成） | 同时显著缩短 AgentLoop 和 Supervisor | 中 |
| P1 | 提取 ToolCallDispatcher（已完成） | 集中 Tool 预算、Hook、事件和消息回填 | 中 |
| P1 | AgentRunState（已完成） | 隔离单次运行的消息、预算、Step 和 fallback 状态 | 中 |
| P1 | Turn Pipeline + TurnState（已完成） | 让单轮执行过程可读、可测、可扩展 | 中 |
| P1 | 显式 Composition Root、消除反向依赖（已完成） | 测试隔离和依赖方向更可靠 | 中 |
| P1 | MultiAgentExecutor 参数收敛（已完成） | 多 Agent 入口与单 Agent 对称 | 中 |
| P1 | RoutingDecision 分层路由（已完成） | 为 Agent/RAG/Web 分流建立稳定边界 | 中 |
| P1 | Memory 与 RAG 拆分（已完成） | 避免未来数据模型和检索逻辑失控 | 中高 |
| P2 | Context token 预算 | 防止 Skill/Memory 挤占历史上下文 | 中 |
| P2 | Skill Registry 生命周期 | 降低每轮扫描和职责耦合 | 低 |
| P2 | Application Query Services | 减少 Router 直接访问 Store | 中 |
| P2 | Repository/Query 分离与 migration | 支撑后续 RAG、指标和数据演进 | 中高 |
| P2 | 类型化错误与日志事件 | 降低跨层错误和参数膨胀 | 中 |
| P3 | 删除兼容层、统一文档 | 显著改善新读者体验 | 低 |

当前 `ModelInvoker`、**Turn Pipeline + TurnState**、`ToolCallDispatcher`、
`AgentRunState`、显式 Composition Root、`MultiAgentExecutor + MultiAgentRequest`
参数收敛、`RoutingDecision` 分层路由与 Memory/RAG 边界拆分已完成。
下一项推荐引入统一 Context token 预算。
