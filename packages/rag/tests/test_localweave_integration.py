from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def test_localweave_registers_rag_as_on_demand_server() -> None:
    registry = json.loads((ROOT / "app/configs/mcp-servers.json").read_text())

    server = registry["servers"]["qwenstack-rag"]
    assert server["transport"] == "stdio"
    assert server["command"] == "./rag/.venv/bin/localweave-rag-mcp"
    assert server["args"] == []
    assert server["auto_start"] is False
    assert server["restart_on_failure"] is False
    assert server["proxy_timeout"] == 900
    assert server["env"]["RAG_LOCALWEAVE_TOKEN"] == {
        "source": "keyring",
        "key": "rag_maintainer_api_key",
    }


def test_rag_has_dedicated_non_enhancing_api_identity() -> None:
    config = json.loads((ROOT / "app/configs/api-keys.json").read_text())

    client = config["keys"]["replace-with-generated-token"]
    assert client["client_name"] == "rag-maintainer"
    assert client["enhance"] is False


def test_deploy_script_installs_isolated_rag_environment() -> None:
    script = (ROOT / "app/scripts/localweave-update.zsh").read_text()

    assert "RAG_DEPS_FILE='rag/pyproject.toml'" in script
    assert '"$DEPLOY_DIR/rag/.venv/bin/pip" install -q -e "$DEPLOY_DIR/rag"' in script
    assert "rag_deps_changed" in script


def test_ci_runs_rag_lint_and_unit_tests() -> None:
    workflow = (ROOT / ".github/workflows/ci.yml").read_text()

    assert "name: RAG" in workflow
    assert "pip install -e rag" in workflow
    assert "pytest rag/tests/" in workflow
    assert "ruff check rag/localweave_rag rag/tests" in workflow
