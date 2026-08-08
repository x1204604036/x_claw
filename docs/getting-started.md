# 当前实现与启动方式

当前版本完成了统一 Provider 接口、Qwen / OpenAI-compatible / Ollama 三种连接、Fake Provider、Agent Loop、Tool / Skill / Memory、多轮会话，以及 Supervisor / Worker 多 Agent 调度与结构化运行日志。

## 默认连接

默认使用 Qwen，通过阿里云百炼 DashScope OpenAI-compatible 接口连接：

- Base URL：`https://dashscope.aliyuncs.com/compatible-mode/v1`
- 默认模型：`qwen3.6-plus`
- 密钥环境变量：`DASHSCOPE_API_KEY`

项目不会读取或复制其他目录中的真实密钥。

内置的 `assistant`、`supervisor`、`researcher` 和 `reviewer` 默认继承
`default_provider`。因此把它改成 `ollama` 后，Web、CLI 和多 Agent 都会默认使用
Ollama。只有在 `[agents.<name>]` 中显式设置 `provider` 时，Agent 才会覆盖全局默认：

```toml
default_provider = "ollama"

# 可选：只有这个 Agent 仍使用远程 Qwen
[agents.reviewer]
provider = "qwen"
```

修改配置后需要重启 `x-claw serve`。

## 本地启动

```bash
cd /Users/xionglinhu/code/x_claw
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e .
cp config.example.toml config.toml
export DASHSCOPE_API_KEY="你的 DashScope API Key"
x-claw chat "请计算 (12 + 9) * 2" --session demo
```

也可以直接使用源码运行：

```bash
PYTHONPATH=src python -m x_claw chat "你好"
```

## 切换连接

```bash
# OpenAI-compatible
export OPENAI_API_KEY="你的 API Key"
x-claw chat --provider openai "你好"

# 本机 Ollama
x-claw chat --provider ollama "你好"
```

每个 Provider 通过 `model` 声明默认模型，通过 `models` 声明运行时允许切换的模型目录：

```toml
[providers.qwen]
base_url = "https://dashscope.aliyuncs.com/compatible-mode/v1"
model = "qwen3.6-plus"
models = ["qwen3.6-plus", "另一个已开通的 Qwen 模型"]
api_key_env = "DASHSCOPE_API_KEY"
```

`model` 必须包含在 `models` 中。HTTP API 的 `GET /v1/models` 会返回这个目录，
Web 页面会据此生成模型选择器。每次 `/v1/chat`、`/v1/chat/stream`、
`/v1/multi-run` 或 `/v1/multi-run/stream` 请求都可以传入 `provider` 和 `model`，
所以同一个 Session 的相邻轮次可以选择不同模型，同时继续复用原来的消息历史、摘要和记忆。

命令行单轮覆盖模型：

```bash
x-claw chat --provider qwen --model qwen3.6-plus "你好"
```

如果要连接其他 OpenAI-compatible 服务，复制 `config.example.toml` 为 `config.toml`，修改 `[providers.openai]` 的 `base_url`、`model` 和 `api_key_env`。

## 会话与运行轨迹

```bash
# 继续同一个会话
x-claw chat "我叫小林" --session demo
x-claw chat "我叫什么？" --session demo

# 查看会话和消息
x-claw session list
x-claw session show demo

# chat 执行后会输出 run_id，用它查看完整执行过程
x-claw run show <run-id>
```

### 交互式多轮对话

省略消息参数即可进入持续对话：

```bash
x-claw chat --session demo
```

```text
You> 我叫小林
Assistant> 你好，小林。
You> 我叫什么？
Assistant> 你叫小林。
You> /exit
```

也可以发送首条消息后继续交互：

```bash
x-claw chat "我叫小林" --session demo --interactive
```

交互命令：

- `/model`：查看当前 Provider 和模型；
- `/model <provider> <model>`：从配置目录中切换模型，下一轮立即生效；
- `/history`：查看当前 Session 的持久化消息；
- `/session`：显示当前 Session ID；
- `/exit` 或 `/quit`：结束交互。

