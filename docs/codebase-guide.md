# x_claw 代码级项目手册

本文描述仓库当前代码的真实行为，适合用于：

- 新成员快速理解代码；
- 项目答辩和面试讲解；
- 定位一次 Query 实际经过了哪些模块；
- 扩展 Provider、Agent、Tool、Skill 或 Memory；
- 排查 Prompt、上下文、日志和持久化问题。

> 本文中的“当前实现”均以 `src/x_claw/` 为准。README 中仍保留了一部分早期设计方案；如果设计方案与本文冲突，以本文和代码为准。

## 1. 项目定位

x_claw 是一个不依赖 LangChain、LangGraph、CrewAI 的轻量 ReAct Agent 项目。当前已经形成以下闭环：

```text
Web 输入
  → 选择 Agent 和 Provider
  → 加载会话历史、摘要、长期记忆和 Skill
  → 组装 System Prompt
  → LLM 流式或非流式生成
  → 可选 Tool Call、权限判断和人工审批
  → Tool Result 回填模型上下文
  → 保存消息、事件、指标和日志
  → 成功结束后提取候选记忆
```

项目同时支持 Supervisor 规划、多个 Worker 并行执行、Supervisor 汇总的多 Agent 模式。

## 2. 快速启动

### 2.1 环境要求

- Python 3.12 或更高版本；
- 默认使用 Qwen，需要 DashScope API Key；
- 如果改用 Ollama，需要本地 Ollama 服务；
- SQLite 由 Python 标准库提供，无需单独安装。

### 2.2 一条命令启动

```bash
cd /Users/xionglinhu/code/x_claw
./start.sh
```

`start.sh` 会：

1. 创建或复用 `.venv`；
2. 在依赖缺失时安装项目；
3. 在配置缺失时创建 `config.toml`；
4. 加载可选的 `.env`；
5. 启动 FastAPI 和 Web 工作台。

API Key 可写入根目录 `.env`：

```bash
DASHSCOPE_API_KEY="你的 DashScope API Key"
```

### 2.3 最小验证

访问 `http://127.0.0.1:8000`，在页面顶部选择 Agent 和模型后直接对话。历史 Session、Memory、Skill、Tool、Run 与运行配置均从网页查看或管理。

### 2.4 切换 Provider

Provider 和模型直接从网页顶部选择。需要持久修改默认值时编辑 `config.toml`，然后重启 `./start.sh`。

默认 Provider 是 Qwen：

```text
base_url = https://dashscope.aliyuncs.com/compatible-mode/v1
model = qwen3.6-plus
api_key_env = DASHSCOPE_API_KEY
```

配置读取优先关系：

```text
命令行 --config
  → X_CLAW_CONFIG
  → 当前目录 config.toml
  → AppConfig 内置默认值
```

默认 Provider 还可由 `X_CLAW_PROVIDER` 覆盖，Workspace 可由 `X_CLAW_WORKSPACE` 覆盖。

## 3. 仓库组织架构

```text
x_claw/
├── start.sh                       # 唯一推荐的本地启动入口
├── pyproject.toml                 # 包、依赖和 Web 服务入口
├── config.example.toml           # 完整配置示例
├── README.md                     # 项目背景、设计目标和路线
├── docs/
│   ├── getting-started.md        # 功能导览和启动说明
│   └── codebase-guide.md         # 本文：当前代码的完整运行说明
├── scripts/
│   └── benchmark_multi_agent.py  # 多 Agent 性能对比
├── src/x_claw/
│   ├── __main__.py               # python -m x_claw 启动 Web
│   ├── api.py                    # 兼容启动入口，不放业务逻辑
│   ├── runtime/                  # 配置和进程级生命周期
│   ├── application/
│   │   ├── runtime.py            # 对话、Turn 和多 Agent 的共享运行实例
│   │   ├── conversation.py       # 对话用例编排和入口无关 Command
│   │   ├── turn.py               # 单 Agent 完整执行用例
│   │   ├── multi_agent.py        # Supervisor / Worker 执行用例
│   │   ├── context.py            # 记忆、摘要和 Skill 上下文准备
│   │   ├── intent.py             # 只识别用户意图，不选择 Agent
│   │   ├── routing.py            # 显式/规则/回退路由与 RoutingDecision
│   │   └── request_tasks.py      # Web 请求任务跟踪与取消
│   ├── webapp/
│   │   ├── app.py                # 配置运行时并挂载 Router
│   │   ├── middleware.py         # 请求 ID、耗时和访问日志
│   │   ├── schemas.py            # HTTP 请求模型
│   │   ├── routers/
│   │   │   ├── catalog.py        # 配置、模型、Agent、Tool、Skill
│   │   │   ├── records.py        # Session、Run、Memory、审批
│   │   │   └── chat.py           # 对话、流式输出、取消请求
│   │   └── utils/
│   │       ├── streaming.py      # SSE 与实时事件转发
│   │       └── trace.py          # 前端可见执行轨迹整理
│   ├── cli.py                    # 仅保留 Web 服务启动入口
│   ├── config.py                 # TOML、环境变量、Provider/Agent 默认值
│   ├── core/
│   │   ├── models.py             # Message、ToolCall、Usage、ModelResponse
│   │   ├── protocols.py          # LLMProvider 协议
│   │   ├── react.py              # ReAct Agent Loop 与运行策略
│   │   ├── agent_state.py        # 单次 Agent 运行的消息、预算、Step 和 fallback 状态
│   │   ├── model_invoker.py      # 单次模型调用、流式统计与调用日志
│   │   ├── tool_dispatcher.py    # ToolCall 执行、预算、事件与消息回填
│   │   ├── context.py            # 历史分轮、裁剪和 Token 估算
│   │   ├── streaming.py          # 流式/非流式统一入口
│   │   ├── budget.py             # 时间、请求、工具、Token、费用预算
│   │   └── events.py             # RuntimeObserver 协议
│   ├── providers/
│   │   ├── manager.py            # Provider 缓存、模型选择和降级候选
│   │   ├── factory.py            # Provider 工厂与重试装配
│   │   ├── qwen.py               # Qwen 特有参数
│   │   ├── openai_compatible.py  # OpenAI Chat Completions 协议
│   │   ├── ollama.py             # Ollama /api/chat 协议
│   │   ├── fake.py               # 测试用确定性 Provider
│   │   ├── retry.py              # 指数退避
│   │   ├── concurrency.py        # Web Provider 并发闸门
│   │   ├── http.py               # JSON 请求、SSE/NDJSON 解析
│   │   └── errors.py             # 统一 Provider 错误
│   ├── agents/
│   │   ├── spec.py               # AgentSpec
│   │   ├── registry.py           # Agent 注册与查询
│   │   ├── supervisor.py         # 规划、并行委派、汇总
│   │   └── tasks.py              # AgentTask / AgentTaskResult
│   ├── prompts/
│   │   ├── agents.py             # 内置 Agent System Prompt
│   │   ├── context.py            # 摘要、记忆和 Skill Prompt 拼接
│   │   └── multi_agent.py        # 多 Agent 规划与汇总消息
│   ├── tools/
│   │   ├── factory.py            # 显式注册所有内置 Tool
│   │   ├── registry.py           # Tool 注册、Schema 和执行分发
│   │   ├── executor.py           # 策略、校验、审批、超时、结果截断
│   │   ├── policy.py             # allow / ask / deny
│   │   ├── validation.py         # JSON Schema 子集校验
│   │   ├── context.py            # 工具工作区和运行限制
│   │   ├── calculator.py         # 安全算术工具
│   │   ├── builtin/filesystem.py # 文件列表、读取、信息、搜索、写入
│   │   └── builtin/web.py        # Tavily 搜索与网页正文读取 Tool
│   ├── web/
│   │   ├── models.py             # 标准化搜索和提取结果
│   │   ├── security.py           # 公网 HTTP(S) URL 安全校验
│   │   ├── errors.py             # 联网 Provider 错误
│   │   └── providers/tavily.py   # Tavily Search / Extract HTTP 适配
│   ├── skills/
│   │   ├── schema.py             # Skill 元数据、描述符和正文模型
│   │   ├── loader.py             # Front Matter 解析和安全校验
│   │   ├── registry.py           # 多目录发现、去重、延迟加载
│   │   └── selector.py           # Query 规则匹配
│   ├── memory/                    # 用户长期记忆
│   ├── retrieval/                 # 独立 RAG 索引、检索和引用
│   │   ├── extractor.py          # 用户自述候选提取
│   │   └── summary.py            # extractive-v1 Session 摘要
│   ├── storage/
│   │   ├── database.py           # SQLite Schema 和轻量列迁移
│   │   ├── sessions.py           # Session / Message
│   │   ├── runs.py               # Run / Event / Metrics
│   │   ├── memories.py           # 候选、审批、混合检索、使用记录
│   │   ├── summaries.py          # Session Summary
│   │   ├── tasks.py              # 多 Agent Task 状态
│   │   └── approvals.py          # Web Tool 审批状态机
│   ├── observability/
│   │   ├── loggers.py            # 全局线程安全 Logger 与日志中心
│   │   ├── recorder.py           # SQLite Trace + 两类文件日志协调器
│   │   ├── jsonl.py              # JSONL 文件落盘
│   │   ├── system.py             # Web / Agent 系统生命周期日志
│   │   ├── model_calls.py        # LLM 输入、上下文、输出、Token 与耗时
│   │   ├── audit.py              # 非 Run 管理操作审计
│   │   └── location.py           # 调用代码文件、函数和行号
│   └── web/index.html            # 单页 Web 工作台
├── workspace/
│   └── skills/
│       ├── calculator-guide/SKILL.md
│       ├── project-summary/SKILL.md
│       └── web-research/SKILL.md
└── tests/                         # 106 个自动化测试（含可选 Live 测试）
```

