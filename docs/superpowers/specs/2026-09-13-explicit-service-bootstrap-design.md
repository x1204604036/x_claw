# 显式服务启动设计

## 目标

用一条显式的启动组合路径替代隐式的领域运行时生命周期。
系统开始提供请求服务前，必须创建全部已配置的 Provider。
Router 通过直接导入已安装的服务门面使用服务。

## 架构

新增 `ApplicationServices` 数据类，集中承载配置、存储、注册表、
Provider 管理器、检索组件、工具和编排服务。

新增 `application.bootstrap.build_services(config_path, provider_factory)`。
它按以下显式顺序创建依赖图：

1. 加载并校验 `AppConfig`，然后配置日志。
2. 初始化 SQLite 存储并恢复中断工作。
3. 创建 Agent 注册表。
4. 创建 `ProviderManager`，预加载每个已配置的 `(provider, model)`。
5. 创建检索组件和工具注册表。
6. 创建路由、任务、收件箱、单轮执行、多 Agent 与会话服务。
7. 返回一个完整的 `ApplicationServices` 实例。

`application.services` 提供一个稳定的 `services` 服务门面。它支持
`install(ApplicationServices)`、供测试使用的 `reset()` 以及各依赖属性。
服务尚未安装时访问属性会抛出专用的初始化异常。仅在
`build_services()` 成功返回后才执行安装，因此消费者不会看到不完整的依赖图。

## 启动入口与消费者

`webapp.app.create_app()` 在构建 Router 之前显式调用 `build_services()`，
随后调用 `services.install(...)`。CLI 和 API 入口使用相同的启动函数。

Router 导入稳定的服务门面：

```python
from ...application.services import services

await services.conversations.chat(...)
```

Router 不再导入领域专用的 `get_runtime()` 或 `get_config()`。
稳定门面可避免直接导入单个服务变量导致的旧引用绑定问题。

## 移除范围

移除 `_domains`、`resolve_domain`、`configure`、`initialize`，以及仅用于
暴露 `get_runtime()` 的运行时模块。将配置、Agent、Provider、存储、工具、
检索和记忆模块的构建逻辑迁移到显式启动函数中。

## 失败处理与测试

配置、存储或 Provider 构建失败时，`build_services()` 直接传播异常并阻止应用启动。
构建失败不会替换已安装的服务门面。重复安装和安装前访问必须显式失败。

测试覆盖构建顺序、全模型预加载、服务门面的安装与重置行为、应用与 CLI 共用的
启动路径，以及现有 Router 行为。