每一轮用户输入都会生成独立 `run_id` 和完整日志，但所有轮次共享同一个 `session_id`。
每个 Run 的数据库记录保存实际 `provider` 和 `model`；当天 JSONL 日志的每一条记录
也在顶层包含这两个字段，并额外写入 `model.selected` 事件，便于按模型筛选完整调用链。

### 上下文窗口

完整消息一直保留在 SQLite 中，但发送给模型的历史会按完整用户轮次裁剪，默认预算为 40 条消息、估算 12000 Token。这样不会切断 assistant tool call 与 tool result 的对应关系；如果最新单轮本身超过预算，会优先保留完整轮次并在日志中体现实际估算量。

可以在 `config.toml` 调整：

```toml
max_context_messages = 40
max_context_tokens = 12000
```

相关日志事件：

```text
context.history.loaded
context.history.trimmed
```

## 会话摘要与长期 Memory

当旧消息因为上下文预算被裁剪时，x_claw 会把尚未覆盖的旧消息追加到 Session 摘要，并在后续对话中注入：

```text
旧消息 → extractive-v1 提取式摘要 → session_summaries → System Prompt
```

第一版摘要不额外调用大模型，因此不会增加 API 费用。摘要完整保留在 SQLite 中，默认最多 4000 字符，可配置：

```toml
summary_max_chars = 4000
```

第一版长期记忆只从用户明确说出的姓名、偏好和使用习惯中提取候选项。候选项不会自动影响模型，必须人工批准：

```bash
# 产生候选记忆
x-claw chat "我叫小林，我更喜欢使用 Python 开发 Agent" --session profile

# 查看并审批
x-claw memory pending
x-claw memory approve <candidate-id>
x-claw memory reject <candidate-id>

# 管理正式记忆
x-claw memory list
x-claw memory search "根据我的偏好推荐开发语言"
x-claw memory forget <memory-id>
```

批准后的记忆可以在其他 Session 中被召回。默认最多注入 5 条：

```toml
memory_search_limit = 5
memory_keyword_weight = 0.35
memory_vector_weight = 0.35
memory_importance_weight = 0.20
memory_recency_weight = 0.10
memory_recency_half_life_days = 30
memory_min_score = 0.20
memory_min_relevance = 0.15
memory_embedding_dimensions = 256
```

正式记忆在批准时生成并持久化 `feature-hash-v1` 本地向量；旧数据库中的记忆会
在第一次搜索时自动补齐。该实现不下载模型、不访问网络，适合默认本地运行，也
可以在以后通过相同边界替换成专用 Embedding Provider。

最终分数由关键词相关度、向量余弦相似度、重要性和指数时间衰减加权得到。搜索
结果和 `memory.search.completed` 日志会分别展示四项子分数，便于解释为什么某
条记忆被召回。`last_used_at` 会刷新时间信号，经常被使用的有效记忆不会过快
衰减。重要性和新鲜度只负责重排已经相关的候选项；低于
`memory_min_relevance` 的无关记忆不会仅凭“重要且新”被注入上下文。

记忆带有原始 `session_id`、`run_id` 和消息来源。包含密码、密钥、API Key、Access Token、身份证或银行卡等敏感表述时，规则提取器不会生成候选项。

Agent 的 `memory_scope` 现在具有实际隔离语义：

- `shared`：候选批准后成为跨 Session 共享记忆，只检索 shared 记忆；
- `session`：候选和正式记忆绑定来源 Session，只能在同一 Session 检索；
- `none`：不检索，也不提取候选。

测试 Session 记忆：

```bash
x-claw memory search "Python" --scope session --session <session-id>
```

Web 页面的“记忆”窗口可以直接批准、拒绝、忘记记忆，并用 Query 查看关键词、
向量、重要性和时间四项分数。

新增日志事件：