运行后会生成：

```text
workspace/
├── x_claw.db
├── logs/system/system_YYYY-MM-DD.jsonl
├── logs/model_calls/model_calls_YYYY-MM-DD.jsonl
└── artifacts/<run-id>/<tool-call-id>.json
```

`workspace` 是运行数据目录；`tool_workspace` 是文件 Tool 可访问的沙箱根目录，两者不是同一个概念。

## 4. 核心领域对象

`core/models.py` 定义 Provider 和 ReAct 对话流程之间唯一认可的数据形态：

| 对象 | 关键字段 | 用途 |
|---|---|---|
| `Message` | role、content、tool_calls、tool_call_id、name | 统一对话消息 |
| `ToolCall` | id、name、arguments | 模型请求执行工具 |
| `Usage` | input_tokens、output_tokens | 用量统计 |
| `ModelResponse` | message、usage、finish_reason、attempts | 完整模型结果 |
| `ModelStreamEvent` | delta、response | 文本增量或最终完整响应 |

核心层不直接读取厂商的 `choices[0]`、`prompt_eval_count` 等字段。所有厂商响应必须先由 Provider 转换为以上对象。

## 5. 单 Agent 完整调用链

Web 启动入口在 `webapp/app.py`，`api.py` 只保留启动兼容。长期服务按照领域放在各目录的
`runtime.py` 中。导入模块不会读取配置或连接数据库；应用入口显式调用 `initialize()` 时，
运行时按配置、存储、记忆/检索/Agent/模型、工具、应用的顺序完成初始化。

```python
from x_claw.runtime import configure, initialize
from x_claw.application.runtime import get_runtime

configure("config.toml")
initialize()
conversations = get_runtime().conversations
result = await conversations.chat(command, history, request_id)
```

多 Agent 入口由 `application/runtime.py` 构造
`MultiAgentExecutor(MultiAgentDependencies(...))`。`ConversationService.multi()` 只把入口参数
翻译成不可变的 `MultiAgentRequest`，把流式、事件和审批回调翻译成 `MultiAgentHooks`，再调用
`MultiAgentExecutor.execute()`。这样配置、Store、Agent Registry、ProviderManager 和
`TurnExecutor` 不再随每次请求重复传递。

单 Agent 入口先生成 `RoutingRequest`。`RoutingService` 按“用户显式选择 →
`IntentService` 分类 → `RuleRouter` 候选 → `RoutePolicy` 可用性校验/回退”的顺序生成
`RoutingDecision`。`Intent` 不再包含 Agent；最终 Agent、置信度、策略和执行模式由路由决策统一表达。

一次请求中的可变数据仍然是显式局部变量，例如 `request_id`、`session_id`、`history`、
`provider_name`、`model_name` 和 `result`，不会写回全局服务。当前实现面向单进程、单配置的
Web 服务；Provider 降级只改变当前对话轮次选中的 Provider，不修改全局默认模型。

```mermaid
sequenceDiagram
    participant U as Web
    participant M as Request Middleware
    participant A as Chat Router
    participant S as Session Service
    participant V as Conversation Service
    participant I as Routing Service
    participant G as Agent Registry
    participant P as Provider Manager
    participant E as TurnExecutor
    participant R as ReActAgent
    participant L as LLM Provider
    participant T as ToolExecutor
    participant D as SQLite/JSONL

    U->>M: message + session + agent
    M->>M: 生成 request_id、记录入口日志和耗时
    M->>A: 已校验的请求
    A->>S: 获取或创建 session_id
    A->>S: 加载 history
    A->>V: chat(command, history, request_id)
    V->>I: RoutingRequest
    I-->>V: RoutingDecision
    V->>G: 取得 AgentSpec
    V->>P: 选择 Provider 与模型
    V->>E: TurnRequest + TurnHooks
    E->>D: 创建 running Run
    E->>E: Memory、Skill、历史裁剪与摘要
    E->>R: history + system_prompt + user message
    R->>D: 保存 user message
    loop 最多 max_steps
        R->>L: messages + 可见 Tool Schema
        L-->>R: 文本和/或 ToolCall
        R->>D: 保存 assistant message 与事件
        opt 存在 ToolCall
            R->>T: 校验策略、参数、审批、执行
            T-->>R: Tool Result
            R->>D: 保存 tool message
        end
    end
    R-->>E: 最终回答
    E->>E: 从本轮用户原文提取候选记忆
    E->>D: Run completed
    E-->>V: answer + session_id + run_id
    V-->>A: TurnResult
    A-->>U: JSON 或 SSE
```

从 Web 请求开始阅读代码时，推荐固定按下面顺序走，不需要先理解旧 CLI：

