# x_claw

`x_claw` 是一个本地优先、面向学习和二次开发的 Agent 对话项目。它通过一条命令启动 Web 服务，用户在浏览器中完成对话、模型选择、Agent 选择、Tool 审批、Memory 管理和运行记录查看。

项目没有依赖 Agent 编排框架，核心流程由 Python 代码直接实现，适合中级开发者阅读和修改。

## 快速开始

环境要求：

- Python 3.12 或更高版本
- 一个可用的大模型服务；仓库当前的 `config.toml` 默认使用本机 Ollama

在项目根目录执行：

```bash
./start.sh
```

脚本会自动创建 `.venv`、安装项目依赖，并在缺少 `config.toml` 时复制 `config.example.toml`。服务启动后访问：

```text
http://127.0.0.1:8000
```

端口被占用时可以临时调整：

```bash
X_CLAW_PORT=8010 ./start.sh
```

更完整的安装和配置说明见 [快速上手](docs/getting-started.md)。

## 当前能力

- 单 Agent 和多 Agent 流式对话
- Session 历史上下文、摘要和长期 Memory
- 基于请求内容的意图识别与 Agent 路由
- ReAct 循环和 Tool 调用
- Tool 权限策略与网页审批
- Skill 自动发现、筛选和 Prompt 注入
- Provider、模型选择、重试、并发限制和同 Provider 模型降级
- 本地知识库索引与检索 API
- 思考阶段摘要、Tool 过程和运行指标的网页展示
- Session、Run、审批和 Agent Task 的 SQLite 持久化
- 系统日志与模型调用日志

## 一次请求如何执行

单 Agent 流式请求的主链路如下：

```text
浏览器
  -> RequestLoggingMiddleware：生成 request_id 并记录 HTTP 日志
  -> chat 路由：校验请求并创建或确认 session_id
  -> Session 锁：保证同一 Session 的请求顺序执行
  -> ConversationService：识别意图并选择 Agent
  -> ProviderManager：确定 Provider、模型和降级模型
  -> TurnPipeline：压缩历史、生成摘要、加载 Memory、选择 Skill、组装 Prompt
  -> AgentLoop：调用模型；有 Tool Call 时执行 Tool 后继续调用模型
  -> 持久化消息、Run、Memory 候选和日志
  -> SSE：持续向网页返回思考摘要、Tool 事件和最终答案
```

这是实际代码顺序的概览。类、文件和各阶段职责见 [代码与架构指南](docs/codebase-guide.md)。

## 配置

`config.toml` 是运行时配置的唯一文件来源。主要配置包括：

- `default_provider`、`providers.*`：Provider、默认模型和可选模型
- `default_agent`、`agents.*`、`agent_presets.*`：Agent 能力和继承关系
- `tool_policy`：Tool 的 `allow`、`ask`、`deny` 策略
- `skill_directories`：Skill 搜索目录
- `workspace`：数据库、日志和产物目录
- `retrieval`：知识库切片与检索参数
- 上下文、超时、并发、Token、Tool 和多 Agent 预算

当前模型的取值优先级为：

1. 当前网页请求显式选择的 Provider 或模型；
2. Agent 配置的 Provider 或模型；
3. 对应 Provider 在 `config.toml` 中配置的默认模型。

同一个 Provider 的 `models` 中除当前模型之外的条目会按配置顺序构成降级候选。修改配置后需要重启服务。

密钥不写入 TOML。Provider 通过 `api_key_env` 指定环境变量，例如：

```bash
export DASHSCOPE_API_KEY="your-key"
./start.sh
```

也可以把环境变量放在项目根目录的 `.env` 中，`start.sh` 会在启动前加载。

## Agent、Tool、Skill 与 Memory

Agent 是 `AgentSpec` 配置对象，定义角色 Prompt、可用 Tool、可选 Skill、模型、最大步骤和 Memory 范围。内置角色包括 `assistant`、`supervisor`、`researcher` 和 `reviewer`，均可在 `config.toml` 中覆盖。

Tool 是可执行动作。全局 `tool_policy` 先给出基础权限，Agent 可以进一步覆盖，但 Agent 未声明的 Tool 会被禁用。

Skill 是存放在 `skill_directories` 下的 `SKILL.md`。每轮对话会根据 Query、Agent 允许的 Skill 和当前可用 Tool 选择 Skill，然后把其说明加入系统 Prompt；Skill 本身不会获得额外 Tool 权限。

Memory 分为 `shared`、`session` 和 `none` 三种 Agent 范围。系统只把确认后的长期记忆注入 Prompt，新提取内容先作为候选保存在网页中供用户确认或拒绝。

## 数据与日志

默认运行数据位于 `workspace/`：

```text
workspace/
├── x_claw.db
├── artifacts/
├── logs/
│   ├── system/system_YYYY-MM-DD.jsonl
│   └── model_calls/model_calls_YYYY-MM-DD.jsonl
└── skills/
```

所有持久化时间和日志时间均使用北京时间 `Asia/Shanghai`。结构化日志包含代码文件、函数和行号。

`model_calls_YYYY-MM-DD.jsonl` 每行对应一次真实模型调用。`messages` 是当次实际发送的完整消息快照；ReAct 的下一步会再次发送累计上下文，因此相邻记录会出现重复历史，这是无状态 HTTP 模型接口的正常行为，并非额外重复发送同一次请求。

## 代码结构

```text
src/x_claw/
├── webapp/          # FastAPI、中间件、路由、Schema、Web 工具函数
├── application/     # 对话用例、路由、上下文、多 Agent、Turn 流程
├── agents/          # Agent 定义、注册表、运行时和多 Agent 辅助对象
├── core/            # ReAct、模型调用、Tool 调度、预算和事件
├── providers/       # 模型 Provider、选择、缓存、重试、并发和降级
├── tools/           # Tool 注册、策略、校验、执行和内置 Tool
├── skills/          # Skill 加载、注册和筛选
├── memory/          # Memory 提取、摘要和运行时入口
├── retrieval/       # 本地知识库索引与检索
├── storage/         # SQLite、Session、Run、Memory、审批和 Task
├── observability/   # 全局线程安全日志和模型调用快照
├── prompts/         # Agent Prompt 与上下文 Prompt 组装
├── runtime/         # 进程级配置和领域运行时初始化
└── web/             # 浏览器页面
```

推荐从以下文件开始阅读：

1. `src/x_claw/webapp/app.py`
2. `src/x_claw/webapp/middleware.py`
3. `src/x_claw/webapp/routers/chat.py`
4. `src/x_claw/application/conversation.py`
5. `src/x_claw/application/turn_pipeline.py`
6. `src/x_claw/core/react.py`

## 开发与验证

安装开发环境：

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -e .
```

运行全部测试：

```bash
.venv/bin/python -m unittest discover -s tests -v
```

查看 API 文档：

```text
http://127.0.0.1:8000/docs
```

## 文档

- [快速上手](docs/getting-started.md)：启动、模型配置和常见问题
- [代码与架构指南](docs/codebase-guide.md)：模块职责、初始化方式和完整业务链路
