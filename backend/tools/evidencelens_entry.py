"""Child entry point for a Research-Agent source checkout. No backend imports."""

import asyncio
import json
import sys
from pathlib import Path


async def main() -> None:
    sys.path.insert(0, str(Path(sys.argv[1]) / "src"))
    from evidencelens.config import Settings
    from evidencelens.llm_client import HybridLLMClient
    from evidencelens.pipeline import run_full_research_pipeline
    from evidencelens.schemas import ResearchMode
    from evidencelens.tools.web import WebToolkit

    request = json.load(sys.stdin)
    settings = Settings(_env_file=None)
    toolkit = WebToolkit(settings)
    try:
        result = await run_full_research_pipeline(
            request["query"],
            mode=ResearchMode(request["depth"].upper()),
            client=HybridLLMClient(settings),
            toolkit=toolkit,
        )
        Path("report.json").write_text(result.model_dump_json(), encoding="utf-8")
    finally:
        await toolkit.aclose()


if __name__ == "__main__":
    asyncio.run(main())