1. `webapp/middleware.py`：请求边界和 request_id。
2. `webapp/routers/chat.py`：将 HTTP Schema 转换为 Application Command。
3. `application/conversation.py`：业务步骤的总编排。
4. `application/turn_models.py`：理解 `TurnRequest`、`TurnHooks` 和 `TurnOptions`。
5. `application/turn.py`：`TurnExecutor` 公开入口与旧参数兼容适配。
6. `application/turn_pipeline.py`：Prompt、Memory、预算、Skill 和 Agent 的阶段编排。
7. `core/react.py`：模型与 Tool 的 ReAct 循环。
8. `storage/` 与 `observability/`：数据库持久化和 JSONL 日志。

这里不使用依赖注入框架，也不存在完整的全局 Service Bag。每个 Router 工厂在应用完成
初始化后，从所属领域的 Runtime 聚合对象取得具体长期实例，并由路由闭包持有：

```python
from x_claw.application.runtime import get_runtime as get_application_runtime
from x_claw.storage.runtime import get_runtime as get_storage_runtime

application = get_application_runtime()
storage = get_storage_runtime()
conversations = application.conversations
sessions = storage.sessions

app.include_router(build_chat_router())
```

`application/runtime.py` 只负责应用层长期对象的实例化；请求参数、Session ID、历史消息、
Hook、Budget 和模型降级进度仍通过 Command、Request、Hooks、Options 或局部变量显式传递。

日志也遵循相同用法：应用加载时会为当前 workspace 初始化一个
`LoggingManager`，业务模块直接导入对应 Logger，不再传递日志目录。

```python
from x_claw.observability import audit_logger, model_logger, system_logger

system_logger.info("request.received", {"path": "/v1/chat"}, source="web")
audit_logger.info("memory.approved", {"memory_id": "memory-1"})
```

`system_logger`、`audit_logger` 和 `model_logger` 共享长期存在的底层
`logging.FileHandler`。Python logging 的 Handler 锁与日志中心的初始化锁共同保证
多线程写入安全；日志按北京时间日期自动切换文件。Logger 在首次解析配置时完成配置，业务模块
直接导入 `system_logger`、`audit_logger` 或 `model_logger` 使用。

`create_app(config_path)` 先记录运行配置、显式初始化完整 Runtime，再挂载零参数 Router。
领域实例在进程内共享；测试或开发需要切换配置时先调用 `x_claw.runtime.reset()`。Session、
Run、Budget、ToolContext 等请求级状态仍保存在 `TurnRequest`、`TurnHooks`、`TurnOptions`
或本轮局部变量中。

`ProviderManager` 按 `provider + model` 缓存 Provider，并提供 `fallback_models()` 和
`next_fallback()`。降级选择属于当前 Run，不修改全局 `current_model`，避免一个会话的
降级影响其他会话。

### 5.1 执行前装配

`TurnExecutor.execute()` 委托给 `TurnPipeline`。Pipeline 使用只包含请求、Hook、Options、
Run ID 和 Recorder 的 `TurnState`，依次完成：

1. 创建 Run，初始状态为 `running`；
2. 创建 `RunRecorder`；
3. 从全局 `tool_service` 取得已经注册的内置 Tool；
4. 合并全局 Tool Policy 和 Agent Tool Policy；
5. 将 Agent 未授权的 Tool 强制改为 `deny`；
6. 创建 `ToolExecutor` 和 `ToolContext`；
7. 创建预算限制；
8. 发现、选择并加载 Skill；
9. 加载 Session 全部历史；
10. 按完整用户轮次裁剪上下文；
11. 必要时更新 Session Summary；
12. 检索长期记忆并记录使用；
13. 组装最终 System Prompt；
14. 进入 `ReActAgent.run()`。

```text
TurnExecutor.execute(request, hooks, options)
  → TurnPipeline.begin()                 创建 Run、Recorder 与 TurnState
  → TurnPipeline.resolve_capabilities()  Tool Policy、预算、ContextCompactor、AgentLoop
  → TurnPipeline.build_context()         Followup、Skill、History、Summary、Memory、Prompt
  → TurnPipeline.run_agent()             执行 AgentLoop
  → TurnPipeline.persist_memory()         触发候选记忆提取
  → TurnPipeline.complete()/fail()/cancel()
```

异常处理覆盖整个 Pipeline。因此 Memory、Skill 或上下文准备失败时，Run 也会在异常
返回调用方之前进入明确终态，不会遗留为 `running`。

### 5.2 ReAct Agent Loop

`ReActAgent` 先把 System Message 放在消息首位，再追加本轮 User Message。每一步：

1. 仅把 Policy 可见的 Tool Schema 暴露给模型；
2. 检查模型请求预算；
3. 调用 Provider；
4. 记录流式片段、模型响应、Token、重试和耗时；
5. 保存 Assistant Message；
6. 无 ToolCall 时返回最终文本；
7. 有 ToolCall 时逐个执行；
8. 把工具结果序列化为 Tool Message；
9. 带着 Tool Message 进入下一次模型调用。

每次 `run()` 都会通过 `core/agent_state.py::AgentRunState.start()` 创建独立状态。
`AgentRunState` 只保存该次运行会变化的消息、预算、当前 Step、计时、active provider 和
fallback 游标；Invoker、Dispatcher、Hook 与 Tool Registry 等稳定依赖仍由 `AgentLoop`
持有。fallback 只推进本次状态，`AgentLoop.provider` 始终表示 primary provider，因此复用
同一个 Loop 时不会继承上一次运行的降级模型。

第 7～8 步由 `core/tool_dispatcher.py::ToolCallDispatcher` 负责。它接收一个
`ToolDispatchRequest`，统一执行 Tool 预算检查、aggregate budget、前后 Hook、
成功/失败/取消事件以及 Tool Message 回填。当前为保持可预测的副作用顺序，同一批
ToolCall 仍按模型返回顺序串行执行；以后若增加并发策略，只需要修改 Dispatcher。

其中第 2～4 步由 `core/model_invoker.py::ModelInvoker` 统一实现。`AgentLoop`
仍负责 Step 推进、Provider fallback 和上下文溢出策略，但通过 `AgentRunState` 读取本次
运行状态；`ModelInvoker` 只负责“一次模型
调用”的共同生命周期：请求快照、预算/扩展 Hook、普通或流式调用、首 Token 与分片统计、
成功/失败/取消日志。多 Agent 的 planning 与 synthesis 也复用同一个组件，因此两条执行链
使用一致的模型调用日志格式。

```text
AgentLoop / MultiAgentSupervisor
        ↓ ModelInvocationRequest + ModelInvocationHooks
ModelInvoker.invoke()
        ├─ capture_model_request
        ├─ before_call
        ├─ generate_with_stream
        ├─ validate_response / after_call
        └─ record_model_call + stream events
```

成功工具结果：

```json
{"ok": true, "result": "<工具结果>"}
```

工具失败不会立刻终止 Agent，而是作为可观察结果回填：

```json
{
  "ok": false,
  "error": "异常类名",
  "message": "异常信息"
}
```

这样模型有机会解释失败、修改参数或给出替代方案。

### 5.3 终止条件

- 模型返回不含 ToolCall 的 Assistant Message；
- 超过 `max_steps`；
- 超过总时间；
- 超过模型请求数；
- 超过工具调用数；
- 超过总 Token；
- 配置了价格且超过估算费用；
- 用户主动取消；
- Provider 或其他基础设施异常。

