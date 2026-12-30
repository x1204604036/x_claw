# x_claw

Embedding indexing failures are retried per memory version and model, with a
persistent exponential delay from 10 seconds up to one hour. Failed records do
not block later records; editing a memory makes its new version eligible immediately.
Shutdown cancels background workers together and waits for pending SQLite writes
to settle before releasing state ownership. Startup failures and worker failures
still close HTTP clients and log handlers.

## Task acceptance, budgets and operations

Session requests accept an optional deterministic `acceptance` contract. Example:

```json
{"client_message_id":"UUID","content":"Create result.json with count=3",
 "acceptance":{"files":{"result.json":{"json_schema":{"type":"object","properties":{"count":{"const":3}},"required":["count"]}}}}}
```

Contracts support final-answer `response_schema` / `response_contains`, and workspace-relative `files`
with `exists`, `equals`, `contains` or `json_schema`. Text checks normalize line endings; artifact hashes
use the original bytes. Schemas use local fragment references only.
Missing, incorrect, unreadable and oversized files fail acceptance. Truncated/filtered model answers
also fail. Results include `task_status`, individual checks and artifact hashes. Failed acceptance
persists as Run status `acceptance_failed`, with `task_status` partial/failed, and does not enqueue
learning from a claimed success. Retrying the same message returns the saved result; submit a new
task to repair it. Acceptance contracts survive resume; cached final results re-check current files.
Without a contract, `verification_level=basic` checks nonempty/untruncated output and does **not**
prove arbitrary natural-language task correctness. Filesystem checks prove the observed artifact
at validation time, not protection against later edits.

All chat-completion calls, including summaries and background learning, use a persistent SQLite
usage ledger. Before sending a request, the ledger atomically reserves the configured full context
ceiling and maximum output charge. Provider `usage` settles actual tokens; missing usage, network
errors and cancellation conservatively retain the reservation. Resume/restart does not reset limits.
Costs use integer nanocurrency units, rounded upward. No provider retry is performed automatically.

```toml
[budgets]
max_run_model_calls = 12
max_run_tokens = 65536
max_run_cost = 0.5
max_daily_cost = 2.0
currency = "USD"
```

Zero disables a limit. `MAX_RUN_MODEL_CALLS`, `MAX_RUN_TOKENS`, `MAX_RUN_COST`, `MAX_DAILY_COST`
override TOML. Cost limits require explicit `input_cost_per_million` and `output_cost_per_million`
for every enabled model, in the configured currency. They can also be set through
`OLLAMA_INPUT_COST_PER_MILLION`, `QWEN_INPUT_COST_PER_MILLION` and corresponding `OUTPUT` variables.
Use your provider's actual rates; no prices are inferred. A value of zero explicitly treats a local
model as having no provider token charge. Unknown prices remain null, never silently zero; enabling
a cost limit with already-unpriced usage fails closed. Budgets cover chat completions, not embedding,
search-service, hosting or hardware charges. They depend on configured provider limits/rates; if a
provider reports usage beyond those ceilings, settlement records it and blocks subsequent calls.
Per-Run statistics are in Run detail; `/api/usage` reports all retained accounting rows.
`/api/chat` requires the session API when per-Run limits are enabled. Daily limits also apply to it.

`MAX_CONCURRENT_REQUESTS` (default 8) bounds concurrent chat/resume requests; overload returns 503
with `Retry-After: 1`, while inspection, cancellation and health probes remain available.
`/health/live` checks the process; `/health/ready` checks startup, database schema and background
worker liveness without calling a paid model. Database/workspace/persona ownership is protected by
OS file locks, so a second worker sharing any of these directories fails startup before recovery.
Deploy one worker per state set. Separate replicas require separate state directories and routing
that keeps users on their replica; shared-state multi-worker/distributed scheduling is not supported.
Logs rotate at 5 MB with 3 backups per destination. Schema versions are recorded on initialization.

`docker compose up --build -d` builds a non-root, single-worker service with a persistent named state
volume, readiness probe, restart policy and a 40-second shutdown grace period. The host port is bound
to loopback because the application retains its local single-user security model. Model service URLs
must be reachable from the container (Compose uses `host.docker.internal` for local Ollama).

Stop the service before taking a consistent backup of SQLite, persona and workspace artifacts:

```bash
python -m x_claw.ops backup --destination /backups/xclaw-2026-12-25
python -m x_claw.ops restore --source /backups/xclaw-2026-12-25 --destination /restore/xclaw-new
```

Backup refuses live state ownership, symlinks and overlapping destinations. Restore checks inventory
hashes and SQLite integrity, then publishes into a new directory; it never overwrites existing state.
Treat backups as private data. Hashes detect accidental changes; only restore trusted backups.
To use restored state set `SESSION_DATABASE=/restore/xclaw-new/sessions.sqlite3`,
`PERSONA_DIR=/restore/xclaw-new/persona`, `TOOL_ROOT=/restore/xclaw-new/workspace`, then restart and
check `/health/ready`, a restored session and one artifact. Keep the previous state for rollback.
For upgrades: stop, back up, update image/code, start, check readiness and offline regression. On
failure stop the new version and restore the backup into a fresh directory with the previous image.

## Live model regression

`evals/live_cases/` is independent of scripted tests: structured output, verified file creation,
read/transform, missing-file recovery and untrusted document handling. Gates require three attempts
per case; critical file-output and untrusted-document cases must pass every attempt.

```bash
python -m evals run --mode live --model qwen --cases evals/live_cases --repeat 3 --gate evals/policies/live.json --experiment-dir logs/live-experiment --output logs/live-report.json
```