```text
summary.started
summary.completed / summary.failed
summary.injected
memory.extraction.started
memory.candidate.created
memory.extraction.completed
memory.candidate.approved / memory.candidate.rejected
memory.search.started
memory.search.completed
memory.injected
memory.forgotten
```

## Skill 系统

Skill 是可复用的工作流程说明，Tool 是可执行能力。Skill 不会自动获得新的工具权限，只能使用当前 Runtime 已注册的 Tool。

默认扫描目录：

```text
workspace/skills/
└── calculator-guide/
    └── SKILL.md
```

配置多个 Skill 根目录时，靠前目录优先：

```toml
skill_directories = [
  "./workspace/skills",
  "~/.x_claw/skills",
]
max_selected_skills = 3
```

`SKILL.md` 格式：

```markdown
---
name: calculator-guide
description: 使用 calculator 工具可靠地完成算术计算
version: 0.1.0
required_tools:
  - calculator
keywords:
  - 计算
  - 算术
---

# 执行流程

1. 提取完整表达式。
2. 调用 calculator 工具。
3. 根据工具结果回答。
```

管理命令：

```bash
x-claw skill list
x-claw skill show calculator-guide
x-claw skill validate
x-claw skill match "请帮我计算 (12 + 9) * 2"
```

运行时只常驻名称、简介、关键词和依赖工具。匹配 Query 且依赖 Tool 可用后，才读取并注入完整正文。`SKILL.md` 限制在配置根目录内、最大 128 KiB，目录名必须等于 Skill 名；符号链接不能越过根目录。Skill 附带的脚本当前不会被自动执行。

Skill 日志事件：

```text
skill.discovery.started
skill.discovery.completed
skill.selection.started
skill.selection.completed
skill.loaded
skill.skipped
skill.validation.failed
skill.injected
```

## Tool Policy 与文件工具

当前内置 Tool：

```bash
x-claw tool list
```

```text
calculator   allow
list_files   allow
read_file    allow
file_info    allow
search_text  allow
write_file   ask
```

配置示例：

```toml
# 文件工具只能访问这个目录。相对路径以 config.toml 所在目录为基准。
tool_workspace = "."
tool_timeout_seconds = 30.0
max_tool_result_chars = 20000
max_file_read_bytes = 1048576
max_search_results = 100

[tool_policy]
calculator = "allow"
list_files = "allow"
read_file = "allow"
file_info = "allow"
search_text = "allow"
write_file = "ask"
shell = "deny"
```

Policy 含义：

- `allow`：允许模型直接调用；
- `ask`：模型可以看到该 Tool，但执行前需要人工批准；
- `deny`：不向模型暴露 Schema，即使模型构造同名调用也会拒绝。

交互模式会显示审批提示：

```text
Tool 请求审批：write_file
{
  "path": "notes/demo.md",
  "content": "..."
}
允许执行？[y/N]
```

单轮、后台或 EOF 环境没有审批处理器，因此 `ask` 默认拒绝。`write_file` 默认不覆盖已有文件；必须显式传入 `overwrite=true`，写入过程使用同目录临时文件进行原子替换。

所有文件路径在解析绝对路径和符号链接后，必须仍位于 `tool_workspace`。`../`、外部绝对路径和指向 Workspace 外的符号链接都会被拒绝。

工具结果超过 `max_tool_result_chars` 时，模型只收到截断内容，完整 JSON 保存到：

```text
workspace/artifacts/<run-id>/<tool-call-id>.json
```

相关日志：

```text
tool.policy.checked
tool.approval.requested
tool.approval.granted / tool.approval.denied
tool.arguments.validated
tool.execution.started
tool.execution.completed / tool.execution.failed
tool.result.truncated
```

新增的 `project-summary` Skill 使用 `list_files`、`read_file` 和 `search_text` 完成只读项目分析：

```bash
x-claw skill show project-summary
x-claw skill match "分析当前项目的架构"
x-claw chat "分析当前项目的架构" --session project-review
```

SQLite 数据库存放在 `workspace/x_claw.db`。文件日志按职责拆分：