外层 `asyncio.timeout(run_timeout_seconds)` 是硬时间上限，`BudgetTracker` 还会在每次模型或工具调用前检查时间。

## 6. 多轮对话和上下文裁剪

每次 Query 都是一个新 Run，但同一个 `session_id` 共用消息历史。

`ContextWindow` 不按单条消息粗暴截断，而是先以 User Message 为边界分组。一个组通常为：

```text
user
assistant(tool_calls)
tool
assistant
```

然后从最新组向前选择，直到达到：

- `max_context_messages`；
- `max_context_tokens`。

当前 Token 是本地估算：

```text
中文字符 ≈ 1 Token
其他字符 ≈ 每 4 字符 1 Token
每条 Message 额外增加 4 Token
当前 Query 额外预留 16 Token
```

最新一轮即使单独超预算，也会整体保留，避免出现孤立的 Tool Result。

### 6.1 Session Summary 触发

只有当历史因上下文预算被丢弃时才更新摘要：

```text
dropped_count > 0
  → 找出尚未被旧摘要覆盖的消息
  → ExtractiveSummarizer.summarize()
  → upsert session_summaries
```

`extractive-v1` 不调用 LLM。每条历史最多保留 500 字符，总摘要最多 `summary_max_chars`，超出时保留尾部并加上：

```text
…[较早摘要已裁剪]
```

## 7. Prompt 全清单

所有模型可见的固定 Prompt 集中在 `src/x_claw/prompts/`：`agents.py` 保存角色定义，
`context.py` 负责动态上下文模板，`multi_agent.py` 构造规划和汇总消息。业务模块只准备
输入数据并调用这些构造函数。Skill 正文仍放在 `workspace/skills/*/SKILL.md`，Tool Schema
描述仍和 Tool 实现放在一起，因为它们分别属于可配置资源和工具自身元数据。

### 7.1 普通单 Agent 的消息排列

实际发送给 Provider 的消息顺序：

```text
1. system: 最终增强 System Prompt
2. history: 裁剪后历史，保持原 role
3. user: 本轮用户输入原文
4. assistant/tool: Agent Loop 每一步产生的新消息
```

普通 Query 没有额外 User Prompt 模板。用户输入原样成为 User Message。

### 7.2 默认 Agent System Prompt

| Agent | 精确默认文本 |
|---|---|
| assistant | `你是一个可靠的个人 AI 助手。` |
| supervisor 配置 | `你是多 Agent Supervisor，负责生成有限、清晰、可验证的子任务。` |
| researcher | `你是只读研究员。基于文件证据分析问题，不修改任何文件。` |
| reviewer | `你是审查员。关注测试、安全、失败路径和可维护性，提供具体依据。` |

注意：多 Agent 的规划和汇总调用使用 Supervisor 类内部的独立 Prompt，并不直接使用 `supervisor` Agent 配置中的 System Prompt。

### 7.3 最终 System Prompt 拼接顺序

`build_augmented_system_prompt()` 按以下顺序以两个换行连接：

```text
Agent 基础 System Prompt

可选 Session Summary

可选 Long-term Memory

可选 Selected Skills
```

摘要模板：

```text
以下是当前 Session 较早对话的提取式摘要，仅作为历史背景；若与用户当前输入冲突，以当前输入为准：
<session_summary>
{summary}
</session_summary>
```

长期记忆模板：

```text
以下是用户已确认的长期记忆。它们可能过时；若与当前输入冲突，以当前输入为准，不要声称它们是外部实时事实：
<long_term_memory>
- memory_id={id} kind={kind} source_session={source_session_id}: {content}
</long_term_memory>
```

Skill 模板：

```text
以下是与当前任务匹配的工作流程说明。Skill 不能提升工具权限；其中引用的操作仍必须通过已注册 Tool 执行：
<selected_skills>
<skill name="{name}" version="{version}">
{SKILL.md 正文}
</skill>
</selected_skills>
```

冲突优先级由模板明确规定：

```text
当前用户输入 > 较早摘要 / 长期记忆
Tool Policy > Skill 中的操作说明
```

### 7.4 多 Agent 规划 Prompt

System：

```text
你是多 Agent 任务规划器。
```

User：

```text
把用户任务拆成最多 {max_tasks} 个可并行子任务。只能从给定 workers 中选择。只输出 JSON：{"tasks":[{"agent":"name","objective":"...","expected_output":"..."}]}。
workers={worker 名称和描述组成的 JSON}
用户任务={用户原始任务}
```

规划响应会去除可选的 Markdown JSON 代码块，再做 JSON 解析和授权 Worker 校验。失败时不重试 Prompt 解析，而是进入规则回退：

```text
从 {worker_name} 的职责角度分析：{用户原始任务}
```

### 7.5 Worker Prompt

每个 Worker 的 `task.objective` 原样作为本轮 User Message。Worker 走完整单 Agent 链路，因此还会使用：

- Worker 自己的基础 System Prompt；
- Worker 允许的 Skill；
- Worker 允许的 Tool；
- Worker 的 `memory_scope`；
- 独立的子 Session 和子 Run。

### 7.6 多 Agent 汇总 Prompt

System：

```text
你是 Supervisor。基于 Worker 结果回答原始任务，保留证据并标记失败。
```

User：

```text
原始任务：{objective}
Worker 结果：{JSON 数组}
```

每个 Worker 结果包含 agent、status、summary、evidence、error、child_run_id。汇总调用不暴露 Tool。

### 7.7 Tool Prompt

Tool 没有额外自然语言 Prompt。Tool 的名称、描述和 `input_schema` 被转换为 Provider 的 function/tool schema。OpenAI-compatible Provider 还设置：

```json
{"tool_choice": "auto"}
```

## 8. Skill 加载流程

### 8.1 目录约定

Skill 只扫描根目录的直接子目录：

```text
workspace/skills/
└── project-summary/
    └── SKILL.md
```

不会递归扫描多层 Skill 入口。`references/` 或 `scripts/` 可以作为 Skill 自己的资源存在，但当前 Agent 不会自动读取或执行它们。

### 8.2 Front Matter

```markdown
---
name: project-summary
description: 分析代码仓库并生成结构化项目总结
version: 0.1.0
required_tools:
  - list_files
  - read_file
keywords:
  - 项目总结
  - 代码结构
---

# 工作流程

这里是注入模型的 Skill 正文。
```

校验规则：

- 文件名必须是 `SKILL.md`；
- 必须以 `---` Front Matter 开始和结束；
- Front Matter 最多 100 行；
- 文件最大 128 KiB；
- UTF-8 编码；
- `name` 为 1～64 位小写字母、数字、`-`、`_`；
- 目录名必须等于 `name`；
- `description` 非空；
- `version` 必须为 `x.y.z`；
- `required_tools`、`keywords` 必须为字符串列表；
- 解析后的真实路径不能越过配置的 Skill 根目录；
- 正文不能为空。

### 8.3 两阶段加载

Skill 采用 Metadata-first 的延迟加载：

```mermaid
flowchart LR
    A["读取 skill_directories"] --> B["扫描直接子目录"]
    B --> C["只读取 Front Matter"]
    C --> D["SkillDescriptor Registry"]
    D --> E["基于 Query 匹配"]
    E --> F["检查 Agent 白名单"]
    F --> G["检查 required_tools"]
    G --> H["只加载命中的完整正文"]
    H --> I["注入 System Prompt"]
```

