# 显式服务启动实施计划

> **供代理执行：** 必须使用 `superpowers:subagent-driven-development`（推荐）或 `superpowers:executing-plans` 逐任务执行。本计划使用复选框跟踪。

**目标：** 用显式构建的服务图和稳定服务门面替代隐式领域运行时缓存。

**架构：** `application.bootstrap.build_services()` 负责按固定顺序创建全部依赖并返回 `ApplicationServices`。`application.services.services` 只安装和暴露完整服务图，Router、CLI 与 API 直接导入该门面，不再调用各类 `get_runtime()`。

**技术栈：** Python 3.12、FastAPI、SQLite、`unittest`。

**规范：** `docs/superpowers/specs/2026-09-13-explicit-service-bootstrap-design.md`

## 全局约束

- Provider 创建必须发生在启动构建期，且对每个配置的 `(provider, model)` 预加载一次。
- 启动期不得发起模型推理、远端模型预热或允许客户端提供连接凭据。
- 服务图构建失败不得覆盖已经安装的服务图。
- 不提交代码；保留工作区中与本任务无关的现有改动。

---

### 任务 1：服务门面

**文件：**
- 新建：`src/x_claw/application/services.py`
- 新建：`tests/test_application_services.py`

**接口：**
- 产出：`ApplicationServices`、`ServicesNotInstalledError`、`ServicesAlreadyInstalledError` 和模块级 `services`。
- `services.install(value: ApplicationServices) -> None` 仅接受完整服务图。
- `services.reset() -> None` 仅供测试和受控重启使用。

- [ ] **步骤 1：编写失败测试**

```python
def test_services_rejects_access_before_installation(self):
    from x_claw.application.services import ServicesNotInstalledError, services

    services.reset()
    with self.assertRaises(ServicesNotInstalledError):
        _ = services.config

def test_services_keeps_stable_import_and_exposes_installed_value(self):
    from x_claw.application.services import ApplicationServices, services

    services.reset()
    value = ApplicationServices(config=object())
    services.install(value)
    self.assertIs(services.config, value.config)
```

- [ ] **步骤 2：运行测试并确认失败**

运行：`.venv/bin/python -m unittest tests.test_application_services`

预期：失败，原因是 `x_claw.application.services` 尚不存在。

- [ ] **步骤 3：实现最小门面**

```python
class ServiceFacade:
    def install(self, value: ApplicationServices) -> None: ...
    def reset(self) -> None: ...
    @property
    def config(self) -> AppConfig: ...

services = ServiceFacade()
```

`ApplicationServices` 包含后续 Router、CLI、API 需要的所有已构建依赖；属性访问在未安装时抛出 `ServicesNotInstalledError`，重复安装抛出 `ServicesAlreadyInstalledError`。

- [ ] **步骤 4：运行测试并确认通过**

运行：`.venv/bin/python -m unittest tests.test_application_services`

预期：通过。

### 任务 2：显式组合根

**文件：**
- 新建：`src/x_claw/application/bootstrap.py`
- 修改：`tests/test_application_runtime.py`
- 修改：`tests/test_webapp_architecture.py`

**接口：**
- 消费：任务 1 的 `ApplicationServices`。
- 产出：`build_services(config_path: str | Path | None = None, *, provider_factory=create_provider) -> ApplicationServices`。

- [ ] **步骤 1：编写失败测试**

```python
def test_build_services_preloads_every_configured_model(self):
    created = []
    result = build_services(config_path, provider_factory=factory)
    self.assertEqual(created, [("qwen", "model-a"), ("qwen", "model-b")])
    self.assertIs(result.models.get("qwen", model="model-a"), result.models.get("qwen", model="model-a"))
```

- [ ] **步骤 2：运行测试并确认失败**

运行：`.venv/bin/python -m unittest tests.test_application_runtime`

预期：失败，原因是 `build_services` 尚不存在。

- [ ] **步骤 3：实现显式构建**

在 `build_services()` 内依次调用 `AppConfig.load`、`configure_logging`、`Database.initialize`、中断恢复、`AgentRegistry`、`ProviderManager`、检索组件、`build_tool_registry`、`TurnExecutor`、`MultiAgentExecutor` 与 `ConversationService`。将所有产物填入 `ApplicationServices` 并返回；函数本身不得安装门面。

- [ ] **步骤 4：运行测试并确认通过**

