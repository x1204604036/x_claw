# x_claw 代码与架构指南

本文以当前代码为准，说明模块边界、初始化方式和请求执行顺序。阅读目标是能够从一个 HTTP 请求追踪到模型调用、Tool 执行、持久化和网页响应。

## 1. 设计边界

`x_claw` 把系统分成三层：

```text
接口层 webapp
    ↓
应用层 application
    ↓
领域与基础设施 agents/core/providers/tools/skills/memory/retrieval/storage
```

- `webapp` 只处理 HTTP、Schema、状态码和 SSE；
- `application` 表达完整业务用例，负责串联 Agent、模型、上下文和 Turn；
- 领域模块实现各自能力，并通过各自的 `runtime.py` 暴露进程级实例；
- `runtime` 只负责应用启动和实例生命周期，不参与单次请求的业务表达。

代码不使用一个万能容器层层转发。路由或服务需要某个领域对象时，直接从对应模块的 `get_runtime()` 获取一次，再把明确的实例赋给局部变量。

## 2. 目录职责

```text
src/x_claw/
├── api.py                     # 命令行启动入口
├── config.py                  # TOML 配置模型、校验和 Agent 配置解析
├── runtime/
│   ├── lifecycle.py           # configure、initialize、领域实例缓存
│   └── config.py              # 加载全局配置并初始化日志
├── webapp/
│   ├── app.py                 # 创建 FastAPI、注册中间件和路由
│   ├── middleware.py          # request_id 与 HTTP 请求日志
│   ├── schemas.py             # HTTP 请求数据模型
│   ├── routers/               # chat、catalog、records、knowledge
│   ├── services/              # Web 兼容导出与局部辅助服务
│   └── utils/                 # SSE、审批和 Trace 投影
├── application/
│   ├── runtime.py             # 应用服务实例图
│   ├── conversation.py        # 单/多 Agent 用例入口
│   ├── routing.py             # 意图、规则、显式选择和回退策略
│   ├── turn.py                # TurnExecutor 公开导出
│   ├── turn_pipeline.py       # 单 Agent Turn 主流程
│   ├── turn_models.py         # TurnRequest、TurnState、TurnResult、Hook
│   ├── context.py             # Memory、摘要和 Skill 上下文
│   ├── multi_agent.py         # Supervisor/Worker 执行流程
│   ├── inbox.py               # followup、steer、cancel 消息
│   └── request_tasks.py       # 请求 Task 和 Session 串行控制
├── agents/
│   ├── spec.py                # AgentSpec
│   ├── registry.py            # AgentRegistry
│   ├── runtime.py             # 全局 Agent 注册表
│   ├── supervisor.py          # Supervisor 任务计划解析
│   └── tasks.py               # Worker Task 数据对象
├── core/
│   ├── react.py               # AgentLoop/ReAct 循环
│   ├── agent_state.py         # 循环内消息、模型和预算状态
│   ├── model_invoker.py       # 一次模型调用及流事件
│   ├── tool_dispatcher.py     # Tool Call 执行与事件
│   ├── context.py             # 上下文压缩
│   ├── budget.py              # 时间、请求、Tool、Token 和成本预算
│   └── events.py              # 运行事件模型
├── providers/                 # Provider 实现、选择、缓存、重试、并发和降级
├── tools/                     # Tool 注册、权限、参数校验、执行和内置 Tool
├── skills/                    # SKILL.md 发现、解析、注册和筛选
├── memory/                    # 长期 Memory 提取与领域运行时
├── retrieval/                 # 知识库切片、索引、存储和检索
├── storage/                   # SQLite 与各类 Store
├── observability/             # 系统日志、模型日志和 RunRecorder
├── prompts/                   # 内置 Agent Prompt 与动态 Prompt 组装
└── web/index.html             # 单页 Web 界面
```

## 3. 启动与全局实例

### 3.1 启动入口

`./start.sh` 最终执行：

```bash
.venv/bin/python -m x_claw --host 127.0.0.1 --port 8000
```

调用顺序为：

```text
__main__.py
  -> api.run()
  -> webapp.app.create_app(config_path)
  -> runtime.configure(config_path, provider_factory)
  -> runtime.initialize()
  -> application.runtime.get_runtime()
```

`create_app()` 完成初始化后再注册中间件和四组路由。

### 3.2 领域运行时

`runtime/lifecycle.py` 内部保存：

- `RuntimeSettings`：启动时的配置路径和 Provider Factory；
- `_domains`：已构建的领域实例；
- `_lock`：保护初始化状态的 `RLock`。

