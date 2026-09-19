import asyncio
import ast
import inspect
import json
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fastapi.testclient import TestClient

from x_claw.api import create_app
from x_claw.application import (
    ChatCommand,
    ConversationService,
    MultiAgentCommand,
    execute_turn,
)
from x_claw.config import AppConfig
from x_claw.observability import logging_manager_for
from x_claw.providers.manager import ProviderManager


class RoutingServiceTest(unittest.TestCase):
    def _request(self, query: str, *, explicit_agent=None, available_agents=None):
        from x_claw.application.routing import RoutingRequest

        return RoutingRequest(
            query=query,
            available_agents=available_agents
            or ("assistant", "researcher", "reviewer"),
            default_agent="assistant",
            explicit_agent=explicit_agent,
        )

    def test_rule_route_returns_explainable_decision(self) -> None:
        from x_claw.application.routing import RoutingService

        decision = RoutingService().route(self._request("审查其中的安全风险"))

        self.assertEqual(decision.intent.name, "review")
        self.assertEqual(decision.agents, ("reviewer",))
        self.assertEqual(decision.strategy, "rule")
        self.assertEqual(decision.execution_mode, "single")
        self.assertGreater(decision.confidence, 0.5)

    def test_explicit_route_has_highest_priority(self) -> None:
        from x_claw.application.routing import RoutingService

        decision = RoutingService().route(
            self._request("你好", explicit_agent="researcher")
        )

        self.assertEqual(decision.intent.name, "explicit")
        self.assertEqual(decision.agents, ("researcher",))
        self.assertEqual(decision.strategy, "explicit")
        self.assertEqual(decision.confidence, 1.0)

    def test_missing_rule_agent_falls_back_to_default(self) -> None:
        from x_claw.application.routing import RoutingService

        decision = RoutingService().route(
            self._request(
                "分析这个项目的代码架构",
                available_agents=("assistant",),
            )
        )

        self.assertEqual(decision.intent.name, "code_research")
        self.assertEqual(decision.agents, ("assistant",))
        self.assertEqual(decision.strategy, "fallback")
        self.assertIn("researcher", decision.reason)

    def test_unknown_explicit_agent_is_rejected(self) -> None:
        from x_claw.application.routing import RoutingService

        with self.assertRaisesRegex(ValueError, "Agent 不可用"):
            RoutingService().route(
                self._request("你好", explicit_agent="missing")
            )


class ApplicationBoundaryTest(unittest.TestCase):
    def test_public_use_cases_do_not_come_from_cli_or_web(self) -> None:
        self.assertEqual(execute_turn.__module__, "x_claw.application.turn")
        self.assertEqual(
            ConversationService.__module__, "x_claw.application.conversation"
        )
        self.assertEqual(ChatCommand.__module__, "x_claw.application.conversation")

    def test_turn_request_is_owned_by_the_application_layer(self) -> None:
        from x_claw.application import TurnRequest

        self.assertEqual(TurnRequest.__module__, "x_claw.application.turn_models")

    def test_chat_route_spells_out_session_history_task_and_result(self) -> None:
        source = (
            Path(__file__).parents[1]
            / "src/x_claw/webapp/routers/chat.py"
        ).read_text(encoding="utf-8")
        self.assertIn("session_id = body.session_id", source)
        self.assertIn("history = sessions.get_history(session_id)", source)
        self.assertIn("task = request_tasks.create(", source)
        self.assertIn("result = await task", source)

    def test_chat_route_helpers_only_accept_request_specific_inputs(self) -> None:
        from x_claw.webapp.routers.chat import _run_json, _run_stream

        self.assertEqual(
            tuple(inspect.signature(_run_json).parameters),
            ("body", "request", "mode"),
        )
        self.assertEqual(
            tuple(inspect.signature(_run_stream).parameters),
            ("body", "request", "mode"),
        )