运行：`.venv/bin/python -m unittest tests.test_application_runtime tests.test_webapp_architecture.ProviderManagerTest`

预期：通过。

### 任务 3：Web 入口和 Router 迁移

**文件：**
- 修改：`src/x_claw/webapp/app.py`
- 修改：`src/x_claw/webapp/routers/chat.py`
- 修改：`src/x_claw/webapp/routers/catalog.py`
- 修改：`src/x_claw/webapp/routers/knowledge.py`
- 修改：`src/x_claw/webapp/routers/records.py`
- 修改：`tests/test_api.py`
- 修改：`tests/test_webapp_architecture.py`

**接口：**
- 消费：`build_services()` 与稳定 `services` 门面。
- 产出：Web 创建过程不再调用 `configure()`、`initialize()` 或任意 `get_runtime()`。

- [ ] **步骤 1：编写失败测试**

```python
def test_create_app_installs_explicit_service_graph(self):
    app = create_app(config_path, provider_factory=factory)
    self.assertIs(services.conversations, app.state.services.conversations)
```

- [ ] **步骤 2：运行测试并确认失败**

运行：`.venv/bin/python -m unittest tests.test_api tests.test_webapp_architecture`

预期：失败，原因是 `create_app()` 尚未安装显式服务图。

- [ ] **步骤 3：实现入口与 Router 访问方式**

`create_app()` 显式构建、安装并在 `app.state.services` 保存同一个服务图。四个 Router 仅导入 `services` 并读取所需属性；删除 Router 中全部 `get_runtime()`、`get_config()` 导入和调用。

- [ ] **步骤 4：运行测试并确认通过**

运行：`.venv/bin/python -m unittest tests.test_api tests.test_webapp_architecture`

预期：通过。

### 任务 4：CLI、API 与旧运行时清理

**文件：**
- 修改：`src/x_claw/cli.py`
- 修改：`src/x_claw/api.py`
- 修改：所有仍导入 `*.runtime.get_runtime` 的生产文件
- 删除：`src/x_claw/runtime/lifecycle.py`、`src/x_claw/runtime/config.py` 及仅暴露运行时单例的领域 `runtime.py` 文件
- 修改：`src/x_claw/runtime/__init__.py`、相关测试

**接口：**
- 消费：任务 1、2 的 `services` 与 `build_services()`。
- 产出：生产代码中不再存在 `resolve_domain`、`configure`、`initialize` 或 `get_runtime` 的调用。

- [ ] **步骤 1：编写失败测试**

```python
def test_cli_bootstraps_services_before_running_command(self):
    exit_code = main(["--config", str(config_path), "multi", "hello"] )
    self.assertEqual(exit_code, 0)
    self.assertIsNotNone(services.models)
```

- [ ] **步骤 2：运行测试并确认失败**

运行：`.venv/bin/python -m unittest tests.test_cli_multi_agent tests.test_domain_runtime`

预期：失败，原因是 CLI 和旧测试仍依赖旧生命周期 API。

- [ ] **步骤 3：迁移入口并删除旧机制**

CLI/API 在入口显式构建并安装服务；业务模块只从 `application.services` 导入稳定门面。将旧领域运行时测试替换为 bootstrap 与门面测试，删除无调用者的运行时模块和导出。

- [ ] **步骤 4：运行迁移测试并确认通过**

运行：`.venv/bin/python -m unittest tests.test_cli_multi_agent tests.test_application_services tests.test_application_runtime`

预期：通过。

### 任务 5：完整回归与文档核对

**文件：**
- 修改：`docs/codebase-guide.md`（仅当其中仍描述旧生命周期时）
- 验证：`tests/`

- [ ] **步骤 1：搜索旧生命周期引用**

运行：`rg -n "resolve_domain|configure\(|initialize\(|get_runtime" src tests`

预期：无旧运行时 API 的生产引用；测试仅保留针对移除行为的断言时也应删除。

- [ ] **步骤 2：更新受影响文档**

将代码库指南中的启动说明改为：入口调用 `build_services()`，再安装 `services` 门面；配置模型在 `ProviderManager` 构造期预加载。

- [ ] **步骤 3：运行完整测试套件**

运行：`.venv/bin/python -m unittest discover -s tests -p "test_*.py"`

预期：全部通过，且无导入旧运行时模块的失败。
