import json
from pathlib import Path


def test_app_launcher_owns_three_processes_and_preserves_database_url():
    scripts = json.loads(Path("package.json").read_text())["scripts"]
    assert "npm:dev:agent" in scripts["dev"]
    assert "npm:dev:backend" in scripts["dev"]
    assert "npm:dev:dashboard" in scripts["dev"]
    assert "--env-file .env" in scripts["dev:agent"]
    assert "--env-file .env" in scripts["dev:backend"]
    assert scripts["start"] == "npm run dev"
    assert "backend.local" not in str(scripts)