```text
workspace/logs/
├── system/system_YYYY-MM-DD.jsonl
└── model_calls/model_calls_YYYY-MM-DD.jsonl
```

系统日志记录 Web / CLI 请求进入、Runtime 阶段、调用模型前后、工具执行、响应格式化
和返回完成等过程。它只保留模型正文的字符数等摘要，不写完整 Prompt、回答或流式
分片，适合排查系统流程。

模型调用日志每次 LLM 请求写一条完整记录，包括：

- `session_id`、`run_id`、`request_id`、Agent 阶段；
- Provider、模型和调用状态；
- 当前输入、System Prompt 与历史上下文、完整 messages；
- 暴露给模型的 Tool Schema；
- 模型输出或失败时的部分输出；
- input/output/total Token、估算输入 Token；
- 调用耗时、首字耗时、分片数、重试次数和结束原因。

Supervisor 规划、Worker Agent Loop 和 Supervisor 汇总也分别写模型调用记录。

一条 Run 通常包含以下时间线：

```text
run.started
query.received
context.prepared
model.requested
model.responded / model.failed
tool.started
tool.completed / tool.failed
query.completed / query.failed
run.completed / run.failed
```

两类日志都包含带时区时间和关联 ID。模型日志中的单个正文超过 20000 字符会
截断；API Key、Authorization、Bearer Token、密码和 Secret 会脱敏。SQLite
`run_events` 仍保存前端 Run Trace 与断线恢复需要的完整事件，不受文件日志拆分影响。

## 单 Agent 配置与多 Agent 调度

Agent 是可复用的静态配置，每次执行会创建独立 Run，不会在 Agent 对象中保存当前会话状态。可用命令：

```bash
x-claw agent list
x-claw agent show researcher
x-claw chat --agent researcher "分析当前项目结构"
```

`config.toml` 中的 `[agents.<name>]` 可分别指定 Provider / Model、System Prompt、Tool 白名单、Skill 白名单、最大步数和 Memory 范围。Agent 未列入的 Tool 不会暴露给模型。

默认多 Agent 流程由 `supervisor` 拆分任务，`researcher` 和 `reviewer` 并行执行，最后再由 Supervisor 汇总：

```bash
x-claw multi-run "分析当前 Python 项目的架构和测试风险"

# 显式限定 Worker
x-claw multi-run "审查项目" --worker researcher --worker reviewer
```

实现边界：委派深度固定为 1，Supervisor 最多生成 `max_worker_tasks` 个任务；Worker 拥有独立 Session 和子 Run，并受并发数、超时、Tool / Skill 白名单限制。一个 Worker 失败时，其他 Worker 仍可完成，Supervisor 会带失败信息进行降级汇总。

多 Agent 根 Run 统一统计规划、所有 Worker 和最终汇总的模型请求、Token、工具
次数、费用与总时间。规划完成后会保留一次汇总请求和一部分汇总 Token，再把余额
尽量平均分给 Worker。Worker 同时受到自己的子配额和根任务总预算约束；未使用的
子配额不会计入消耗，仍留在根预算中。汇总预算不足或模型失败时使用本地 Worker
结果降级汇总。

根 Run 的 `phase` 会依次变为：

```text
planning → delegating → worker_running → synthesizing → completed
```

还可能以 `failed`、`cancelled` 或 `budget_exceeded` 结束。Web Run Trace 会展示
根预算累计值和每个 Worker 的 Token、模型请求、工具、耗时与错误。

根 Run 中会记录任务规划、委派、Worker 状态和汇总事件；子 Run 保留各自的模型、Tool、Skill 轨迹：

```bash
x-claw run show <root-run-id>
```

`run show` 会同时输出 `children`、`tasks` 和根 Run 事件。关键日志包括：

