# x_claw

面向个人、本地部署的异步智能助手与 ReAct Agent 实验项目。基于 FastAPI 和 SQLite，将模型对话、工具执行、会话恢复、长期记忆、用户资料、文件技能和定时任务串成可观察、可控制的执行流程。

## 阅读提纲

新增：[链接知识库使用说明](docs/knowledge.md)。访问 `/knowledge` 可导入公开 HTML、TXT、Markdown 链接，保存完整提取正文、来源与版本；支持对话导入和检索引用、命名知识库、后台任务、重试、更新与删除。PDF、登录及动态渲染页面暂不支持。

1. [项目定位与功能亮点](#项目定位与功能亮点)：解决什么问题、适合哪些场景。
2. [功能对应的实现策略](#功能对应的实现策略)：任务规划、上下文、记忆、技能、恢复和预算如何实现。
3. [安装与运行](#安装与运行)：本地 Ollama、远程模型、联网搜索和启动检查。
4. [配置与环境变量](#配置与环境变量)：配置优先级、变量导入方式和分组清单。
5. [启动流程与数据目录](#启动流程与数据目录)：服务初始化、后台任务、状态持久化和关闭逻辑。
6. [页面与接口](#页面与接口)：会话、任务验收、审批恢复和定时任务。
7. [容器部署与运维](#容器部署与运维)：Docker 配置、健康检查、备份和恢复。
8. [测试、评测与扩展](#测试评测与扩展)：离线验证、真实模型回归和代码入口。

## 项目定位与功能亮点

本项目适合探索“能调用工具、保留状态、积累经验并定时执行技能”的个人助手，也可作为开发自定义工具和提示词的实验基础。聊天服务通过 OpenAI 兼容协议连接 Ollama、Qwen 和 DeepSeek；远程模型仅在提供对应密钥后注册到可用列表。

| 主要功能 | 亮点与使用场景 |
| --- | --- |
| 多模型聊天与工具执行 | 在网页选择模型，通过 ReAct 循环读取文件、写入产物、查询时间，按需联网检索 |
| 通用任务编排 | 先明确目标、交付物和信息缺口，再收集证据、复核并交付；限制搜索与重复尝试 |
| 持久化会话与运行记录 | 刷新后恢复会话；通过检查点继续中断任务，查看工具轨迹和运行状态 |
| 长期记忆与用户资料 | 跨会话召回有用信息，维护用户资料和助手设定，支持自动学习及人工管理 |
| 文件技能与经验学习 | 技能保存为可阅读的 `SKILL.md`，按需加载；从多次经验中提炼、验证和发布技能 |
| 技能定时任务 | 单次、固定间隔、每日计划，支持暂停、立即执行和查看历史 |
| 验收、权限与预算 | 用文件或回复契约验收交付物，控制工具审批、模型调用次数、Token 和费用 |
| 可观察与可回归 | 分离应用日志、模型日志和请求流程日志，提供离线评测及真实模型评测 |

当前采用本地单用户信任模型，无用户身份认证；每套数据库、工作区和资料目录仅支持一个应用进程。适合绑定 `127.0.0.1` 使用，尚不支持共享状态的多工作进程或分布式调度。开放式任务的效果依赖所选模型与实际评测结果。

## 功能对应的实现策略

| 能力 | 实现策略 | 主要代码入口 |
| --- | --- | --- |
| 模型和工具解耦 | 模型注册表统一兼容协议；工具注册表统一导出函数定义、校验 JSON Schema 并执行异步处理函数 | `x_claw/models/client.py`、`x_claw/tools/registry.py` |
| 有界任务执行 | 规划目标与缺口，跟踪证据和停滞，限制搜索、重规划、总步骤及耗时；为收尾预留步骤 | `x_claw/agent/planner.py`、`controller.py`、`orchestrated.py` |
| 检索反思 | 根据重复或无帮助的检索结果注入策略调整提示，本身不增加模型调用 | `x_claw/agent/reflection.py` |
| 上下文管理 | 活跃会话优先最近轮次，非活跃会话按问题召回历史并按需缓存摘要；每次模型调用前重新核算预算 | `x_claw/context/`、`x_claw/memory/service.py` |
| 上下文裁剪 | 输入预算为 `floor(context_window_tokens × 0.8) - max_output_tokens`；先移除低相关可选内容，再按完整工具轮次裁剪并缩短结果，保持调用与结果配对 | `x_claw/context/builder.py`、`tool_results.py` |
| 长期记忆与资料学习 | 统一抽取对话中的记忆及资料更新，通过持久化后台任务落库；可结合向量相似度召回 | `x_claw/memory/unified.py`、`worker.py`、`x_claw/persona/` |
| 向量索引容错 | 按记忆版本和模型记录失败，持久化指数退避从 10 秒到 1 小时；失败项不阻塞后续记录，修改后的新版本可立即重试 | `x_claw/memory/semantic.py` |
| 文件技能 | 请求时发现技能目录，系统提示只注入目录，模型按需调用 `load_skill`、`read_skill_resource`；学习结果经过验证再发布 | `x_claw/skills/` |
| 技能调度 | 每秒检查到期计划，在 SQLite 事务中入队并推进执行时间，逐条执行；复用 Agent、工具政策与模型预算 | `x_claw/scheduling.py` |
| 持久化执行 | SQLite 保存检查点和稳定的工具执行 ID；恢复时复用成功结果，未知副作用必须先人工核实，避免自动重放 | `x_claw/agent/durable.py`、`runtime.py` |
| 可验证交付 | 检查回复结构、文件存在性、内容和 JSON Schema，保存验收项及产物哈希；验收失败不按成功任务触发学习 | `x_claw/agent/acceptance.py` |
| 资源与状态保护 | SQLite 账本在调用前预留额度、按实际用量结算；操作系统文件锁保护状态目录 | `x_claw/models/accounting.py`、`x_claw/operations.py` |

工具结果裁剪只影响发送给模型的副本，执行记录仍保存完整结果。必要输入仍超限时返回 `ContextTooLong`。可配置匹配模型的本地 `tokenizer.json`，缺失或加载失败时回退到保守的 UTF-8 字节估算；请求期间不会自动下载。模型上下文上限是应用配置，Ollama 服务端实际分配的窗口也要单独匹配。

进一步阅读：[策略解析](docs/x_claw策略解析.md)、[定时任务说明](docs/schedules.md)、[多模型上线评测流程](evals/workflows/README.md)。

## 安装与运行

要求 Python 3.11+。以下命令均从项目根目录执行，安装后使用同一虚拟环境启动。

### 1. 安装依赖

Windows PowerShell：

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e .
```

Linux / macOS：

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e .
```

若 PowerShell 不允许激活脚本，可直接使用 `.\.venv\Scripts\python.exe` 执行下面的 Python 命令。

### 2. 选择一种模型配置

**方案一：本地 Ollama。** 先安装并启动 Ollama，再准备聊天模型。下面提供不依赖远程密钥的最小配置，暂时关闭联网及向量检索，长期记忆存储仍可使用。

```powershell
ollama pull qwen3.5:4b
$env:DEFAULT_MODEL = "ollama"
$env:SEARCH_ENABLED = "false"
$env:DEFAULT_EMBEDDING = "none"
```

Linux / macOS 对应的变量导出方式：

```bash
ollama pull qwen3.5:4b
export DEFAULT_MODEL=ollama
export SEARCH_ENABLED=false
export DEFAULT_EMBEDDING=none
```

Ollama 默认连接 `http://127.0.0.1:11434/v1`。如未运行，可在另一个终端运行 `ollama serve`。需要向量召回时运行 `ollama pull qwen3-embedding:0.6b`，设置 `DEFAULT_EMBEDDING=ollama` 后重启应用。

**方案二：远程 Qwen 或 DeepSeek。** 在启动服务的终端设置密钥；以下为 PowerShell 示例：

```powershell
$env:QWEN_API_KEY = "替换为你的密钥"
$env:DEFAULT_MODEL = "qwen"
$env:SEARCH_ENABLED = "false"
$env:DEFAULT_EMBEDDING = "none"
```

使用 DeepSeek 时，将模型配置改为：

```powershell
$env:DEEPSEEK_API_KEY = "替换为你的密钥"
$env:DEFAULT_MODEL = "deepseek"
```

远程方案也可选择 `DEFAULT_EMBEDDING=qwen`，此时需要 `QWEN_API_KEY` 或独立的 `QWEN_EMBEDDING_API_KEY`。Linux / macOS 使用 `export 变量名=值` 设置相同变量。

**可选：启用联网。** 同时设置以下两项，然后重启服务：

```powershell
$env:SEARCH_ENABLED = "true"
$env:TAVILY_API_KEY = "替换为你的密钥"
```

联网工具为 `web_search` 和 `read_webpage`，通过 Tavily 搜索和提取网页正文，不继承浏览器登录状态。已知 URL 可直接读取；检索结果作为参考资料，返回来源及截断标记。

### 3. 启动与确认

```bash
python -m uvicorn x_claw.web.app:create_app --factory --host 127.0.0.1 --port 8000 --workers 1
```

打开 <http://127.0.0.1:8000>。检查 <http://127.0.0.1:8000/health/ready> 和 <http://127.0.0.1:8000/api/models>，再在网页发送消息验证真实模型连接。健康检查不调用付费模型，也不证明模型服务可达。

注意：仓库当前默认配置是 `DEFAULT_MODEL=qwen`、`SEARCH_ENABLED=true`、`DEFAULT_EMBEDDING=ollama`。不配置密钥直接启动会失败；上面的最小示例显式覆盖了这些默认值。

## 配置与环境变量

配置由 [默认 TOML](x_claw/config/default.toml) 加载；可复制完整配置并通过 `X_CLAW_CONFIG` 指向自定义文件。自定义 TOML 替代默认文件，环境变量再覆盖对应字段；相对路径按进程启动目录解析。

[.env.example](.env.example) 仅是变量参考，项目不会自动读取 `.env`。可以直接在终端导出变量；如使用文件，可复制为 `.env` 并显式加载：

```powershell
Copy-Item .env.example .env
# 编辑 .env，只保留需要的 KEY=value；下面按纯文本解析，不执行文件内容。
Get-Content -Encoding utf8 .env | ForEach-Object {
    $line = $_.Trim()
    if ($line -and -not $line.StartsWith("#")) {
        $parts = $line -split "=", 2
        if ($parts.Count -eq 2 -and $parts[1].Trim()) {
            [Environment]::SetEnvironmentVariable($parts[0].Trim(), $parts[1].Trim(), "Process")
        }
    }
}
```

上述 PowerShell 导入格式为不带引号的 `KEY=value`，空值跳过。Linux / macOS 可在确认 `.env` 是可信的 Shell 赋值文件后执行：

```bash
cp .env.example .env
# 编辑配置后，在启动服务的同一个终端加载。
set -a
source .env
set +a
```

变量只影响当前终端及其子进程；修改后需重启应用。不要将真实密钥提交到仓库。

### 模型、联网与基础路径

| 环境变量 | 默认值或作用 |
| --- | --- |
| `X_CLAW_CONFIG` | 自定义完整 TOML 路径，默认 `x_claw/config/default.toml` |
| `DEFAULT_MODEL` | `qwen`；可选配置名称 `ollama`、`qwen`、`deepseek` |
| `QWEN_API_KEY`、`DEEPSEEK_API_KEY` | 对应远程模型的密钥，选择该模型时必需 |
| `OLLAMA_MODEL` / `OLLAMA_BASE_URL` | `qwen3.5:4b` / `http://127.0.0.1:11434/v1` |
| `QWEN_MODEL` / `QWEN_BASE_URL` | `qwen4-35b-a3b` / `https://dashscope.aliyuncs.com/compatible-mode/v1` |
| `DEEPSEEK_MODEL` / `DEEPSEEK_BASE_URL` | `deepseek-flash` / `https://api.deepseek.com` |
| `DEFAULT_EMBEDDING` | `ollama`；可选 `qwen`、`none`，与聊天模型独立选择 |
| `SEARCH_ENABLED` / `TAVILY_API_KEY` | 默认开启搜索，启用时必须提供 Tavily 密钥；`.env.example` 示例则设为关闭 |
| `SEARCH_TIMEOUT_SECONDS` / `SEARCH_MAX_RESULTS` / `SEARCH_DEPTH` | `15` / `5`（范围 1–20）/ `basic`（或 `advanced`） |
| `TOOL_ROOT` | `./workspace`，文件工具工作区与技能目录所在位置 |
| `SESSION_DATABASE` | `./data/sessions.sqlite3` |
| `PERSONA_DIR` | 默认数据库旁的 `persona/` 目录 |
| `LOG_FILE` / `MODEL_IO_LOG_FILE` / `REQUEST_FLOW_LOG_FILE` | `./logs/app.log` / `./logs/model_io.log` / `./logs/request_flow.log`，三者必须不同 |

模型变量采用统一前缀：`<模型名>_CONTEXT_WINDOW_TOKENS`、`<模型名>_MAX_OUTPUT_TOKENS`、`<模型名>_TOKENIZER_PATH`、`<模型名>_INPUT_COST_PER_MILLION`、`<模型名>_OUTPUT_COST_PER_MILLION`。模型名使用大写 `OLLAMA`、`QWEN` 或 `DEEPSEEK`。

当前应用窗口/最大输出分别为：Ollama `4096/1024`，Qwen 和 DeepSeek `800000/131072`；这些是仓库配置值，部署时应按实际模型和服务端限制调整。默认本地分词器路径为 `./data/tokenizers/qwen3.5-4b.json`，更换模型时需更换匹配文件或清空路径。

向量模型使用 `<前缀>_EMBEDDING_MODEL`、`_EMBEDDING_BASE_URL`、`_EMBEDDING_API_KEY`、`_EMBEDDING_TIMEOUT_SECONDS`、`_EMBEDDING_QUERY_TIMEOUT_SECONDS`、`_EMBEDDING_MIN_SIMILARITY`，前缀为 `OLLAMA` 或 `QWEN`。默认模型分别为 `qwen3-embedding:0.6b`、`text-embedding-v4`；查询超时分别为 3/5 秒，索引超时为 10/15 秒，相似度阈值均为 `0.45`。

### 执行、记忆与学习

| 环境变量 | 默认值与含义 |
| --- | --- |
| `MAX_STEPS` / `AGENT_TIMEOUT_SECONDS` | `15` / `120` 秒，Agent 总步骤及耗时限制 |
| `REQUEST_TIMEOUT_SECONDS` / `MAX_CONCURRENT_REQUESTS` | `120` 秒 / `8`，请求超时及并发准入；过载返回 503 和 `Retry-After: 1` |
| `TASK_ENABLED` / `TASK_MAX_SEARCH_CALLS` | `true` / `6`，启用编排及搜索、网页读取合计上限 |
| `TASK_MAX_STALE_ROUNDS` / `TASK_MAX_REPLANS` | `2` / `1`，停滞阈值和重规划上限 |
| `REFLECTION_ENABLED` / `REFLECTION_MAX_STALE_ROUNDS` | `true` / `2`，检索反思开关和停滞阈值 |
| `REFLECTION_MAX_HINTS` / `REFLECTION_SIMILARITY_THRESHOLD` | `2` / `0.72`，反思提示次数和相似度阈值 |
| `ACTIVE_TIMEOUT_HOURS` / `RETENTION_DAYS` | `12` 小时 / `7` 天，活跃会话窗口和会话、轨迹清理保留期 |
| `RECENT_TURNS` / `MAX_RECALLED_TURNS` / `MIN_RELEVANCE` | `6` / `4` / `0.30`，近期轮次、历史召回轮次及相关性阈值 |
| `SUMMARY_TIMEOUT_SECONDS` / `MAX_TOOL_RESULT_BYTES` | `15` 秒 / `16000` 字节，摘要超时及单条工具结果上限；联网时上限至少为 1024 |
| `MEMORY_LEARNING_ENABLED` / `MEMORY_EXTRACT_TIMEOUT_SECONDS` | `true` / `15` 秒，记忆学习开关及抽取超时 |
| `PERSONA_ENABLED` / `PERSONA_LEARNING_ENABLED` | 均为 `true`，资料注入及自动学习开关 |
| `PERSONA_BUDGET_RATIO` / `PERSONA_TIMEOUT_SECONDS` | `0.25` / `15` 秒，资料预算占比及学习超时 |
| `SKILLS_ENABLED` / `SKILL_LEARNING_ENABLED` | 均为 `true`，文件技能及技能学习开关 |
| `SKILL_BUDGET_RATIO` / `SKILL_MIN_EXPERIENCES` | `0.25` / `3`，技能目录预算占比和最低学习经验数 |
| `SKILL_TIMEOUT_SECONDS` / `SKILL_EXPERIENCE_RETENTION_DAYS` | `30` 秒 / `30` 天，技能学习超时和经验保留期 |
| `MAX_RUN_MODEL_CALLS` / `MAX_RUN_TOKENS` | 默认 `0`，单次运行调用次数和 Token 上限，零表示关闭该限制 |
| `MAX_RUN_COST` / `MAX_DAILY_COST` | 默认 `0`，单次运行和每日费用上限，零表示关闭该限制 |

费用限制启用时，必须为所有启用的聊天模型显式配置每百万输入、输出 Token 的价格；本地模型也应显式填 `0`。币种由 TOML 的 `[budgets].currency` 配置，默认 `USD`，价格按实际供应商费率填写。

每次聊天补全（包括摘要和后台学习）发送前，账本原子预留完整上下文及最大输出额度，再按供应商 `usage` 结算；缺少用量、网络错误或取消时保守保留预留值。重启不会重置额度，历史未知价格也不会默认为零。统计见运行详情和 `/api/usage`；预算不包含向量模型、搜索服务、主机或硬件费用。

## 启动流程与数据目录

1. `create_app` 加载配置并校验密钥、预算、路径与模型参数，建立日志、模型客户端、工具注册表和各存储服务。
2. 生命周期启动时获取数据库、工作区和资料目录的系统文件锁，初始化 SQLite，恢复中断运行并清理过期会话。
3. 按开关启动记忆抽取、资料学习、技能学习、向量索引和定期清理任务；初始化并恢复技能计划，启动调度及执行队列。
4. 浏览器通过会话 API 提交消息，服务组织上下文，执行规划及工具循环，保存检查点、验收结果、用量和最终回复。
5. 关闭时停止调度与后台任务，取消工作并等待未完成的 SQLite 写入结束，关闭 HTTP 客户端及日志，最后释放状态所有权。

| 默认位置 | 保存内容 |
| --- | --- |
| `data/sessions.sqlite3` | 会话、运行、检查点、执行账本、长期记忆、学习任务、计划及用量等持久化状态 |
| `data/persona/` | 用户资料与助手设定等文件 |
| `workspace/` | 工具读写的工作区及任务交付物 |
| `workspace/skills/<name>/SKILL.md` | 文件技能；YAML 头包含与目录一致的 `name` 及 `description`，正文为执行说明 |
| `logs/` | 应用日志、完整模型输入输出、请求流程日志 |

文件工具提供 `list_files`、`read_file`、`write_file`，路径限制在工作区内，读写各有 100 KB 上限，资料目录受保护。技能目录修改在后续聊天请求中发现，无需重启；提示词模板缓存于应用实例，修改后需要重启。

模型日志、流程日志及数据库检查点可能包含完整聊天、文件内容和工具参数，需作为私人数据保存。日志按每份 5 MB、3 个备份轮转。

## 页面与接口

| 页面 | 用途 |
| --- | --- |
| `/` | 聊天、选择模型、恢复会话 |
| `/runs` | 查看运行进度、取消、审批、核实工具效果及继续执行 |
| `/memories` | 管理长期记忆，按完整或部分会话 ID 搜索历史、分页查看并继续会话 |
| `/persona` | 查看和管理用户资料、助手设定 |
| `/skills` | 浏览文件技能 |
| `/schedules` | 创建、编辑、暂停、启用、删除和立即执行技能计划，查看执行历史 |

### 会话与验收

主要接口为 `POST /api/sessions`、`GET/DELETE /api/sessions/{session_id}`、`POST /api/sessions/{session_id}/chat`。会话聊天请求示例：

```json
{
  "client_message_id": "替换为唯一的 UUID",
  "model": "ollama",
  "content": "创建 result.json，内容为 count 等于 3 的 JSON 对象",
  "acceptance": {
    "files": {
      "result.json": {
        "json_schema": {
          "type": "object",
          "properties": {"count": {"const": 3}},
          "required": ["count"]
        }
      }
    }
  }
}
```

`acceptance` 可省略；支持回复的 `response_schema`、`response_contains`，以及工作区相对路径文件的 `exists`、`equals`、`contains`、`json_schema`。Schema 仅允许本地片段引用；文本比较归一化换行，产物哈希使用原始字节。缺失、错误、不可读或超大文件均不能通过验收。

验收失败保存为 `acceptance_failed`，任务标记部分完成或失败。相同消息 ID 的已保存结果用于幂等重试，修复任务应提交新 ID；进行中或失败的重复请求可能返回 409。恢复与缓存结果仍会检查当前文件。没有契约时，基础验证只检查输出非空、未截断等条件，不能证明任意自然语言任务已经正确完成；文件检查也只证明验收时观察到的状态。

历史列表：`GET /api/sessions?session_id=片段&limit=50&offset=0`；完整轮次分页：`GET /api/sessions/{session_id}/history?limit=100&offset=0`。保留了兼容的无状态 `POST /api/chat`，但启用工具政策或单次运行预算时，应使用会话接口。

### 审批、核实与继续执行

运行挂起时，聊天或恢复接口返回 HTTP 202，带 `run_id` 和 `status`。控制接口为：

```text
POST /api/sessions/{session_id}/runs/{run_id}/cancel
POST /api/sessions/{session_id}/runs/{run_id}/approve
POST /api/sessions/{session_id}/runs/{run_id}/reconcile
POST /api/sessions/{session_id}/runs/{run_id}/resume
```

审批体示例为 `{"execution_id":"1:0"}`，仅批准该条记录的工具和参数。未知效果经核实已完成后提交 `{"execution_id":"1:0","result":"{\"saved\":true}"}`；确认未发生效果后提交 `{"execution_id":"1:0","not_executed":true}`。审批及核实后仍需调用 `resume`。

重启后原运行中的请求标为中断；未知工具效果不会自动重放，取消也不会撤销已完成的副作用。同一会话的新消息应等待未完成运行结束或取消。

工具默认允许；可在自定义 TOML 中设置顺序规则，最后匹配的规则生效：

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

路径规则基于规范化工作区相对路径，考虑符号链接和 Windows 大小写，原有目录保护仍有效。这些是本地操作控制，不构成多用户授权体系。

### 技能计划

支持单次、至少 60 秒的固定间隔及每日计划，默认时区为 `Asia/Shanghai`。每次读取技能最新内容并创建独立会话，自动计划指令不进入记忆、资料或技能学习。审批仍在运行页面处理，结果保存在本地，不自动发送外部通知。

停止期间不执行；重启后错过多次的计划合并补跑一次。同计划已有排队或运行任务时不重复入队，失败不自动重试。暂停、编辑或删除会取消排队任务，正在运行的任务继续，删除计划仍保留历史。

接口入口为 `GET/POST /api/schedules`、`PUT/PATCH/DELETE /api/schedules/{id}`、`POST /api/schedules/{id}/trigger` 和 `GET /api/schedules/runs`，详细字段与时间处理见[定时任务文档](docs/schedules.md)。

## 容器部署与运维

仓库提供非 root、单工作进程镜像、命名状态卷、就绪探针及 40 秒停机宽限。但当前 `compose.yaml` 没有传入远程密钥，也没有覆盖默认 Qwen 和搜索开关；首次运行需补充配置。

例如创建 `compose.local.yaml`，使用宿主机 Ollama：

```yaml
services:
  xclaw:
    environment:
      DEFAULT_MODEL: ollama
      SEARCH_ENABLED: "false"
      DEFAULT_EMBEDDING: none
```

```bash
docker compose -f compose.yaml -f compose.local.yaml up --build -d
docker compose -f compose.yaml -f compose.local.yaml logs -f
```

基础 Compose 已通过 `host.docker.internal` 配置宿主机 Ollama 地址；宿主机模型服务必须允许容器访问。使用远程模型时，在覆盖文件的 `environment` 或 `env_file` 中显式传入密钥和模型选择；Compose 的 `.env` 插值文件不会自动把所有变量注入容器。

服务端口仅绑定宿主机回环地址，状态卷挂载至 `/state`。同一套状态只运行一个工作进程；独立副本需独立状态目录及固定用户路由。

`/health/live` 检查进程，`/health/ready` 检查启动状态、数据库结构和后台任务存活。备份前停止服务；在能访问相同状态目录且配置一致的环境执行：

```bash
python -m x_claw.ops backup --destination /backups/xclaw-backup
python -m x_claw.ops restore --source /backups/xclaw-backup --destination /restore/xclaw-new
```

备份拒绝活动状态、符号链接和重叠目标；恢复校验清单哈希与 SQLite 完整性，只发布到新的目录，不覆盖旧状态。容器部署应挂载备份目录，并从容器环境执行或先将状态复制到对应运维环境。

恢复后设置 `SESSION_DATABASE=/restore/xclaw-new/sessions.sqlite3`、`PERSONA_DIR=/restore/xclaw-new/persona`、`TOOL_ROOT=/restore/xclaw-new/workspace`，重启并检查就绪状态、历史会话及一个产物。升级流程为停止、备份、更新、启动、检查及离线回归；失败时用旧版本和恢复到新目录的备份回滚。

## 测试、评测与扩展

离线测试使用模拟模型，无需真实模型服务：

```bash
python -m tests.run_all
python -m evals run --gate evals/policies/offline.json --experiment-dir logs/offline-experiment --output logs/offline-report.json
node tests/web/test_history_ui.mjs
```

Node 命令用于历史页面交互回归，无需 npm 依赖。CI 在 Linux / Windows、Python 3.11 / 3.13 上运行测试及离线评测，并检查容器构建。

真实模型回归需先配置模型及费用，会实际消耗供应商用量：

```bash
python -m evals run --mode live --model qwen --cases evals/live_cases --repeat 3 --gate evals/policies/live.json --experiment-dir logs/live-experiment --output logs/live-report.json
python -m evals run --mode live --model ollama --cases evals/persona_cases --repeat 3 --gate evals/policies/persona.json --experiment-dir logs/persona-experiment
python -m evals compare logs/baseline/summary.json logs/candidate/summary.json
```

真实评测在隔离工作区运行；通用 Agent 评测关闭自动学习，资料评测则通过独立数据库、资料目录和生产聊天 API 验证后台学习。报告提供验证项、用量、失败轨迹及提示词与数据快照。离线测试通过不代表真实模型通过，单次诊断也不代表稳定性；多模型分阶段上线验证见[评测流程](evals/workflows/README.md)。

| 目录 | 职责 |
| --- | --- |
| `x_claw/config/` | TOML 配置、环境变量覆盖和校验 |
| `x_claw/models/`、`x_claw/tools/` | 模型客户端、用量账本及工具注册与执行 |
| `x_claw/agent/`、`x_claw/context/` | ReAct、任务编排、执行恢复、验收及上下文预算 |
| `x_claw/memory/`、`x_claw/persona/` | 会话、长期记忆、资料及后台学习 |
| `x_claw/skills/`、`x_claw/scheduling.py` | 文件技能、技能学习及持久化调度 |
| `x_claw/web/` | FastAPI 组装、页面及 HTTP 接口 |
| `x_claw/prompts/templates/` | Jinja2 提示词模板，修改后需重启 |
| `tests/`、`evals/`、`docs/` | 测试、评测数据和设计说明 |

新增工具时定义参数 Schema 和异步处理函数，通过 `ToolRegistry` 在应用组装阶段注册；参数按 Schema 校验，处理函数返回可 JSON 序列化结果。新增技能放入工作区技能目录，新增提示词集中在模板目录维护。
