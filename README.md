# x_claw

`x_claw` 是一个本地优先、面向学习和二次开发的 Agent 对话项目。它通过一条命令启动 Web 服务，用户在浏览器中完成对话、模型选择、Agent 选择、Tool 审批、Memory 管理和运行记录查看。

项目没有依赖 Agent 编排框架，核心流程由 Python 代码直接实现，适合中级开发者阅读和修改。

## 快速开始

以下命令都在项目根目录执行。需要 **Python 3.12 或更高版本**、网络连接（用于安装 Python 依赖），以及一个可用的大模型服务。下面以阿里云百炼的 Qwen 为例；请先按[百炼官方说明](https://help.aliyun.com/zh/model-studio/get-api-key)准备 API Key。

### 1. 创建虚拟环境并安装依赖

macOS（终端）：

```bash
python3.12 --version
python3.12 -m venv .venv
.venv/bin/python -m pip install -e .
```

Windows（PowerShell）：

```powershell
py -3.12 --version
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e .
```

如果尚未安装 Python，请先安装 3.12 或更高版本；上面的版本检查命令应能正常输出版本号。安装命令会从 `pyproject.toml` 安装本项目及其运行依赖，无需另外逐个安装 FastAPI 等包。若使用更高版本的 Python，将命令中的 `3.12` 换成已安装的版本。

### 2. 准备配置并选择 Qwen 模型

如果项目根目录还没有 `config.toml`，先从示例创建：

```bash
# macOS
cp config.example.toml config.toml
```

```powershell
# Windows PowerShell
Copy-Item config.example.toml config.toml
```

打开 `config.toml`，确认以下配置（仓库已有的 `config.toml` 可能默认使用 Ollama，需要改为 `qwen`）：

```toml
default_provider = "qwen"

[providers.qwen]
base_url = "https://dashscope.aliyuncs.com/compatible-mode/v1"
model = "qwen3.6-plus"
models = ["qwen3.6-plus"]
api_key_env = "DASHSCOPE_API_KEY"
```

要指定其他 Qwen 模型，修改 `[providers.qwen]` 下的 `model`，并把同一个模型名加入 `models`；`models` 也是网页里的可选模型列表。模型名须是你的百炼账号和接入地址实际支持的名称；示例 `base_url` 对应中国内地接入地址，其他地域需使用该地域的 API Key 和接入地址。`api_key_env` 填的是环境变量**名称**，不要把密钥写进 `config.toml`。

### 3. 设置密钥并启动

macOS（在同一个终端窗口执行）：

```bash
export DASHSCOPE_API_KEY="你的百炼 API Key"
./start.sh
```

Windows PowerShell（在同一个窗口执行）：

```powershell
$env:DASHSCOPE_API_KEY = "你的百炼 API Key"
.\.venv\Scripts\python.exe -m x_claw
```

这些环境变量设置只对当前终端会话有效。macOS 也可以在项目根目录创建不提交到 Git 的 `.env` 文件，写入 `DASHSCOPE_API_KEY="你的百炼APIKey"`；`start.sh` 会在启动时加载它。Windows 上述启动命令不会自动读取 `.env`，请使用 PowerShell 的 `$env:` 设置方式。

服务启动后，打开 <http://127.0.0.1:8000>，在页面发一条消息确认模型可用。修改 `config.toml` 后需要重启服务。macOS 的 `start.sh` 还会在缺少虚拟环境、依赖或配置文件时自动准备它们；Windows 使用上面的手动安装流程。

端口被占用时，macOS 可运行 `X_CLAW_PORT=8010 ./start.sh`，Windows 可运行 `.\.venv\Scripts\python.exe -m x_claw --port 8010`，然后访问 `http://127.0.0.1:8010`。

更多 Provider 和常见问题见 [快速上手](docs/getting-started.md)。

## 当前能力

- 单 Agent 流式对话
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
- 上下文、超时、并发、Token 和 Tool 预算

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

当前只启用 `assistant` Agent。其 `AgentSpec` 配置定义 Prompt、可用 Tool、可选 Skill、模型、最大步骤和 Memory 范围，可在 `config.toml` 中覆盖。

Tool 是可执行动作。全局 `tool_policy` 先给出基础权限，Agent 可以进一步覆盖，但 Agent 未声明的 Tool 会被禁用。

Skill 是存放在 `skill_directories` 下的 `SKILL.md`。启动时及每轮对话前会重新扫描目录；运行中新增 Skill 会在下一轮对话被发现。只有被当前 Agent 的 `skills` 列表允许、且所需 Tool 可用的 Skill 才会加载说明；Skill 本身不会获得额外 Tool 权限。

Memory 分为 `shared`、`session` 和 `none` 三种 Agent 范围。系统只把确认后的长期记忆注入 Prompt，新提取内容先作为候选保存在网页中供用户确认或拒绝。

每次模型调用前都会对完整输入（系统 Prompt、摘要、Memory、Skill、历史、当前消息和 Tool Schema）做预算检查，预留输出 Token 和安全余量。已知 OpenAI tokenizer 使用 `tiktoken` 统计文本；消息协议的额外 Token 仍为估算。Qwen、Ollama 等未提供对应 tokenizer 的模型使用通用 `cl100k_base` 加 25% 安全系数估算，无法保证与模型实际分词一致；tokenizer 不可用时回退 UTF-8 字节估算。事件 `context.request.planned.token_count_method` 会标明方法，实际 usage 为最终统计依据。首次使用 tokenizer 需要下载其公开数据；离线部署请预先准备 tiktoken 缓存。

只有 `completed` Run 的消息和无 Run 的导入消息会进入后续模型上下文。失败、取消和中断的消息仍保留在审计历史中；Session fork 也遵循此边界，且不允许截断未配对的 Tool Call。结构化会话摘要按消息 ID 增量保存目标、背景、决定、约束、待办和工具产物摘录，并保留来源 ID；当前使用本地提取式摘要，不增加模型调用。

历史接口 `GET /v1/sessions/{id}?limit=50&before_id=123` 按稳定消息 ID 分页，返回 `has_more`、`next_before_id` 和每条消息的 `id`、`run_status`。网页可点击“加载更早消息”。对话上下文仅加载最近的完整轮次，较早消息按每批 200 条推进摘要，不再每轮加载整个 Session。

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
├── application/     # 对话用例、上下文和 Turn 流程
├── agents/          # Agent 定义、注册表和运行时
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
