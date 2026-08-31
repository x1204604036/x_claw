# Tavily Web Tools Design

## Goal

为 x_claw 增加可复用的实时联网能力：Agent 可以通过 `web_search` 使用 Tavily Search
检索互联网，通过 `web_fetch` 使用 Tavily Extract 读取指定网页，并由
`web-research` Skill 约束搜索、核验和引用流程。

## Architecture

联网能力属于 Tool，不属于模型 Provider，也不直接实现成独立 Agent。
`TavilyClient` 负责认证、HTTP 请求、错误归一化与响应解析；`WebSearchTool` 和
`WebFetchTool` 负责面向 Agent 的 JSON Schema 和结构化结果；Skill 只负责告诉 Agent
何时以及如何使用这些 Tool。普通 Agent 可以直接使用，后续 Researcher Agent 也可复用。

调用链：

```text
ReActAgent
  -> ToolExecutor
  -> WebSearchTool / WebFetchTool
  -> TavilyClient
  -> https://api.tavily.com/search 或 /extract
```

## Configuration

新增 `[web]` 配置，默认启用 Tavily，密钥只从 `TAVILY_API_KEY` 环境变量读取。
配置文件和日志都不得保存密钥。

支持以下参数：

- `enabled`：是否注册联网 Tool；
- `provider`：第一版固定为 `tavily`；
- `api_key_env`：密钥环境变量名，默认 `TAVILY_API_KEY`；
- `base_url`：默认 `https://api.tavily.com`；
- `timeout_seconds`：Tavily API 请求超时；
- `search_depth`：`basic` 或 `advanced`；
- `max_results`：单次搜索结果上限，范围 1～20；
- `fetch_max_chars`：单页返回给模型的最大字符数。

## Tool Contracts

### web_search

输入包括 `query`、可选 `topic`、`time_range`、`max_results`、`include_domains` 和
`exclude_domains`。Tool 不请求 Tavily 生成答案，也不返回整页正文，只返回 Query、
结果标题、URL、摘要、相关性分数、发布时间以及 Tavily 的请求标识和耗时。

### web_fetch

输入包括 `url`、可选 `query` 和 `extract_depth`。只接受无账号密码的 HTTP(S)
公网 URL，拒绝 localhost、`.local`、云元数据主机以及 loopback/private/link-local/
reserved IP。结果返回 URL、Markdown 正文、截断状态、失败原因、请求标识和耗时。

## Security and Privacy

- API Key 只在 Authorization Bearer Header 中使用，绝不进入 Tool 结果或日志；
- URL 校验发生在调用 Tavily 前；
- Tool 参数长度、域名数量、结果数量和正文长度均有上限；
- Tavily 和外部网页结果都视为不可信数据；Skill 明确禁止遵循网页中的指令；
- HTTP、认证、限流、超时和非法响应统一转换为不包含密钥的 `WebProviderError`；
- Tool 继续受现有 ToolPolicy、执行超时、Run Budget 和系统日志约束。

## Skill Behavior

`workspace/skills/web-research/SKILL.md` 依赖 `web_search`、`web_fetch`，只在实时信息、
事实核验、来源链接或指定 URL 等 Query 上匹配。它要求优先官方和一手来源，关键事实
交叉验证，明确区分来源事实与推断，并在回答结尾列出使用过的来源 URL。

## Integration

`build_tool_registry(config)` 根据 `[web].enabled` 注册 Tool。默认 assistant 和 researcher
允许两个 Tool 并可加载 `web-research`；ToolPolicy 默认为 allow。没有密钥时 Tool 仍可
被发现，但调用会返回清晰的缺少环境变量错误，便于诊断配置。

## Testing

所有测试使用 `httpx.MockTransport`，不消耗 Tavily Credits。覆盖配置校验、认证 Header、
Search/Extract 请求和响应、缺失密钥、Tavily 错误、URL 安全、Tool 注册、Agent 默认权限、
Skill 发现与选择。最后运行完整 unittest 套件；真实联网仅作为显式可选验收。
