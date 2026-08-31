# Tavily Web Tools Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 为 x_claw 增加基于 Tavily 的 `web_search`、`web_fetch` Tool 和 `web-research` Skill。

**Architecture:** 新建独立 `x_claw.web` 子系统封装 Tavily HTTP API 与 URL 安全策略，内置 Tool 只承担 JSON Schema 和结果映射。Tool 由现有工厂注入 ReActAgent，Skill 通过现有发现、匹配和 Prompt 注入链路生效。

**Tech Stack:** Python 3.12+、httpx、unittest、Tavily Search API、Tavily Extract API

**Spec:** `docs/superpowers/specs/2026-08-25-tavily-web-tools-design.md`

## Global Constraints

- 不引入 `tavily-python`，复用项目已有 `httpx`。
- 密钥只从 `TAVILY_API_KEY` 或配置指定的环境变量读取，禁止写入仓库和日志。
- 所有生产行为先写失败测试并确认 RED。
- 不覆盖或整理当前工作区中与本功能无关的未提交重构。
- 默认搜索深度为 `advanced`，单次结果数不超过 20。

---

### Task 1: Web 配置与 Tavily 客户端

**Files:**
- Create: `src/x_claw/web/__init__.py`
- Create: `src/x_claw/web/errors.py`
- Create: `src/x_claw/web/models.py`
- Create: `src/x_claw/web/security.py`
- Create: `src/x_claw/web/providers/__init__.py`
- Create: `src/x_claw/web/providers/tavily.py`
- Modify: `src/x_claw/config.py`
- Test: `tests/test_web_tools.py`
- Test: `tests/test_config.py`

**Interfaces:**
- Produces: `WebConfig`, `TavilyClient.search(...)`, `TavilyClient.extract(...)`, `validate_public_http_url(url)`。
- Consumes: `httpx.AsyncClient`，API Key 环境变量。

- [ ] 写配置、Tavily Search/Extract、缺失密钥、错误映射和 URL 安全的失败测试。
- [ ] 运行 `python -m unittest tests.test_web_tools tests.test_config -v`，确认因接口缺失而失败。
- [ ] 实现最小配置、模型、错误、安全校验和客户端。
- [ ] 重跑目标测试并确认通过。

### Task 2: web_search 与 web_fetch Tool

**Files:**
- Create: `src/x_claw/tools/builtin/web.py`
- Modify: `src/x_claw/tools/builtin/__init__.py`
- Modify: `src/x_claw/tools/__init__.py`
- Modify: `src/x_claw/tools/factory.py`
- Test: `tests/test_web_tools.py`
- Test: `tests/test_tools_security.py`

**Interfaces:**
- Consumes: `TavilyClient.search`、`TavilyClient.extract`、`WebConfig`。
- Produces: `WebSearchTool`、`WebFetchTool`，注册名为 `web_search`、`web_fetch`。

- [ ] 写 Tool Schema、结果映射、字符截断和工厂注册的失败测试。
- [ ] 运行目标测试，确认新增断言失败。
- [ ] 实现两个 Tool，并由 `build_tool_registry(config)` 条件注册。
- [ ] 重跑目标测试并确认通过。

### Task 3: 默认 Agent、Tool Policy 与 Skill

**Files:**
- Modify: `src/x_claw/config.py`
- Modify: `src/x_claw/dependencies.py`
- Modify: `src/x_claw/application/turn.py`
- Modify: `config.example.toml`
- Modify: `.env.example`
- Create: `workspace/skills/web-research/SKILL.md`
- Test: `tests/test_config.py`
- Test: `tests/test_skills.py`
- Test: `tests/test_web_tools.py`

**Interfaces:**
- Consumes: 现有 AgentSpec、SkillRegistry、SkillSelector、ToolPolicy。
- Produces: assistant/researcher 的联网 Tool 与 Skill 默认权限，以及进程级 ToolRegistry。

- [ ] 写默认 Agent 权限、Skill 发现匹配、应用工厂接线的失败测试。
- [ ] 运行目标测试，确认失败原因是默认配置和 Skill 尚未添加。
- [ ] 添加默认配置、Skill 文件和应用接线。
- [ ] 重跑目标测试并确认通过。

### Task 4: 文档与回归验证

**Files:**
- Modify: `README.md`
- Modify: `docs/getting-started.md`
- Modify: `docs/codebase-guide.md`

**Interfaces:**
- Documents: `TAVILY_API_KEY`、`[web]`、Tool 参数、Skill 流程、安全边界和验证命令。

- [ ] 更新启动说明和代码级流程，不写入真实密钥。
- [ ] 运行 `git diff --check`。
- [ ] 运行 `python -m unittest discover -s tests -q`。
- [ ] 检查 Git Diff，确认没有真实 Tavily Key，也没有混入无关改动。