每个领域的 `get_runtime()` 调用 `resolve_domain(name, builder)`。同一个进程中，每个领域只构建一次，后续导入后可直接获取已初始化实例。

领域依赖关系大致为：

```text
config
  ├── logging
  ├── storage
  │     ├── memory
  │     └── retrieval
  │            └── tools
  ├── agents
  └── providers
          └── application
```

`application.runtime._build()` 显式创建 `RoutingService`、`RequestTaskService`、`AgentInbox`、`TurnExecutor`、`MultiAgentExecutor` 和 `ConversationService`。测试可以调用 `reset()` 清空进程实例，再使用不同配置重新初始化。

### 3.3 配置来源

运行时配置只来自 `config.toml`，默认路径可由 `X_CLAW_CONFIG` 覆盖。`AppConfig.load()` 会校验 Provider、模型、Agent、权限和各类预算。

环境变量只用于少数启动覆盖或密钥：

- `X_CLAW_CONFIG`：配置文件路径；
- `X_CLAW_PROVIDER`：默认 Provider 覆盖；
- `X_CLAW_WORKSPACE`：运行数据目录覆盖；
- Provider 配置的 `api_key_env`：密钥变量名；
- `X_CLAW_HOST`、`X_CLAW_PORT`：`start.sh` 监听参数。

## 4. 单 Agent 请求链

以下以 `POST /v1/chat/stream` 为例。

### 4.1 中间件

`RequestLoggingMiddleware.dispatch()`：

1. 读取 `X-Request-ID`，没有则生成 UUID；
2. 写入 `request.state.request_id`；
3. 记录 `http.request.received`；
4. 执行后续路由；
5. 返回时设置响应头 `X-Request-ID`，并记录状态码和耗时。

### 4.2 路由和 Session

`webapp/routers/chat.py::_run_stream()`：

1. 直接获取 application、storage 和 config 领域实例；
2. 从请求体读取 `session_id`；
3. 未传时创建 Session，传入但不存在时返回 404；
4. 把请求体转换成 `ChatCommand`；
5. 先通过 SSE 返回 `request_id` 和 `session_id`；
6. 创建流事件通道和 Tool 审批处理器；
7. 使用 `request_tasks.session_turn(session_id)` 串行化同一 Session 的 Turn；
8. 从 `SessionStore` 读取历史消息；
9. 调用 `ConversationService.chat()`；
10. `relay_stream()` 把模型增量、思考摘要、Tool 事件和最终结果发回网页。

JSON 接口 `POST /v1/chat` 使用相同业务服务，只是在执行完成后一次性返回结果。

### 4.3 意图识别与 Agent 路由

`ConversationService.chat()` 创建 `RoutingRequest`，交给 `RoutingService.route()`：

1. 请求显式指定 `agent` 时，直接使用该 Agent；
2. 否则 `IntentService` 用规则识别 Query；
3. `RuleRouter` 当前把 review 路由到 `reviewer`，把 code_research 路由到 `researcher`，其他请求使用默认 Agent；
4. `RoutePolicy` 检查 Agent 是否存在；自动候选不存在时回退默认 Agent，显式指定不存在时直接报错。

路由结果包含意图、置信度、原因和策略，并写入 `intent.detected` 事件。

### 4.4 模型选择

Agent 确定后，`ConversationService` 选择 Provider 和模型：

```text
Provider：请求 provider > Agent provider
Model：请求 model > Agent model > Provider 默认 model
```

`ProviderManager` 校验模型是否存在于 `providers.<name>.models`，按 `(provider, model)` 缓存 Provider 实例，并为 Provider 包装重试和并发限制。

`fallback_chain()` 把同一 Provider 的其他已配置模型作为降级序列。模型发生可恢复错误或上下文溢出时，`AgentLoop` 可以切换到下一模型，并记录转换事件。

### 4.5 Turn 开始

`TurnExecutor.execute()` 直接委托 `TurnPipeline.execute()`。主流程是：

```text
begin
  -> resolve_capabilities
  -> build_context
  -> run_agent
  -> persist_memory
  -> complete
```

任何异常都会进入统一的 timeout、cancel 或 fail 分支，保证 Run 状态被结束。

`begin()` 创建 Run 和 `RunRecorder`，随后记录 Provider、模型、Agent 解析结果和路由决定。

### 4.6 能力和权限

`resolve_capabilities()` 为当前 Turn 实例化：

