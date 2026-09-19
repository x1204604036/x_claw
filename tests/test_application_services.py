import tempfile
import unittest
from pathlib import Path

from tests.test_domain_runtime import write_config


class ApplicationServicesTest(unittest.TestCase):
    def tearDown(self) -> None:
        from x_claw.application.services import services

        services.reset()

    def test_services_require_explicit_installation(self) -> None:
        from x_claw.application.services import ServicesNotInstalledError, services

        with self.assertRaises(ServicesNotInstalledError):
            _ = services.config

    def test_bootstrap_builds_a_complete_service_graph(self) -> None:
        from x_claw.application.bootstrap import build_services

        with tempfile.TemporaryDirectory() as temporary:
            built = build_services(write_config(Path(temporary)))

        self.assertIs(built.conversations.turn_executor, built.turn_executor)
        self.assertIs(built.tools.get("knowledge_search").retriever, built.knowledge_retriever)


if __name__ == "__main__":
    unittest.main()
