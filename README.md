# MiniClaw

一个用于学习和展示的本地优先 ReAct Agent 项目。通过一个 Web 工作台提供多模型对话、思考与工具轨迹、会话与长期记忆、Skill 加载，以及单 Agent / 多 Agent 协作。

## 一条命令启动

```bash
cd /Users/xionglinhu/code/x_claw
./start.sh
```

然后访问 `http://127.0.0.1:8000`。首次启动会自动准备本地 Python 环境、安装依赖并创建配置文件。API Key 可以写入项目根目录的 `.env`，格式参考 `.env.example`。

日常操作全部集中在网页：对话、模型切换、单/多 Agent、Session、Memory、Skill、Tool、Run 轨迹和运行配置。命令行只负责启动服务。

## 当前进度

目前已经完成可运行的核心链路：Qwen（默认）、OpenAI-compatible、Ollama 三种模型连接与真实流式输出，支持配置化模型目录和同一 Session 逐轮切换 Provider/模型，统一 Provider 错误与指数退避重试、带时间/Token/工具/费用预算的 Agent Loop、SQLite Session/Run 持久化、交互式多轮对话、上下文窗口裁剪、Session 摘要、需人工批准且支持 shared/session/none 作用域和关键词/向量/重要性/时间混合检索的长期 Memory、Web 记忆审批与检索解释、按需加载的 `SKILL.md` 系统、集中管理的 Prompt 模块、带权限策略和 Web 人工审批的 Tool Executor、安全文件工具、基于 Tavily 的实时 `web_search` / `web_fetch` Tool 与来源核验 Skill、具备根级聚合预算、Worker 公平配额、阶段状态和取消传播的 Supervisor / Worker 多 Agent 并行调度、FastAPI 服务与 Web 对话工作台、逐轮执行说明和 Tool 时间线、持久化流事件与断线游标恢复、有限队列背压、请求取消和 Provider 并发限制、首字耗时等 Run 指标、实时执行状态，以及相互隔离的系统生命周期日志和包含完整请求 messages、输出、Token、模型与关联 ID 的 LLM 调用日志。

网页使用和配置方法见 [当前实现与启动方式](docs/getting-started.md)。

如果要从代码层理解一次 Query 的完整调用链，包括项目目录职责、所有 Prompt、Skill
发现与延迟加载、Memory 保存触发与混合检索、Tool 审批、数据库、日志、多 Agent
调度以及 Web SSE 断线恢复，请阅读 [代码级项目手册](docs/codebase-guide.md)。

## 1. 为什么做这个项目

很多 Agent 项目只是把现成框架的接口串起来，难以体现对 Agent 系统的理解。MiniClaw 刻意不依赖 LangChain、LangGraph、CrewAI 等 Agent 框架，而是自行实现运行时中的关键抽象与执行流程。

项目完成后应当能够演示：

- 使用 OpenAI-compatible、Anthropic 或本地 Ollama 模型完成多轮对话；
- 模型通过 JSON Schema 选择并调用本地工具；
- 同一会话保留短期上下文，跨会话检索长期记忆；
- 通过 `SKILL.md` 动态加载面向特定任务的操作说明；
- 单 Agent 独立完成任务，或由 Supervisor 将子任务委派给多个 Agent；
- 在网页中查看完整执行轨迹、工具耗时、Token 用量和失败重试；
- 对高风险工具进行权限控制和人工确认。