发现阶段只读取 Front Matter，不读取正文。只有命中后，`registry.load(name)` 才重新读取完整文件，并检查元数据是否在发现后发生变化，同时计算 SHA-256 `content_hash`。

配置多个根目录时按配置顺序扫描。Skill 重名时保留先发现的高优先级版本，并记录校验问题。

### 8.4 选择算法

对 Query 和 Skill 可搜索文本分别分词。可搜索文本由：

```text
name + description + keywords
```

组成。英文/数字使用正则词项；中文同时加入完整中文串和连续二元组。

得分：

```text
overlap = Query 词项与 Skill 词项交集 / Query 词项数
keyword_hits = 有多少 keywords 直接出现在 Query 中
name_hit = Skill 名称是否直接出现在 Query 中

score = 0.6 * overlap
      + 0.3 * min(1, keyword_hits / 2)
      + 0.1 * name_hit
```

低于 `0.12` 的 Skill 跳过，最后按得分降序取 `max_selected_skills`。

在打分前还会检查：

1. Skill 是否在 Agent 的 `skills` 白名单；
2. `required_tools` 是否全部属于当前 Policy 可见工具。

因此，一个被 Agent 禁止的 Tool 也会导致依赖它的 Skill 被跳过。

### 8.5 Skill 事件

```text
skill.discovery.started
skill.discovery.completed
skill.validation.failed
skill.selection.started
skill.selection.completed
skill.skipped
skill.loaded
skill.injected
```

这些事件可以回答“扫描了什么、为什么没选中、加载了哪个版本和 Hash”。

## 9. Memory 与 RAG 的边界

Memory 面向“用户是谁、偏好什么”，成功回答后从用户输入提取候选，
经人工审批后进入 `memories`，检索时考虑重要性和时间衰减。

RAG 面向“项目文档说了什么”，只能通过 Knowledge API 显式索引。
`KnowledgeIndexer` 负责分块和 embedding，`KnowledgeRetriever` 负责关键词+向量混合召回、
重排和字符预算打包，最后由 `knowledge_search` Tool 返回 `Citation`。

```text
POST /v1/knowledge/documents
  -> KnowledgeIndexer -> TextSplitter -> FeatureHashEmbedder
  -> KnowledgeRepository -> knowledge_documents + knowledge_chunks

Agent -> knowledge_search -> KnowledgeRetriever
  -> hybrid score -> rerank -> context pack -> [K1] Citation
```

RAG 不 import `memory` 或 `storage.memories`，也不读写任何 Memory 表。

### 9.1 Memory 生命周期

Memory 分为三类：

| 类型 | 存储 | 触发 |
|---|---|---|
| 原始消息 | `messages` | 每轮 User/Assistant/Tool 消息 |
| Session Summary | `session_summaries` | 历史被上下文窗口裁剪 |
| 长期记忆 | `memory_candidates` → `memories` | 成功回答后提取，人工批准后正式保存 |

### 9.1 记忆保存触发机制

候选提取只在以下条件同时满足时发生：

1. `TurnExecutor.execute()` 成功得到最终回答；
2. Run 没有超时、失败或取消；
3. 当前 Agent 的长期记忆开关有效；
4. 用户原文命中明确规则；
5. 原文不包含敏感标记；
6. 归一化内容未与已有候选重复。

`memory_scope` 有三种实际语义：

- `shared`：提取 shared 候选，只检索跨 Session 共享记忆；
- `session`：提取带来源 Session 的候选，只检索同一 Session 的 session 记忆；
- `none`：不检索，也不提取候选。

Session 候选的去重键包含 `session_id`，因此不同 Session 可以分别保存内容相同的
会话记忆；shared 候选仍在全局范围去重。

提取源仅为本轮 User Message，不读取 Assistant 回答，也不使用 LLM 推断。

### 9.2 当前提取规则

| 用户表达 | 候选类型 | 保存内容 | importance |
|---|---|---|---:|
| `我叫 X` / `我的名字是 X` | identity | `用户姓名是 X` | 0.90 |
| `我喜欢/偏好/习惯...` | preference | `用户偏好 ...` | 0.80 |
| `我通常使用/用...` | preference | `用户通常使用 ...` | 0.72 |

只提取明确自述，不猜测隐含事实。

提取层通过 `MemoryExtractor` 协议注入 `TurnExecutor`，默认实现仍是
`RuleBasedMemoryExtractor`，后续可以替换成返回同一 `MemoryExtractionReport`
结构的 LLM 提取器。候选还会统一检查允许类型、非空、最大 500 字符和数据库重复
项；跳过原因写入 `memory.candidate.skipped`。

若原文包含以下任一标记，本轮完全不生成候选：

```text
密码、密钥、api key、apikey、access token、身份证、银行卡
```

### 9.3 候选审批状态

```mermaid
stateDiagram-v2
    [*] --> pending: 成功 Run 后规则提取
    pending --> approved: memory approve
    pending --> rejected: memory reject
    approved --> forgotten: memory forget（软删除）
```

候选默认只是 `pending`，不会参与模型上下文。批准时才会：

1. 写入 `memories`；
2. 保留来源 session/run/message；
3. 生成本地特征哈希向量；
4. 将候选状态改为 `approved`。

常用命令：

```bash
x-claw memory pending
x-claw memory approve <candidate-id>
x-claw memory reject <candidate-id>
x-claw memory list
x-claw memory forget <memory-id>
x-claw memory search "Python" --scope session --session <session-id>
```

`forget` 设置 `deleted_at`，不物理删除记录；之后不会再被搜索。

### 9.4 混合检索

正式记忆在每次 Query 调用模型前检索。默认：

```text
keyword_weight = 0.35
vector_weight = 0.35
importance_weight = 0.20
recency_weight = 0.10
recency_half_life_days = 30
min_relevance = 0.15
min_score = 0.20
limit = 5
```

关键词分数：

```text
recall = 交集词项数 / Query 词项数
jaccard = 交集词项数 / 并集词项数
keyword_score = 0.7 * recall + 0.3 * jaccard
```

向量不是外部 Embedding 模型，而是零依赖的 `feature-hash-v1`：

1. 提取英文/数字词项、中文串和中文二元组；
2. 加入去空格文本的连续三字符特征；
3. 用 BLAKE2b 把每个特征映射到 256 维；
4. 使用 Hash 位决定 `+1/-1`；
5. 做 L2 归一化；
6. 用余弦相似度比较。

老数据没有向量或维度不匹配时，会在第一次搜索时懒生成并回写。

时间分数：

```text
recency = exp(-ln(2) * age_days / half_life_days)
```

时间基准优先使用 `last_used_at`，否则使用 `created_at`。

最终得分：

```text
score = (
    Wk * keyword
  + Wv * vector
  + Wi * importance
  + Wr * recency
) / (Wk + Wv + Wi + Wr)
```

有两个过滤门槛：

1. `max(keyword, vector) >= min_relevance`；
2. 最终 `score >= min_score`。

第一道门槛保证“很重要、很新但和 Query 无关”的记忆不会被注入。

### 9.5 检索后的副作用

每条被召回的记忆会：

- 写入 `memory_usage`，记录 query、score、run_id；
- 更新 `memories.last_used_at`；
- 记录四项子分数；
- 以带来源的文本注入 System Prompt。

