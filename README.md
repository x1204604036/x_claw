# x_claw

一个异步的聊天与 ReAct Agent 原型。后端基于 FastAPI，支持 Ollama 中的 `qwen3.5:4b` 和通过 OpenAI 兼容接口调用的远程 `qwen3.7-max`。远程模型只有在设置 `QWEN_API_KEY` 后才会出现在可选列表中。

代码按 `config/`、`models/`、`tools/`、`agent/`、`web/`、`logging/` 分模块；测试在 `tests/` 下使用对应目录。

## 启动

要求 Python 3.11+。

```bash
python3 -m venv .venv
.venv/bin/pip install -e .
```

默认配置在 [x_claw/config/default.toml](x_claw/config/default.toml)，模型名、接口地址、默认模型、工具目录和运行限制均在其中。可以复制该文件并通过 `X_CLAW_CONFIG=/path/to/custom.toml` 指定配置；环境变量覆盖 TOML 中的相应值。远程 Qwen 的密钥通过 `QWEN_API_KEY` 读取，不写入配置文件。可选的覆盖变量列在 `.env.example` 中。

运行：

```bash
.venv/bin/uvicorn x_claw.web.app:app --host 127.0.0.1 --port 8000
```

打开 `http://127.0.0.1:8000`。本地模型需要先启动 Ollama 并拉取 `qwen3.5:4b`；远程模型的接口地址、模型名和 Key 均可由环境变量修改。`GET /api/models` 返回启动时注册的模型，`POST /api/chat` 接收 `{"model":"ollama","messages":[{"role":"user","content":"你好"}]}`。响应包含回答、模型调用步数及工具调用结果。

文件工具提供 `list_files`、`read_file`、`write_file`。路径只允许位于 `TOOL_ROOT` 中；读写上限各为 100 KB。`MAX_STEPS` 与 `AGENT_TIMEOUT_SECONDS` 限制 ReAct 循环。HTTP 请求结束时，方法、路径、状态码和耗时会立即写入 `LOG_FILE`；日志不记录聊天内容或 API Key。

每次模型调用的完整请求体和响应体单独写入 `MODEL_IO_LOG_FILE`（默认 `./logs/model_io.log`），包括本轮对话历史、工具定义和工具结果。每组请求与响应使用相同的 `call_id`，方便在 ReAct 多步调用中对应。此日志不记录请求头中的 API Key，但可能包含聊天内容及文件工具读取的内容，应妥善保管。

## 功能验证

```bash
cp tests/config/test.toml.example tests/config/test.toml  # 可选，按本机环境修改
.venv/bin/python -m tests.run_all
```

各模块测试也可分别以 `python -m tests.config.test_config`、`python -m tests.models.test_models`、`python -m tests.tools.test_tools`、`python -m tests.agent.test_agent`、`python -m tests.web.test_api` 运行。模型响应使用模拟数据，因此不需要真实模型服务。实际模型连通性可在网页中测试。
