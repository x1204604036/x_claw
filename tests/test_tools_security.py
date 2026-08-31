import tempfile
import unittest
from pathlib import Path
from typing import Any

from x_claw.core.events import NullObserver
from x_claw.core.models import Message, ModelResponse, ToolCall
from x_claw.core.react import ReActAgent
from x_claw.providers.fake import FakeProvider
from x_claw.tools import (
    CalculatorTool,
    ToolContext,
    ToolExecutor,
    ToolPipeline,
    ToolPolicy,
    ToolRegistry,
)
from x_claw.tools.builtin import (
    FileInfoTool,
    ListFilesTool,
    ReadFileTool,
    SearchTextTool,
    WriteFileTool,
)
from x_claw.tools.builtin.filesystem import WorkspacePathError
from x_claw.tools.executor import ToolApprovalDenied, ToolPolicyDenied
from x_claw.tools.validation import ToolArgumentsError


class CaptureObserver(NullObserver):
    def __init__(self) -> None:
        self.events: list[tuple[str, dict[str, Any], int | None]] = []

    def emit(self, event_type, payload, *, step=None) -> None:
        self.events.append((event_type, payload, step))


class EchoTool:
    name = "echo"
    description = "echo"
    input_schema = {
        "type": "object",
        "properties": {"text": {"type": "string", "maxLength": 1000}},
        "required": ["text"],
        "additionalProperties": False,
    }

    def __init__(self) -> None:
        self.calls = 0

    async def execute(self, arguments, context):
        self.calls += 1
        return arguments["text"]