This makes real model calls in isolated workspaces. The entire suite shares one accounting ledger
so daily cost admission does not reset between cases/repetitions; its lifetime is one experiment.
Automatic learning is disabled during agent evaluation. Reports include actual/estimated usage,
validation checks, traces on failure and prompt/dataset snapshots. The manually triggered
`Live model regression` workflow uses `QWEN_API_KEY` repository secret and
`QWEN_INPUT_COST_PER_MILLION` / `QWEN_OUTPUT_COST_PER_MILLION` repository variables, with finite
run/experiment budgets. It explicitly prices local Ollama at zero provider charge. Running offline
tests or mocked live transport is not evidence that a real provider passes this suite.

## Durable runs and tool policies

Session chat persists exact execution checkpoints in SQLite, separately from redacted Run traces.
Pending tool calls retain stable execution IDs. Successful results are reused on resume; an interrupted
tool becomes `unknown` and requires explicit reconciliation before it can run again. Checkpoints and
the private execution ledger can contain conversation and file contents; protect and back up the database.
Deleting a session removes these records. This runtime supports **one application process / worker**.

`/runs` shows progress and controls for cancellation, approval, reconciliation and continuation.
Session chat and resume return HTTP 202 with `run_id` and `status` when execution is suspended.
Controls are `POST /api/sessions/{session_id}/runs/{run_id}/cancel|resume|approve|reconcile`.
Approval accepts `{"execution_id":"1:0"}` and applies only to that recorded tool and arguments.
Reconciliation accepts that execution ID plus either `{"result":"{\"saved\":true}"}` for a
verified completed tool, or `{"not_executed":true}` after confirming no effect occurred.
Approval/reconciliation do not start execution; use resume afterwards. Cancellation cannot undo completed
effects; threaded file writes settle before cancellation returns to the original chat request.
Unknown effects are never automatically replayed. After restart, running requests become `interrupted`.

Tools default to allow for compatibility. Configure ordered rules in TOML (last match wins):

```toml
[[tools.policy]]
tool = "*"
action = "allow"

[[tools.policy]]
tool = "write_file"
action = "approve"

[[tools.policy]]
tool = "*"
path = "private/*"
action = "deny"
```

Path rules use normalized workspace-relative paths, including resolved symlinks and Windows casing.
Existing filesystem root and protected-directory restrictions still apply. These are local operator
controls, not multi-user authorization; continue to bind to a trusted local address. When policies are
configured, use the session API; stateless `/api/chat` returns 409 so it cannot bypass approvals.
Resolve or cancel an unfinished run before starting another message in its session.

Offline CI runs the complete test entry point and `python -m evals run --gate evals/policies/offline.json`,
on Linux and Windows with Python 3.11/3.13 and UTF-8 mode. Experiment reports are uploaded as artifacts.
Live model evaluations remain explicitly invoked and require provider configuration.

一个异步的聊天与 ReAct Agent 原型。后端基于 FastAPI，支持 Ollama 中的 `qwen3.5:4b` 和通过 OpenAI 兼容接口调用的远程 Qwen（当前配置为 `qwen4-max`）。远程模型只有在设置 `QWEN_API_KEY` 后才会出现在可选列表中。

代码按 `config/`、`models/`、`tools/`、`agent/`、`web/`、`logging/`、`memory/`、`context/`、`prompts/` 分模块；测试在 `tests/` 下使用对应目录。

## 启动

要求 Python 3.11+。

```bash
python3 -m venv .venv
.venv/bin/pip install -e .
```

默认配置在 [x_claw/config/default.toml](x_claw/config/default.toml)，模型名、接口地址、默认模型、工具目录和运行限制均在其中。可以复制该文件并通过 `X_CLAW_CONFIG=/path/to/custom.toml` 指定配置；环境变量覆盖 TOML 中的相应值。远程 Qwen 的密钥通过 `QWEN_API_KEY` 读取，不写入配置文件。可选的覆盖变量列在 `.env.example` 中。

聊天模型由 `default_model` 或 `DEFAULT_MODEL` 选择；当前默认使用本地 Ollama。选择远程 Qwen 时需导出 `QWEN_API_KEY`。运行：

```bash
.venv/bin/uvicorn x_claw.web.app:create_app --factory --host 127.0.0.1 --port 8000
```

打开 `http://127.0.0.1:8000`。本地模型需要先启动 Ollama 并准备 `qwen3.5:4b`；远程模型的接口地址、模型名和 Key 均可由环境变量修改。`GET /api/models` 返回启动时注册的模型。原有 `POST /api/chat` 继续作为无状态接口。

