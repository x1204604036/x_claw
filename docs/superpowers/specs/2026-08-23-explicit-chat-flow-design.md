# 显式对话流程架构设计

## 目标

让中级开发者从 HTTP 请求入口开始，能够按源码顺序直接读出完整业务流程，不再通过 `runtime`、`container` 或动态执行门面寻找真实依赖。

## 设计原则

- 一个 Python 进程只运行一个 x_claw 应用。
- 配置在进程启动时从默认配置文件和环境变量读取一次；`create_app(config_path)` 只保留为测试兼容入口。
- 长生命周期对象在 `dependencies.py` 中以有业务含义的名字初始化，例如 `session_service`、`model_service`、`conversation_service`。
- 路由和 Service 直接导入命名实例，不出现 `runtime.container.xxx`。
- 请求数据使用局部变量显式传递；Session、历史、意图、Agent、模型、记忆、工具和结果均有清楚的变量名。
- 不把 Session、当前模型、当前 Agent 或请求任务放进全局可变状态。
- 保留线程安全全局 Logger，但 Logger 不再通过 Runtime 查找。

## 启动与依赖

`dependencies.py` 是唯一基础设施初始化入口。它创建配置、数据库、Store、AgentRegistry、ProviderManager、ToolRegistry、MemoryContextLoader、ConversationService 和 RequestTaskService，并导出命名实例。

生产启动只初始化一次。测试兼容的重新初始化会替换模块中的命名实例，因此业务函数在执行处直接导入所需实例，不在模块加载时复制旧引用。项目不再支持同一进程同时运行两套不同 workspace 的 FastAPI 应用。

## HTTP 请求流程

中间件只负责 request_id、耗时、请求/响应日志和异常日志，不绑定 Runtime 上下文。

`chat.py` 的单 Agent 流程按以下顺序显式展开：

1. 从请求体读取 `session_id`。
2. 没有 `session_id` 时调用 `session_service.create()`。
3. 使用 `session_service.get_history(session_id)` 加载历史上下文。
4. 从请求读取 provider/model 选择。
5. 构造 `ChatCommand`。
6. 调用 `request_task_service.create()` 保存可取消的 asyncio Task。
7. 调用 `conversation_service.chat()` 并等待结果。
8. 返回 answer、session_id、run_id、trace 和日志路径。

流式接口使用相同步骤，只额外创建 SSE channel 和监听器。取消接口直接调用 `request_task_service.cancel(request_id)`。

## Conversation 与 Agent/ReAct

`ConversationService.chat()` 按以下顺序显式展开：

1. `intent = intent_service.detect(message)`。
2. 显式 Agent 选择覆盖意图结果。
3. `agent = agent_service.get(agent_name)`。
4. `provider = model_service.get(provider_name, model_name)`。
5. `memory_context = memory_service.load(...)`。
6. `conversation = ConversationTurn(...)` 实例化本轮对话对象。
7. `result = await conversation.execute()`。

`ConversationTurn.execute()` 负责上下文裁剪、摘要、记忆、Skill、ToolExecutor、预算和持久化。真正的模型工具循环使用变量名 `react_agent`，类名改为 `ReActAgent`；旧 `AgentRuntime` 仅在兼容导出中保留一个别名，不再出现在正式流程。

## 模型与降级

`model_service` 缓存 `(provider, model)` 对应的 Provider 实例。一次 Run 的模型选择使用局部变量，不修改全局默认模型。后续自动降级通过 `model_service.next_fallback()` 取得下一个 Provider，并只替换当前 ConversationTurn 的 `provider`。

## 日志

`configure_logging(log_dir)` 在依赖初始化时设置全局日志中心。`system_logger`、`audit_logger` 和 `model_logger` 直接使用该中心，不引用 Runtime。JSONL、北京时间、脱敏、代码文件/函数/行号和线程安全保持不变。

## 错误处理

- Session 不存在返回 404；请求字段或配置选择错误返回 400。
- 用户取消返回 409，并将运行状态持久化为 cancelled。
- Provider、Tool 或预算异常由 ConversationTurn 记录 run.failed 后向路由传播。
- SSE 客户端断开遵循当前 detach/cancel 策略。

## 删除与兼容边界

- 删除正式流程中的 `runtime`、`RuntimeContext`、`RuntimeProxy` 和 `ApplicationContainer`。
- CLI 只保留启动 Web 服务的一条命令；旧管理命令不再作为正式接口。
- 底层 `execute_turn()` 和 `execute_multi_run()` 可暂时保留用于现有单元测试，但新代码只能调用 ConversationService。

## 验证

- 架构测试确保 `webapp/`、`application/`、`observability/` 正式流程没有 `runtime.`。
- 路由测试覆盖 Session 复用、新 Session 创建、历史传入、请求取消和流式输出。
- Conversation 测试覆盖意图、显式 Agent 覆盖、模型选择、记忆加载和 ReAct 调用。
- 保留全部持久化、Tool、Memory、日志、模型协议及多 Agent 回归测试。