class FileToolsSecurityTest(unittest.IsolatedAsyncioTestCase):
    async def test_read_list_info_and_search_inside_workspace(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            (root / "src").mkdir()
            (root / "src" / "app.py").write_text(
                "def main():\n    return 'hello'\n",
                encoding="utf-8",
            )
            context = _context(root)

            listing = await ListFilesTool().execute(
                {"path": "src", "recursive": True}, context
            )
            content = await ReadFileTool().execute({"path": "src/app.py"}, context)
            info = await FileInfoTool().execute({"path": "src/app.py"}, context)
            matches = await SearchTextTool().execute(
                {"query": "return", "path": "src"}, context
            )

            self.assertEqual(listing["items"][0]["path"], "src/app.py")
            self.assertIn("def main", content["content"])
            self.assertEqual(info["type"], "file")
            self.assertEqual(matches["results"][0]["line"], 2)

    async def test_parent_path_and_absolute_escape_are_denied(self) -> None:
        with tempfile.TemporaryDirectory() as workspace, tempfile.TemporaryDirectory() as outside:
            context = _context(Path(workspace))
            outside_file = Path(outside) / "secret.txt"
            outside_file.write_text("secret", encoding="utf-8")

            with self.assertRaises(WorkspacePathError):
                await ReadFileTool().execute({"path": "../secret.txt"}, context)
            with self.assertRaises(WorkspacePathError):
                await ReadFileTool().execute({"path": str(outside_file)}, context)

    async def test_symlink_escape_is_denied(self) -> None:
        with tempfile.TemporaryDirectory() as workspace, tempfile.TemporaryDirectory() as outside:
            root = Path(workspace)
            outside_file = Path(outside) / "secret.txt"
            outside_file.write_text("secret", encoding="utf-8")
            (root / "link.txt").symlink_to(outside_file)

            with self.assertRaises(WorkspacePathError):
                await ReadFileTool().execute({"path": "link.txt"}, _context(root))


class ToolExecutorTest(unittest.IsolatedAsyncioTestCase):
    async def test_pipeline_separates_model_content_from_display_data(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            tool = EchoTool()
            registry = ToolRegistry()
            registry.register(tool)
            observer = CaptureObserver()
            pipeline = ToolPipeline(
                registry,
                ToolPolicy({"echo": "allow"}),
                _context(root, max_result_chars=20),
            )

            outcome = await pipeline.execute(
                ToolCall("call-large", "echo", {"text": "x" * 100}),
                observer,
                step=1,
            )

            self.assertTrue(outcome.success)
            self.assertTrue(outcome.model_content["truncated"])
            self.assertEqual(outcome.display_data["original_chars"], 102)
            self.assertTrue(Path(outcome.display_data["artifact_path"]).is_file())
            self.assertGreaterEqual(outcome.duration_ms, 0)

    async def test_policy_deny_blocks_execution(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            tool = EchoTool()
            executor, observer = _executor(Path(temp_dir), tool, "deny")

            with self.assertRaises(ToolPolicyDenied):
                await executor.execute(
                    ToolCall("call-1", "echo", {"text": "hello"}), observer, step=1
                )

            self.assertEqual(tool.calls, 0)
            self.assertIn("tool.policy.checked", _event_types(observer))

    async def test_ask_without_handler_is_denied(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            tool = EchoTool()
            executor, observer = _executor(Path(temp_dir), tool, "ask")

            with self.assertRaises(ToolApprovalDenied):
                await executor.execute(
                    ToolCall("call-1", "echo", {"text": "hello"}), observer, step=1
                )

            self.assertEqual(tool.calls, 0)
            self.assertIn("tool.approval.denied", _event_types(observer))

    async def test_ask_executes_after_approval(self) -> None:
        async def approve(tool_name, arguments, context):
            return True

        with tempfile.TemporaryDirectory() as temp_dir:
            tool = EchoTool()
            executor, observer = _executor(
                Path(temp_dir), tool, "ask", approval_handler=approve
            )

            result = await executor.execute(
                ToolCall("call-1", "echo", {"text": "hello"}), observer, step=1
            )

            self.assertEqual(result, "hello")
            self.assertEqual(tool.calls, 1)
            self.assertIn("tool.approval.granted", _event_types(observer))

    async def test_write_file_requires_approval_and_writes_inside_workspace(self) -> None:
        async def approve(tool_name, arguments, context):
            return True

        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            executor, observer = _executor(
                root,
                WriteFileTool(),
                "ask",
                approval_handler=approve,
            )

            result = await executor.execute(
                ToolCall(
                    "call-write",
                    "write_file",
                    {"path": "notes/demo.txt", "content": "hello", "create_parents": True},
                ),
                observer,
                step=1,
            )

            self.assertEqual((root / "notes" / "demo.txt").read_text(), "hello")
            self.assertEqual(result["bytes_written"], 5)
            self.assertIn("tool.approval.requested", _event_types(observer))

    async def test_arguments_are_validated_before_execution(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            tool = EchoTool()
            executor, observer = _executor(Path(temp_dir), tool, "allow")

            with self.assertRaises(ToolArgumentsError):
                await executor.execute(
                    ToolCall("call-1", "echo", {"unknown": "value"}), observer, step=1
                )

            self.assertEqual(tool.calls, 0)

    async def test_large_result_is_saved_as_artifact(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            tool = EchoTool()
            executor, observer = _executor(root, tool, "allow", max_result_chars=20)

            result = await executor.execute(
                ToolCall("call-large", "echo", {"text": "x" * 100}), observer, step=1
            )

            self.assertTrue(result["truncated"])
            self.assertTrue(Path(result["artifact_path"]).is_file())
            self.assertIn("tool.result.truncated", _event_types(observer))

    async def test_denied_tool_schema_is_not_sent_to_model(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            registry = ToolRegistry()
            registry.register(CalculatorTool())
            executor = ToolExecutor(
                registry,
                ToolPolicy({"calculator": "deny"}),
                _context(root),
            )
            provider = FakeProvider(
                [ModelResponse(Message(role="assistant", content="没有工具"))]
            )

            await ReActAgent(
                provider,
                registry,
                tool_executor=executor,
            ).run("你好")

            self.assertEqual(provider.tool_requests[0], [])


def _context(
    root: Path,
    *,
    approval_handler=None,
    max_result_chars: int = 20000,
) -> ToolContext:
    return ToolContext(
        session_id="session",
        run_id="run",
        workspace=root,
        artifact_dir=root / "artifacts",
        max_result_chars=max_result_chars,
        approval_handler=approval_handler,
    )


def _executor(root, tool, action, *, approval_handler=None, max_result_chars=20000):
    registry = ToolRegistry()
    registry.register(tool)
    observer = CaptureObserver()
    executor = ToolExecutor(
        registry,
        ToolPolicy({tool.name: action}),
        _context(
            root,
            approval_handler=approval_handler,
            max_result_chars=max_result_chars,
        ),
    )
    return executor, observer


def _event_types(observer: CaptureObserver) -> list[str]:
    return [event_type for event_type, _payload, _step in observer.events]


if __name__ == "__main__":
    unittest.main()
