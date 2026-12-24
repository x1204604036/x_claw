# x_claw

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

## 会话与上下文

网页现在使用服务端会话。`POST /api/sessions` 创建会话；`GET /api/sessions/{session_id}` 恢复最近轮次；`POST /api/sessions/{session_id}/chat` 发送 `{"client_message_id":"UUID","model":"ollama","content":"你好"}`；`DELETE /api/sessions/{session_id}` 删除会话。页面将会话 ID 保存在浏览器本地，刷新后可恢复最近轮次。V1 只适合本机、单个应用 worker 使用，不提供用户身份认证或跨 worker 并发控制。

已完成轮次写入 `SESSION_DATABASE`（默认 `./data/sessions.sqlite3`）。活跃会话优先带入最近 6 轮；超过 12 小时未成功交互时，按当前问题召回相关历史，必要时生成并缓存摘要。ReAct 在每次模型调用前重新检查上下文预算；工具结果过长时截断给模型的副本。会话与 Trace 由清理任务按默认 7 天保留期回收。相同 `client_message_id` 的成功重试直接返回原结果，进行中或失败的重复请求返回 409，避免自动重放工具。模型的 `context_window_tokens` 和 `max_output_tokens` 在 TOML 中配置，请按实际部署模型的限制核对。

## 长期记忆

长期记忆保存在同一个 SQLite 文件的独立表中，按本地单用户范围管理。新建或删除会话、会话 7 天过期清理都不会删除已保存的长期记忆。聊天时同时使用词项匹配和语义向量召回：词项相关性阈值为 0.15，两路结果按排名融合，语义相似度门槛默认为 0.45，最多召回 4 条，其中全局回答偏好最多 2 条。记忆占约 15% 的输入预算，整体超预算时比较记忆与历史的相关性再裁剪。每轮模型调用的 `memory_selection` 事件记录实际注入的记忆 ID 和裁剪原因，context 步骤记录语义相似度。token 预算继续使用保守的字节估算。网页顶部的“长期记忆”跳转到独立页面，可查看、添加、修改和删除记忆，并查看来源、范围、保护状态和最近的提取任务。

成功回复与提取任务在同一 SQLite 事务中保存。普通消息立即返回，由后台 worker 调用本次选定的模型提取；包含“记住”或 remember 的消息最多等待提取超时时间加 2 秒，再返回。后台提取具有租约和最多 3 次尝试，失败后退避重试，应用重启可恢复待处理或租约过期的任务。紧接着发送的下一条消息可能尚未读到新记忆；面板中的“刷新”可检查是否完成。删除会话会取消其尚未提交的提取任务。

提取只依据本轮用户原话，保留证据，最多 4 条；先提供相关主题，再补充最近主题，最多 20 条。更新已有主题时沿用其 ID、类别和键，检查来源消息时间和提取时看到的版本，防止旧结果覆盖新值。相同内容不刷新更新时间。带“今天、下周、本次、暂时”等明显临时限定的整条消息会保守跳过，不将临时要求概括为永久偏好。范围为 personal（个人）、project（项目）或 global（通用回答偏好）；项目范围还需在内容里保留项目名。模型判断仍不能保证语义去重和范围识别完全准确。

语义召回有两套可选配置：`[embeddings.ollama]` 使用本地 `qwen3-embedding:0.6b`（先运行 `ollama pull qwen3-embedding:0.6b`），`[embeddings.qwen]` 使用百炼 `text-embedding-v4` 和 `QWEN_API_KEY`。由 `[app] default_embedding` 或 `DEFAULT_EMBEDDING=ollama|qwen|none` 选择；`none` 仅使用关键词检索。每套配置可独立设置模型、接口地址、密钥、索引及查询超时和相似度门槛；环境变量使用 `OLLAMA_EMBEDDING_` 或 `QWEN_EMBEDDING_` 前缀，具体见 `.env.example`。启动后后台会逐条为旧记忆补向量；新增和修改会按版本重建，两套模型的向量分别缓存，删除会移除向量。尚未建好向量或 embedding 服务出错时继续使用关键词结果。当前 project 范围仍没有独立的项目 ID，不会按项目隔离；跨项目使用前需要增加明确的项目标识。可运行 `.venv/bin/python -m evals.memory_retrieval` 对当前选中的 embedding 模型进行召回评测并调整门槛。

接口：`GET /api/memories` 列表；`POST /api/memories` 接收 `{"category":"preference","key":"回答长度","content":"回答尽量简洁","scope":"global"}`；`PATCH /api/memories/{id}` 修改 `content`；`DELETE /api/memories/{id}` 删除。分类可用 `fact`、`preference`、`goal`，仅 preference 可使用 global。手动新增或修改的条目受保护，不会被自动提取覆盖；删除会清空内容与证据，并保留主题删除标记以拦截旧任务重建。显式通过 POST 保存同一类别和主题键可恢复该条目。`GET /api/memories/jobs` 查看最近 20 个任务，`GET /api/memories/jobs/{id}` 查看状态、重试次数和写入统计；会话聊天结果带 `memory_job_id`。旧库在启动时自动增加字段，原记录保留。提取调用默认超时 15 秒，可通过 `MEMORY_EXTRACT_TIMEOUT_SECONDS` 配置。本地版没有身份认证，所有访问者共用这一组记忆，因此服务应只绑定可信的本机地址。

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