这意味着检索不是纯读操作；使用会刷新该记忆的时间信号。

## 10. Tool 系统

### 10.1 当前内置 Tool

| Tool | 默认策略 | 功能 |
|---|---|---|
| calculator | allow | 基本安全算术 |
| list_files | allow | 列出沙箱内文件 |
| read_file | allow | 读取 UTF-8 文本 |
| file_info | allow | 文件/目录元数据 |
| search_text | allow | 文本字面搜索 |
| web_search | allow | 使用 Tavily 搜索实时互联网信息 |
| web_fetch | allow | 使用 Tavily Extract 读取公网网页正文 |
| write_file | ask | 写入 UTF-8 文本 |
| shell | deny | 仅有策略占位，当前未注册实现 |

### 10.2 策略合并

```text
全局 tool_policy
  → Agent 自己的 tool_policy 覆盖
  → Agent tools 白名单之外的工具强制 deny
```

`deny` 工具不会暴露 Schema 给模型。`ask` 工具会暴露，但执行前必须审批。

### 10.3 执行顺序

```text
Registry 查找 Tool
  → Policy 检查
  → 参数 Schema 校验
  → ask 时等待审批
  → asyncio 超时控制
  → Tool.execute()
  → 大结果截断和 Artifact 保存
  → Tool Message 回填
```

参数校验发生在审批之前，避免让用户审批一组本来就无效的参数。

### 10.4 文件安全

文件 Tool 把相对路径解析到 `tool_workspace` 内，并校验真实路径，防止：

- `../` 目录穿越；
- 绝对路径绕过；
- 符号链接跳出沙箱；
- 读取超过 `max_file_read_bytes`；
- 搜索结果超过 `max_search_results`。

### 10.5 联网 Tool

`build_tool_registry(config)` 在 `[web].enabled = true` 时注册两个联网 Tool。
二者共享进程级 `TavilyClient` 配置，但每次调用仍经过 ToolPolicy、参数校验、执行超时、
Run Tool 次数预算和审计事件。

```text
web_search(query)
  → Tavily /search
  → title / url / snippet / score / published_date

web_fetch(url)
  → 公网 URL 安全校验
  → Tavily /extract
  → Markdown content / truncated / failed_results
```

Tavily Key 只从 `web.api_key_env` 指向的环境变量读取，默认是
`TAVILY_API_KEY`。Authorization Header 不会进入 Tool 结果、System Log 或模型日志。
`web_fetch` 在请求前拒绝非 HTTP(S)、含账号密码、localhost、`.local`、云元数据主机和
非公网 IP。返回正文受 `web.fetch_max_chars` 限制，外层 ToolExecutor 仍会应用全局
`max_tool_result_chars` 限制。

`web-research` Skill 依赖这两个 Tool，负责触发条件、官方来源优先、关键事实交叉验证、
网页提示注入防护和引用格式。Tool 提供联网能力，Skill 提供使用方法，二者都不会提升
Agent 原有权限。

### 10.6 大结果

工具结果序列化后如果超过 `max_tool_result_chars`：

1. 完整 JSON 写入 `workspace/artifacts/<run>/<call>.json`；
2. 模型只收到截断内容、原长度和 Artifact 路径；
3. 记录 `tool.result.truncated`。

### 10.7 审批

CLI 交互模式会在终端显示工具名和参数，用户输入 `y/yes` 才允许。

Web 会创建 `tool_approvals` 记录并等待：

```text
pending → approved / rejected / expired / cancelled
```

审批是一次性的，并绑定 request、session、run、tool_call_id、tool_name 和 arguments。

## 11. Provider 层

### 11.1 工厂

`create_provider()` 根据名称创建：

- `qwen` → `QwenProvider`；
- `openai` / `openai-compatible` / `remote` → `OpenAICompatibleProvider`；
- `ollama` → `OllamaProvider`。

生产 Provider 外层默认包一层 `RetryingProvider`。

### 11.2 Qwen

Qwen 复用 OpenAI-compatible `/chat/completions`。额外设置：

```json
{"enable_thinking": false}
```

如果 `think = true`，还会把 temperature 强制设为 1。

### 11.3 OpenAI-compatible

负责：

- Bearer API Key；
- Message 序列化；
- Function Tool Schema；
- 普通 JSON 响应；
- SSE 流式文本；
- 流式 ToolCall 参数拼接；
- Usage 和 finish_reason 转换。

### 11.4 Ollama

调用 `/api/chat`，使用 NDJSON 流。Token 来自：

- `prompt_eval_count`；
- `eval_count`。

### 11.5 重试

只对统一的、标记为 `retryable` 的 `ProviderError` 重试，使用指数退避：

```text
delay = min(retry_max, retry_base * 2^(attempt-1))
```

流式请求一旦已经向用户输出任何文本，就不再重试，避免重复文本。

### 11.6 Web 并发限制

Web 为每个 Provider 名称维护一个 Semaphore，默认最大并发 4。等待时间会写入 `queue_wait_ms`。

## 12. 多 Agent 运行机制

```mermaid
flowchart TD
    A["用户目标"] --> B["Supervisor 规划模型调用"]
    B --> C["解析并校验 tasks JSON"]
    C --> D["创建 agent_tasks"]
    D --> E1["researcher 子 Session/Run"]
    D --> E2["reviewer 子 Session/Run"]
    E1 --> F["Supervisor 汇总模型调用"]
    E2 --> F
    F --> G["根 Session 保存最终回答"]
```

CLI：

```bash
x-claw multi-run "分析这个项目的架构和安全风险"

x-claw multi-run "分析项目" \
  --worker researcher \
  --worker reviewer
```

未显式指定 Worker 时，使用除 default Agent 和 Supervisor 外的 Agent。

每个 Worker：

- 有独立的 `session_id:task:<task-id>`；
- 有独立 child Run；
- `parent_run_id`、`root_run_id` 指向根 Run；
- 使用自己的 Provider、System Prompt、Tool、Skill、max_steps；
- 默认并行执行，受 `max_worker_concurrency` 限制；
- 受 `worker_timeout_seconds` 限制。
- 同时检查 Worker 子配额和根任务聚合预算。

任一 Worker 失败不会阻止其他 Worker。失败信息也会进入最终汇总。

规划模型失败或返回非法 JSON 时使用规则回退。汇总模型失败、返回空文本或预算
不足时使用本地回退汇总。

根级 `BudgetTracker` 覆盖规划、所有并发 Worker 和汇总。规划完成后会为汇总预留
一次模型请求和最多 2000 Token（或剩余 Token 的 20%），其余模型请求、Token、
工具次数和启用时的费用额度尽量平均分给 Worker。Worker 每次调用模型或
工具时先检查自己的配额，再同步扣减根预算；因此并发不会绕过总上限。

根 Run 的持久化 `phase` 为 `planning`、`delegating`、`worker_running`、
`synthesizing`，最终
随状态变为 `completed`、`failed`、`cancelled` 或 `budget_exceeded`。关键事件：

```text
agent.phase.changed
multi_agent.budget.prepared
multi_agent.budget.allocated
multi_agent.budget.usage
multi_agent.budget.exceeded
```

## 13. 配置说明

### 13.1 AgentSpec

