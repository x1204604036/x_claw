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


class BootstrapTest(unittest.TestCase):
    def test_importing_dependencies_has_no_configuration_side_effects(self) -> None:
        project_src = Path(__file__).parents[1] / "src"
        environment = os.environ.copy()
        environment.pop("X_CLAW_CONFIG", None)
        environment["PYTHONPATH"] = str(project_src)

        with tempfile.TemporaryDirectory() as temporary:
            result = subprocess.run(
                [
                    sys.executable,
                    "-c",
                    "import x_claw.dependencies; print('imported')",
                ],
                cwd=temporary,
                env=environment,
                capture_output=True,
                text=True,
                check=False,
            )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "imported")

    def test_build_application_returns_isolated_service_graphs(self) -> None:
        from x_claw.bootstrap import build_application

        with tempfile.TemporaryDirectory() as first, tempfile.TemporaryDirectory() as second:
            first_root = Path(first)
            second_root = Path(second)

            first_services = build_application(write_config(first_root))
            second_services = build_application(write_config(second_root))

        self.assertIsNot(first_services.database, second_services.database)
        self.assertIsNot(first_services.sessions, second_services.sessions)
        self.assertIsNot(first_services.request_tasks, second_services.request_tasks)
        self.assertIsNot(first_services.knowledge_repository, second_services.knowledge_repository)
        self.assertIn("knowledge_search", first_services.tools.names())
        self.assertEqual(
            first_services.config.workspace.resolve(),
            (first_root / "workspace").resolve(),
        )
        self.assertEqual(
            second_services.config.workspace.resolve(),
            (second_root / "workspace").resolve(),
        )

    def test_create_app_owns_the_explicit_service_graph(self) -> None:
        from x_claw.bootstrap import build_application
        from x_claw.webapp.app import create_app

        with tempfile.TemporaryDirectory() as temporary:
            services = build_application(write_config(Path(temporary)))

            app = create_app(services=services)

        self.assertIs(app.state.services, services)


if __name__ == "__main__":
    unittest.main()
