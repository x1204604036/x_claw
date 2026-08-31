import unittest

from x_claw.core.events import AgentEvent, EventType


class AgentEventTest(unittest.TestCase):
    def test_event_keeps_an_immutable_payload_snapshot(self) -> None:
        payload = {"status": "running", "nested": {"count": 1}}

        event = AgentEvent.create(EventType.STEP_STARTED, payload, step=2)
        payload["status"] = "mutated"
        payload["nested"]["count"] = 99

        self.assertEqual(event.event_type, "step.started")
        self.assertEqual(event.step, 2)
        self.assertEqual(
            event.payload,
            {"status": "running", "nested": {"count": 1}},
        )

        first_read = event.payload
        first_read["status"] = "changed again"
        self.assertEqual(event.payload["status"], "running")


if __name__ == "__main__":
    unittest.main()