| 字段 | 含义 |
|---|---|
| name | 唯一名称 |
| description | Supervisor 规划时可见的职责 |
| provider | 默认 Provider |
| model | 可选模型覆盖 |
| system_prompt | 基础 System Prompt |
| tools | Tool 白名单 |
| skills | Skill 白名单 |
| max_steps | Agent Loop 最大步数 |
| memory_scope | shared / session / none |
| tool_policy | Agent 级策略覆盖 |

内置 Agent 没有写死 Provider，会继承全局 `default_provider`；只有用户在
`[agents.<name>]` 中显式声明 `provider` 时才覆盖它。这个规则同时作用于 CLI、
Web 单 Agent 和 Supervisor / Worker 多 Agent 流程。

### 13.2 重要全局配置

每个 `[providers.<name>]` 使用 `model` 表示默认模型，使用 `models` 表示运行时
允许选择的模型目录。请求中的 `provider` / `model` 只影响当前 Run，不修改
Session，因此切换后仍会读取同一个 Session 的历史消息、摘要和记忆。旧配置如果
只有 `model`，加载时会自动把它视为唯一可选模型。

| 配置 | 默认值 | 用途 |
|---|---:|---|
| max_context_messages | 40 | 上下文最大历史消息 |
| max_context_tokens | 12000 | 本地估算 Token 上限 |
| summary_max_chars | 4000 | 摘要长度 |
| memory_search_limit | 5 | 记忆注入条数 |
| max_selected_skills | 3 | Skill 注入数量 |
| tool_timeout_seconds | 30 | 单 Tool 超时 |
| run_timeout_seconds | 300 | 单 Run 硬超时 |
| max_model_requests_per_run | 10 | 模型请求预算 |
| max_tool_calls_per_run | 20 | Tool 调用预算 |
| max_total_tokens_per_run | 100000 | Token 预算 |
| max_estimated_cost_usd | 0 | 0 表示不启用费用上限 |
| max_worker_tasks | 3 | Supervisor 最大任务数 |
| max_worker_concurrency | 3 | Worker 并发 |
| provider_max_concurrency | 4 | Web Provider 并发 |
| stream_queue_maxsize | 64 | SSE 内存队列容量 |
| approval_timeout_seconds | 300 | Web 审批等待时间 |
| web.enabled | true | 是否注册联网 Tool |
| web.search_depth | advanced | Tavily 搜索深度 |
| web.max_results | 5 | 单次搜索结果上限 |
| web.fetch_max_chars | 20000 | 单页返回给模型的正文上限 |

相对路径以实际存在的 `config.toml` 所在目录为基准；没有配置文件时以当前工作目录为基准。

## 14. 数据库存储

SQLite 使用 WAL 模式并开启外键。

| 表 | 作用 |
|---|---|
| sessions | 会话和标题 |
| runs | 一次执行及父子关系、Agent、request_id |
| messages | User/Assistant/Tool 消息 |
| run_events | 每个阶段的结构化事件 |
| tool_approvals | Web 工具审批 |
| agent_tasks | 多 Agent 子任务 |
| session_summaries | 滚动摘要和覆盖位置 |
| memory_candidates | 待审批/已审批/已拒绝候选 |
| memories | 正式长期记忆、向量、使用时间、软删除 |
| memory_usage | 每次召回记录 |

数据库初始化使用 `CREATE TABLE IF NOT EXISTS`，并通过 `_ensure_column()` 为旧数据库补充后加字段。这是轻量迁移方案，不是完整版本化 Migration 系统。

## 15. 日志、事件和指标

### 15.1 SQLite Trace 与两类文件日志

`RunRecorder.emit()` 继续把完整事件写入 SQLite `run_events`，用于 Web Run Trace、
指标统计和流式断线恢复。文件日志按职责拆成：

1. `workspace/logs/system/system_YYYY-MM-DD.jsonl`：交互和系统生命周期；
2. `workspace/logs/model_calls/model_calls_YYYY-MM-DD.jsonl`：每次真实 LLM 调用。

系统日志示例：

```json
{
  "timestamp": "ISO-8601",
  "category": "system",
  "event": "response.formatting.started",
  "source": "web",
  "session_id": "...",
  "run_id": "...",
  "request_id": "...",
  "provider": "qwen",
  "model": "qwen3.6-plus",
  "step": 1,
  "code_file": "src/x_claw/api.py",
  "code_function": "chat",
  "code_line": 560,
  "payload": {}
}
```

模型日志示例：

```json
{
  "timestamp": "ISO-8601",
  "category": "model_call",
  "event": "model.call",
  "status": "completed",
  "stage": "agent_loop",
  "session_id": "...",
  "run_id": "...",
  "request_id": "...",
  "provider": "qwen",
  "model": "qwen3.6-plus",
  "code_file": "src/x_claw/core/react.py",
  "code_function": "_record_model_call",
  "code_line": 520,
  "messages": [
    {"role": "system", "content": "..."},
    {"role": "user", "content": "..."}
  ],
  "message_count": 2,
  "tool_schemas": [],
  "output": {"role": "assistant", "content": "..."},
  "input_tokens": 100,
  "output_tokens": 30,
  "total_tokens": 130,
  "estimated_input_tokens": 105,
  "duration_ms": 820,
  "time_to_first_token_ms": 240
}
```

所有时间使用 `Asia/Shanghai`，例如 `2026-08-20T14:30:00.123+08:00`；日志文件名日期同样按北京时间生成。`code_file` 使用项目相对路径，配合函数名和行数可定位事件来源。行数会随代码调整而变化，文档中的数字仅为格式示例。

`messages` 是这一轮传给 Provider 的唯一权威消息列表。旧版日志同时保存
`input`、`context` 和 `messages`，其中前两者拼接后等于第三者，容易被误认为发送了
三遍；新版已移除这两个冗余字段。Provider 的请求体只序列化一次 `messages`。

Agent Loop 调用 Tool 后会再次请求模型，并携带 system、历史消息、ToolCall 和
Tool Result。模型 HTTP 接口是无状态的，因此跨 Step 重复携带历史属于必要上下文，
并不代表同一次请求内重复发送。

消息通过 `record_message()` 写入 `messages`。

### 15.2 脱敏

Key 或正文包含以下敏感标记时，值改为 `***REDACTED***`：

```text
api_key、authorization、Bearer、access token、password、secret、sk-...
```

模型日志单个字符串超过 20000 字符会截断。系统日志不会保存完整模型正文或流式
delta，只保存字符数、Token、耗时、状态等系统排障信息。

### 15.3 关键事件顺序

一次无工具普通回答通常为：

```text
run.started
model.selected
skill.discovery.*
skill.selection.*
context.history.loaded
memory.search.started
memory.search.completed
context.prepared
model.requested
budget.prepared / budget.usage
model.stream.*
model.responded
query.completed
memory.extraction.*
run.completed
```

有工具时会增加：

```text
tool.started
tool.policy.checked
tool.arguments.validated
tool.approval.requested / granted / denied
tool.execution.started
tool.execution.completed / failed
tool.result.truncated
tool.completed / failed
```

### 15.4 查看

Run、Session、Memory、审批和配置均通过 Web 工作台查看；命令行只用于 `./start.sh`
启动服务，不再提供额外的管理命令。

Run 指标从事件聚合，包括模型请求/失败/尝试次数、Tool 调用、Worker 成败、Token、费用、首字耗时和流式时长。