## 技能与自动学习

技能保存“某类任务如何处理”，与保存用户事实/偏好的长期记忆独立。网页顶部的“技能”进入 `/skills`，可以创建、编辑、启停、查看来源与验证报告、浏览版本和恢复旧版本。手动维护的技能受保护；恢复旧版本会生成新的候选版本，需要检查后启用。删除会清空定义、历史版本及向量，保留名称和触发词标记以阻止自动重建；手动创建同名技能可恢复。

会话聊天先检索启用且依赖工具可用的技能，再将少量相关技能放入每轮模型上下文。采用词项匹配；配置 embedding 时后台另建技能向量索引，支持同义问题检索，服务不可用时退回词项匹配。技能内容占独立输入预算，预算不足时记录排除原因。`skill_selection` trace 记录每轮实际注入的 ID；聊天结果 `recalled_skills` 给出曾注入的技能 ID、名称和版本，表示“召回给模型参考”，不声称模型严格执行了全部步骤。执行仍由 ReAct 完成。

每次完成有工具调用的会话轮次，会在同一 SQLite 事务中保存脱敏、限长的参数/结果预览和学习任务。重试已成功请求会返回原响应，不再次入队。后台查询当前任务之前、具有相同有效工具调用序列的最近最多 100 条经验，并按任务词项相似度排序，由模型挑选真正相同目标的训练证据。默认需要至少 3 次不同请求的有效执行，其中当前请求作为未提供给提炼模型的保留案例，再由独立模型调用验证任务适用性、参数化和权限约束。调用失败、参数不符合 schema、伪造来源不作为成功依据；工具相同不会直接触发技能启用。

通过验证的只读技能可自动启用；涉及写操作或未通过模型审查的技能保留为候选，供管理页检查。内置 `list_files`、`read_file` 标记为只读，`write_file` 为可写；自定义 `ToolDefinition` 默认可写，只有明确设置 `read_only=True` 才能参与自动启用。验证只审查历史记录，不重放读写工具。工具执行成功并不代表用户认可；验证依赖模型判断，仍应通过运行记录检查实际效果。

学习任务保存在 `skill_jobs`，带租约、最多 3 次尝试、退避重试和版本检查，重启可恢复。后台异常不阻塞已完成的回答。自动提炼不会覆盖手动维护、停用或删除的技能；模型等待期间发生编辑、删除、来源会话删除或任务被重新领取时，陈旧提交会被拒绝。普通会话过期清理不会删除已学技能；原始学习经验默认保留 30 天，完成任务随经验清理，技能定义和验证摘要独立保留。显式删除会话会删除相关经验和任务，并移除技能及其版本中的来源列表和验证摘要引用。经验过期后会保留不含原文的来源映射，以便将来显式删除会话时仍能清理引用；删除完成后移除对应映射。

默认配置及环境变量覆盖：

| `[skills]` 配置 | 默认值 | 环境变量 |
|---|---|---|
| `enabled` | `true` | `SKILLS_ENABLED` |
| `learning_enabled` | `true` | `SKILL_LEARNING_ENABLED` |
| `min_experiences` | `3`，最少 3 | `SKILL_MIN_EXPERIENCES` |
| `timeout_seconds` | `30` | `SKILL_TIMEOUT_SECONDS` |
| `max_recalled` | `2` | `SKILL_MAX_RECALLED` |
| `budget_ratio` | `0.25`，最大 0.3 | `SKILL_BUDGET_RATIO` |
| `experience_retention_days` | `30` | `SKILL_EXPERIENCE_RETENTION_DAYS` |

关闭 `learning_enabled` 可保留技能召回而停止新增经验及后台学习；关闭 `enabled` 停止会话中的召回及学习，管理接口仍可使用。自动学习通过有持久化会话的 `POST /api/sessions/{id}/chat` 提供；兼容的无状态 `/api/chat` 可以召回已有技能，但不积累学习经验。本次实现不自动生成/执行代码工具，也未新增天气外部接口；天气等任务需先注册对应查询工具，才能积累真实执行经验。技能会重新获取实时结果，不缓存过去的天气或文件列表。

接口：`GET/POST /api/skills`；`GET/PATCH/DELETE /api/skills/{id}`；`GET /api/skills/{id}/versions`；`POST /api/skills/{id}/restore`；`GET /api/skills/catalog` 查看工具及开关；`GET /api/skills/jobs`、`GET /api/skills/jobs/{id}` 查看学习状态；`GET /api/skills/experiences` 查看最近脱敏执行记录。创建使用 `{"definition": {...}, "status": "candidate"}`，定义字段为 `name`、`description`、`triggers`、`inputs`（对象 JSON Schema）、`required_tools`、`instructions`、`success_criteria` 和 `fallback`。更新必须携带 `expected_version`，版本冲突返回 409；恢复使用 `{"version":1,"expected_version":2}`。本地单用户权限模型与现有长期记忆接口一致。

技能模块测试已加入 `.venv/bin/python -m tests.run_all`；端到端测试模拟外部模型服务，覆盖三次真实文件工具执行、后台提炼、服务重启及新会话读取新目录。
