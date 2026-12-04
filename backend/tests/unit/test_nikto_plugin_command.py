from __future__ import annotations

from typing import Any

from app.plugins.base import PluginResult, run_with_active_runner
from app.plugins.nikto_plugin import NiktoPlugin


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
        return PluginResult(True, "{}", "", 0)


def test_nikto_captures_json_on_stdout_without_creating_dev_file() -> None:
    runner = RecordingRunner()
    result = run_with_active_runner(
        runner,
        lambda: NiktoPlugin().execute({"target": "example.test"}, 120),
    )

    assert result.success
    assert runner.command == ["nikto", "-h", "example.test", "-Format", "json"]
    assert "/dev/stdout" not in (runner.command or [])
