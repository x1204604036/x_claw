import unittest

from x_claw.webapp.utils.trace import TraceProjector, visible_trace


class TraceProjectorTest(unittest.TestCase):
    def test_live_and_stored_tool_events_share_one_projection(self) -> None:
        projector = TraceProjector()
        payload = {
            "name": "calculator",
            "result": {"value": 42},
            "duration_ms": 3.5,
        }

        live = projector.project(
            "tool.completed",
            payload,
            step=2,
            run_id="run-1",
        )
        stored = visible_trace(
            [
                {
                    "event_type": "tool.completed",
                    "payload": payload,
                    "step": 2,
                }
            ]
        )[0]

        self.assertEqual(live["title"], "工具 calculator 已完成")
        self.assertEqual(live["kind"], "tool")
        self.assertEqual(live["details"], {"结果": {"value": 42}, "耗时毫秒": 3.5})
        self.assertEqual(
            {key: live[key] for key in stored},
            stored,
        )

    def test_hidden_low_level_event_is_not_projected(self) -> None:
        self.assertIsNone(
            TraceProjector().project(
                "model.stream.delta",
                {"content": "secret"},
                step=1,
            )
        )

    def test_agent_resolution_exposes_inheritance_without_system_prompt(self) -> None:
        projected = TraceProjector().project(
            "agent.resolved",
            {
                "name": "reviewer",
                "provider": "qwen",
                "model": None,
                "inherits_from": ["preset:readonly"],
                "tools": ["read_file"],
                "skills": ["project-summary"],
                "max_steps": 10,
                "system_prompt": "internal prompt",
            },
            step=None,
        )

        self.assertEqual(projected["title"], "加载 Agent：reviewer")
        self.assertEqual(projected["details"]["继承"], ["preset:readonly"])
        self.assertNotIn("system_prompt", projected["details"])


if __name__ == "__main__":
    unittest.main()
