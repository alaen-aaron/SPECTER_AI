from __future__ import annotations

from typing import Any

from app.domain.exceptions import InvalidPluginConfigError
from app.plugins.base import PluginResult, run_with_active_runner
from app.plugins.gitleaks_plugin import GitleaksPlugin


class RecordingRunner:
    def __init__(self) -> None:
        self.command: list[str] | None = None

    def run(
        self,
        command: list[str],
        *,
        timeout_seconds: int,
        target: str = "",
        metadata: dict[str, Any] | None = None,
    ) -> PluginResult:
        self.command = command
        return PluginResult(True, "[]", "", 0)


def test_gitleaks_uses_checked_out_repo_helper_in_executor() -> None:
    runner = RecordingRunner()
    plugin = GitleaksPlugin()
    config = {"repo_url": "https://github.com/example/project", "branch": "release/1.0"}

    result = run_with_active_runner(runner, lambda: plugin.execute(config, 120))

    assert result.success
    assert runner.command == [
        "specter-gitleaks-scan",
        "https://github.com/example/project",
        "release/1.0",
    ]
    assert "--branch" not in (runner.command or [])


def test_gitleaks_rejects_non_https_repository_urls() -> None:
    try:
        GitleaksPlugin().validate_config({"repo_url": "file:///tmp/source"})
    except InvalidPluginConfigError as exc:
        assert "https URL" in str(exc)
    else:
        raise AssertionError("non-HTTPS repository URLs must be rejected")