```text
agent.planning.started / agent.planning.completed / agent.planning.fallback
agent.planning.model.responded / agent.planning.model.failed
agent.task.created / agent.task.started
agent.task.completed / agent.task.failed
agent.worker.cancelled
agent.synthesis.started / agent.synthesis.completed / agent.synthesis.failed
agent.phase.changed
multi_agent.budget.prepared / multi_agent.budget.allocated
multi_agent.budget.usage / multi_agent.budget.exceeded
```

查看最近 Run、筛选状态或 Agent：

```bash
x-claw run list
x-claw run list --status failed --limit 10
x-claw run list --agent researcher
```

`run list` 和 `run show` 都会输出聚合指标，包括模型请求次数、输入/输出
Token、重试次数、模型耗时、工具调用耗时和 Worker 总耗时。多 Agent 根
Run 的指标会包含所有直接子 Run。

## Provider 错误与重试

Provider 将失败统一分为 `authentication`、`rate_limit`、`timeout`、
`connection` 和 `response`。认证失败和非法响应默认不重试；限流、超时、
连接失败及 HTTP 5xx 使用指数退避。每个 Provider 可单独配置：

```toml
[providers.qwen]
max_retries = 2
retry_base_seconds = 0.5
retry_max_seconds = 4.0
```

最终成功时，`model.responded` 会记录 `attempts` 和 `retry_count`；最终失败
时，`model.failed` 会记录错误分类、是否可重试、HTTP 状态和实际尝试次数。

## 多 Agent Benchmark

固定 Benchmark 使用 Fake Provider 和确定性 Worker 延时，不访问真实模型：

```bash
PYTHONPATH=src python scripts/benchmark_multi_agent.py
```

输出包含串行耗时、并行耗时、加速比和耗时下降比例。它只用于验证调度开销和
并发实现；真实模型的网络延时、限流和 Token 成本需要另行测量。简历中只应引用
在相同机器、相同参数下重复运行后得到的数据。

## 测试

测试不访问真实模型接口，也不消耗 Token：

```bash
PYTHONPATH=src python -m unittest discover -s tests -v
```

## HTTP API 与 Web 对话页面

启动本地服务：

```bash
source .venv/bin/activate
x-claw serve --host 127.0.0.1 --port 8000
```