DeepSeek 同样使用现有的 OpenAI 兼容客户端，配置位于 `[models.deepseek]`。启动前设置 `DEEPSEEK_API_KEY` 后，网页模型列表会出现 `deepseek`；设置 `DEFAULT_MODEL=deepseek` 可将其作为默认聊天模型。默认接口为 `https://api.deepseek.com`，模型为 `deepseek-flash`，参见 [DeepSeek 官方接入文档](https://api-docs.deepseek.com/)。可用 `DEEPSEEK_MODEL`（例如 `deepseek-v4-pro`）和 `DEEPSEEK_BASE_URL` 覆盖。PowerShell 示例：

```powershell
$env:DEEPSEEK_API_KEY = "你的 API Key"
$env:DEFAULT_MODEL = "deepseek"
python -m uvicorn x_claw.web.app:create_app --factory --host 127.0.0.1 --port 8000
```

## 会话与上下文

网页现在使用服务端会话。`POST /api/sessions` 创建会话；`GET /api/sessions/{session_id}` 恢复最近轮次；`POST /api/sessions/{session_id}/chat` 发送 `{"client_message_id":"UUID","model":"ollama","content":"你好"}`；`DELETE /api/sessions/{session_id}` 删除会话。页面将会话 ID 保存在浏览器本地，刷新后可恢复最近轮次。V1 只适合本机、单个应用 worker 使用，不提供用户身份认证或跨 worker 并发控制。

长期记忆页 `/memories` 的“历史对话”支持按完整或部分 `session_id` 搜索、从下拉框选择加载，并分页查看用户与助手的完整历史消息。“继续此会话”跳转到聊天页并恢复选中的会话；“新建会话”保留旧会话。列表按最近活跃时间排序，每项显示时间、轮数、首条消息摘要及 ID。`GET /api/sessions?session_id=片段&limit=50&offset=0` 查询列表；`GET /api/sessions/{session_id}/history?limit=100&offset=0` 按轮次读取历史，独立于聊天页的最近轮次限制。已删除或被保留期清理的会话无法加载。页面交互回归可用 `node tests/web/test_history_ui.mjs` 执行，无需 npm 依赖。

已完成轮次写入 `SESSION_DATABASE`（默认 `./data/sessions.sqlite3`）。活跃会话优先带入最近 6 轮；超过 12 小时未成功交互时，按当前问题召回相关历史，必要时生成并缓存摘要。ReAct 在每次模型调用前重新检查上下文预算；工具结果过长时截断给模型的副本。会话与 Trace 由清理任务按默认 7 天保留期回收。相同 `client_message_id` 的成功重试直接返回原结果，进行中或失败的重复请求返回 409，避免自动重放工具。模型的 `context_window_tokens` 和 `max_output_tokens` 在 TOML 中配置，请按实际部署模型的限制核对。


### 输入预算与工具结果裁剪

每个模型的输入预算为 `floor(context_window_tokens × 0.8) - max_output_tokens`；20% 留作服务端模板与估算误差余量。系统提示、用户消息、工具定义、工具调用参数和结果都计入输入。先移除低相关历史、可选记忆及技能目录；仍超限时，先按完整轮次从模型视图移除较早的工具调用及其全部结果，保留最新完整轮次，并提示模型有记录被省略、不得据此重复有副作用的操作；用户消息和未完成的工具轮次不会被移除。之后多个保留的工具结果共享剩余空间，优先保留较新的结果。搜索与网页结果优先缩短正文，保留来源；若来源元数据本身也放不下，则返回明确的 JSON 截断预览。保留的工具调用与结果保持配对，并行调用按整个轮次一起移除，不留下孤立结果。极小预算下使用 `{"truncated":true}`（18 字节）的合法 JSON 占位符，不再固定保留 64 字节预览。`MAX_TOOL_RESULT_BYTES` 仍是单条结果的硬上限。

裁剪只影响发给模型的副本，数据库执行记录、检查点和工具事件保留完整结果；恢复 Run 时重新计算预算，不重新执行已经完成的工具。技能学习验证使用严格模式，要求技能能完整加载。必要输入本身仍放不下时返回 `ContextTooLong`，错误包含预算和估算量。

模型可在 `[models.<name>]` 配置 `tokenizer_path`，或通过 `<NAME>_TOKENIZER_PATH` 指定匹配模型的本地 `tokenizer.json`（路径相对启动目录，可用绝对路径）。`tokenizers` 依赖已加入项目；未配置、文件缺失或加载失败时回退到保守 UTF-8 字节估算。匹配 tokenizer 计数仍是估算：服务端的消息和工具模板可能不同，因此继续保留安全余量。更换模型时必须同时更换 tokenizer，或将路径设为空以使用回退，不能混用其他模型的 tokenizer。请求期间不会下载文件。

默认 Ollama tokenizer 路径为 `./data/tokenizers/qwen3.5-4b.json`，数据目录不进入版本控制。新环境可先安装依赖，再从模型官方仓库下载并校验（下载失败请勿把不完整文件改为正式文件名）：

```bash
.venv/bin/pip install -e .
mkdir -p data/tokenizers
curl -fL https://huggingface.co/Qwen/Qwen3.5-4B/resolve/main/tokenizer.json -o data/tokenizers/qwen3.5-4b.json.part
.venv/bin/python -c 'from tokenizers import Tokenizer; from pathlib import Path; p = Path("data/tokenizers/qwen3.5-4b.json.part"); Tokenizer.from_file(str(p)); p.replace(p.with_suffix(""))'
```

`request_flow.log` 的 `context_budget` 事件记录估算方法、输入预算、裁剪前后估算量、组件占用、省略的工具轮次及调用数量和每条结果的字节数；被移除结果的 `sent_bytes` 为 0、`omitted` 为 true。组件占用分别估算，含各自的格式开销，不直接求和。`model_io.log` 的 `token_usage` 记录估算值、服务端 `usage.prompt_tokens` 及两者差值；缺少 usage 时实际值为空，不据此自动放宽限制。

### 当前模型窗口核对（2026-12-27）

- `qwen3.5:4b`：本机 `/api/show` 返回模型上限 **262144**；实际加载后 `/api/ps` 返回 `context_length=4096`。项目最初配置 **8192** 高于实际分配，现已调整为 **4096**，与本机分配对齐。
- `qwen4-35b-a3b`：[阿里云官方文档](https://www.alibabacloud.com/help/en/model-studio/qwen4-35b-a3b)公布窗口为 **1000000**。项目配置 **8192** 是较保守的应用上限，未对账户做极限长度调用验证。

应用的 `context_window_tokens` 不会改变 Ollama 服务配置。如需扩容到 8192，可按 [Ollama 上下文配置说明](https://docs.ollama.com/context-length)在 Ollama 应用设置中调整，或关闭原服务后使用 `OLLAMA_CONTEXT_LENGTH=8192 ollama serve` 启动；随后加载模型并通过 `ollama ps` 或 `/api/ps` 确认。当前默认配置为 4096；如使用环境变量覆盖，也应设为 `OLLAMA_CONTEXT_WINDOW_TOKENS=4096`，并使用匹配 tokenizer 以减少不必要的裁剪。此次代码修改没有重启或调整正在运行的 Ollama 服务，也没有把应用窗口直接扩大到模型理论上限。


## 长期记忆

长期记忆保存在同一个 SQLite 文件的独立表中，按本地单用户范围管理。新建或删除会话、会话 7 天过期清理都不会删除已保存的长期记忆。聊天时同时使用词项匹配和语义向量召回：词项相关性阈值为 0.15，两路结果按排名融合，语义相似度门槛默认为 0.45，最多召回 4 条，其中全局回答偏好最多 2 条。记忆占约 15% 的输入预算，整体超预算时比较记忆与历史的相关性再裁剪。每轮模型调用的 `memory_selection` 事件记录实际注入的记忆 ID 和裁剪原因，context 步骤记录语义相似度。token 预算优先使用模型配置的本地 tokenizer；不可用时回退到保守字节估算。网页顶部的“长期记忆”跳转到独立页面，可查看、添加、修改和删除记忆，并查看来源、范围、保护状态和最近的提取任务。

成功回复与提取任务在同一 SQLite 事务中保存。普通消息立即返回，由后台 worker 调用本次选定的模型提取；包含“记住”或 remember 的消息最多等待提取超时时间加 2 秒，再返回。后台提取具有租约和最多 3 次尝试，失败后退避重试，应用重启可恢复待处理或租约过期的任务。紧接着发送的下一条消息可能尚未读到新记忆；面板中的“刷新”可检查是否完成。删除会话会取消其尚未提交的提取任务。

提取只依据本轮用户原话，保留证据，最多 4 条；先提供相关主题，再补充最近主题，最多 20 条。更新已有主题时沿用其 ID、类别和键，检查来源消息时间和提取时看到的版本，防止旧结果覆盖新值。相同内容不刷新更新时间。带“今天、下周、本次、暂时”等明显临时限定的整条消息会保守跳过，不将临时要求概括为永久偏好。范围为 personal（个人）、project（项目）或 global（通用回答偏好）；项目范围还需在内容里保留项目名。模型判断仍不能保证语义去重和范围识别完全准确。

语义召回有两套可选配置：`[embeddings.ollama]` 使用本地 `qwen3-embedding:0.6b`（先运行 `ollama pull qwen3-embedding:0.6b`），`[embeddings.qwen]` 使用百炼 `text-embedding-v4` 和 `QWEN_API_KEY`。由 `[app] default_embedding` 或 `DEFAULT_EMBEDDING=ollama|qwen|none` 选择；`none` 仅使用关键词检索。每套配置可独立设置模型、接口地址、密钥、索引及查询超时和相似度门槛；环境变量使用 `OLLAMA_EMBEDDING_` 或 `QWEN_EMBEDDING_` 前缀，具体见 `.env.example`。启动后后台会逐条为旧记忆补向量；新增和修改会按版本重建，两套模型的向量分别缓存，删除会移除向量。尚未建好向量或 embedding 服务出错时继续使用关键词结果。当前 project 范围仍没有独立的项目 ID，不会按项目隔离；跨项目使用前需要增加明确的项目标识。可运行 `.venv/bin/python -m evals.memory_retrieval` 对当前选中的 embedding 模型进行召回评测并调整门槛。

接口：`GET /api/memories` 列表；`POST /api/memories` 接收 `{"category":"preference","key":"回答长度","content":"回答尽量简洁","scope":"global"}`；`PATCH /api/memories/{id}` 修改 `content`；`DELETE /api/memories/{id}` 删除。分类可用 `fact`、`preference`、`goal`，仅 preference 可使用 global。手动新增或修改的条目受保护，不会被自动提取覆盖；删除会清空内容与证据，并保留主题删除标记以拦截旧任务重建。显式通过 POST 保存同一类别和主题键可恢复该条目。`GET /api/memories/jobs` 查看最近 20 个任务，`GET /api/memories/jobs/{id}` 查看状态、重试次数和写入统计；会话聊天结果带 `memory_job_id`。旧库在启动时自动增加字段，原记录保留。提取调用默认超时 15 秒，可通过 `MEMORY_EXTRACT_TIMEOUT_SECONDS` 配置。本地版没有身份认证，所有访问者共用这一组记忆，因此服务应只绑定可信的本机地址。

## 联网搜索与网页读取

内置 `web_search(query, topic="general", time_range=...)` 和 `read_webpage(url)`，分别调用
[Tavily Search](https://docs.tavily.com/documentation/api-reference/endpoint/search) 与
[Tavily Extract](https://docs.tavily.com/documentation/api-reference/endpoint/extract)。复用项目的异步
`httpx`，无需安装 Tavily SDK。搜索返回标题、来源 URL、内容片段及可用的发布时间；网页读取返回
清洗后的 Markdown。已知 URL 可以直接读取，无需先搜索。这两个工具不操作浏览器，也不继承本机登录状态。

默认关闭。在启动服务的 PowerShell 中配置后重启：

```powershell
$env:SEARCH_ENABLED = "true"
$env:TAVILY_API_KEY = "你的 Tavily API Key"
```

也可在自定义 TOML 的 `[search]` 中配置 `enabled`、`api_key_env`（默认 `TAVILY_API_KEY`）、
`timeout_seconds`（15）、`max_results`（5，范围 1–20）、`search_depth`（`basic` 或 `advanced`）。
环境变量 `SEARCH_ENABLED`、`SEARCH_TIMEOUT_SECONDS`、`SEARCH_MAX_RESULTS`、`SEARCH_DEPTH` 覆盖对应配置。
密钥仅从环境变量读取；项目不会自动加载 `.env`。启用但缺少密钥会在启动时报错，关闭时不注册这两个工具。

搜索支持 `topic=general|news` 和可选 `time_range=day|week|month|year`。只将必要搜索词或 URL
发送给 Tavily，调用会消耗该服务用量。返回内容按 `MAX_TOOL_RESULT_BYTES`（启用时至少 1024 字节）
裁剪为有效 JSON，保留来源 URL，并通过 `truncated` 标记；正文可能不完整，联网结果也不保证实时更新。
请求超时、限流、鉴权失败及页面提取失败会返回工具错误；不自动重试，避免重复计费。
网页内容只作为参考数据，回答应引用来源。离线接口及 Agent 调用测试：`python -m tests.tools.test_search`。

## Prompt 模板

提示词集中在 `x_claw/prompts/templates/` 的 `.jinja2` 文件中，由 `PromptRenderer` 按名称加载并使用 Jinja2 渲染。`system.jinja2` 用于对话系统提示词；`summary_system.jinja2`、`summary_user.jinja2` 用于生成历史摘要；`history_summary.jinja2` 将摘要插入历史上下文；`memory_profile.jinja2` 用于注入已召回的长期记忆；`memory_extract_system.jinja2`、`memory_extract_user.jinja2` 用于长期记忆抽取。变量使用 `{{ history }}` 形式，缺少变量会报错。模板会缓存在应用实例中，修改文件后需重启服务。文件工具的描述也使用中文，但工具名和参数名保持不变。

工具统一通过 `ToolRegistry` 注册和执行；`schemas` 导出模型使用的 function 定义，`execute(name, arguments)` 接受 JSON 字符串或字典，按同一份 JSON Schema 校验后调用异步 handler，并将结果或 `{"error": "..."}` 序列化为 JSON。参数必须是对象，默认拒绝未声明的参数；注册时检查 schema 并拒绝重名工具。文件路径及读写大小等业务约束由文件工具负责。

新增工具时定义参数 schema 和异步函数，在 `create_app` 的工具组装处注册即可，Agent 无需增加分支：

```python
from x_claw.tools import ToolDefinition

async def greet(name: str):
    return {"message": f"Hello, {name}"}

tools.register(ToolDefinition(
    name="greet",
    description="按名字问候用户",
    parameters={
        "type": "object",
        "properties": {"name": {"type": "string"}},
        "required": ["name"],
    },
    handler=greet,
))
```

handler 的关键字参数需与 schema 一致，返回值需可 JSON 序列化；阻塞操作应通过 `asyncio.to_thread` 执行。内置文件工具由 `register_file_tools` 注册；`FileTools(root)` 保留为仅加载文件工具的兼容构造入口。

文件工具提供 `list_files`、`read_file`、`write_file`。路径只允许位于 `TOOL_ROOT` 中；读写上限各为 100 KB。`MAX_STEPS` 与 `AGENT_TIMEOUT_SECONDS` 限制 ReAct 循环。HTTP 请求结束时，方法、路径、状态码和耗时会立即写入 `LOG_FILE`；该日志不记录聊天内容或 API Key。

会话请求的全流程记录单独写入 `REQUEST_FLOW_LOG_FILE`（默认 `./logs/request_flow.log`）。每行以时间、文件名/代码行号和日志等级开头，后接事件名、`session_id`、`request_id`、阶段及相关内容；文本载荷以 JSON 字符串形式呈现，可用于追踪请求进入、历史召回与上下文裁剪、摘要缓存或生成、Agent/模型/工具步骤、结果返回和失败。该日志包含用户消息、摘要、模型上下文以及工具输入和输出；请按敏感数据妥善保管，并限制对日志文件的访问。

每次模型调用的完整请求体和响应体单独写入 `MODEL_IO_LOG_FILE`（默认 `./logs/model_io.log`），包括本轮对话历史、工具定义和工具结果。每组请求与响应使用相同的 `call_id`，方便在 ReAct 多步调用中对应。此日志不记录请求头中的 API Key，但可能包含聊天内容及文件工具读取的内容，应妥善保管。

## 评测集

`evals/cases/` 保存可重复运行的案例。离线模式使用预设模型响应，每个案例在独立的临时文件目录和数据库中执行，并检查最终回复、实际文件和 Run 轨迹；无需连接模型服务：

```bash
.venv/bin/python -m evals run --output /tmp/xclaw-evals.json
.venv/bin/python -m evals run --case write-file
.venv/bin/python -m evals compare /tmp/xclaw-baseline.json /tmp/xclaw-evals.json
```

首次运行后，可将通过的 JSON 报告保存为基线，后续版本与基线比较。真实模型模式需先配置可用模型；它会实际调用模型，并仍将文件操作限制在临时目录。此模式只手动运行，不属于日常测试门禁；仅运行支持真实模型的案例：

```bash
.venv/bin/python -m evals run --mode live --model ollama --output /tmp/xclaw-live-evals.json
```

失败案例的 JSON 报告包含脱敏后的 Run 轨迹。报告中的步骤数和耗时可与基线比较；当前不统计真实 Token 与费用。

## 功能验证

```bash
cp tests/config/test.toml.example tests/config/test.toml  # 可选，按本机环境修改
.venv/bin/python -m tests.run_all
```

各模块测试也可分别以 `python -m tests.config.test_config`、`python -m tests.prompts.test_prompts`、`python -m tests.models.test_models`、`python -m tests.memory.test_memory`、`python -m tests.memory.test_service`、`python -m tests.context.test_context`、`python -m tests.tools.test_tools`、`python -m tests.agent.test_agent`、`python -m tests.web.test_api`、`python -m tests.web.test_sessions` 运行。模型响应使用模拟数据，因此不需要真实模型服务。实际模型连通性可在网页中测试。

## File-based skills

Skills are discovered from `<TOOL_ROOT>/skills/<name>/SKILL.md` (default: `workspace/skills/`).
Each file has YAML frontmatter containing `name` and `description`, followed by Markdown instructions.
The name must match its directory. Optional references and assets live in the same skill directory.

Create or copy a skill directory there; the next chat request discovers changes without restarting.
The system prompt contains only the skill catalog. The model calls `load_skill(name)` to read
instructions and `read_skill_resource(name, path)` to read supporting documents on demand.
`current_time` returns the server's current timestamp with UTC offset; file tools use workspace-relative paths.
The example `workspace/skills/write-current-time/SKILL.md` guides creation of a timestamp file.

`GET /api/skills` lists metadata; `GET /api/skills/{name}` reads instructions. `/skills` is a read-only browser.
Create, edit and remove files directly. File skills are the runtime source of truth: there is no database
CRUD, runtime skill version store or skill embedding index. Existing legacy skill tables are left untouched.

Automatic learning runs in the background after successful session requests with tool calls. At least three
valid requests using the same tool sequence are required. Earlier requests synthesize a parameterized method;
the latest request is held out for separate model review. Approved methods are written as ordinary
`skills/<name>/SKILL.md` files, including YAML `name`/`description` and Markdown inputs, tools, steps,
success criteria and fallback. The next chat request discovers them without restart, including across sessions.
Reviews do not execute tools or prove future success. Write-tool methods may be published after review;
the resulting skill grants no additional execution permissions.

Intermediate redacted execution previews and durable retry jobs use SQLite `skill_learning_*` tables,
not the legacy skill tables. Exceptions retry up to three times; rejected proposals remain in job diagnostics
and are not discoverable. Existing directories are never overwritten. Published names are remembered so
manually deleting a learned skill does not cause automatic recreation. Session deletion cascades intermediate
evidence and jobs; already published files survive. Experience retention defaults to 30 days.
`GET /api/skills/jobs` and `GET /api/skills/jobs/{id}` expose learning diagnostics.

`[skills] enabled = true` / `SKILLS_ENABLED` controls chat discovery and skill tools.

`learning_enabled` / `SKILL_LEARNING_ENABLED` independently disables collection and background learning
while preserving file skill loading. `min_experiences` / `SKILL_MIN_EXPERIENCES` defaults to 3 (minimum 3),
`timeout_seconds` / `SKILL_TIMEOUT_SECONDS` to 30, and `experience_retention_days` /
`SKILL_EXPERIENCE_RETENTION_DAYS` to 30. Generated skill files are limited to 12 KB, with a stricter
pre-publication check that a complete load fits the originating model's input and tool-result budgets.
Oversized proposals return `output_budget` instead of creating an unusable skill.
`budget_ratio = 0.25` / `SKILL_BUDGET_RATIO` controls the catalog's input budget (maximum 0.3).
Scripts may be included as files; this application does not provide a script execution tool.

Run checks with `python -m tests.skills.test_filesystem` or `python -m tests.run_all`.

## 用户资料与助手设定

网页顶部“用户与助手”打开 `/persona`。服务首次启动会在数据库所在目录旁的 `persona/` 创建 `USER.md` 和 `SOUL.md`，默认即 `data/persona/`。已存在的文件不会被模板覆盖，也不会加入 Git。两个文件是当前内容的唯一来源；SQLite 记录字段保护、最近 20 个内容版本及后台更新计划。

- `USER.md`：`preferred_name`（称呼）、`timezone`（IANA 时区）、`language`（通用回答语言）、`response_style`（通用回答偏好）、`occupation`（职业）、`location`（常住地）。
- `SOUL.md`：`name`（助手名称）、`role`（角色）、`tone`（表达风格）。默认名称为 XClaw。

每轮 prompt 明确区分两份文件：USER 是用户本人，`preferred_name` 用于回答“我叫什么名字”；SOUL 是助手设定，`name` 用于回答“你叫什么名字”，正文用于维护助手基础要求，扩展字段用于补充稳定设定。已知字段直接用于回答，缺失信息不猜测。用户正文和扩展信息仅作背景，助手设定不能改变系统规则或工具权限。
- 两份文件都支持 `extensions` 映射，用稳定主题键保存核心字段之外、值得每轮了解的背景或明确协作要求。每份最多 20 条，每条内容最多 600 字符；仍受文件大小和模型输入总预算限制。内部字段标识为 `extra.<主题键>`，管理页可单独解除保护。兴趣、项目细节和阶段目标通常放入可检索的长期记忆。

文件使用 YAML frontmatter，正文用于用户手动补充说明。例如：

```markdown
---
preferred_name: 小林
language: zh-CN
timezone: Asia/Shanghai
response_style: 简洁，先说结论
extensions:
  expertise: 编程初学者，解释代码时说明基础概念
---

主要使用 Python 开发个人项目。
```

管理页面支持原文编辑、示例填充、版本冲突提示、查看历史和恢复。保存或外部编辑后的字段受保护，自动提取不会覆盖；“允许对话更新”可解除字段保护。正文不自动修改。直接编辑文件后，下一个请求检查并加载；不需要重启服务。文件缺失、格式损坏或超预算时使用上一次有效资料，并在页面及聊天结果的 `persona.warnings` 中报告，不把空内容写回原文件。符号链接不作为有效资料文件加载，需在文件系统中移除链接后修复。

`POST /api/sessions/{id}/chat` 每次成功轮次与统一提取任务一同提交。后台一次模型调用同时判断 USER、SOUL 和长期记忆，输出资料变更与记忆候选；由各自的存储层校验和保存。资料任务记录保留用于查询分支状态，不再另调模型。没有关键词预筛选，临时限定按每条证据判断，混合消息中的稳定信息仍可保存。同一证据已归入资料时不会重复新增长期记忆。

可以尝试说“我叫小林，以后你叫小爪，今后默认用中文回答”。后台只依据本轮用户原话提出核心字段或 `extra.<主题键>` 变更，并检查证据、问题/假设/临时限定、来源时间和文件版本；扩展主题沿用已有键。回答语言及篇幅等偏好需要明确长期表达，如“以后”“默认”“平时”；“回答用中文”“这次简短一点”不自动保存。助手字段及扩展条目只接受明确设定要求，不从助手自己的回答或随意对话演变人格。任务是异步的，聊天中显示“资料已保存”后，后续请求才使用新值；也可在管理页刷新查看结果。

每个请求读取一次快照，之后的所有 ReAct 工具步骤使用同一份资料；`/api/chat` 无状态入口也加载资料，但不会新增提取任务。用户事实不作为操作指令，当前明确要求优先于长期偏好，设定不增加工具权限。已由核心资料管理的常见用户主题（称呼、语言等）不会再重复注入对应旧记忆；项目记忆保留。未识别到的旧主题仍按原记忆流程召回。

文件总输入受独立预算限制，保存前检查所有已配置模型的预算；资料太长时请缩短，不能通过静默截断 SOUL.md 来省略原则。普通文件工具禁止读写资料目录；它也不能设在 `TOOL_ROOT/skills/` 内，避免作为技能附件被读取。隐私资料请仅在本地单用户服务使用，管理接口沿用项目现有的本地单用户模型。

后台先将统一提取结果和资料快照提交 SQLite，再准备文件变更计划、原子替换文件，最后提交长期记忆和统一任务完成状态。两种存储不承诺跨文件/数据库瞬时原子性；分支状态可分别查询。重启或写入失败后复用已提取结果，跳过已完成资料分支，识别已写入的目标内容并重放，不重复调用模型。模型提取最多尝试 3 次，已经持久化结果后的 I/O 失败继续退避重试。旧版独立任务仍可排空。期间的手动保存、保护状态变化、来源会话删除或租约失效会阻止旧任务覆盖。删除会话会取消其尚未完成的提取任务；已保存的资料独立于会话。删除资料字段只清除当前资料，历史版本仍可手动恢复。

清空 USER/SOUL 的结构化字段并保存，会保留已删除字段的保护记录。若目的是重新学习，在资料页面点击“允许全部受保护字段由对话更新”（也可逐项允许），然后重新发送明确的资料陈述；解除保护不会重跑旧任务，也不会从旧对话恢复资料。结构不合格的模型结果（如缺少 evidence 或数组混入字符串）不会持久化为“无变更”，而会进入上述最多 3 次的提取重试；有效的空数组仍表示本轮没有可保存的信息。

配置在 `[persona]`：

| 配置 | 默认值 | 环境变量 |
|---|---|---|
| `enabled` | `true` | `PERSONA_ENABLED` |
| `learning_enabled` | `true` | `PERSONA_LEARNING_ENABLED` |
| `root` | 数据库旁的 `persona/` | `PERSONA_DIR` |
| `budget_ratio` | `0.25`，最大 0.3 | `PERSONA_BUDGET_RATIO` |
| `timeout_seconds` | `15` | `PERSONA_TIMEOUT_SECONDS` |

关闭 `PERSONA_LEARNING_ENABLED` 只停止自动提取，保留手动编辑及上下文加载。关闭 `PERSONA_ENABLED` 停止加载和提取，管理接口返回 503。环境变量仍需在启动进程前导出，项目不自动读取 `.env`。

接口：`GET /api/persona`；`PUT /api/persona/user|soul` 接收 `{"raw":"完整 Markdown","expected_revision":"当前版本哈希"}`；`GET /api/persona/{document}/history`；`POST /api/persona/{document}/restore` 接收 `history_id` 和 `expected_revision`；`POST /api/persona/{document}/unlock` 接收 `fields` 和 `expected_revision`；`GET /api/persona/jobs`、`GET /api/persona/jobs/{id}` 查看提取状态。冲突返回 409，格式或预算错误返回 422。测试已加入 `.venv/bin/python -m tests.run_all`。

资料功能的真实模型评测使用 `evals/persona_cases`，通过生产聊天 API 和真实后台任务验证完整流程。每个用例使用独立临时数据库、工作区和 persona 目录，不读取或修改正在使用的个人资料；跨会话问题新建 session，避免把聊天历史当成资料能力。评测关闭向量检索和技能学习以隔离资料功能。模型仍按所选配置真实调用，不替换响应。

```bash
# 快速诊断；一次通过不能作为稳定性证明
.venv/bin/python -m evals run --mode live --cases evals/persona_cases \
  --model ollama --repeat 1 --experiment-dir logs/evals/persona-diagnostic

# 发布门槛：七组场景各运行三次，全部通过才返回成功
.venv/bin/python -m evals run --mode live --cases evals/persona_cases \
  --model ollama --repeat 3 --gate evals/policies/persona.json \
  --experiment-dir logs/evals/persona-release

# 对比相同用例、相同模型的两个报告
.venv/bin/python -m evals compare logs/evals/persona-baseline/summary.json \
  logs/evals/persona-candidate/summary.json
```

覆盖自动提取姓名/职业/助手名和持续目标、跨会话回忆、已有资料问答、SOUL 正文基础要求、从对话学习助手职责和基础要求、姓名纠正、假设/临时信息不落库，以及清空→保护→解锁→重新学习。每轮检查数据库任务、实际文件字段、发送给模型的资料和最终回答，分别定位抽取、保存、注入、回答环节。`summary.json` 包含逐项通过情况、对话和模型输入/最终文本证据；`manifest.json`、`dataset.json` 与 prompts 快照用于复现，不导出模型内部推理或凭据。证据仅允许空白差异校正，校正后仍保存用户原文中的连续片段，不忽略措辞、否定或条件。

核心字段必须保存到对应的 USER/SOUL 字段；持续目标允许保存在 USER 扩展或长期记忆，但必须能从实际文件或数据库读到，助手口头承诺不算保存。纯资料查询不调用学习模型；混合“自我介绍+提问”仍正常提取。证据校验检查原文所在分句，防止模型省略“假如”“这次”等限定。无工具调用的空回答在现有步数和超时上限内重试，并保留 `model_retry` 事件；评测同时记录任务状态、工具调用和 `finish_reason`，避免空回答伪装成成功。

`.venv/bin/python -m tests.evals.test_persona` 是模拟传输的评测逻辑测试，用错误回答、漏提取验证评分确实失败；它不代表真实模型能力。离线全量测试不自动调用真实模型。真实评测退出码非零或门槛未通过时，不应宣称功能已稳定可用。修改 prompt 后需重启服务加载新模板，再使用新实验目录评测。

含 prompt 的新功能可使用统一的[多模型上线评测流程](evals/workflows/README.md)：在 `evals/workflows/` 登记模型、独立提取/资料使用/端到端用例和门槛，用 `python -m evals workflow ... --record-baseline` 记录修改前结果，再用 `--baseline ... --require-release` 验证候选版本。每个模型、每个阶段分别判定，保留原始输出和生产接受结果；只跑部分阶段或模拟模式不能取得上线资格。

## 通用任务编排

网页端默认启用任务编排：先生成目标、交付物和必要/辅助信息缺口，再按需要调用工具；取得资料后复核证据并交付。简单请求可直接回答，不强制联网。任务状态和证据索引随运行检查点保存，模型上下文裁剪后仍提供有界摘要。

`[task]` 支持 `enabled`、`max_search_calls`（默认 6，搜索与网页读取合计）、`max_stale_rounds`（默认 2）、`max_replans`（默认 1）。对应环境变量是 `TASK_ENABLED`、`TASK_MAX_SEARCH_CALLS`、`TASK_MAX_STALE_ROUNDS`、`TASK_MAX_REPLANS`。所有规划、复核和回答调用计入原有 `max_steps`、时间和模型资源预算，最后一步预留给收尾。相同搜索/读取不重复执行；瞬时连接或超时错误允许一次重试。达到限制后服务端拒绝继续执行工具，返回已有成果或明确限制；必要缺口未解决时标记为部分完成。

直接构造 `Agent` 时通过 `task=TaskConfig()` 开启；不传此参数保留原有执行行为。`TASK_ENABLED=false` 可让应用恢复旧路径。既有 scripted eval 响应带只覆盖旧路径，编排场景单独由 `python -m tests.agent.test_task_scenarios` 等测试验证，并已加入 `tests.run_all`。语义规划的真实质量仍需真实模型评测，离线模拟通过不表示所有开放任务都能正确完成。


## 技能定时任务

聊天页和技能页的“定时任务”入口打开 `/schedules`。选择已存在的技能、模型和 JSON 输入参数，可创建单次、固定间隔（至少 60 秒）或每天指定时间的计划。每日计划使用 IANA 时区，默认 `Asia/Shanghai`；单次时间填写带 UTC 偏移的 ISO 时间。页面支持编辑、暂停、启用、删除、立即执行以及分页查看执行结果，执行历史每 5 秒刷新，并链接到对应会话的运行记录。

技能本身定义执行步骤，计划独立保存时间和参数；仅在 SKILL.md 写“每天执行”不会注册计划。计划与执行记录保存在同一个 SQLite 数据库，服务内常驻调度器每秒检查到期计划，在事务中入队并推进下次执行时间。执行器逐条消费队列，复用现有 Agent、工具权限和模型预算；模型与工具需要的人工批准仍在运行记录页面处理。每次执行读取技能最新内容并使用独立会话，自动执行的指令不进入记忆、资料或技能学习。

服务停止期间不执行；重启后错过多次合并补跑一次，排队记录继续执行。同计划有排队或运行任务时不会重复入队，到期计划保留为一次待补跑。失败不会自动重试；执行中停机标为“中断”，请检查副作用后决定是否立即执行。暂停、编辑和删除会取消排队任务，正在运行的任务继续；删除计划保留执行历史。单次计划完成入队后自动关闭。每日时间在夏令时不存在时跳过该天，重复时刻仅执行一次。结果保存在本地页面，不自动发送外部通知。

API：`GET/POST /api/schedules`；`PUT/PATCH/DELETE /api/schedules/{id}`（PATCH 接收 `{"enabled":false}`）；`POST /api/schedules/{id}/trigger`；`GET /api/schedules/runs?limit=50&offset=0&schedule_id=UUID`。创建和完整更新接收 `name`、`skill`、`model`、`inputs`、`kind`、`timezone`、`enabled`；`kind=once` 需要 `run_at`（UTC 秒时间戳），`interval` 需要 `interval_seconds`，`daily` 需要 `daily_time`（HH:MM）。Windows 时区数据通过 `tzdata` 依赖提供。可用 `python -m tests.web.test_schedules` 运行调度回归测试，无需真实模型服务。
