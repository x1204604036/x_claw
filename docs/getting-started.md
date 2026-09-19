# x_claw 快速上手

本文只介绍当前项目实际支持的启动和配置方式。日常使用都在网页完成，命令行只负责启动 Web 服务。

## 1. 准备环境

需要 Python 3.12 或更高版本，以及一个可访问的大模型服务。

仓库中的 `config.toml` 当前默认使用本机 Ollama：

```toml
default_provider = "ollama"

[providers.ollama]
base_url = "http://localhost:11434"
model = "qwen3.5:4b"
models = ["qwen3.5:4b"]
```

启动 `x_claw` 前，请先确认该模型已经在 Ollama 中可用：

```bash
ollama list
```

如果使用在线 Provider，请先在 `config.toml` 中配置 Provider，并通过环境变量提供密钥。

## 2. 启动服务

进入项目根目录并执行：

```bash
./start.sh
```

首次启动时脚本会：

1. 创建 `.venv`；
2. 安装当前项目和依赖；
3. 在配置不存在时从 `config.example.toml` 创建 `config.toml`；
4. 加载项目根目录的 `.env`；
5. 启动 FastAPI 服务。

浏览器访问：

```text
http://127.0.0.1:8000
```

调整监听地址或端口：

```bash
X_CLAW_HOST=0.0.0.0 X_CLAW_PORT=8010 ./start.sh
```

`0.0.0.0` 会允许其他设备访问，请只在可信网络中使用。

## 3. 使用网页

主页面可以直接完成以下操作：

- 新建、切换和重命名 Session；
- 选择单 Agent 或多 Agent 模式；
- 选择 Agent、Provider 和模型；
- 查看流式答案、思考阶段摘要和 Tool 调用；
- 批准或拒绝需要确认的 Tool；
- 查看 Run、预算和调用指标；
- 查看、确认、拒绝或删除 Memory；
- 查看 Skill、Tool 和当前配置；
- 在对话中使用已建立的本地知识库。

请求发送后，服务会返回 `request_id`、`session_id` 和 `run_id`。排查问题时优先使用这些 ID 对照网页运行记录和日志。

## 4. 配置 Provider 和模型

运行时只读取 `config.toml`。代码不会再提供隐藏的 Provider 或模型默认表。

一个 Provider 的完整示例：

```toml
[providers.qwen]
base_url = "https://dashscope.aliyuncs.com/compatible-mode/v1"
model = "qwen3.7-max"
models = ["qwen3.7-max"]
api_key_env = "DASHSCOPE_API_KEY"
temperature = 0.7
timeout = 120.0
think = false
max_retries = 2
retry_base_seconds = 0.5
retry_max_seconds = 4.0
context_window = 32768
max_output_tokens = 2048
```

其中：

- `model` 是该 Provider 的默认模型；
- `models` 是网页可选模型，也是同 Provider 降级候选集合；
- `api_key_env` 是密钥所在的环境变量名；
- `context_window` 和 `max_output_tokens` 用于计算可用上下文预算；
- `think` 会传给支持该参数的 Provider。

密钥可以直接导出：

```bash
export DASHSCOPE_API_KEY="your-key"
./start.sh
```

也可以写入不会提交到 Git 的 `.env`：

```dotenv
DASHSCOPE_API_KEY=your-key
TAVILY_API_KEY=your-key
```

修改 `config.toml` 后重启服务。打开网页“管理 → 当前配置”可以确认实际加载结果。

## 5. 配置 Agent

Agent 在 `config.toml` 中声明：

```toml
[agents.assistant]
description = "通用个人助手"
provider = "ollama"
model = "qwen3.5:4b"
tools = ["calculator", "read_file", "knowledge_search"]
skills = ["calculator-guide", "project-summary"]
max_steps = 10
memory_scope = "shared"
```

`provider` 和 `model` 可以省略；省略时 Agent 使用 `default_provider` 及该 Provider 的默认模型。`memory_scope` 支持：

- `shared`：读取共享长期记忆；
- `session`：只读取当前 Session 的长期记忆；
- `none`：不读取或提取长期记忆。

`agent_presets` 可以复用 Agent 配置。Agent 使用 `preset` 或 `extends` 继承配置，并在自身配置中覆盖差异项。

## 6. Tool、Skill 和联网搜索

`tool_policy` 控制 Tool 权限：

- `allow`：直接执行；
- `ask`：在网页中请求用户批准；
- `deny`：禁止执行。

Skill 存放在 `skill_directories` 配置的目录中，默认是 `workspace/skills/`。每个 Skill 使用独立目录和 `SKILL.md`。服务会在每轮请求中按 Query 选择相关 Skill。

联网搜索使用 Tavily。启用 `[web]` 后，还需要设置它在 `api_key_env` 中声明的环境变量；没有密钥时，本地对话和其他 Tool 仍可使用，但联网 Tool 会失败。

## 7. 数据位置

默认目录结构：

```text
workspace/
├── x_claw.db
├── artifacts/
├── logs/
│   ├── system/
│   └── model_calls/
└── skills/
```

- `x_claw.db`：Session、消息、Run、Memory、摘要、审批、知识库和 Agent Task；
- `artifacts/`：过大的 Tool 结果等运行产物；
- `logs/system/`：结构化系统事件；
- `logs/model_calls/`：每次真实模型调用的输入快照和结果；
- `skills/`：项目 Skill。

时间统一使用北京时间。日志中的 `code_file`、`code_function` 和 `code_line` 用于定位记录来源。

## 8. 常见问题

### 页面能打开，但对话失败

依次检查：

1. 网页“当前配置”中的默认 Provider 和模型；
2. 本地模型服务是否正在运行，或在线 Provider 密钥是否存在；
3. `workspace/logs/system/` 中相同 `request_id` 的事件；
4. `workspace/logs/model_calls/` 中对应模型调用的错误。

### 页面没有出现某个模型

网页模型列表完全来自 `config.toml` 的 `providers.<name>.models`。加入模型后必须重启服务。

### 模型日志中的历史内容看起来重复

每一行代表一次独立的真实模型请求。ReAct 调用 Tool 后，下一次请求需要重新携带系统 Prompt、历史消息、之前的 Tool Call 和 Tool 结果，所以相邻调用的 `messages` 会包含重复前缀。这与实际发送给模型的内容一致。

### 配置文件不存在

执行 `./start.sh` 会从 `config.example.toml` 创建一份。也可以显式指定配置启动：

```bash
.venv/bin/python -m x_claw --config /absolute/path/to/config.toml
```

## 9. 验证安装

健康检查：

```bash
curl http://127.0.0.1:8000/health
```

API 文档：

```text
http://127.0.0.1:8000/docs
```

运行测试：

```bash
.venv/bin/python -m unittest discover -s tests -v
```

下一步阅读 [代码与架构指南](codebase-guide.md)。
