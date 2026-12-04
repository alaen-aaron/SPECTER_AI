from __future__ import annotations

from typing import Any

from app.infrastructure.execution.authorized_target_runner import AuthorizedTargetRunner
from app.plugins.base import PluginResult


class RecordingRunner:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def run(
        self,
        command: list[str],
        *,
        timeout_seconds: int,
        target: str = "",
        metadata: dict[str, Any] | None = None,
    ) -> PluginResult:
        self.calls.append({"command": command, "target": target, "metadata": metadata})
        return PluginResult(True, "ok", "", 0)


def test_gitleaks_repository_must_match_a_scope_validated_target_host() -> None:
    inner = RecordingRunner()
    runner = AuthorizedTargetRunner(inner, ["mercadolivre.com"])

    result = runner.run(
        ["specter-gitleaks-scan", "https://github.com/alaen-aaron/SPECTER_AI", "main"],
        timeout_seconds=120,
        target="https://github.com/alaen-aaron/SPECTER_AI",
        metadata={"plugin": "gitleaks"},
    )

    assert not result.success
    assert "must exactly match" in result.stderr
    assert inner.calls == []


def test_gitleaks_repository_runs_when_host_matches_authorized_target() -> None:
    inner = RecordingRunner()
    runner = AuthorizedTargetRunner(inner, ["https://github.com/alaen-aaron/SPECTER_AI"])

    result = runner.run(
        ["specter-gitleaks-scan", "https://github.com/alaen-aaron/SPECTER_AI", "main"],
        timeout_seconds=120,
        target="https://github.com/alaen-aaron/SPECTER_AI",
        metadata={"plugin": "gitleaks"},
    )

    assert result.success
    assert len(inner.calls) == 1
