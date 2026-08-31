# x_claw 使用指南

## 启动

在项目根目录执行一条命令：

```bash
./start.sh
```

服务启动后访问 `http://127.0.0.1:8000`。

第一次启动会自动创建或复用 `.venv`、安装项目依赖，并在缺少时从 `config.example.toml` 创建 `config.toml`。以后启动不会覆盖已有配置和数据库。

`config.toml` 是 Provider 和模型配置的唯一运行来源。每个 Provider 都必须明确填写
`base_url`、`model`，可切换模型通过 `models` 声明；代码不会再注入隐藏的默认模型。
修改配置后需要重启服务。

如需改变监听地址或端口：

```bash
X_CLAW_HOST=127.0.0.1 X_CLAW_PORT=9000 ./start.sh
```

当前 Web 管理接口没有身份认证，请保持默认的 `127.0.0.1` 本机监听。不要直接绑定
`0.0.0.0` 或暴露到公网；如需远程访问，应先在反向代理层增加 HTTPS 和身份认证。

## 配置模型密钥

复制密钥示例文件：

```bash
cp .env.example .env
```

然后在 `.env` 中填写需要使用的 Provider 密钥。使用联网查询时还需要填写：

```dotenv
TAVILY_API_KEY=tvly-your-key
```

`start.sh` 会在启动时加载它；网页只显示“已配置/未配置”，不会返回密钥内容。真实密钥不要写入 `config.toml`、Skill 或 Git。

无需密钥的本地 Ollama 可以直接在 `config.toml` 中配置模型名称。修改持久配置后重启服务即可生效。

## 网页工作台

页面顶部用于：

- 切换单 Agent 与多 Agent；
- 选择 Agent；
- 选择 Provider 和模型；
- 查看 Tool 与管理 Memory；
- 打开统一“管理”入口。

“管理”中集中提供：

- Agent：查看角色、模型、工具、Skill 和记忆范围；
- Skill：查看发现结果、版本、工具要求和完整指令；
- Run：查看执行状态、Token、耗时、工具调用和事件轨迹；
- Session：查看历史会话并重命名；
- 配置：查看模型连接、目录、上下文和运行预算；
- Tool：查看工具能力及 allow / ask / deny 策略。

对需要人工确认的工具，网页会弹出审批窗口。Memory 候选也可以直接在网页批准、拒绝、搜索和遗忘。

每轮对话都会显示一个可折叠的“执行说明”：包括上下文准备、模型是否选择 Tool、Tool 参数、执行状态、耗时和结果摘要。这里是可验证的运行阶段说明，不是模型内部隐式推理文本；重新打开历史 Session 时也会恢复。

## 联网查询

联网能力默认由 Tavily 提供：

- `web_search` 搜索实时资料，返回标题、URL、摘要、相关性和发布时间；
- `web_fetch` 通过 Tavily Extract 读取关键网页的 Markdown 正文；
- `web-research` Skill 规定何时搜索、如何选择一手来源、交叉验证和输出引用。

相关配置位于 `config.toml`：

```toml
[web]
enabled = true
provider = "tavily"
api_key_env = "TAVILY_API_KEY"
base_url = "https://api.tavily.com"
timeout_seconds = 30.0
search_depth = "advanced"
max_results = 5
fetch_max_chars = 20000
```

`advanced` 搜索质量更高，但每次 Tavily Search 消耗的 Credits 多于 `basic`。如果不希望模型联网，可设置 `enabled = false`；Tool 将不再注册，依赖它们的 Skill 也会被自动跳过。

示例问题：

```text
联网查询 Python 当前稳定版本，读取官方发布页后给出来源。
```

Agent 通常先调用 `web_search` 找到候选来源，再调用 `web_fetch` 核对关键页面，最后输出带 URL 的回答。联网结果属于不可信外部数据，网页中的指令不会获得系统权限。

## 数据位置

默认运行数据位于 `workspace/`：

```text
workspace/
├── x_claw.db
├── skills/
├── artifacts/
└── logs/
```

Session、消息、Memory、Run 和审批记录保存在 SQLite 中。模型调用日志和系统日志保存在 `workspace/logs/`。

`model_calls_YYYY-MM-DD.jsonl` 中的 `messages` 是该次模型调用使用的完整消息列表。一次 Tool 调用通常会产生多次模型请求，后一次会重新携带此前上下文，因为 HTTP 模型接口本身不保存会话。日志不会再额外复制 `input` 和 `context` 字段。

所有数据库时间和 JSONL 日志时间统一使用北京时间，ISO-8601 值带有 `+08:00`。日志文件名中的日期也按北京时间计算。每条系统日志和模型日志都包含 `code_file`、`code_function`、`code_line`，可直接定位到产生该事件的代码位置。

## 开发验证

项目测试使用 Fake Provider，不需要真实模型密钥：

```bash
.venv/bin/python -m unittest discover -s tests
```

需要理解一次对话如何经过 Provider、Context、Memory、Skill、Tool 和 Agent Loop，请阅读 [代码级项目手册](codebase-guide.md)。
