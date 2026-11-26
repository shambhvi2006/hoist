"""Thin wrapper over the `flagsmith` CLI (v2). Read-only uses: listing flags, evaluating an
identity as an independent cross-check, and the A0 smoke test. Writes go through MCP (rule 6).

The CLI's FLAGSMITH_API_URL is the bare host (https://api.flagsmith.com), unlike Hoist's
setting which ends in /api/v1/ — this wrapper strips the suffix.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
from typing import Any

from hoist.flagsmith.backend import FlagsmithError
from hoist.replay.recorder import Recorder, null_recorder


def cli_base_url(api_url: str) -> str:
    u = api_url.rstrip("/")
    for suffix in ("/api/v1", "/api"):
        u = u.removesuffix(suffix)
    return u


class FlagsmithCli:
    def __init__(self, api_key: str, api_url: str, project: str | int,
                 recorder: Recorder | None = None, binary: str = "flagsmith") -> None:
        path = shutil.which(binary)
        if not path:
            raise FlagsmithError("flagsmith CLI not installed (brew install Flagsmith/tap/flagsmith)")
        self.bin = path
        self.project = str(project)
        self.rec = recorder or null_recorder()
        self.env = {
            **os.environ,
            "FLAGSMITH_API_KEY": api_key,
            "FLAGSMITH_API_URL": cli_base_url(api_url),
            "FLAGSMITH_NO_INPUT": "1",
        }

    def run(self, *args: str, environment: str | None = None) -> Any:
        cmd = [self.bin, *args, "--json", "-p", self.project]
        if environment:
            cmd += ["-e", environment]
        t0 = time.perf_counter()
        p = subprocess.run(cmd, capture_output=True, text=True, env=self.env, timeout=120)
        ok = p.returncode == 0
        try:
            out: Any = json.loads(p.stdout) if p.stdout.strip() else None
        except json.JSONDecodeError:
            out = p.stdout[:2000]
        self.rec.record("cli", "flagsmith " + " ".join(args), {"environment": environment},
                        out if ok else p.stderr[:500], ok=ok,
                        duration_ms=(time.perf_counter() - t0) * 1000)
        if not ok:
            raise FlagsmithError(f"flagsmith {' '.join(args)} failed: {p.stderr.strip()[:300]}")
        return out

    def version(self) -> str:
        p = subprocess.run([self.bin, "--version"], capture_output=True, text=True, timeout=30)
        return p.stdout.strip()

    def flag_list(self, environment: str) -> Any:
        return self.run("flag", "list", environment=environment)

    def evaluate(self, feature: str, environment: str, identity: str | None = None,
                 traits: dict[str, str] | None = None) -> Any:
        args = ["evaluate", feature]
        if identity:
            args += ["--identity", identity]
        for k, v in (traits or {}).items():
            args += ["--trait", f"{k}={v}"]
        return self.run(*args, environment=environment)

    def feature_get(self, feature: str) -> Any:
        return self.run("feature", "get", feature)


def cli_from_settings(recorder: Recorder | None = None) -> FlagsmithCli:
    from hoist.settings import get_settings

    s = get_settings()
    return FlagsmithCli(s.flagsmith_api_key.get_secret_value(), s.flagsmith_api_url,
                        s.flagsmith_project_id, recorder)
