import unittest
from pathlib import Path


class WebLayoutTest(unittest.TestCase):
    def test_long_answers_stay_inside_the_chat_viewport(self) -> None:
        page = (
            Path(__file__).parents[1] / "src" / "x_claw" / "web" / "index.html"
        ).read_text(encoding="utf-8")

        self.assertIn(".main{display:grid", page)
        self.assertIn("min-height:0;height:100%;overflow:hidden", page)
        self.assertIn(
            ".messages{min-width:0;min-height:0;overflow-y:auto;overflow-x:hidden",
            page,
        )
        self.assertIn("overflow-wrap:anywhere", page)
        self.assertIn(".bubble pre{max-width:100%;overflow:auto", page)
        self.assertIn('id="modelSelect"', page)
        self.assertIn('api("/v1/models")', page)
        self.assertIn("provider:selected.provider,model:selected.model", page)
        self.assertIn('id="manageBtn"', page)
        self.assertIn('api("/v1/skills")', page)
        self.assertIn('api("/v1/config")', page)
        self.assertIn('method:"PATCH"', page)
        self.assertIn("执行说明", page)
        self.assertIn('e==="tool.started"', page)
        self.assertIn('e==="tool.completed"', page)
        self.assertIn('e==="turn.started"', page)
        self.assertIn('e==="step.started"', page)
        self.assertIn('e==="step.ended"', page)
        self.assertIn('e==="turn.ended"', page)
        self.assertIn("不包含模型内部隐式推理", page)
        self.assertIn("streamEl.dataset.raw=data.answer", page)
        self.assertIn('event.event_type==="run.completed"', page)


if __name__ == "__main__":
    unittest.main()