OpenClaw 对本项目的主要启发是：Agent Runtime 负责循环与工具装配，Tool 是可执行动作，Skill 是教 Agent 如何完成某类任务的说明，Workspace 则承载 Agent 的身份、规则和记忆。可参考 [OpenClaw Agent Runtime](https://docs.openclaw.ai/agent) 与 [Tools / Skills 概览](https://docs.openclaw.ai/tools)。

## 2. 技术选型

- Python 3.12：类型提示、异步 I/O 和 AI 生态都比较成熟；
- `asyncio`：并行工具调用和多 Agent 并发；
- Pydantic：配置、消息、工具参数和事件模型校验；
- HTTPX：直接调用各模型厂商 API；
- FastAPI：暴露会话、Agent 和运行记录接口；
- Typer + Rich：构建易演示的 CLI；
- SQLite：MVP 的会话、消息、记忆和运行记录存储；
- SQLite + 本地特征哈希向量：默认零外部依赖的混合检索；
- Pytest：单元、集成和端到端测试；
- OpenTelemetry（后期）：Trace、Span 和指标导出。

第一版建议直接使用 HTTPX 编写 Provider Adapter，而不是依赖各厂商 SDK。核心层只识别统一的消息和工具调用协议，厂商的请求字段、流式事件和错误码全部留在 Provider 层。

## 3. 总体架构

```mermaid
flowchart TD
    Client["Web / HTTP API"] --> Middleware["Request Middleware"]
    Middleware --> Route["Chat Router"]
    Route --> SessionService["Session Service"]
    Route --> Conversation["Conversation Service"]
    Conversation --> Intent["Intent / Agent Selection"]
    Conversation --> Context["Memory / Context Builder"]
    Context --> SessionStore["Session Store"]
    Context --> Memory["Memory Manager"]
    Context --> Skills["Skill Registry"]
    Conversation --> Turn["Conversation Turn"]
    Turn --> React["ReAct Agent"]
    React --> LLM["LLM Provider"]
    LLM --> React
    React --> Policy["Permission Policy"]
    Policy --> Tools["Tool Registry / Executor"]
    Tools --> React
    React --> Events["Event Bus / Trace Store"]
    Conversation --> Supervisor["Multi-Agent Supervisor"]
    Supervisor --> Workers["Worker Agents"]
```

最重要的设计原则是调用链显式、基础服务直接可用：长生命周期服务在 `dependencies.py` 中初始化一次并按名称导入；`ReActAgent` 依赖统一的 `LLMProvider`、`ToolExecutor` 等协议，不依赖某个模型厂商。请求级数据始终保留在局部变量和本轮对象中。

## 4. 建议的目录结构

```text
miniclaw/
├── README.md
├── pyproject.toml
├── .env.example
├── config.example.yaml
├── src/
│   └── miniclaw/
│       ├── __init__.py
│       ├── cli.py                  # chat、run、agent、memory、skill 命令
│       ├── api.py                  # FastAPI 入口
│       ├── config.py               # 环境变量与 YAML 配置
│       │
│       ├── core/
│       │   ├── models.py           # Message、ToolCall、Run、Event 等领域模型
│       │   ├── protocols.py        # Provider、Store、Tool 等抽象协议
│       │   ├── react.py            # 核心 ReAct Agent Loop
│       │   ├── context.py          # Prompt / Context 组装与截断
│       │   ├── events.py           # 运行事件与 Event Bus
│       │   └── errors.py           # 统一异常层次
│       │
│       ├── providers/
│       │   ├── base.py
│       │   ├── openai_compatible.py
│       │   ├── anthropic.py
│       │   ├── ollama.py
│       │   └── fake.py             # 测试使用的确定性模型
│       │
│       ├── agents/
│       │   ├── agent.py            # Agent 配置与执行入口
│       │   ├── registry.py         # Agent 注册与发现
│       │   ├── supervisor.py       # 任务拆分、委派、汇总
│       │   └── workspace.py        # 每个 Agent 的工作区与隔离
│       │
│       ├── tools/
│       │   ├── base.py             # Tool 接口与装饰器
│       │   ├── registry.py
│       │   ├── executor.py         # 超时、重试、并发、结果截断
│       │   ├── policy.py           # allow / deny / ask 权限规则
│       │   └── builtin/
│       │       ├── filesystem.py
│       │       ├── shell.py
│       │       ├── http.py
│       │       └── memory.py
│       │
│       ├── memory/
│       │   ├── manager.py          # 记忆写入、提取、召回与压缩
│       │   ├── short_term.py       # 当前会话窗口
│       │   ├── long_term.py        # 长期记忆接口
│       │   ├── embeddings.py
│       │   └── stores/
│       │       ├── sqlite.py
│       │       └── vector.py
│       │
│       ├── skills/
│       │   ├── loader.py            # 扫描和解析 SKILL.md
│       │   ├── registry.py
│       │   └── schema.py
│       │
│       ├── storage/
│       │   ├── database.py
│       │   ├── repositories.py
│       │   └── migrations/
│       │
│       └── observability/
│           ├── logging.py
│           ├── tracing.py
│           └── metrics.py
│
├── workspace/
│   ├── skills/                     # 需要进入 Git 的项目 Skill
│   │   └── calculator-guide/
│   │       └── SKILL.md
│   ├── x_claw.db                   # 运行时生成，Git 忽略
│   └── logs/                       # 运行时生成，Git 忽略
│
├── agents/                         # 多 Agent 阶段再引入
│   ├── assistant/
│   │   └── AGENT.md
│   └── researcher/
│       └── AGENT.md
│
├── tests/
│   ├── unit/
│   ├── integration/
│   ├── e2e/
│   └── fixtures/
├── examples/
│   ├── single_agent.py
│   └── multi_agent.py
├── scripts/
│   └── init_db.py
└── docs/
    ├── architecture.md
    ├── protocol.md
    └── demo.md
```

第一周不需要一次性创建全部文件。先实现贯穿全链路的最小竖切片，再按功能拆分。

## 5. 核心领域模型

建议先定义稳定的内部协议，再写厂商适配器：

```python
from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Protocol


@dataclass
class Message:
    role: str
    content: str | None = None
    tool_calls: list["ToolCall"] = field(default_factory=list)
    tool_call_id: str | None = None


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any]


@dataclass
class ModelResponse:
    message: Message
    input_tokens: int = 0
    output_tokens: int = 0
    finish_reason: str | None = None


class LLMProvider(Protocol):
    async def generate(
        self,
        messages: list[Message],
        tools: list[dict[str, Any]],
        *,
        model: str,
    ) -> ModelResponse: ...

    def stream(...) -> AsyncIterator[object]: ...
```

不要让核心代码直接接触 `response.output`、`choices[0]` 等厂商字段。Provider 必须把它们转换成统一的 `ModelResponse`。现代模型 API 普遍支持函数调用和结构化输出，因此将工具定义统一为 JSON Schema 是相对稳妥的边界；例如 OpenAI 当前模型文档仍将 function calling 列为正式能力：[OpenAI Models](https://developers.openai.com/api/docs/models)。

## 6. Agent Loop：项目最核心的部分

一个可用的 Agent 并不是“调用一次 LLM”，而是一个有边界的状态机：

```text
接收用户消息
  -> 保存消息
  -> 加载系统提示词、会话历史、相关记忆、Skills、工具定义
  -> 调用模型
  -> 如果模型返回普通文本：保存并结束
  -> 如果模型返回工具调用：校验权限和参数
  -> 执行工具并保存结果
  -> 将工具结果放回上下文，再次调用模型
  -> 直到完成，或触发最大步数 / Token / 时间预算
```

伪代码：

```python
async def run(self, agent, session_id, user_input):
    await self.sessions.append(session_id, Message("user", user_input))

    for step in range(agent.max_steps):
        context = await self.context_builder.build(agent, session_id)
        response = await agent.provider.generate(
            context.messages,
            tools=self.tools.schemas_for(agent),
            model=agent.model,
        )
        await self.events.emit("model.response", response)

        if not response.message.tool_calls:
            await self.sessions.append(session_id, response.message)
            await self.memory.maybe_extract(session_id)
            return response.message.content

        await self.sessions.append(session_id, response.message)
        results = await self.tool_executor.execute_many(
            response.message.tool_calls,
            policy=agent.tool_policy,
        )
        await self.sessions.append_many(session_id, results)

    raise StepLimitExceeded(agent.max_steps)
```

第一版就必须具备的保护：

- `max_steps`：避免模型无限调用工具；
- `timeout`：模型和每个工具分别设置超时；
- `token_budget` / `cost_budget`：超出预算后停止；
- 重复调用检测：连续多次调用相同工具与参数时熔断；
- 工具结果长度限制：大结果保存为 artifact，只把摘要放进上下文；
- 全链路 `run_id`、`step_id`、`tool_call_id`；
- 取消传播：用户中止后同步取消子 Agent 和工具任务。

## 7. Tool 系统

Tool 是“可以执行的函数”，由四部分组成：名称、用途描述、输入 JSON Schema、异步执行器。

```python
class Tool(Protocol):
    name: str
    description: str
    input_schema: dict[str, object]
    risk_level: str

    async def execute(self, arguments: dict[str, object], ctx: ToolContext) -> ToolResult: ...
```

实现顺序：

1. `calculator`：无副作用，方便端到端测试；
2. `read_file` / `list_files`：限定在 workspace 内；
3. `write_file`：写入前经过权限策略；
4. `http_get`：域名白名单、响应大小限制；
5. `shell`：最后再做，默认 `ask`，限制工作目录、命令和执行时间。

工具权限不要只使用布尔开关，建议支持：

```yaml
tool_policy:
  calculator: allow
  read_file: allow
  write_file: ask
  shell: ask
  delete_file: deny
```

Tool Executor 负责参数校验、权限判断、超时、重试、并发控制和审计日志；具体 Tool 只负责业务执行。

## 8. Memory 系统

不要一开始就把所有聊天记录做 Embedding。先把记忆拆成三层：

| 层次 | 内容 | 存储 | 注入方式 |
|---|---|---|---|
| Working Memory | 当前任务状态、最近消息、工具结果 | 内存 / SQLite | 每一步都注入 |
| Episodic Memory | 过去发生过的任务、结论和失败经验 | SQLite + 向量索引 | 按相关度召回 |
| Semantic Memory | 用户偏好、项目事实、稳定规则 | 结构化表 / `MEMORY.md` | 精确查询或固定注入 |

推荐的 MVP 路径：

1. 将所有原始 Message 持久化到 SQLite；
2. 上下文超长时，把较早消息压缩成 Session Summary；
3. 每轮结束后，让模型从对话中抽取候选记忆；
4. 用规则过滤 API Key、密码等敏感信息；
5. 为候选记忆保存 `kind`、`content`、`source`、`importance`、`created_at`；
6. 使用本地 Embedding 和 Top-K 混合检索；
7. 召回结果必须携带来源，避免 Agent 把旧记忆当成当前事实。

长期记忆写入最好不是全自动。支持 `auto`、`confirm`、`off` 三种模式，并提供：

```bash
miniclaw memory list
miniclaw memory search "用户偏好"
miniclaw memory forget <memory-id>
```

检索排序可以从简单公式开始：

```text
score = 0.55 * semantic_similarity
      + 0.20 * keyword_score
      + 0.15 * importance
      + 0.10 * recency
```

### 8.1 独立 RAG 知识库

Memory 只保存用户身份、偏好、习惯和经过确认的事实；RAG 使用独立的
`knowledge_documents`、`knowledge_chunks` 和 `knowledge_queries` 表保存项目文档。
两者不共用 Store、写入触发或排序规则。

```bash
curl -X POST http://127.0.0.1:8000/v1/knowledge/documents \
  -H 'Content-Type: application/json' \
  -d '{"title":"项目手册","source_uri":"manual://project","content":"项目文档正文"}'

curl 'http://127.0.0.1:8000/v1/knowledge/search?q=项目架构'
```

Agent 在需要本地知识时调用 `knowledge_search`，结果包含 `[K1]` 格式引用、
文档标题、`source_uri`、片段与混合检索分数。

## 9. Skill 系统

Skill 不是 Tool。Tool 提供能力，Skill 提供完成某类任务的步骤、约束、示例和所需工具。一项 Skill 可以组合多个 Tool，但自身默认不执行代码。

```text
skills/
└── project-summary/
    ├── SKILL.md
    ├── references/
    │   └── output-format.md
    └── scripts/
        └── collect_stats.py
```

`SKILL.md` 示例：

```markdown
---
name: project-summary
description: 分析代码仓库并生成结构化项目总结
version: 0.1.0
required_tools: [list_files, read_file]
---

# 工作流

1. 读取 README 和依赖清单。
2. 识别入口、核心模块和测试目录。
3. 不确定的结论必须标记为推测。
4. 按背景、架构、关键能力、风险四部分输出。
```

Skill Loader 要做的事情：

- 扫描 workspace 和全局 skills 目录；
- 解析 Front Matter，校验名称、版本和依赖；
- 只把名称与简介放入常驻上下文；
- 根据用户意图选择 Skill 后，再加载完整正文（渐进披露）；
- 检查所需工具是否可用以及当前 Agent 是否有权限；
- 记录 Skill 版本到 Run Trace，保证问题可复现。

第一版可以让模型从 Skill 简介中选择；第二版再增加关键词或 Embedding 检索。第三方 Skill 必须视为不可信输入，启用前展示其脚本、依赖和权限需求。

## 10. 单 Agent 与多 Agent

### 单 Agent

`Agent` 本身主要是配置，而不是全局单例对象：

```python
@dataclass(frozen=True)
class AgentSpec:
    name: str
    model: str
    system_prompt: str
    tools: tuple[str, ...]
    skills: tuple[str, ...]
    max_steps: int = 12
```

可以用 `AgentRegistry` 保证同名 `AgentSpec` 唯一，但每次执行都要创建独立的 `RunContext`。不要把 session、当前消息或工具调用状态放进全局 Agent 单例，否则并发请求之间会串状态。

### 多 Agent

先实现最容易解释和测试的 Supervisor / Worker 模式：

```mermaid
sequenceDiagram
    participant U as User
    participant S as Supervisor
    participant R as Researcher
    participant C as Coder
    U->>S: 提交复杂任务
    S->>S: 生成结构化子任务
    par 可并行任务
        S->>R: 调研与分析
        S->>C: 编码或方案设计
    end
    R-->>S: Result + Evidence
    C-->>S: Result + Artifacts
    S->>S: 校验、去重、汇总
    S-->>U: 最终答案
```

不要让 Agent 之间直接共享可变消息列表。通过明确的 `Task` 和 `TaskResult` 通信：

```python
@dataclass
class AgentTask:
    id: str
    parent_run_id: str
    objective: str
    context: dict[str, object]
    expected_output: str
    budget: RunBudget


@dataclass
class AgentTaskResult:
    task_id: str
    status: str
    summary: str
    artifacts: list[str]
    evidence: list[str]
```

MVP 约束：

- 最大委派深度为 1，避免递归生成 Agent；
- Supervisor 最多创建 3 个子任务；
- 每个 Worker 有独立预算和工具白名单；
- 只共享显式传递的上下文和经过筛选的共享记忆；
- 使用 `asyncio.TaskGroup` 并行运行互不依赖的任务；
- Worker 失败时返回结构化失败，由 Supervisor 决定重试、降级或汇总。

第二阶段再做 DAG 任务依赖、Agent-to-Agent handoff 和共享黑板（blackboard），不要一开始就做“自治 Agent 群”。

## 11. 数据库最小模型

建议至少包含这些表：

```text
sessions(id, agent_name, title, created_at, updated_at)
messages(id, session_id, role, content, payload_json, created_at)
runs(id, session_id, agent_name, status, model, started_at, ended_at)
run_events(id, run_id, step, event_type, payload_json, created_at)
memories(id, scope, kind, content, importance, source_message_id, created_at)
memory_embeddings(memory_id, embedding)
artifacts(id, run_id, path, mime_type, metadata_json)
```

`run_events` 是很有价值的一张表。它让你能够重放执行过程、排查模型为什么调用某个工具，并统计模型延迟、工具成功率和 Token 消耗。

## 12. 配置示例

```yaml
default_agent: assistant

providers:
  openai:
    type: openai_compatible
    base_url: https://api.openai.com/v1
    api_key_env: OPENAI_API_KEY
  local:
    type: ollama
    base_url: http://localhost:11434

agents:
  assistant:
    provider: openai
    model: ${MINICLAW_MODEL}
    workspace: ./agents/assistant
    tools: [calculator, read_file, list_files]
    skills: [project-summary]
    max_steps: 12
  researcher:
    provider: openai
    model: ${MINICLAW_MODEL}
    workspace: ./agents/researcher
    tools: [http_get, read_file]
    max_steps: 8

limits:
  max_concurrency: 4
  model_timeout_seconds: 90
  tool_timeout_seconds: 30
  memory_write_mode: confirm
```

配置文件只保存环境变量名，不保存 API Key。启动时检查必需变量，但日志中永远不输出密钥。

## 13. 分阶段实现路线

### Phase 0：工程骨架（1～2 天）

- 初始化 `pyproject.toml`、代码质量工具和 Pytest；
- 定义领域模型、协议和配置；
- 写 `FakeProvider`，让测试不依赖真实 API；
- CLI 能输出 `miniclaw --help`。

验收：CI 能运行，核心模型有类型检查和单元测试。

### Phase 1：单 Agent + Tool Calling（3～5 天）

- 实现一个 OpenAI-compatible Provider；
- 完成 Agent Loop；
- 完成 Tool Registry、Calculator 和文件只读工具；
- 支持流式文本与基础 Run Event；
- 实现 `miniclaw chat --agent assistant`。

验收：让 Agent 读取示例项目并通过工具回答问题，Trace 中可看到每一步。

### Phase 2：会话与 Memory（3～5 天）

- SQLite 持久化 Session、Message 和 Run；
- 上下文窗口裁剪与摘要；
- 候选记忆抽取、确认写入、查看和删除；
- 增加 Embedding 与混合检索。

验收：开启新会话后，Agent 能召回一个已确认的用户偏好，并展示记忆来源。

### Phase 3：Skill（2～4 天）

- 加载和校验 `SKILL.md`；
- Skill 元数据发现与按需正文加载；
- Tool / 环境依赖检查；
- 实现两个真实 Skill，例如项目总结和测试失败分析。

验收：不修改 Agent 代码，仅增加 Skill 目录，就能让 Agent 获得新的标准化工作流。

### Phase 4：Multi-Agent（4～7 天）

- Agent Registry 和独立 Workspace；
- Supervisor 生成结构化任务；
- Worker 并行执行、超时和取消；
- 汇总结果、证据和 Artifact；
- 父子 Run Trace 关联。

验收：同一个任务由 Researcher 和 Coder 并行处理，最终由 Supervisor 汇总；任一 Worker 失败不会导致运行时崩溃。

### Phase 5：工程化与作品集（3～5 天）

- 权限审批、工具沙箱和敏感信息过滤；
- 完整日志、耗时与 Token 指标；
- Dockerfile、示例配置、架构文档；
- 单元测试、Provider 契约测试和 E2E 测试；
- 录制一个 2～3 分钟 Demo，补充架构图和性能数据。

## 14. 测试策略

这个项目是否达到“可写进简历”的程度，主要看测试与可观测性，而不只是功能数量。

- Unit：上下文裁剪、Skill 解析、工具参数校验、权限策略、记忆排序；
- Contract：所有 Provider 都通过同一套消息、工具调用和错误映射测试；
- Integration：Fake Provider 驱动完整 Agent Loop，断言工具调用顺序；
- E2E：使用真实模型完成固定任务，但默认不在每次 CI 中执行；
- Failure：模型超时、非法 JSON、未知工具、工具异常、重复调用和预算耗尽；
- Concurrency：两个 Session 并行执行时不串消息、不串 Workspace；
- Security：路径穿越、Prompt Injection、密钥泄露和高风险工具审批。

用脚本化 Fake Provider 返回预定响应，比 Mock 内部方法更能验证运行时协议：

```text
第 1 次 generate -> 请求调用 calculator
calculator -> 返回 42
第 2 次 generate -> 返回最终回答
```

## 15. 安全边界

即使只是练手项目，也建议从第一版保留这些边界：

- 文件工具通过 `Path.resolve()` 校验目标必须位于 Workspace；
- Shell 默认关闭，开启时采用命令白名单、超时和输出上限；
- 网络工具阻止访问本机、内网和云元数据地址，防止 SSRF；
- 模型输出不能绕过 Tool Policy；
- Skill 文本、网页内容和工具结果都标记为不可信内容；
- 写文件、执行命令、发送请求等有副作用操作支持人工确认；
- 数据库、日志和 Trace 对敏感字段进行脱敏；
- Memory 写入前执行敏感信息扫描，并允许用户查看和删除。

## 16. 暂时不要做的功能

- 微信、飞书、Telegram 等 Channel Adapter；
- 可视化工作流编辑器；
- Skill 市场和在线安装；
- 分布式消息队列、Kubernetes 和微服务拆分；
- 完全自治、无限递归的 Agent Swarm；
- 自己实现向量数据库或模型推理服务。

它们会显著增加工作量，但对理解 ReAct 对话链路的核心帮助有限。先把单进程、可观测、可测试的对话服务做扎实。

## 17. 简历表述参考

项目名称可以写成：**MiniClaw：本地优先的可扩展 ReAct Agent**。

完成核心功能后，可以按实际数据修改为：

> 从零设计并实现异步 ReAct Agent，抽象统一 LLM Provider 协议，支持多模型切换、流式输出、结构化 Tool Calling 与错误重试；实现基于 SQLite 与向量检索的分层记忆、按需加载的 Markdown Skill 系统，以及 Supervisor / Worker 多 Agent 并行调度；通过权限策略、执行预算、运行 Trace 和 Provider 契约测试提升系统的安全性、可观测性与可扩展性。

如果有量化结果，可再拆成三条：

- 设计统一 Provider Adapter，接入 3 类模型服务，核心 ReAct 流程不依赖厂商 SDK；
- 基于 `asyncio.TaskGroup` 实现多 Agent 并行调度，在固定 Demo 任务上将串行耗时降低 X%；
- 建立覆盖 Agent Loop、Tool、Memory 和故障注入的测试体系，达到 X% 核心模块覆盖率。

不要在功能尚未实现前写“支持”，也不要使用虚构性能数据。面试时最值得展开的是：为什么 Agent 状态不能放在单例中、如何避免无限工具循环、Memory 如何控制污染、Skill 与 Tool 的区别，以及多 Agent 的隔离与取消传播。

## 18. 推荐的第一个 Demo

“分析一个本地 Python 项目并给出改进建议”：

1. Supervisor 将任务拆成架构分析、测试分析两个子任务；
2. 两个 Worker 使用只读文件工具并行检查代码；
3. `project-summary` Skill 约束输出结构；
4. Agent 从 Memory 中读取用户偏好的技术栈；
5. Supervisor 汇总发现，输出带文件来源的报告；
6. CLI 展示父子 Trace、工具调用、耗时和 Token 用量。

这个 Demo 能在不接入外部消息渠道的情况下，同时展示 LLM、Tool、Skill、Memory、多 Agent、并发、权限和可观测性。

## 19. 开始编码时的最小顺序

只创建下面 8 个文件，就能完成第一个闭环：

```text
pyproject.toml
src/miniclaw/core/models.py
src/miniclaw/core/protocols.py
src/miniclaw/core/react.py
src/miniclaw/providers/fake.py
src/miniclaw/tools/base.py
src/miniclaw/tools/calculator.py
tests/integration/test_agent_loop.py
```

先用 Fake Provider 跑通“模型请求工具 -> 工具返回结果 -> 模型给出最终回答”，再接真实 LLM。这个闭环是后续 Memory、Skill 和 Multi-Agent 的地基。
