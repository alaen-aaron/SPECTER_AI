from __future__ import annotations

import socket

import pytest

from executor.app import network_policy


def test_expand_url_target_resolves_only_its_hostname(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []

    def fake_getaddrinfo(host: str, *args: object, **kwargs: object) -> list[tuple[object, ...]]:
        calls.append(host)
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("203.0.113.25", 0))]

    monkeypatch.setattr(network_policy.socket, "getaddrinfo", fake_getaddrinfo)

    assert network_policy.expand_target_addresses(["https://example.test/path?q=1"]) == [
        "203.0.113.25"
    ]
    assert calls == ["example.test"]


def test_expand_target_addresses_rejects_non_http_url() -> None:
    with pytest.raises(network_policy.NetworkPolicyError, match="http or https"):
        network_policy.expand_target_addresses(["ftp://example.test/repo"])
