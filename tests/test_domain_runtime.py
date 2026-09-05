import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


def write_config(root: Path) -> Path:
    path = root / "config.toml"
    path.write_text(
        f'''default_provider = "fake"
workspace = "{(root / 'workspace').as_posix()}"
tool_workspace = "{root.as_posix()}"

[agents.assistant]
provider = "fake"
model = "test-model"
''',
        encoding="utf-8",
    )
    return path


class DomainRuntimeTest(unittest.TestCase):
    def tearDown(self) -> None:
        from x_claw.runtime import reset

        reset()

    def test_importing_domain_instances_does_not_create_workspace(self) -> None:
        project_src = Path(__file__).parents[1] / "src"
        environment = os.environ.copy()
        environment.pop("X_CLAW_CONFIG", None)
        environment["PYTHONPATH"] = str(project_src)

        with tempfile.TemporaryDirectory() as temporary:
            result = subprocess.run(
                [
                    sys.executable,
                    "-c",
                    "import x_claw.storage.runtime; print('imported')",
                ],
                cwd=temporary,
                env=environment,
                capture_output=True,
                text=True,
                check=False,
            )
            created = list(Path(temporary).iterdir())

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "imported")
        self.assertEqual(created, [])

    def test_storage_instances_share_one_database(self) -> None:
        from x_claw.runtime import configure, initialize
        from x_claw.storage.runtime import get_runtime

        with tempfile.TemporaryDirectory() as temporary:
            configure(write_config(Path(temporary)))
            initialize()
            storage = get_runtime()

            self.assertIs(storage.sessions.database, storage.database)
            self.assertFalse(hasattr(storage.sessions, "resolve"))

    def test_retrieval_and_tools_share_one_retriever(self) -> None:
        from x_claw.retrieval.runtime import get_runtime as get_retrieval_runtime
        from x_claw.runtime import configure, initialize
        from x_claw.tools.runtime import get_runtime as get_tool_runtime

        with tempfile.TemporaryDirectory() as temporary:
            configure(write_config(Path(temporary)))
            initialize()
            tool_runtime = get_tool_runtime()
            retrieval_runtime = get_retrieval_runtime()

        self.assertIn("knowledge_search", tool_runtime.tools.names())
        self.assertIs(
            tool_runtime.knowledge_retriever,
            retrieval_runtime.knowledge_retriever,
        )

    def test_reset_rebuilds_instances_for_new_config(self) -> None:
        from x_claw.runtime import configure, initialize, reset
        from x_claw.storage.runtime import get_runtime

        with tempfile.TemporaryDirectory() as first, tempfile.TemporaryDirectory() as second:
            configure(write_config(Path(first)))
            initialize()
            first_database = get_runtime().database

            reset()
            configure(write_config(Path(second)))
            initialize()
            second_database = get_runtime().database

        self.assertIsNot(first_database, second_database)
        self.assertNotEqual(first_database.path, second_database.path)


if __name__ == "__main__":
    unittest.main()