## 16. Web API、流式和断线恢复

主要接口：

| 方法 | 路径 | 用途 |
|---|---|---|
| GET | `/` | Web 页面 |
| GET | `/health` | 健康状态 |
| GET | `/v1/agents` | Agent 列表 |
| GET | `/v1/tools` | Tool 和策略 |
| GET | `/v1/memories` | 正式记忆与候选 |
| GET | `/v1/memories/search?q=` | 记忆检索解释 |
| POST | `/v1/memories/candidates/{id}/approve` | 批准候选记忆 |
| POST | `/v1/memories/candidates/{id}/reject` | 拒绝候选记忆 |
| DELETE | `/v1/memories/{id}` | 软删除正式记忆 |
| GET | `/v1/approvals` | 审批列表 |
| POST | `/v1/approvals/{id}/approve` | 批准 Tool |
| POST | `/v1/approvals/{id}/reject` | 拒绝 Tool |
| GET/POST | `/v1/sessions` | 会话列表/创建 |
| GET | `/v1/sessions/{id}` | 会话消息 |
| GET | `/v1/runs` | Run 列表 |
| GET | `/v1/runs/{id}` | Run、子 Run、Task、指标、事件 |
| POST | `/v1/chat` | 非流式单 Agent |
| POST | `/v1/chat/stream` | SSE 单 Agent |
| POST | `/v1/multi-run` | 非流式多 Agent |
| POST | `/v1/multi-run/stream` | SSE 多 Agent |
| GET | `/v1/requests/{id}/events` | 游标恢复持久化事件 |
| DELETE | `/v1/requests/{id}` | 主动取消 |

SSE 消息类型包括：

```text
request、session、run_event、chunk、done、cancelled、error
```

文本 Chunk 进入有界 Queue，Queue 满时 Provider 流会等待，形成背压。临时 UI 状态事件在 Queue 满时允许丢弃，但所有事件仍已持久化到 SQLite。

浏览器断开 SSE 时只会 detach 页面，不取消后台 Run。页面可用：

```text
GET /v1/requests/{request_id}/events?after_id={cursor}
```

读取断线后的持久化事件。`model.stream.delta` 也已落库，因此页面可以重建遗漏文本。只有显式 DELETE 才会取消后台任务。

## 17. 如何扩展

### 17.1 新增 Provider

1. 实现 `name`、`model`；
2. 实现 `generate(messages, tools)`；
3. 可选实现 `stream(messages, tools)`；
4. 转换为统一 `ModelResponse`；
5. 把厂商错误转换为 `ProviderError`；
6. 在 `config.py` 增加配置；
7. 在 `factory.py` 注册；
8. 添加普通、ToolCall、流式、错误和重试测试。

不要让厂商字段泄漏到 ReAct 和业务编排层。

### 17.2 新增 Tool

1. 定义唯一 `name`；
2. 编写面向模型的 `description`；
3. 提供 `input_schema`；
4. 实现异步 `execute(arguments, context)`；
5. 在 `_build_tool_registry()` 注册；
6. 在全局 Policy 和目标 Agent 白名单配置权限；
7. 为路径、参数、超时和副作用添加测试。

高副作用 Tool 默认应使用 `ask` 或 `deny`。

### 17.3 新增 Skill

1. 创建 `workspace/skills/<name>/SKILL.md`；
2. 填写 Front Matter；
3. 写清步骤、边界、输出格式和失败处理；
4. 声明全部 `required_tools`；
5. 把名称加入目标 Agent 的 `skills`；
6. 运行：

```bash
x-claw skill validate
x-claw skill match "测试 Query"
x-claw skill show <name>
```

### 17.4 新增 Agent

在 `config.toml` 增加：

```toml
[agents.coder]
description = "实现和修改代码"
provider = "qwen"
system_prompt = "你是代码实现 Agent。先阅读现有代码，再做最小、可验证的修改。"
tools = ["list_files", "read_file", "file_info", "search_text", "write_file"]
skills = ["project-summary"]
max_steps = 12
memory_scope = "none"
```

`description` 影响 Supervisor 分工，`system_prompt` 影响 Worker 执行，二者用途不同。

### 17.5 替换 Embedding

当前 `_embedding()` 和 `_cosine()` 在 `storage/memories.py` 内。替换为真实 Embedding Provider 时建议：

1. 抽出 `EmbeddingProvider` 协议；
2. 把 model 和 dimensions 写入配置；
3. 保留 `embedding_model` 版本；
4. 在模型切换时批量或懒重建；
5. 保留关键词、重要性、时间四路可解释分数；
6. 不要在搜索循环中逐条发网络请求。

## 18. 测试和调试

运行：

```bash
.venv/bin/python -m unittest discover -s tests -v
```

测试覆盖：

- Agent Loop 和 Tool 回填；
- 多轮历史与完整轮次裁剪；
- Provider 序列化、流式、重试；
- Tool Policy、审批和文件沙箱；
- Skill 发现、校验、选择、延迟加载；
- Memory 候选、审批、敏感过滤和混合检索；
- Session、Run、Event 和日志持久化；
- 单/多 Agent Web API、SSE、取消和恢复；
- 预算和多 Agent 调度。

Live Provider 测试依赖真实环境变量，未配置时会跳过。

排查一次异常 Query 的建议顺序：

1. 从 Web 对话响应或浏览器开发工具拿到 `session_id` 和 `run_id`；
2. 在 Web 的 Run 记录中查看阶段和首次失败；
3. 看 `model.responded` 是否有 ToolCall；
4. 看 `tool.policy.checked` 和审批事件；
5. 看 `memory.search.completed` 的四项分数；
6. 看 `skill.selection.completed` 和 `skill.skipped`；
7. 看 `budget.exceeded`；
8. 必要时查当天 JSONL；
9. 多 Agent 再查 root Run 的 children 和 tasks。

## 19. 当前明确边界

以下不是隐藏功能，而是当前版本的边界：

- 长期记忆提取是规则式，不是 LLM 结构化提取；
- 特征哈希向量适合零依赖 Demo，不等价于语义 Embedding 模型；
- Skill 选择是规则打分，不是 Embedding 或模型路由；
- Skill 的 references/scripts 不会自动加载或执行；
- ToolCall 当前逐个执行，不在单个 Agent Step 内并行；
- SQLite 迁移是加列式兼容，不是版本化 Migration；
- 当前没有认证，Web 服务应默认只监听 `127.0.0.1`；
- Shell Tool 未实现并默认 deny；
- 联网查询当前只实现 Tavily，不包含浏览器自动化或需要登录的网页操作；
- README 中部分“建议架构”是早期蓝图，不代表当前代码存在对应文件。

这些边界也正好构成后续迭代路线：真实 Embedding、LLM Memory Extractor、版本化 Migration、鉴权和更成熟的 Skill 资源系统。

## 20. 一句话讲清项目

面试时可以这样概括：

> x_claw 是我从零实现的本地优先 ReAct Agent：用统一协议接入 Qwen、OpenAI-compatible 和 Ollama，以显式调用链实现带预算的模型与 Tool 循环、人工审批、多轮上下文和可解释的混合长期记忆、按需 Skill 注入，以及带父子 Run、流式事件、断线恢复和完整审计日志的 Supervisor/Worker 多 Agent 调度。
