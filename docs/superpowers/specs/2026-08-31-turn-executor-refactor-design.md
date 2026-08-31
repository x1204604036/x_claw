# Turn Executor 重构设计

## 目标

在不改变单 Agent、多 Agent、Web 流式、CLI 兼容入口、Memory、Skill、Tool、预算、模型回退和 Inbox 行为的前提下，消除 `ConversationService -> ConversationTurn -> execute_turn` 的参数透传链。

## 当前问题

- `execute_turn()` 同时接收稳定基础设施、业务输入、运行元数据、回调和多 Agent 预算，共约 32 个参数。
- `AgentContext` 已经聚合部分输入，但 `ConversationTurn.execute()` 又将其拆开逐项传递。
- `ConversationService` 和 `ConversationTurn` 通过函数内导入读取全局依赖，调用签名短但依赖不透明。
- `AgentContext` 位于 `agents` 层，却包含 Intent、ModelSelection、Request、Session 等应用层概念，并以 `Any` 避免循环依赖。
- Memory 既可在 `ConversationService` 预加载，也可在 `execute_turn` 内加载，责任重复。

## 目标结构

### `TurnRequest`

应用层已经解析完成的一次单 Agent 运行输入：Session、Request、Query、History、Agent、Provider、Fallback、Intent、ModelSelection、Followup 和交互来源。

### `TurnHooks`

外部交互回调：文本流、运行事件、Tool 审批、Steer 消费和取消原因消费。

### `RunLineage` 与 `BudgetScope`

分别封装多 Agent Worker 的父子 Run 信息，以及本轮预算/聚合预算。两者合并在 `TurnOptions` 中，普通单 Agent 使用默认值。

### `TurnExecutor`

构造函数接收稳定依赖：配置、SessionStore、RunStore、MemoryStore、SummaryStore、ToolRegistry 和 MemoryExtractor。`execute(request, hooks, options)` 负责当前 `execute_turn` 的完整行为。

### `ConversationService`

构造函数显式接收配置、Agent Registry、Intent Service、Provider Manager、Agent Inbox 和 TurnExecutor。`chat()` 只解析业务选择、构建 `TurnRequest/TurnHooks` 并调用 TurnExecutor。

## 调用链

```text
Web/CLI
  -> ConversationService.chat(command, history, request_id, hooks...)
  -> TurnRequest + TurnHooks
  -> TurnExecutor.execute(request, hooks, options)
  -> AgentLoop
```

多 Agent Worker 直接构造 `TurnRequest`，并通过 `TurnOptions(lineage=..., budget=...)` 调用同一个 TurnExecutor。

## 兼容策略

- 保留 `execute_turn()` 作为测试和旧导入的薄兼容函数，但其内部只构造临时 `TurnExecutor` 和结构化参数；新生产代码不调用它。
- 移除未被生产代码使用的 `AgentContext`，统一使用应用层 `TurnRequest`。
- 删除 `ConversationTurn` 生产调用；如无剩余使用则移除该类。

## 行为约束

- Run、Message、Event、日志内容和顺序保持不变。
- 单 Agent 的 Memory 检索移动到 TurnExecutor，ConversationService 不预加载 Memory。
- Followup 只由 TurnExecutor 追加并持久化一次，避免同时存在于预修改 History 和独立参数中。
- Web 流式、Tool 审批、Steer、取消原因和模型 fallback 保持原行为。
- Multi-Agent 的 Run lineage 与 aggregate budget 保持原行为。

## 测试策略

- 架构测试验证 `ConversationService` 构造注入、生产代码不再实例化 `ConversationTurn`、TurnExecutor 的三对象调用契约。
- 单轮集成测试验证 Memory、Skill、Tool、模型回退、Steer 和取消。
- 多 Agent 测试验证子 Run 层级与聚合预算。
- Web API 测试验证流式和 Session 行为。
- 最终运行完整 unittest 套件。
