import tempfile
import unittest
from pathlib import Path

from tests.test_domain_runtime import write_config


class ApplicationRuntimeTest(unittest.TestCase):
    def tearDown(self) -> None:
        from x_claw.application.services import services

        services.reset()

    def test_conversations_resolves_one_complete_application_runtime(self) -> None:
        from x_claw.application.runtime import get_runtime
        from x_claw.runtime import configure, initialize

        with tempfile.TemporaryDirectory() as temporary:
            configure(write_config(Path(temporary)))
            initialize()
            runtime = get_runtime()
            service = runtime.conversations

        self.assertIs(service, runtime.conversations)
        self.assertFalse(hasattr(service, "resolve"))
        self.assertIs(service.turn_executor, runtime.turn_executor)
        self.assertIs(service.multi_executor, runtime.multi_agent_executor)

    def test_router_factories_build_without_service_arguments(self) -> None:
        from x_claw.application.bootstrap import build_services
        from x_claw.application.services import services
        from x_claw.webapp.routers import (
            build_catalog_router,
            build_chat_router,
            build_knowledge_router,
            build_records_router,
        )

        with tempfile.TemporaryDirectory() as temporary:
            services.install(build_services(write_config(Path(temporary))))
            routers = (
                build_catalog_router(),
                build_chat_router(),
                build_knowledge_router(),
                build_records_router(),
            )

        paths = {route.path for router in routers for route in router.routes}
        self.assertIn("/health", paths)
        self.assertIn("/v1/chat", paths)
        self.assertIn("/v1/knowledge/search", paths)
        self.assertIn("/v1/sessions", paths)


if __name__ == "__main__":
    unittest.main()