- `ToolPipeline`：当前 Tool 注册表、合并后的权限和 Tool 上下文；
- `ContextCompactor`：消息数、Token 和 Tool 结果限制；
- `AgentLoop`：Provider、Tool、最大步骤、降级列表、预算和 Hook。

Tool 权限先读取全局 `tool_policy`，再应用 Agent 的覆盖规则。没有出现在 Agent `tools` 中的 Tool 会被设为 `deny`。

### 4.7 上下文与 Prompt

`build_context()` 按实际顺序处理：

1. 消费等待中的 followup；
2. 根据 Query、Agent Skill 白名单和可用 Tool 选择 Skill；
3. 合并 Session 历史与 followup；
4. 按消息数和 Token 上限压缩上下文；
5. 对被裁剪的早期消息生成或更新 Session 摘要；
6. 按 Agent 的 `memory_scope` 检索已确认 Memory；
7. 组装最终系统 Prompt。

`prompts/context.py::assemble_system_prompt()` 的片段顺序固定为：

```text
Agent 基础 Prompt
  -> Session 摘要（存在时）
  -> 已确认长期 Memory（存在时）
  -> 本轮选中的 Skill（存在时）
```

当前 Query 不会拼入系统 Prompt，而是在 `AgentLoop` 中作为独立 user message 加入消息列表。

### 4.8 ReAct 循环

`core/react.py::AgentLoop.run()` 的每一步：

1. 处理实时 steer 消息；
2. 获取当前 Agent 有权使用的 Tool Schema；
3. 压缩当前消息并保存本次模型输入快照；
4. 发出 `reasoning.summary` 和 `model.requested`；
5. 通过 `ModelInvoker` 请求当前 Provider；
6. 把 assistant message 加入上下文；
7. 没有 Tool Call 时返回最终答案；
8. 有 Tool Call 时交给 `ToolCallDispatcher`；
9. 把 Tool 结果作为 tool message 加入上下文，进入下一步。

循环受 `max_steps`、总耗时、模型请求次数、Tool 次数、Token 和估算成本预算控制。

网页展示的是结构化的阶段摘要和 Tool 事件，不暴露模型未提供或系统未记录的私有推理文本。

### 4.9 完成与持久化

模型返回最终答案后：

1. 如果 Agent 启用了 Memory，系统从本轮对话提取 Memory 候选；
2. `RunRecorder` 保存最终事件和消息；
3. `RunStore` 把 Run 标为 `completed`；
4. `TurnResult` 返回答案、Session、Run 和日志路径；
5. SSE 发送完成事件和指标。

## 5. 多 Agent 请求链

多 Agent 使用 `/v1/multi-run` 或 `/v1/multi-run/stream`，HTTP、Session、审批和流式通道与单 Agent 共用。

`ConversationService.multi()` 把请求转换为 `MultiAgentRequest`，交给 `MultiAgentExecutor`：

1. 选择 Supervisor、Provider 和模型；
2. Supervisor 生成有限的子任务计划；
3. 校验 Worker 名称、任务数量和依赖；
4. 在并发和总预算约束下执行 Worker Task；
5. 每个 Worker 仍通过同一个 `TurnExecutor` 运行完整 Turn；
6. Supervisor 汇总 Worker 结果；
7. 保存父子 Run、Agent Task、事件和指标。

多 Agent 没有另一套 ReAct 实现，只是在应用层组织多个共享 Turn 流程。

## 6. 前端如何显示过程

`web/index.html` 使用 `fetch()` 读取 SSE。后端事件经过 `webapp/utils/trace.py` 投影后，前端主要展示：

- 请求、Session 和 Run 标识；
- Agent 和模型选择；
- 意图识别；
- 上下文准备与每步思考摘要；
- Tool 开始、完成、失败、取消和审批；
- Token、耗时、重试、预算和多 Agent 指标；
- 最终流式答案。

断线后，前端可通过 `/v1/requests/{request_id}/events` 按游标补取持久化事件。

## 7. Provider 与模型日志

### 7.1 Provider 适配

`providers/factory.py` 根据 Provider 名称创建实现。当前包含 Qwen、OpenAI-compatible、Ollama 和测试用 Fake Provider。

`ProviderManager` 负责选择和缓存；`RetryingProvider` 负责短暂错误重试；`ConcurrencyLimitedProvider` 使用 `asyncio.Semaphore` 限制并发。

### 7.2 为什么 model_calls 日志有重复历史