class TurnExecutorTest(unittest.IsolatedAsyncioTestCase):
    async def test_preparation_failure_finishes_the_run_before_returning(self) -> None:
        from x_claw.agents import AgentSpec
        from x_claw.application import TurnExecutor, TurnRequest
        from x_claw.core.models import Message, ModelResponse
        from x_claw.providers.fake import FakeProvider
        from x_claw.storage import Database, MemoryStore, RunStore, SessionStore, SummaryStore
        from x_claw.tools import build_tool_registry

        class FailingMemoryStore(MemoryStore):
            def search(self, query, *, limit=5, scope="shared", session_id=None):
                raise RuntimeError("memory backend unavailable")

        with tempfile.TemporaryDirectory() as temporary:
            workspace = Path(temporary)
            config = AppConfig(workspace=workspace)
            database = Database(workspace / "x_claw.db")
            database.initialize()
            sessions = SessionStore(database)
            runs = RunStore(database)
            session_id = sessions.ensure("preparation-failure")
            executor = TurnExecutor(
                config,
                sessions,
                runs,
                FailingMemoryStore(database),
                SummaryStore(database),
                build_tool_registry(config),
            )
            request = TurnRequest(
                session_id=session_id,
                request_id="request-preparation-failure",
                query="触发准备阶段错误",
                history=(),
                agent_spec=AgentSpec(
                    name="assistant",
                    description="test",
                    provider="fake",
                ),
                provider=FakeProvider(
                    [ModelResponse(Message(role="assistant", content="不应调用"))]
                ),
            )

            with self.assertRaisesRegex(RuntimeError, "memory backend unavailable"):
                await executor.execute(request)

            run = runs.runs_for_request("request-preparation-failure")[0]
            self.assertEqual(run["status"], "failed")
            self.assertEqual(
                run["error"],
                "RuntimeError: memory backend unavailable",
            )

    async def test_grouped_contract_executes_a_real_turn(self) -> None:
        from x_claw.agents import AgentSpec
        from x_claw.application import TurnExecutor, TurnHooks, TurnOptions, TurnRequest
        from x_claw.core.models import Message, ModelResponse
        from x_claw.providers.fake import FakeProvider
        from x_claw.storage import (
            Database,
            RunStore,
            SessionStore,
            SummaryStore,
            create_memory_store,
        )
        from x_claw.tools import build_tool_registry

        with tempfile.TemporaryDirectory() as temporary:
            workspace = Path(temporary)
            config = AppConfig(workspace=workspace)
            database = Database(workspace / "x_claw.db")
            database.initialize()
            sessions = SessionStore(database)
            runs = RunStore(database)
            memories = create_memory_store(config, database)
            summaries = SummaryStore(database)
            session_id = sessions.ensure("grouped-turn")
            provider = FakeProvider(
                [ModelResponse(Message(role="assistant", content="结构化调用成功"))]
            )
            executor = TurnExecutor(
                config,
                sessions,
                runs,
                memories,
                summaries,
                build_tool_registry(config),
            )
            request = TurnRequest(
                session_id=session_id,
                request_id="request-grouped",
                query="测试结构化执行接口",
                history=(),
                agent_spec=AgentSpec(
                    name="assistant",
                    description="test",
                    provider="fake",
                    memory_scope="none",
                ),
                provider=provider,
            )

            with patch(
                "x_claw.application.turn.execute_turn",
                side_effect=AssertionError("TurnExecutor 不得调用兼容适配器"),
            ):
                result = await executor.execute(
                    request,
                    hooks=TurnHooks(),
                    options=TurnOptions(),
                )

            self.assertEqual(result.answer, "结构化调用成功")
            self.assertEqual(result.session_id, session_id)
            self.assertEqual(
                [(item.role, item.content) for item in sessions.get_messages(session_id)],
                [
                    ("user", "测试结构化执行接口"),
                    ("assistant", "结构化调用成功"),
                ],
            )

    async def test_followup_is_persisted_once_and_injected_into_model_context(self) -> None:
        from x_claw.agents import AgentSpec
        from x_claw.application import TurnExecutor, TurnRequest
        from x_claw.core.models import Message, ModelResponse
        from x_claw.providers.fake import FakeProvider
        from x_claw.storage import (
            Database,
            RunStore,
            SessionStore,
            SummaryStore,
            create_memory_store,
        )
        from x_claw.tools import build_tool_registry

        with tempfile.TemporaryDirectory() as temporary:
            workspace = Path(temporary)
            config = AppConfig(workspace=workspace)
            database = Database(workspace / "x_claw.db")
            database.initialize()
            sessions = SessionStore(database)
            runs = RunStore(database)
            session_id = sessions.ensure("followup-turn")
            provider = FakeProvider(
                [ModelResponse(Message(role="assistant", content="已处理补充"))]
            )
            executor = TurnExecutor(
                config,
                sessions,
                runs,
                create_memory_store(config, database),
                SummaryStore(database),
                build_tool_registry(config),
            )
            request = TurnRequest(
                session_id=session_id,
                request_id="request-followup",
                query="继续处理",
                history=(),
                agent_spec=AgentSpec(
                    name="assistant",
                    description="test",
                    provider="fake",
                    memory_scope="none",
                ),
                provider=provider,
                followups=("优先处理错误路径",),
            )

            await executor.execute(request)

            model_messages = [
                (item.role, item.content) for item in provider.requests[0]
            ]
            persisted = [
                (item.role, item.content) for item in sessions.get_messages(session_id)
            ]
            self.assertIn(("user", "[followup] 优先处理错误路径"), model_messages)
            self.assertEqual(
                persisted.count(("user", "[followup] 优先处理错误路径")),
                1,
            )


