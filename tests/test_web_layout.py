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


if __name__ == "__main__":
    unittest.main()
