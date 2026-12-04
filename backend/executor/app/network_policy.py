"""
Target-only network policy enforcement (SRS §7.3).

Each plugin container runs on its own ephemeral Docker bridge network,
and its egress is restricted by a short-lived helper container which
shares only the plugin container's network namespace. The helper installs
iptables rules there, with `NET_ADMIN` scoped to that namespace. Only the declared
target addresses (plus loopback, Docker's embedded DNS, and established
connection return traffic) are permitted; everything else is dropped.

This is the infrastructure-level enforcement of the Scope Guard: even a
bug in the API/worker-layer allow-list check cannot give the plugin
container unrestricted egress, because the container's OUTPUT chain
defaults to DROP. If the rules cannot be installed, the executor fails
closed (the command is never run with unrestricted network access).

The executor itself does not join the host PID namespace or need elevated
Linux capabilities. The plugin containers get no capabilities; the
temporary helper gets only `NET_ADMIN`, no Docker socket, and no additional
network attachment.
"""

from __future__ import annotations

import ipaddress
import socket
from dataclasses import dataclass, field
from urllib.parse import urlsplit

_DOCKER_EMBEDDED_DNS = "127.0.0.11"


class NetworkPolicyError(RuntimeError):
    """Raised when target-only egress cannot be enforced (fail closed)."""


@dataclass(frozen=True, slots=True)
class NetworkPolicy:
    policy: str = "target-only"
    allowed_addresses: tuple[str, ...] = ()
    rules_applied: int = 0
    details: dict[str, object] = field(default_factory=dict)


def _is_ip(value: str) -> bool:
    try:
        ipaddress.ip_address(value)
        return True
    except ValueError:
        return False


def _is_cidr(value: str) -> bool:
    try:
        ipaddress.ip_network(value, strict=False)
        return True
    except ValueError:
        return False


def _resolve_host(value: str) -> list[str]:
    """Resolve a hostname to its A-record IPs (fail closed on error)."""
    try:
        infos = socket.getaddrinfo(value, None, socket.AF_INET, socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise NetworkPolicyError(
            f"cannot resolve target hostname '{value}' for network policy: {exc}"
        ) from None
    return sorted({info[4][0] for info in infos})


def expand_target_addresses(targets: list[str]) -> list[str]:
    """
    Expand declared targets (IP, CIDR, or domain) into the IP/CIDR
    addresses that the plugin container is allowed to reach.
    """
    allowed: list[str] = []
    for target in targets:
        if _is_ip(target) or _is_cidr(target):
            allowed.append(target)
        else:
            host = target
            if "://" in target:
                parsed = urlsplit(target)
                if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
                    raise NetworkPolicyError("URL target must use http or https and include a host")
                host = parsed.hostname
            allowed.extend(_resolve_host(host))
    return allowed


def target_only_rule_commands(allowed_addresses: list[str]) -> list[list[str]]:
    """Return argv-only iptables commands for the target-only OUTPUT policy."""
    rules: list[tuple[str, list[str]]] = [
        ("OUTPUT", ["-o", "lo", "-j", "ACCEPT"]),
        (
            "OUTPUT",
            ["-m", "conntrack", "--ctstate", "ESTABLISHED,RELATED", "-j", "ACCEPT"],
        ),
        ("OUTPUT", ["-d", _DOCKER_EMBEDDED_DNS, "-p", "udp", "--dport", "53", "-j", "ACCEPT"]),
        ("OUTPUT", ["-d", _DOCKER_EMBEDDED_DNS, "-p", "tcp", "--dport", "53", "-j", "ACCEPT"]),
    ]
    rules.extend(("OUTPUT", ["-d", address, "-j", "ACCEPT"]) for address in allowed_addresses)
    rules.append(("OUTPUT", ["-j", "DROP"]))
    return [["iptables", "-A", chain, *args] for chain, args in rules]