class ConversationServiceInjectionTest(unittest.IsolatedAsyncioTestCase):
    async def test_chat_resolves_request_and_delegates_to_injected_executor(self) -> None:
        from x_claw.agents import AgentRegistry, AgentSpec
        from x_claw.application import ChatCommand
        from x_claw.core.models import Message
        from x_claw.providers.manager import ModelSelection
        from x_claw.webapp.services.intent import RoutingService

        agent = AgentSpec(
            name="assistant",
            description="test",
            provider="fake",
            model="model-a",
            memory_scope="none",
        )
        provider = SimpleNamespace(name="fake", model="model-a")
        selection = ModelSelection("fake", "model-a", "agent_default")

        class Models:
            def select(self, name, *, model, source):
                self.selected = (name, model, source)
                return selection

            def get(self, name, *, model):
                self.loaded = (name, model)
                return provider

            def fallback_chain(self, selected):
                self.fallback_for = selected
                return ()

        class Inbox:
            def consume_followups(self, session_id):
                return ("补充要求",)

            def consume_steers(self, session_id):
                return ()

            def consume_cancel_reason(self, request_id):
                return None

        expected_result = SimpleNamespace(answer="ok")

        class Executor:
            async def execute(self, request, *, hooks, options=None):
                self.request = request
                self.hooks = hooks
                self.options = options
                return expected_result

        models = Models()
        inbox = Inbox()
        executor = Executor()
        service = ConversationService(
            SimpleNamespace(default_agent="assistant"),
            AgentRegistry([agent]),
            RoutingService(),
            models,
            inbox,
            executor,
        )
        history = [Message(role="user", content="较早问题")]
        stream_handler = object()
        event_listener = object()
        approval_handler = object()

        result = await service.chat(
            ChatCommand(message="当前问题", session_id="session-1"),
            history,
            "request-1",
            stream_handler=stream_handler,
            event_listener=event_listener,
            approval_handler=approval_handler,
            interaction_source="web",
        )

        self.assertIs(result, expected_result)
        self.assertEqual(executor.request.session_id, "session-1")
        self.assertEqual(executor.request.query, "当前问题")
        self.assertEqual(executor.request.history, tuple(history))
        self.assertEqual(executor.request.followups, ("补充要求",))
        self.assertEqual(executor.request.routing.intent.name, "general")
        self.assertEqual(executor.request.routing.primary_agent, "assistant")
        self.assertIs(executor.request.provider, provider)
        self.assertEqual(executor.request.interaction_source, "web")
        self.assertIs(executor.hooks.stream_handler, stream_handler)
        self.assertIs(executor.hooks.event_listener, event_listener)
        self.assertIs(executor.hooks.approval_handler, approval_handler)
        self.assertEqual(models.selected, ("fake", "model-a", "agent_default"))

    async def test_multi_translates_command_into_request_and_hooks(self) -> None:
        expected_result = SimpleNamespace(answer="multi ok")

        class CapturingMultiExecutor:
            async def execute(self, request, *, hooks=None):
                self.request = request
                self.hooks = hooks
                return expected_result

        multi_executor = CapturingMultiExecutor()
        service = ConversationService(
            SimpleNamespace(default_agent="assistant"),
            SimpleNamespace(),
            SimpleNamespace(),
            SimpleNamespace(),
            SimpleNamespace(),
            SimpleNamespace(),
            multi_executor=multi_executor,
        )
        stream_handler = object()
        event_listener = object()
        approval_handler = object()

        result = await service.multi(
            MultiAgentCommand(
                message="分析项目",
                session_id="session-1",
                supervisor="supervisor",
                workers=("researcher", "reviewer"),
                provider="qwen",
                model="model-a",
            ),
            "request-1",
            stream_handler=stream_handler,
            event_listener=event_listener,
            approval_handler=approval_handler,
            interaction_source="web",
        )

        self.assertIs(result, expected_result)
        self.assertEqual(multi_executor.request.message, "分析项目")
        self.assertEqual(multi_executor.request.session_id, "session-1")
        self.assertEqual(multi_executor.request.supervisor, "supervisor")
        self.assertEqual(
            multi_executor.request.workers,
            ("researcher", "reviewer"),
        )
        self.assertEqual(multi_executor.request.provider, "qwen")
        self.assertEqual(multi_executor.request.model, "model-a")
        self.assertEqual(multi_executor.request.request_id, "request-1")
        self.assertEqual(multi_executor.request.interaction_source, "web")
        self.assertIs(multi_executor.hooks.stream_handler, stream_handler)
        self.assertIs(multi_executor.hooks.event_listener, event_listener)
        self.assertIs(multi_executor.hooks.approval_handler, approval_handler)


