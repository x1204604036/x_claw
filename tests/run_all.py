"""Run all direct module checks."""
import asyncio
import tempfile
from pathlib import Path

from tests.config.test_config import check_config
from tests.models.test_models import check_models
from tests.tools.test_tools import check_tools
from tests.agent.test_agent import check_agent
from tests.web.test_api import check_api

async def main() -> None:
    await check_config()
    await check_models()
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        await check_tools(root / "tools")
        await check_agent(root / "agent")
        await check_api(root / "api")
    print("all checks passed")


if __name__ == "__main__":
    asyncio.run(main())
