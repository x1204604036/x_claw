import asyncio
import json
import tempfile
import threading
import time
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from x_claw.api import _relay_stream, _stream_channel, create_app
from x_claw.application.runtime import get_runtime as get_application_runtime
from x_claw.core.models import Message, ModelResponse, ToolCall, Usage
from x_claw.providers.fake import FakeProvider
from x_claw.runtime import reset
from x_claw.storage.runtime import get_runtime as get_storage_runtime


def write_config(root: Path, *, multi: bool = False) -> Path:
    extra = """
[agents.supervisor]
provider = "fake"
model = "supervisor-test"

[agents.researcher]
provider = "fake"
model = "researcher-test"

[agents.reviewer]
provider = "fake"
model = "reviewer-test"
""" if multi else ""
    path = root / "config.toml"
    path.write_text(
        f"""
default_provider = "fake"
workspace = "{(root / "workspace").as_posix()}"
tool_workspace = "{root.as_posix()}"
provider_max_concurrency = 2

[providers.qwen]
base_url = "https://example.test/v1"
model = "qwen-test"

[agents.assistant]
provider = "fake"
model = "assistant-test"
{extra}
""",
        encoding="utf-8",
    )
    return path


class WebApiTest(unittest.TestCase):
    def tearDown(self) -> None:
        reset()

    def test_knowledge_document_index_search_and_delete(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            app = create_app(write_config(root))

            with TestClient(app) as client:
                indexed = client.post(
                    "/v1/knowledge/documents",
                    json={
                        "title": "x_claw 架构",
                        "source_uri": "manual://x-claw-architecture",
                        "content": "x_claw 使用显式 Composition Root 组装依赖。" * 8,
                        "metadata": {"team": "platform"},
                    },
                )
                documents = client.get("/v1/knowledge/documents")
                searched = client.get(
                    "/v1/knowledge/search",
                    params={"q": "Composition Root 依赖组装"},
                )
                document_id = indexed.json()["document"]["id"]
                deleted = client.delete(f"/v1/knowledge/documents/{document_id}")
                empty = client.get("/v1/knowledge/documents")

            self.assertEqual(indexed.status_code, 201)
            self.assertGreater(indexed.json()["chunk_count"], 0)
            self.assertEqual(len(documents.json()["documents"]), 1)
            self.assertEqual(searched.status_code, 200)
            self.assertEqual(searched.json()["citations"][0]["source_uri"], "manual://x-claw-architecture")
            self.assertEqual(deleted.status_code, 200)
            self.assertEqual(empty.json()["documents"], [])

    def test_agent_inbox_accepts_followup_and_steer_for_existing_session(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            app = create_app(write_config(root))

            with TestClient(app) as client:
                session_id = client.post("/v1/sessions").json()["session_id"]
                followup = client.post(
                    f"/v1/sessions/{session_id}/followup",
                    json={"message": "下一轮处理"},
                )
                steer = client.post(
                    f"/v1/sessions/{session_id}/steer",
                    json={"message": "当前任务改为简短回答"},
                )

            self.assertEqual(followup.status_code, 202)
            self.assertEqual(steer.status_code, 202)
            self.assertEqual(
                get_application_runtime().inbox.consume_followups(session_id),
                ("下一轮处理",),
            )
            self.assertEqual(
                get_application_runtime().inbox.consume_steers(session_id),
                ("当前任务改为简短回答",),
            )

    def test_web_management_exposes_skills_config_and_session_rename(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            config = write_config(root)
            skill_dir = root / "workspace" / "skills" / "demo-skill"
            skill_dir.mkdir(parents=True)
            (skill_dir / "SKILL.md").write_text(
                """---
name: demo-skill
description: Demo workflow
version: 1.0.0
keywords: [demo]
---
Always explain the result clearly.
""",
                encoding="utf-8",
            )
            app = create_app(config)

            with TestClient(app) as client:
                session_id = client.post("/v1/sessions").json()["session_id"]
                renamed = client.patch(
                    f"/v1/sessions/{session_id}",
                    json={"title": "新的会话名称"},
                )
                skills = client.get("/v1/skills")
                skill = client.get("/v1/skills/demo-skill")
                runtime_config = client.get("/v1/config")

            self.assertEqual(renamed.status_code, 200)
            self.assertEqual(renamed.json()["session"]["title"], "新的会话名称")
            self.assertEqual(skills.status_code, 200)
            self.assertEqual(skills.json()["skills"][0]["name"], "demo-skill")
            self.assertIn("explain the result", skill.json()["instructions"])
            self.assertEqual(runtime_config.status_code, 200)
            self.assertEqual(runtime_config.json()["default_agent"], "assistant")
            self.assertNotIn("api_key", runtime_config.json()["providers"][0])

    def test_default_provider_is_inherited_by_builtin_agents_and_web_chat(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            config = root / "config.toml"
            config.write_text(
                f"""
default_provider = "ollama"
workspace = "{(root / "workspace").as_posix()}"
tool_workspace = "{root.as_posix()}"

[providers.ollama]
base_url = "http://localhost:11434"
model = "local-test-model"
models = ["local-test-model"]
""",
                encoding="utf-8",
            )
            selected: list[tuple[str | None, str | None]] = []

            def factory(config, name=None, *, model=None):
                selected.append((name, model))
                provider = FakeProvider(
                    [ModelResponse(Message(role="assistant", content="本地回答"))]
                )
                provider.name = name or "ollama"
                provider.model = model or "local-test-model"
                return provider

            app = create_app(config, provider_factory=factory)
            with TestClient(app) as client:
                agents = client.get("/v1/agents").json()["agents"]
                self.assertTrue(
                    all(agent["provider"] == "ollama" for agent in agents)
                )

                response = client.post("/v1/chat", json={"message": "你好"})

            self.assertEqual(response.status_code, 200)
            self.assertEqual(selected, [("ollama", "local-test-model")])
            run = get_storage_runtime().runs.get(response.json()["run_id"])
            self.assertEqual(run["provider"], "ollama")
            self.assertEqual(run["model"], "local-test-model")

    def test_same_session_can_switch_models_per_request_and_logs_selection(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            config = root / "config.toml"
            config.write_text(
                f"""
default_provider = "qwen"
workspace = "{(root / "workspace").as_posix()}"
tool_workspace = "{root.as_posix()}"

[providers.qwen]
base_url = "https://example.test/v1"
model = "model-a"
models = ["model-a", "model-b"]

[agents.assistant]
provider = "qwen"
model = "model-a"
""",
                encoding="utf-8",
            )
            selected: list[tuple[str | None, str | None]] = []

            def factory(config, name=None, *, model=None):
                selected.append((name, model))
                provider = FakeProvider(
                    [ModelResponse(Message(role="assistant", content=f"来自 {model}"))]
                )
                provider.name = name or "qwen"
                provider.model = model or "model-a"
                return provider

            app = create_app(config, provider_factory=factory)
            with TestClient(app) as client:
                catalog = client.get("/v1/models")
                self.assertEqual(catalog.status_code, 200)
                self.assertEqual(
                    catalog.json()["providers"][0]["models"],
                    ["model-a", "model-b"],
                )

                first = client.post(
                    "/v1/chat",
                    json={"message": "第一轮", "provider": "qwen", "model": "model-a"},
                )
                second = client.post(
                    "/v1/chat",
                    json={
                        "message": "第二轮",
                        "session_id": first.json()["session_id"],
                        "provider": "qwen",
                        "model": "model-b",
                    },
                )

                self.assertEqual(first.status_code, 200)
                self.assertEqual(second.status_code, 200)
                self.assertEqual(first.json()["session_id"], second.json()["session_id"])
                self.assertEqual(selected, [("qwen", "model-a"), ("qwen", "model-b")])
                self.assertEqual(
                    {row["model"] for row in get_storage_runtime().runs.list()},
                    {"model-a", "model-b"},
                )

                invalid = client.post(
                    "/v1/chat",
                    json={"message": "非法模型", "provider": "qwen", "model": "model-c"},
                )
                self.assertEqual(invalid.status_code, 400)

            log_path = next(
                (root / "workspace" / "logs" / "system").glob("*.jsonl")
            )
            events = [
                json.loads(line)
                for line in log_path.read_text(encoding="utf-8").splitlines()
            ]
            selections = [
                event for event in events if event["event"] == "model.selected"
            ]
            self.assertEqual(
                {(event["provider"], event["model"]) for event in selections},
                {("qwen", "model-a"), ("qwen", "model-b")},
            )
            system_event_names = {event["event"] for event in events}
            self.assertIn("interaction.received", system_event_names)
            self.assertIn("response.formatting.started", system_event_names)
            self.assertIn("response.returned", system_event_names)
            self.assertNotIn("来自 model-a", log_path.read_text(encoding="utf-8"))

            model_log_path = next(
                (root / "workspace" / "logs" / "model_calls").glob("*.jsonl")
            )
            model_calls = [
                json.loads(line)
                for line in model_log_path.read_text(encoding="utf-8").splitlines()
            ]
            self.assertEqual(
                {(event["model"], event["status"]) for event in model_calls},
                {("model-a", "completed"), ("model-b", "completed")},
            )
            self.assertTrue(
                all(event["session_id"] == first.json()["session_id"] for event in model_calls)
            )
            self.assertTrue(all(event["messages"] for event in model_calls))
            self.assertTrue(all("input" not in event for event in model_calls))
            self.assertTrue(all("context" not in event for event in model_calls))
            self.assertIn("来自 model-a", model_log_path.read_text(encoding="utf-8"))

    def test_memory_candidates_can_be_managed_from_web_api(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            config = write_config(root)
            provider = FakeProvider(
                [
                    ModelResponse(Message(role="assistant", content="记下了")),
                    ModelResponse(Message(role="assistant", content="也记下了")),
                ]
            )
            app = create_app(
                config,
                provider_factory=lambda config, name=None, model=None: provider,
            )

            with TestClient(app) as client:
                first = client.post(
                    "/v1/chat",
                    json={"message": "我更喜欢使用 Python。"},
                )
                self.assertEqual(first.status_code, 200, first.text)
                second = client.post(
                    "/v1/chat",
                    json={
                        "message": "我叫小林",
                        "session_id": first.json()["session_id"],
                    },
                )
                self.assertEqual(second.status_code, 200)
                candidates = client.get("/v1/memories").json()["pending"]
                preference = next(
                    item for item in candidates if item["kind"] == "preference"
                )
                identity = next(
                    item for item in candidates if item["kind"] == "identity"
                )

                approved = client.post(
                    f"/v1/memories/candidates/{preference['id']}/approve"
                )
                self.assertEqual(approved.status_code, 200)
                memory_id = approved.json()["memory"]["id"]
                rejected = client.post(
                    f"/v1/memories/candidates/{identity['id']}/reject"
                )
                self.assertEqual(rejected.status_code, 200)

                search = client.get(
                    "/v1/memories/search",
                    params={"q": "Python", "scope": "shared"},
                )
                self.assertEqual(search.status_code, 200)
                result = search.json()["results"][0]
                self.assertEqual(result["id"], memory_id)
                self.assertIn("vector_score", result)
                self.assertIn("recency_score", result)

                forgotten = client.delete(f"/v1/memories/{memory_id}")
                self.assertEqual(forgotten.status_code, 200)
                self.assertIsNotNone(forgotten.json()["memory"]["deleted_at"])
                self.assertEqual(
                    client.get(
                        "/v1/memories/search",
                        params={"q": "Python", "scope": "shared"},
                    ).json()["results"],
                    [],
                )

                invalid = client.get(
                    "/v1/memories/search",
                    params={"q": "Python", "scope": "session"},
                )
                self.assertEqual(invalid.status_code, 400)

    def test_page_and_multi_turn_chat_share_session(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            config = write_config(root)
            assistant = FakeProvider(
                [
                    ModelResponse(
                        Message(role="assistant", content="第一轮回答"),
                        usage=Usage(10, 4),
                    ),
                    ModelResponse(
                        Message(role="assistant", content="第二轮回答"),
                        usage=Usage(14, 5),
                    ),
                ]
            )

            def factory(config, name=None, *, model=None):
                self.assertEqual(model, "assistant-test")
                return assistant

            app = create_app(config, provider_factory=factory)
            with TestClient(app) as client:
                page = client.get("/")
                self.assertEqual(page.status_code, 200)
                self.assertIn("x_claw", page.text)
                self.assertIn("/v1/chat/stream", page.text)

                first = client.post("/v1/chat", json={"message": "我叫小林"})
                self.assertEqual(first.status_code, 200)
                first_data = first.json()
                self.assertEqual(first_data["answer"], "第一轮回答")
                self.assertEqual(first_data["metrics"]["input_tokens"], 10)
                self.assertTrue(first_data["request_id"])

                second = client.post(
                    "/v1/chat",
                    json={
                        "message": "我叫什么？",
                        "session_id": first_data["session_id"],
                    },
                )
                self.assertEqual(second.status_code, 200)
                self.assertEqual(second.json()["answer"], "第二轮回答")
                prior = [
                    message.content
                    for message in assistant.requests[1]
                    if message.role in {"user", "assistant"}
                ]
                self.assertIn("我叫小林", prior)
                self.assertIn("第一轮回答", prior)

                session = client.get(
                    f"/v1/sessions/{first_data['session_id']}"
                ).json()
                self.assertEqual(len(session["messages"]), 4)
                assistant_message = next(
                    message
                    for message in session["messages"]
                    if message["content"] == "第二轮回答"
                )
                self.assertTrue(
                    any(
                        item["event"] == "reasoning.summary"
                        for item in assistant_message["trace"]
                    )
                )
                run = client.get(f"/v1/runs/{second.json()['run_id']}").json()
                self.assertEqual(
                    run["run"]["request_id"],
                    second.json()["request_id"],
                )

    def test_multi_agent_stream_returns_trace(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            config = write_config(root, multi=True)
            providers = {
                "supervisor-test": FakeProvider(
                    [
                        ModelResponse(
                            Message(
                                role="assistant",
                                content=(
                                    '{"tasks":['
                                    '{"agent":"researcher","objective":"分析架构"},'
                                    '{"agent":"reviewer","objective":"分析风险"}'
                                    "]}"
                                ),
                            ),
                            usage=Usage(20, 8),
                        ),
                        ModelResponse(
                            Message(role="assistant", content="综合报告"),
                            usage=Usage(24, 10),
                        ),
                    ]
                ),
                "researcher-test": FakeProvider(
                    [ModelResponse(Message(role="assistant", content="架构结论"))]
                ),
                "reviewer-test": FakeProvider(
                    [ModelResponse(Message(role="assistant", content="风险结论"))]
                ),
            }

            def factory(config, name=None, *, model=None):
                return providers[model]

            app = create_app(config, provider_factory=factory)
            with TestClient(app) as client:
                response = client.post(
                    "/v1/multi-run/stream",
                    json={"message": "审查项目"},
                )
                self.assertEqual(response.status_code, 200)
                self.assertIn('"type": "request"', response.text)
                self.assertIn('"type": "chunk"', response.text)
                self.assertIn("综合报告", response.text)
                self.assertIn('"type": "done"', response.text)

                runs = client.get("/v1/runs?agent=supervisor").json()["runs"]
                self.assertEqual(len(runs), 1)
                detail = client.get(f"/v1/runs/{runs[0]['id']}").json()
                self.assertEqual(len(detail["children"]), 2)
                self.assertEqual(len(detail["tasks"]), 2)
                self.assertEqual(len(detail["worker_metrics"]), 2)
                self.assertTrue(
                    all(item["metrics"] for item in detail["worker_metrics"])
                )
                self.assertEqual(detail["metrics"]["model_requests"], 4)
                self.assertEqual(
                    detail["metrics"]["aggregate_budget"]["model_requests"],
                    4,
                )
                self.assertEqual(detail["metrics"]["stream_requests"], 1)
                self.assertGreater(detail["metrics"]["stream_chunks"], 0)
                request_ids = {
                    detail["run"]["request_id"],
                    *(child["request_id"] for child in detail["children"]),
                }
                self.assertEqual(len(request_ids), 1)

            model_log_path = next(
                (root / "workspace" / "logs" / "model_calls").glob("*.jsonl")
            )
            model_calls = [
                json.loads(line)
                for line in model_log_path.read_text(encoding="utf-8").splitlines()
            ]
            self.assertEqual(len(model_calls), 4)
            self.assertEqual(
                {event["stage"] for event in model_calls},
                {
                    "supervisor.planning",
                    "agent_loop",
                    "supervisor.synthesis",
                },
            )
            self.assertEqual(
                sum(event["stage"] == "agent_loop" for event in model_calls),
                2,
            )

    def test_chat_stream_sends_multiple_model_chunks_and_stream_events(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            config = write_config(root)
            provider = FakeProvider(
                [ModelResponse(Message(role="assistant", content="abcdefghij"))]
            )
            app = create_app(
                config,
                provider_factory=lambda config, name=None, model=None: provider,
            )

            with TestClient(app) as client:
                response = client.post(
                    "/v1/chat/stream",
                    json={"message": "流式测试"},
                )
                self.assertEqual(response.status_code, 200)
                self.assertGreaterEqual(response.text.count('"type": "chunk"'), 3)
                self.assertIn('"event": "reasoning.summary"', response.text)
                self.assertIn('"type": "run_event"', response.text)
                self.assertNotIn(
                    '"type": "chunk", "content": "abcdefghij"',
                    response.text,
                )
                runs = client.get("/v1/runs").json()["runs"]
                detail = client.get(f"/v1/runs/{runs[0]['id']}").json()
                event_names = [item["event_type"] for item in detail["events"]]
                self.assertIn("turn.started", event_names)
                self.assertIn("step.started", event_names)
                self.assertIn("step.ended", event_names)
                self.assertIn("turn.ended", event_names)
                self.assertIn("model.stream.started", event_names)
                self.assertIn("model.stream.completed", event_names)
                self.assertIsNotNone(detail["metrics"]["time_to_first_token_ms"])
                self.assertGreaterEqual(detail["metrics"]["stream_chunks"], 3)
                payloads = [
                    json.loads(line[6:])
                    for line in response.text.splitlines()
                    if line.startswith("data: ")
                ]
                request_id = next(
                    item["request_id"]
                    for item in payloads
                    if item["type"] == "request"
                )
                replay = client.get(
                    f"/v1/requests/{request_id}/events"
                ).json()
                self.assertTrue(
                    any(
                        item["event_type"] == "model.stream.delta"
                        for item in replay["events"]
                    )
                )
                self.assertFalse(replay["running"])

    def test_web_approval_resumes_tool_loop_and_writes_file(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            config = write_config(root)
            provider = FakeProvider(
                [
                    ModelResponse(
                        Message(
                            role="assistant",
                            tool_calls=[
                                ToolCall(
                                    id="write-1",
                                    name="write_file",
                                    arguments={
                                        "path": "approved.txt",
                                        "content": "approved content",
                                    },
                                )
                            ],
                        )
                    ),
                    ModelResponse(
                        Message(role="assistant", content="文件已经写入")
                    ),
                ]
            )
            app = create_app(
                config,
                provider_factory=lambda config, name=None, model=None: provider,
            )
            response_box = {}

            with TestClient(app) as client:
                thread = threading.Thread(
                    target=lambda: response_box.setdefault(
                        "response",
                        client.post(
                            "/v1/chat/stream",
                            json={"message": "写入文件"},
                        ),
                    )
                )
                thread.start()
                approval = None
                for _ in range(100):
                    pending = client.get(
                        "/v1/approvals?status=pending"
                    ).json()["approvals"]
                    if pending:
                        approval = pending[0]
                        break
                    time.sleep(0.01)

                self.assertIsNotNone(approval)
                decided = client.post(
                    f"/v1/approvals/{approval['id']}/approve"
                )
                self.assertEqual(decided.status_code, 200)
                thread.join(timeout=3)
                self.assertFalse(thread.is_alive())
                self.assertIn('"event": "approval.required"', response_box["response"].text)
                self.assertIn("文件已经写入", response_box["response"].text)
                self.assertEqual(
                    (root / "approved.txt").read_text(encoding="utf-8"),
                    "approved content",
                )

    def test_cancel_endpoint_propagates_to_running_chat(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            config = write_config(root)

            class SlowProvider:
                name = "fake"
                model = "slow"

                async def generate(self, messages, tools):
                    await asyncio.Event().wait()

            app = create_app(
                config,
                provider_factory=lambda config, name=None, model=None: SlowProvider(),
            )
            response_box = {}
            with TestClient(app) as client:
                thread = threading.Thread(
                    target=lambda: response_box.setdefault(
                        "response",
                        client.post("/v1/chat", json={"message": "慢任务"}),
                    )
                )
                thread.start()
                request_id = None
                for _ in range(100):
                    active = list(get_application_runtime().request_tasks.tasks)
                    if active:
                        request_id = active[0]
                        break
                    time.sleep(0.01)
                self.assertIsNotNone(request_id)
                cancelled = client.delete(f"/v1/requests/{request_id}")
                self.assertEqual(cancelled.status_code, 200)
                thread.join(timeout=3)
                self.assertFalse(thread.is_alive())
                self.assertEqual(response_box["response"].status_code, 409)
                runs = client.get("/v1/runs").json()["runs"]
                detail = client.get(f"/v1/runs/{runs[0]['id']}").json()
                cancelled = next(
                    event
                    for event in detail["events"]
                    if event["event_type"] == "run.cancelled"
                )
                self.assertEqual(
                    cancelled["payload"]["cancelled_at"],
                    "agent_runtime",
                )


class StreamRelayTest(unittest.IsolatedAsyncioTestCase):
    async def asyncTearDown(self) -> None:
        reset()

    async def test_bounded_channel_applies_backpressure(self) -> None:
        channel, handle_delta, event_listener, _detach = _stream_channel(1)
        await handle_delta("first")
        blocked = asyncio.create_task(handle_delta("second"))
        await asyncio.sleep(0)
        self.assertFalse(blocked.done())

        event_listener("model.requested", {}, 1, "run")
        self.assertEqual((await channel.get())["content"], "first")
        await blocked
        self.assertEqual((await channel.get())["content"], "second")

    async def test_approval_event_waits_for_space_instead_of_being_dropped(self) -> None:
        channel, handle_delta, event_listener, _detach = _stream_channel(1)
        await handle_delta("first")

        event_listener("approval.required", {"approval_id": "approval-1"}, 1, "run")
        self.assertEqual((await channel.get())["content"], "first")
        await asyncio.sleep(0)

        approval = await channel.get()
        self.assertEqual(approval["event"], "approval.required")

    async def test_client_disconnect_cancels_background_task(self) -> None:
        class DisconnectedRequest:
            async def is_disconnected(self):
                return True

        async def never_finishes():
            await asyncio.Event().wait()

        task = asyncio.create_task(never_finishes())
        channel: asyncio.Queue[dict] = asyncio.Queue()
        events = [
            item
            async for item in _relay_stream(
                DisconnectedRequest(),
                None,
                "request",
                task,
                channel,
            )
        ]

        self.assertEqual(events, [])
        self.assertTrue(task.cancelled())

    async def test_detached_client_leaves_background_task_running(self) -> None:
        class DisconnectedRequest:
            async def is_disconnected(self):
                return True

        completed = asyncio.Event()

        async def finishes_later():
            await asyncio.sleep(0.01)
            completed.set()

        task = asyncio.create_task(finishes_later())
        channel: asyncio.Queue[dict] = asyncio.Queue()
        detached = False

        def detach():
            nonlocal detached
            detached = True

        events = [
            item
            async for item in _relay_stream(
                DisconnectedRequest(),
                None,
                "request",
                task,
                channel,
                detach=detach,
            )
        ]
        await task

        self.assertEqual(events, [])
        self.assertTrue(detached)
        self.assertTrue(completed.is_set())


if __name__ == "__main__":
    unittest.main()