`ModelRequestSnapshot.capture()` 在每次真实模型调用前复制完整 `messages` 和 Tool Schema。`ModelCallLogger` 写入的正是这份快照，测试会逐条比较日志 `messages` 与 Fake Provider 实际收到的请求。

ReAct 是多次独立 HTTP 调用：

```text
第 1 次：system + 历史 + 当前 user
第 2 次：system + 历史 + 当前 user + assistant(tool_call) + tool(result)
第 3 次：继续携带前两步消息
```

所以不同日志行共享历史前缀是必需行为。同一个 `model_call_id` 只代表一次逻辑模型调用；Provider 内部重试不会产生一份伪造的新对话上下文，而由 `attempt_count` 和 `retry_count` 表达。

## 8. 存储

`storage/runtime.py` 启动时创建一个 `Database`，数据库路径为 `workspace/x_claw.db`，并实例化：

- `SessionStore`：Session 和消息；
- `RunStore`：Run、事件和指标；
- `MemoryStore`：长期 Memory 与候选；
- `SummaryStore`：Session 摘要；
- `AgentTaskStore`：多 Agent Task；
- `ApprovalStore`：Tool 审批。

知识库也复用该数据库。启动时会恢复上次异常中断后仍标记为运行中的 Run 和 Agent Task。

## 9. 日志与时间

`runtime/config.py` 加载配置后立即调用 `configure_logging(config.workspace / "logs")`。业务代码直接导入：

```python
from x_claw.observability import audit_logger, model_logger, system_logger
```

日志管理器、系统日志写入器和模型日志写入器均以 `RLock` 保护共享状态，供整个进程复用。

日志文件：

```text
workspace/logs/system/system_YYYY-MM-DD.jsonl
workspace/logs/model_calls/model_calls_YYYY-MM-DD.jsonl
```

所有时间通过 `storage/time.py` 生成，时区固定为 `Asia/Shanghai`。每条结构化日志包含 `code_file`、`code_function` 和 `code_line`。

系统日志保存便于检索的事件摘要；模型日志保存实际模型请求快照、输出、Token、耗时、首 Token 时间、重试和错误，并对密钥和超长文本做脱敏或截断。

## 10. HTTP 路由

主要接口按职责分组：

| 路由模块 | 主要接口 | 职责 |
| --- | --- | --- |
| `chat.py` | `/v1/chat*`、`/v1/multi-run*`、`/v1/requests/*/cancel` | 对话、流式执行和取消 |
| `catalog.py` | `/health`、`/v1/config`、`/v1/models`、`/v1/agents`、`/v1/tools`、`/v1/skills` | 能力和只读配置 |
| `records.py` | `/v1/sessions`、`/v1/runs`、`/v1/memories`、`/v1/approvals`、请求事件 | 运行记录与用户管理操作 |
| `knowledge.py` | `/v1/knowledge/documents`、`/v1/knowledge/search` | 知识库索引和检索 |

Pydantic 请求模型集中在 `webapp/schemas.py`。路由只把 HTTP 输入翻译成应用命令，不实现 ReAct 或上下文逻辑。

## 11. Prompt 位置

项目 Prompt 只有两个代码入口：

- `prompts/agents.py`：四个内置 Agent 的基础 System Prompt；
- `prompts/context.py`：Session 摘要、Memory 和 Skill 的 Prompt 片段及组装顺序。

Agent 也可以在 `config.toml` 的 `agents.<name>.system_prompt` 中覆盖基础 Prompt。Skill 的正文来自 `workspace/skills/<name>/SKILL.md`。

## 12. 推荐阅读顺序

第一次阅读建议按一个请求纵向追踪：

1. `webapp/app.py`
2. `webapp/middleware.py`
3. `webapp/routers/chat.py`
4. `application/conversation.py`
5. `application/routing.py`
6. `application/turn_pipeline.py`
7. `core/react.py`
8. `core/model_invoker.py`
9. `core/tool_dispatcher.py`
10. `observability/recorder.py`

理解主链后，再按需要阅读 Provider、Memory、Skill、Retrieval 或多 Agent 模块。

## 13. 修改代码后的验证

运行完整测试：

```bash
.venv/bin/python -m unittest discover -s tests -v
```

如果修改 HTTP 流程，至少同时验证：

- `/health`；
- 新 Session 的流式对话；
- 已有 Session 的多轮对话；
- Tool 调用及审批；
- 页面过程展示；
- `workspace/logs/` 中 request、run 和 model call 的关联。
