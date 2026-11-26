"""Evaluate flags the way the app will: with the Flagsmith SDK and each environment's server key.

Used by the parity check. Evaluation is remote (no default handler) so a missing flag is an error,
not a silently matching default.
"""

from __future__ import annotations

import time
from typing import Any

from hoist.flagsmith.backend import FlagsmithError
from hoist.replay.recorder import Recorder, null_recorder


class SdkEvaluator:
    def __init__(self, server_key: str, env_name: str, api_url: str | None = None,
                 recorder: Recorder | None = None) -> None:
        if not server_key:
            raise FlagsmithError(f"no server key for {env_name}")
        from flagsmith import Flagsmith

        kwargs: dict[str, Any] = {"environment_key": server_key}
        if api_url:
            kwargs["api_url"] = api_url
        self.fs = Flagsmith(**kwargs)
        self.env = env_name
        self.rec = recorder or null_recorder()

    def environment(self, names: list[str]) -> dict[str, tuple[bool, Any]]:
        t0 = time.perf_counter()
        flags = self.fs.get_environment_flags()
        out = {}
        for n in names:
            f = flags.get_flag(n)
            if getattr(f, "is_default", False):
                raise FlagsmithError(f"{n} not found in {self.env}")
            out[n] = (bool(f.enabled), f.value)
        self.rec.record("sdk", "get_environment_flags", {"env": self.env, "flags": len(names)},
                        {n: list(v) for n, v in out.items()}, duration_ms=(time.perf_counter() - t0) * 1000)
        return out

    def identity(self, identifier: str, traits: dict[str, Any], name: str) -> tuple[bool, Any]:
        f = self.fs.get_identity_flags(identifier, traits=traits, transient=True).get_flag(name)
        if getattr(f, "is_default", False):
            raise FlagsmithError(f"{name} not found in {self.env}")
        return bool(f.enabled), f.value


def evaluators_from_settings(recorder: Recorder | None = None) -> dict[str, SdkEvaluator]:
    from hoist.settings import ENVIRONMENTS, get_settings

    s = get_settings()
    return {env: SdkEvaluator(s.env_key(env), env, recorder=recorder) for env in ENVIRONMENTS}
