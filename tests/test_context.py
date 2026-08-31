import unittest

from x_claw.core.context import ContextCompactor, ContextWindow
from x_claw.core.models import Message, ToolCall


class ContextWindowTest(unittest.TestCase):
    def test_compactor_trims_large_tool_results_before_dropping_turns(self) -> None:
        history = [
            Message(role="user", content="读取文件"),
            Message(
                role="assistant",
                tool_calls=[ToolCall("call-1", "read_file", {"path": "a.txt"})],
            ),
            Message(
                role="tool",
                content="x" * 500,
                tool_call_id="call-1",
                name="read_file",
            ),
            Message(role="assistant", content="读取完成"),
        ]

        result = ContextCompactor(
            max_messages=10,
            max_tokens=1000,
            max_tool_result_chars=80,
        ).compact(history, reason="threshold")

        self.assertEqual(result.trimmed_tool_results, 1)
        self.assertEqual(result.dropped_count, 0)
        self.assertIn("tool_result_compacted", result.messages[2].content or "")
        self.assertEqual(result.reason, "threshold")

    def test_keeps_latest_complete_user_turn(self) -> None:
        history = [
            Message(role="user", content="第一轮"),
            Message(role="assistant", content="第一轮回答"),
            Message(role="user", content="第二轮"),
            Message(
                role="assistant",
                tool_calls=[ToolCall("call-2", "calculator", {"expression": "2+2"})],
            ),
            Message(role="tool", content='{"result": 4}', tool_call_id="call-2"),
            Message(role="assistant", content="第二轮回答"),
        ]

        selection = ContextWindow(max_messages=4, max_tokens=1000).select(history)

        self.assertEqual(selection.selected_count, 4)
        self.assertEqual(selection.dropped_count, 2)
        self.assertEqual(selection.messages[0].content, "第二轮")
        self.assertEqual(selection.messages[2].role, "tool")

    def test_token_budget_drops_old_turns(self) -> None:
        history = [
            Message(role="user", content="旧消息" * 100),
            Message(role="assistant", content="旧回答" * 100),
            Message(role="user", content="新消息"),
            Message(role="assistant", content="新回答"),
        ]

        selection = ContextWindow(max_messages=40, max_tokens=80).select(
            history,
            current_query="继续",
        )

        self.assertEqual([item.content for item in selection.messages], ["新消息", "新回答"])
        self.assertEqual(selection.dropped_count, 2)

    def test_never_splits_latest_tool_call_turn(self) -> None:
        history = [
            Message(role="user", content="计算"),
            Message(
                role="assistant",
                tool_calls=[ToolCall("call-1", "calculator", {"expression": "1+1"})],
            ),
            Message(role="tool", content='{"result": 2}', tool_call_id="call-1"),
            Message(role="assistant", content="结果是 2"),
        ]

        selection = ContextWindow(max_messages=2, max_tokens=20).select(history)

        self.assertEqual(selection.messages, history)
        self.assertEqual(selection.dropped_count, 0)


if __name__ == "__main__":
    unittest.main()
