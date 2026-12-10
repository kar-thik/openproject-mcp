"""The console entry point: configuration problems become messages and exit codes."""

from __future__ import annotations

from pathlib import Path

import pytest

from openproject_mcp.__main__ import EXIT_CONFIG_ERROR, EXIT_OK, main
from tests.conftest import TEST_URL


@pytest.fixture(autouse=True)
def configured_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """A valid minimal environment, away from any ``.env`` in the working directory."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("OPENPROJECT_URL", TEST_URL)
    monkeypatch.setenv("OPENPROJECT_API_KEY", "test-token")


def test_check_accepts_known_disabled_tools(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("OPENPROJECT_MCP_DISABLE_TOOLS", "delete_work_package,delete_project")
    assert main(["--check"]) == EXIT_OK
    assert "configuration OK" in capsys.readouterr().err


def test_check_refuses_an_unknown_disabled_tool(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("OPENPROJECT_MCP_DISABLE_TOOLS", "delete_workpackage")
    assert main(["--check"]) == EXIT_CONFIG_ERROR
    err = capsys.readouterr().err
    assert "cannot start" in err
    assert "delete_workpackage (did you mean delete_work_package?)" in err


def test_start_refuses_an_unknown_disabled_tool_before_serving(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("OPENPROJECT_MCP_DISABLE_TOOLS", "not_a_tool")
    assert main([]) == EXIT_CONFIG_ERROR
    assert (
        "OPENPROJECT_MCP_DISABLE_TOOLS names unknown tools: not_a_tool" in capsys.readouterr().err
    )
