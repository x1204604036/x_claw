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

当前默认模型是 `qwen`，启动前需导出 `QWEN_API_KEY`。使用本地 Ollama 时可以设置 `DEFAULT_MODEL=ollama`。运行：

```bash
.venv/bin/uvicorn x_claw.web.app:create_app --factory --host 127.0.0.1 --port 8000
```

打开 `http://127.0.0.1:8000`。本地模型需要先启动 Ollama 并准备 `qwen3.5:4b`；远程模型的接口地址、模型名和 Key 均可由环境变量修改。`GET /api/models` 返回启动时注册的模型。原有 `POST /api/chat` 继续作为无状态接口。

## 会话与上下文

网页现在使用服务端会话。`POST /api/sessions` 创建会话；`GET /api/sessions/{session_id}` 恢复最近轮次；`POST /api/sessions/{session_id}/chat` 发送 `{"client_message_id":"UUID","model":"ollama","content":"你好"}`；`DELETE /api/sessions/{session_id}` 删除会话。页面将会话 ID 保存在浏览器本地，刷新后可恢复最近轮次。V1 只适合本机、单个应用 worker 使用，不提供用户身份认证或跨 worker 并发控制。

已完成轮次写入 `SESSION_DATABASE`（默认 `./data/sessions.sqlite3`）。活跃会话优先带入最近 6 轮；超过 12 小时未成功交互时，按当前问题召回相关历史，必要时生成并缓存摘要。ReAct 在每次模型调用前重新检查上下文预算；工具结果过长时截断给模型的副本。会话与 Trace 由清理任务按默认 7 天保留期回收。相同 `client_message_id` 的成功重试直接返回原结果，进行中或失败的重复请求返回 409，避免自动重放工具。模型的 `context_window_tokens` 和 `max_output_tokens` 在 TOML 中配置，请按实际部署模型的限制核对。

## 长期记忆

长期记忆保存在同一个 SQLite 文件的独立表中，按本地单用户范围管理。新建或删除会话、会话 7 天过期清理都不会删除长期记忆。聊天时按当前问题的词项与记忆内容匹配，最多召回 4 条；记忆占用单独的上下文额度，超预算时会被裁剪。当前是词面检索，尚未使用 embedding。网页顶部的“长期记忆”可查看、添加、修改和删除记忆。

每次成功回复后，系统调用本次选定的大模型，从本轮用户消息中提取可跨会话复用的事实、偏好或持续目标；没有合适内容时返回空列表。抽取结果必须是带用户原话证据片段的 JSON，最多保存 4 条；相同分类和主题键会更新原值。抽取失败或超时不会改变已经保存的聊天结果，可在请求流程日志中查看失败事件。抽取调用默认最多等待 15 秒，可通过 `MEMORY_EXTRACT_TIMEOUT_SECONDS` 配置。模型回答和工具输出不会作为记忆来源；记忆仍可在网页中手动添加、修改和删除。

接口：`GET /api/memories` 列表；`POST /api/memories` 接收 `{"category":"preference","key":"我喜欢","content":"我喜欢红色"}`；`PATCH /api/memories/{id}` 修改 `content`；`DELETE /api/memories/{id}` 删除。分类可用 `fact`、`preference`、`goal`。本地版没有身份认证，所有访问者共用这一组记忆，因此服务应只绑定可信的本机地址。记忆写入发生在聊天结果保存后；若该步骤失败，聊天仍返回成功，可通过日志发现并手动补录。

## Prompt 模板

提示词集中在 `x_claw/prompts/templates/` 的 `.jinja2` 文件中，由 `PromptRenderer` 按名称加载并使用 Jinja2 渲染。`system.jinja2` 用于对话系统提示词；`summary_system.jinja2`、`summary_user.jinja2` 用于生成历史摘要；`history_summary.jinja2` 将摘要插入历史上下文；`memory_profile.jinja2` 用于注入已召回的长期记忆；`memory_extract_system.jinja2`、`memory_extract_user.jinja2` 用于长期记忆抽取。变量使用 `{{ history }}` 形式，缺少变量会报错。模板会缓存在应用实例中，修改文件后需重启服务。文件工具的描述也使用中文，但工具名和参数名保持不变。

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