class DependencyDirectionTest(unittest.TestCase):
    def test_lower_layers_do_not_import_bootstrap_or_web(self) -> None:
        package = Path(__file__).parents[1] / "src" / "x_claw"
        violations = []
        forbidden = {
            "application": {"bootstrap", "dependencies", "webapp"},
            "core": {"bootstrap", "dependencies", "webapp"},
            "webapp": {"dependencies"},
        }
        for layer, banned_modules in forbidden.items():
            for path in (package / layer).rglob("*.py"):
                tree = ast.parse(path.read_text(encoding="utf-8"))
                for node in ast.walk(tree):
                    modules = []
                    if isinstance(node, ast.ImportFrom):
                        modules.append(node.module or "")
                    elif isinstance(node, ast.Import):
                        modules.extend(alias.name for alias in node.names)
                    if any(
                        banned in module.split(".")
                        for module in modules
                        for banned in banned_modules
                    ):
                        violations.append(str(path.relative_to(package)))

        self.assertEqual(violations, [])


class RequestTaskServiceTest(unittest.IsolatedAsyncioTestCase):
    def tearDown(self) -> None:
        from x_claw.runtime import reset

        reset()

    async def test_tracks_and_cancels_named_request_task(self) -> None:
        from x_claw.application.request_tasks import RequestTaskService

        service = RequestTaskService()
        started = asyncio.Event()

        async def wait_forever():
            started.set()
            await asyncio.Event().wait()

        task = service.create("request-1", wait_forever())
        await started.wait()

        self.assertTrue(service.contains("request-1"))
        self.assertTrue(service.cancel("request-1"))
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertFalse(service.contains("request-1"))

    async def test_duplicate_request_id_cannot_replace_running_task(self) -> None:
        from x_claw.application.request_tasks import RequestTaskService

        service = RequestTaskService()
        first = service.create("same-id", asyncio.Event().wait())
        duplicate = asyncio.sleep(0)
        with self.assertRaisesRegex(ValueError, "已在运行"):
            service.create("same-id", duplicate)

        self.assertIs(service.tasks["same-id"], first)
        first.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await first

    async def test_session_turns_are_serialized(self) -> None:
        from x_claw.application.request_tasks import RequestTaskService

        service = RequestTaskService()
        order = []

        async def enter(name):
            async with service.session_turn("session-1"):
                order.append(f"{name}:start")
                await asyncio.sleep(0)
                order.append(f"{name}:end")

        await asyncio.gather(enter("first"), enter("second"))

        self.assertEqual(
            order,
            ["first:start", "first:end", "second:start", "second:end"],
        )

    def test_create_app_initializes_named_services(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            config = root / "config.toml"
            config.write_text(
                f'''default_provider = "fake"
workspace = "{(root / "workspace").as_posix()}"
''',
                encoding="utf-8",
            )
            app = create_app(config)

            with TestClient(app) as client:
                self.assertEqual(client.get("/health").status_code, 200)

            self.assertTrue((root / "workspace/logs/system").exists())


class ProviderManagerTest(unittest.TestCase):
    def test_model_selection_records_source_and_fallback_chain(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            config_path = root / "config.toml"
            config_path.write_text(
                f'''default_provider = "qwen"
workspace = "{(root / "workspace").as_posix()}"

[providers.qwen]
base_url = "https://example.test/v1"
model = "model-a"
models = ["model-a", "model-b", "model-c"]
''',
                encoding="utf-8",
            )

            class Provider:
                name = "qwen"

                def __init__(self, model):
                    self.model = model

            manager = ProviderManager(
                AppConfig.load(config_path),
                lambda config, name=None, *, model=None: Provider(model),
            )

            selection = manager.select("qwen", model="model-a", source="agent_default")
            fallbacks = manager.fallback_chain(selection)

            self.assertEqual(selection.provider, "qwen")
            self.assertEqual(selection.model, "model-a")
            self.assertEqual(selection.source, "agent_default")
            self.assertEqual([item.model for item in fallbacks], ["model-b", "model-c"])

    def test_provider_models_are_preloaded_and_expose_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            config_path = root / "config.toml"
            config_path.write_text(
                f'''default_provider = "qwen"
workspace = "{(root / "workspace").as_posix()}"

[providers.qwen]
base_url = "https://example.test/v1"
model = "model-a"
models = ["model-a", "model-b"]
''',
                encoding="utf-8",
            )
            created = []

            class Provider:
                name = "qwen"

                def __init__(self, model):
                    self.model = model

            def factory(config, name=None, *, model=None):
                created.append((name, model))
                return Provider(model)

            manager = ProviderManager(AppConfig.load(config_path), factory)
            self.assertEqual(created, [("qwen", "model-a"), ("qwen", "model-b")])

            first = manager.get("qwen", model="model-a")
            again = manager.get("qwen", model="model-a")
            fallback = manager.next_fallback("qwen", current_model="model-a")

            self.assertIs(first, again)
            self.assertEqual(len(created), 2)
            self.assertEqual(fallback.model, "model-b")


class GlobalLoggerTest(unittest.TestCase):
    def test_global_logger_can_be_configured_without_runtime(self) -> None:
        from x_claw.observability import configure_logging, system_logger

        with tempfile.TemporaryDirectory() as temporary:
            log_dir = Path(temporary) / "logs"
            manager = configure_logging(log_dir)
            system_logger.info("logger.configured", {}, source="test")

            events = [
                json.loads(line)
                for line in manager.system.path.read_text(encoding="utf-8").splitlines()
            ]
            self.assertEqual(events[-1]["event"], "logger.configured")

    def test_shared_logger_is_thread_safe(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            log_dir = Path(temporary) / "logs"
            first = logging_manager_for(log_dir)
            second = logging_manager_for(log_dir)
            self.assertIs(first, second)

            def write(index: int) -> None:
                first.system.info(
                    "thread.test",
                    {"index": index},
                    source="test",
                )

            with ThreadPoolExecutor(max_workers=8) as executor:
                list(executor.map(write, range(200)))

            events = [
                json.loads(line)
                for line in first.system.path.read_text(encoding="utf-8").splitlines()
            ]
            indexes = {event["payload"]["index"] for event in events}
            self.assertEqual(len(events), 200)
            self.assertEqual(indexes, set(range(200)))


class RequestMiddlewareTest(unittest.TestCase):
    def tearDown(self) -> None:
        from x_claw.runtime import reset

        reset()

    def test_request_id_is_reused_and_logged_with_code_location(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            config = root / "config.toml"
            config.write_text(
                f'''default_provider = "fake"
workspace = "{(root / "workspace").as_posix()}"
''',
                encoding="utf-8",
            )
            app = create_app(config)

            with TestClient(app) as client:
                response = client.get("/health", headers={"X-Request-ID": "known-id"})

            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.headers["X-Request-ID"], "known-id")
            log_path = next((root / "workspace/logs/system").glob("*.jsonl"))
            events = [
                json.loads(line)
                for line in log_path.read_text(encoding="utf-8").splitlines()
            ]
            received = next(item for item in events if item["event"] == "http.request.received")
            self.assertEqual(received["request_id"], "known-id")
            self.assertTrue(received["code_file"].endswith("middleware.py"))
            self.assertEqual(received["code_function"], "dispatch")
            self.assertIsInstance(received["code_line"], int)
