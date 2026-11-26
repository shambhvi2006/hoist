"""Where the API gets its outside-world clients. Tests and replay swap these out.

Live mode builds real clients from .env; nothing here invents data.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from hoist.replay.recorder import Recorder


@dataclass
class Services:
    # each factory takes the run's Recorder
    backend: Callable[[Recorder], tuple[Any, Callable[[], None]]] | None = None
    evaluators: Callable[[Recorder], dict[str, Any]] | None = None
    sim_client: Callable[[str], Any] | None = None  # env name -> SimClient
    llm: Callable[[Recorder], Any] | None = None
    open_pr: Callable[..., Any] | None = None
    run_tests: Callable[..., Any] | None = None
    workspace: Path = field(default_factory=lambda: Path("workspace"))


def live_services() -> Services:
    from hoist.experiment.simulator import SdkSimClient
    from hoist.flagsmith.mcp_client import make_backend
    from hoist.flagsmith.sdk_eval import evaluators_from_settings
    from hoist.github.pr import open_pull_request
    from hoist.llm import make_llm
    from hoist.migrate.parity import run_tests
    from hoist.settings import get_settings

    def backend(rec: Recorder):
        b, conn = make_backend(rec)
        return b, conn.close

    def sim(env: str):
        return SdkSimClient(get_settings().env_key(env))

    return Services(backend=backend, evaluators=evaluators_from_settings, sim_client=sim,
                    llm=make_llm, open_pr=open_pull_request, run_tests=run_tests)


_current: Services | None = None


def get_services() -> Services:
    global _current
    if _current is None:
        _current = live_services()
    return _current


def set_services(s: Services | None) -> None:
    global _current
    _current = s
