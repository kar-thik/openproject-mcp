"""The console entry point: configuration problems become messages and exit codes."""

from __future__ import annotations

from pathlib import Path

import pytest

from openproject_mcp.__main__ import EXIT_CONFIG_ERROR, EXIT_OK, main
from tests.conftest import TEST_URL


class _Served(Exception):
    """Raised in place of serving, to prove startup got that far."""


@pytest.fixture(autouse=True)
def configured_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """A valid minimal environment, away from any ``.env`` in the working directory."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("OPENPROJECT_URL", TEST_URL)
    monkeypatch.setenv("OPENPROJECT_API_KEY", "test-token")


@pytest.fixture
def no_serving(monkeypatch: pytest.MonkeyPatch) -> None:
    """Stop ``main`` where it would start serving."""
    import openproject_mcp.server as server

    def refuse(*args: object, **kwargs: object) -> None:
        raise _Served

    monkeypatch.setattr(server, "build_server", refuse)


def test_start_creates_a_missing_relative_upload_root(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, no_serving: None
) -> None:
    monkeypatch.setenv("OPENPROJECT_MCP_UPLOAD_ROOT", "tmp/mcp-upload-root")
    with pytest.raises(_Served):
        main([])
    assert (tmp_path / "tmp" / "mcp-upload-root").is_dir()


def test_check_reports_a_missing_root_without_creating_it(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("OPENPROJECT_MCP_DOWNLOAD_ROOT", str(tmp_path / "downloads"))
    assert main(["--check"]) == EXIT_OK
    err = capsys.readouterr().err
    assert "OPENPROJECT_MCP_DOWNLOAD_ROOT does not exist and will be created at startup" in err
    assert "configuration OK" in err
    assert not (tmp_path / "downloads").exists()


def test_start_refuses_a_root_that_is_a_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "file").write_text("x")
    monkeypatch.setenv("OPENPROJECT_MCP_UPLOAD_ROOT", str(tmp_path / "file"))
    assert main([]) == EXIT_CONFIG_ERROR
    assert "OPENPROJECT_MCP_UPLOAD_ROOT must be a directory" in capsys.readouterr().err


def test_start_refuses_a_root_it_cannot_create(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "file").write_text("x")
    monkeypatch.setenv("OPENPROJECT_MCP_UPLOAD_ROOT", str(tmp_path / "file" / "below"))
    assert main([]) == EXIT_CONFIG_ERROR
    err = capsys.readouterr().err
    assert "a file root could not be created" in err
    assert "OPENPROJECT_MCP_UPLOAD_ROOT could not be created" in err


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
