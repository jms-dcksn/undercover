"""Real backend with temporary SQLite; never load development credentials."""

import os
from tempfile import TemporaryDirectory

import uvicorn

from e2e import fixtures


def main() -> None:
    with TemporaryDirectory(prefix="undercover-e2e-") as directory:
        os.environ.pop("DATABASE_URL", None)
        os.environ["SQLITE_DATABASE_URL"] = f"sqlite:///{directory}/business.sqlite"
        os.environ["UNDERCOVER_AGENT"] = "http://127.0.0.1:8003"
        os.environ["LANGFUSE_TRACING_ENABLED"] = "false"
        os.environ["OPENROUTER_API_KEY"] = ""
        fixtures.prepare()
        uvicorn.run("backend.main:app", host="127.0.0.1", port=8010)


if __name__ == "__main__":
    main()
