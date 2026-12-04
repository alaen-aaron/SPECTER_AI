#!/usr/bin/env python3
"""Clone a declared HTTPS repository snapshot and scan it with Gitleaks."""

from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
from pathlib import Path


def main() -> int:
    if len(sys.argv) < 3:
        print("usage: gitleaks_scan.py HTTPS_REPO_URL BRANCH [GITLEAKS_FLAGS...]", file=sys.stderr)
        return 2

    repo_url, branch, *flags = sys.argv[1:]
    with tempfile.TemporaryDirectory(prefix="specter-gitleaks-", dir="/tmp") as temp_dir:
        checkout = str(Path(temp_dir) / "repo")
        clone = subprocess.run(
            ["git", "clone", "--depth", "1", "--single-branch", "--branch", branch,
             "--", repo_url, checkout],
            capture_output=True,
            text=True,
            check=False,
        )
        if clone.returncode:
            sys.stderr.write(clone.stderr)
            return clone.returncode

        scanner = shutil.which("gitleaks")
        if scanner is None:
            print("gitleaks binary not found", file=sys.stderr)
            return 127
        result = subprocess.run(
            [scanner, "detect", "--source", checkout, "--report-format", "json", "--no-banner", *flags],
            capture_output=True,
            text=True,
            check=False,
        )
        sys.stdout.write(result.stdout)
        sys.stderr.write(result.stderr)
        return result.returncode


if __name__ == "__main__":
    raise SystemExit(main())
