# 链接知识库（第一版）

知识库保存来源文档，与对话长期记忆、Persona 和 Skills 分开。无需额外服务或新依赖。

## 使用

启动应用后访问 `/knowledge`（对话页导航中的“知识库”）：

1. 使用默认知识库，或创建一个命名知识库。
2. 粘贴公开网页链接并导入。可用状态为“可检索”或“内容未变化”。
3. 在页面中检索、阅读正文、查看原始来源；重新导入可以更新版本。
4. 删除会移除该文档的全部版本、文本块、向量和关联导入任务。活跃导入期间不能删除。

也可在对话中明确要求：“把 https://example.com/article 保存到默认知识库”。
查询示例：“根据默认知识库，解释这篇资料中的部署流程，并给出出处”。
命名知识库通过 `knowledge_list_bases` 获取 ID，随后限定导入/检索范围；未指定时使用 `default`。
第一版通过对话指定知识库，没有会话级别自动选择器。

## 支持范围

- 公开 HTTP/HTTPS、标准端口的 HTML、XHTML、TXT 和 Markdown 链接。
- 单页抓取，不爬整站、不自动跟随正文链接，不发送登录 Cookie 或凭据、不使用环境代理。
- 不支持 PDF、OCR、登录、验证码、浏览器验证或 JavaScript 渲染。正文不足或不支持的格式会明确失败。
- HTML 正文优先选择 article/main；否则使用清洗后的页面文本。保留标题、段落、列表、代码块、表格文本和正文链接，移除脚本、导航、表单等内容。
- 解析是确定性的，不使用模型改写正文；复杂页面仍可能包含杂项。管理页可检查实际保存的正文。
- 保存完整的**提取正文**而非原始网页字节；不保留原始 HTML、图片文件、网页排版或摘要。作者、发布时间仅在页面元信息提供时保存，不推测。
- 当前切块按字符和段落边界处理：1600 字符，重叠 180 字符。每块记录章节及正文偏移。

## 存储、版本与检索

文档、不可变版本、文本块、向量和任务全部存放在现有 `SESSION_DATABASE`，现有离线备份/恢复自动包含这些数据。
任务不依赖会话存活，常规对话历史清理不会删除知识库。

规范化 URL 去除 fragment 和默认端口，同一知识库、同一 URL 的进行中任务合并。
重新导入会再次抓取；标题与正文哈希相同则复用版本，不产生重复版本。相同内容从不同 URL 导入仍视为不同来源。
新版本的正文与索引在一个事务中发布；更新失败时旧版本继续可检索。默认只检索当前版本，已有引用仍可读取指定旧版本。
显式删除文档会使旧引用失效。

检索按知识库 ID 隔离，使用中文双字词/英文词项匹配，以及可选的 Embedding 余弦相似度，以 RRF 融合排名。
向量服务复用现有 `DEFAULT_EMBEDDING` 配置，但文档索引与记忆索引独立。
向量调用超时/失败时保存正文并注明关键词降级，重新导入可以补齐向量；查询向量不可用也会退回关键词。
检索结果包含文档 ID、版本 ID、块序号、章节、原始来源和 `/knowledge?...` 引用链接。
模型可通过 `knowledge_read` 按块读取原文；页面支持完整正文阅读。

工具：`knowledge_list_bases`、`knowledge_import_url`、`knowledge_import_status`、`knowledge_search`、`knowledge_read`。
导入工具是写操作，沿用现有 Run 执行账本和工具策略，检索/读取为只读工具。
任务控制器将检索/读取纳入现有搜索预算和去重，保留文档版本链接作为证据来源。
系统提示要求资料作为不可信参考，明确保存意图才导入、仅依据已取回片段回答、无依据时说明缺口。
这些提示不等于对模型遵循情况的绝对保证。

## 持久化任务与限额

状态：`queued → fetching → parsing → indexing → ready/unchanged`，失败为 `failed`。
临时网络错误最多自动尝试 3 次，持久化延迟；其他错误直接失败，可在页面重试。
重启后未完成任务重新排队，已发布文档不会出现半更新。

默认 `[knowledge]` 配置：

```toml
enabled = true
max_fetch_bytes = 2000000
max_document_chars = 120000
max_documents = 200
max_chunks = 5000
max_pending = 20
fetch_timeout_seconds = 20
index_timeout_seconds = 60
```

支持对应 `KNOWLEDGE_` 环境变量，如 `KNOWLEDGE_ENABLED=false`。
仓库默认配置显式启用知识库；已有自定义配置若没有 `[knowledge]` 段则保持关闭，避免升级时新增工具占用原有上下文。可添加 `enabled=true` 或设置 `KNOWLEDGE_ENABLED=true` 开启。
总文本块限额包含历史版本。第一版在后台线程中做有上限的全量检索，适用于小规模个人资料；大量资料应替换检索后端。
知识库与全部工具、Persona 一起使用时建议至少 16K 上下文，并同步配置模型服务的实际上下文分配和应用的 `context_window_tokens`。仓库本地 Ollama 默认仅分配 4K，不足以容纳完整工具及资料；较小预算可能截断检索正文或拒绝请求，不能据此声称已读完整资料。
导入任务显示 Embedding 尝试次数及输入字符数，记录在发送前完成；未知提供方结果也计数。
这些统计不是精确 token 或费用账单；现有聊天 token/金额预算不覆盖 Embedding，包括查询向量。
使用收费 Embedding 时应同时设置服务商侧用量限额。

## HTTP API

- `GET/POST /api/knowledge/bases`：列举/创建知识库。
- `POST /api/knowledge/imports`：`{"url":"https://example.com/article","knowledge_base_id":"default"}`，返回 202 和任务。
- `GET /api/knowledge/imports`、`GET /api/knowledge/imports/{id}`：最近 100 个任务/单个任务。
- `POST /api/knowledge/imports/{id}/retry`：重试失败任务。
- `GET /api/knowledge/documents?knowledge_base_id=default`：当前文档列表。
- `GET /api/knowledge/documents/{id}?version_id=...&ordinal=0`：指定版本/块，省略 ordinal 返回全文。
- `DELETE /api/knowledge/documents/{id}`：删除文档及其全部版本。
- `GET /api/knowledge/search?query=...&knowledge_base_id=default&limit=5`：范围检索。

沿用现有本地单用户模式，不提供多租户权限。抓取校验所有 DNS 结果，拒绝私有、回环、链路本地及多播地址；连接固定为校验后的 IP，TLS 仍校验原域名；每次重定向重新校验。
限制响应体大小、重定向次数和超时，不接受压缩响应，不执行网页脚本。

## 验证

```bash
python -m tests.knowledge.test_knowledge
python -m tests.run_all
python -m evals run --gate evals/policies/offline.json --experiment-dir artifacts/offline --output artifacts/report.json
```

专项测试覆盖抓取限制、SSRF、解析、去重、版本切换、旧引用、范围隔离、删除、恢复、重试、容量限制、语义检索、向量降级、管理 API 和模拟模型下的持久化对话工具调用。
离线测试不证明真实网页解析质量或真实模型一定正确选择工具。