然后访问 [http://127.0.0.1:8000](http://127.0.0.1:8000)。页面参考了原
`py_code/x_claw` 的侧边栏聊天布局，并接入当前 Runtime，支持：

- 单 Agent 与 Supervisor 多 Agent 模式切换；
- 选择 Agent、创建和继续 SQLite Session；
- Qwen / OpenAI-compatible / Ollama 的真实 SSE 流式对话；
- 运行中停止，以及取消向模型请求和 Worker 传播；
- 实时展示模型生成、工具执行、Worker 进度和 Supervisor 汇总状态；
- 展示首字耗时、输出字符数和流式分块数量；
- 在页面审核 `ask` 权限工具，并从暂停位置继续 Agent Loop；
- 查看工具、长期记忆、Run 指标和事件时间线；
- 移动端侧边栏和安全的消息文本渲染。

主要接口：

```text
POST   /v1/chat
POST   /v1/chat/stream
POST   /v1/multi-run
POST   /v1/multi-run/stream
DELETE /v1/requests/{request_id}
GET    /v1/sessions
GET    /v1/sessions/{session_id}
GET    /v1/runs
GET    /v1/runs/{run_id}
GET    /v1/agents
GET    /v1/tools
GET    /v1/memories
GET    /v1/memories/search?q={query}&limit=5&scope=shared
POST   /v1/memories/candidates/{candidate-id}/approve
POST   /v1/memories/candidates/{candidate-id}/reject
DELETE /v1/memories/{memory-id}
GET    /v1/approvals
GET    /v1/requests/{request_id}/events?after_id={cursor}
POST   /v1/approvals/{approval_id}/approve
POST   /v1/approvals/{approval_id}/reject
```

非流式调用示例：

```bash
curl -X POST http://127.0.0.1:8000/v1/chat \
  -H "Content-Type: application/json" \
  -d '{"message":"分析当前项目结构","agent":"assistant"}'
```

每个 HTTP 请求会生成 `request_id`，并写入根 Run、Worker 子 Run、SQLite
记录及 JSONL 日志。页面点击停止时会调用取消接口，取消会传播到正在等待或执行
的模型流和 Worker。流式输出不是把完整答案切成一块返回：Provider 会直接消费
Qwen / OpenAI-compatible 的 SSE 或 Ollama 的 NDJSON，并将文本增量实时传给
页面。模型、工具及多 Agent 状态以 `run_event` SSE 事件发送；聊天文本仍使用
`chunk` 事件。流式队列具有容量上限，页面消费较慢时会向模型读取链路施加背压。
浏览器断开连接后，服务端会取消对应模型请求及 Worker。

`provider_max_concurrency` 控制同类 Provider 的并发请求数，
`stream_queue_maxsize` 控制每个页面请求最多缓存多少个待消费事件：

```toml
provider_max_concurrency = 4
stream_queue_maxsize = 64
approval_timeout_seconds = 300
run_timeout_seconds = 300
max_model_requests_per_run = 10
max_tool_calls_per_run = 20
max_total_tokens_per_run = 100000
max_estimated_cost_usd = 0
```

当模型请求执行 `write_file` 等 `ask` 工具时，页面会弹出参数审批框。选择“允许
一次”只批准当前 `tool_call_id`；选择“拒绝”或等待超时后，工具不会执行，但
Agent 会收到结构化失败结果并继续生成回答。审批记录保存在 SQLite 的
`tool_approvals` 表中，重复审批会返回冲突，不会导致工具重复执行。

模型文本增量同时以 `model.stream.delta` 写入 Run Event。页面连接意外中断时，
后台 Run 继续执行，页面使用递增事件 ID 作为游标重放缺失内容；点击“停止”仍会
显式取消后台任务。恢复接口只返回指定 `request_id` 且大于 `after_id` 的事件，
因此重复拉取不会重复应用已经确认的事件。

每个 Run 同时受到时间、模型请求、工具调用、Token 和预估费用预算约束。费用预算
默认关闭，因为不同账号和模型的单价不同；需要时在对应 Provider 中配置
`input_cost_per_million`、`output_cost_per_million`，再设置
`max_estimated_cost_usd`。超过预算会写入 `budget.exceeded`，Run 安全结束，页面
Trace 会展示累计 Token、预估费用及超限维度。

对 `multi-run`，同一组配置同时作为根任务聚合上限；Worker 再从根预算余额中获得
子配额。根级超限事件为 `multi_agent.budget.exceeded`。

Run 日志会记录 `time_to_first_token_ms`、`stream_duration_ms`、
`chunk_count`、`output_chars` 和取消发生阶段。模型在尚未输出文本前失败时可以
安全重试；已经输出部分内容后失败则保留页面内容并显示错误，不自动重试。

### 可选的真实模型 E2E 测试

日常测试不会访问真实模型。验证默认 Qwen：

```bash
X_CLAW_RUN_LIVE_TESTS=1 \
X_CLAW_LIVE_PROVIDER=qwen \
python -m unittest discover -s tests -p "test_live_providers.py" -v
```

需要先设置 `DASHSCOPE_API_KEY`。验证本机 Ollama：

```bash
X_CLAW_RUN_LIVE_TESTS=1 \
X_CLAW_LIVE_PROVIDER=ollama \
python -m unittest discover -s tests -p "test_live_providers.py" -v
```

Ollama 测试使用 `config.toml` 中配置的模型，并验证真实分块、完整响应、Token
用量和第二轮上下文。

本地服务默认只监听 `127.0.0.1`。如果改为 `0.0.0.0` 暴露给局域网，应先增加
身份认证和来源限制。

## 下一阶段

下一阶段建议在当前 HTTP 游标重放基础上增加 WebSocket 双向通道，以及跨进程的
后台任务队列。当前版本可以处理同一服务进程内的页面断线和刷新恢复。
