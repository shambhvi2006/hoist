"""Prove nothing changed (spec 8.4).

For every flag × environment, evaluate with the SDK and that environment's server key and compare
with the value the old code computed. For user lists, every listed id must be enabled and 20
non-listed ids must be disabled. Then run the repo's tests. The PR opens only if every row matches
and the tests pass (or a person explicitly approves "open anyway").
"""

from __future__ import annotations

import os
import random
import re
import shlex
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from pydantic import BaseModel

from hoist.models import FlagKind, MigrationPlan, ParityRow
from hoist.naming import coerce, values_match
from hoist.replay.recorder import Recorder, null_recorder

NON_LISTED_SAMPLE = 20


class Evaluator(Protocol):
    def environment(self, names: list[str]) -> dict[str, tuple[bool, Any]]: ...
    def identity(self, identifier: str, traits: dict[str, Any], name: str) -> tuple[bool, Any]: ...


class TestRun(BaseModel):
    command: str
    exit_code: int
    passed: int = 0
    failed: int = 0
    errors: int = 0
    skipped: int = 0
    duration_s: float = 0.0
    tail: str = ""

    @property
    def ok(self) -> bool:
        return self.exit_code == 0 and self.failed == 0 and self.errors == 0


class ParityReport(BaseModel):
    plan_id: str
    rows: list[ParityRow]
    tests_before: TestRun | None = None
    tests_after: TestRun | None = None
    evaluated_with: str = "Flagsmith Python SDK, server-side key per environment"

    @property
    def matched(self) -> int:
        return sum(r.match for r in self.rows)

    @property
    def all_match(self) -> bool:
        return bool(self.rows) and all(r.match for r in self.rows)

    @property
    def ready_for_pr(self) -> bool:
        return self.all_match and (self.tests_after is None or self.tests_after.ok)


def _non_listed(ids: list[str], seed: str, n: int = NON_LISTED_SAMPLE) -> list[str]:
    rnd = random.Random(seed)
    listed = set(ids)
    numeric = all(i.isdigit() for i in ids)
    out: list[str] = []
    while len(out) < n:
        cand = str(rnd.randint(1, 10_000_000)) if numeric else f"hoist-parity-{rnd.randint(1, 10**9)}@example.invalid"
        if cand not in listed and cand not in out:
            out.append(cand)
    return out


def check_parity(plan: MigrationPlan, evaluators: dict[str, Evaluator],
                 recorder: Recorder | None = None) -> list[ParityRow]:
    rec = recorder or null_recorder()
    rows: list[ParityRow] = []
    plain = [c for c in plan.flags if c.kind != FlagKind.USER_LIST]
    lists = [c for c in plan.flags if c.kind == FlagKind.USER_LIST]
    for env, ev in evaluators.items():
        got = ev.environment([c.flagsmith_name for c in plain]) if plain else {}
        for c in plain:
            old = c.values.get(env)
            enabled, value = got[c.flagsmith_name]
            if c.value_type == "bool":
                new: Any = enabled
                match = old is not None and values_match(old, new, "bool")
            else:
                try:
                    new = coerce(value, c.value_type)
                except ValueError:
                    new = value
                match = old is not None and values_match(old, new, c.value_type)
            rows.append(ParityRow(flag=c.flagsmith_name, env=env, old=old, new=new, match=match))
        for c in lists:
            ids = c.user_ids or []
            for uid in ids:
                enabled, _ = ev.identity(uid, {"user_id": uid}, c.flagsmith_name)
                rows.append(ParityRow(flag=c.flagsmith_name, env=env, old=True, new=enabled,
                                      match=enabled is True, identity=uid))
            for uid in _non_listed(ids, f"{plan.id}:{c.flagsmith_name}"):
                enabled, _ = ev.identity(uid, {"user_id": uid}, c.flagsmith_name)
                rows.append(ParityRow(flag=c.flagsmith_name, env=env, old=False, new=enabled,
                                      match=enabled is False, identity=uid))
    rec.record("info", "parity", {"plan": plan.id},
               {"rows": len(rows), "matched": sum(r.match for r in rows)})
    return rows


# --------------------------------------------------------------------------- tests


_COUNT = re.compile(r"(\d+) (passed|failed|errors?|skipped)")


def parse_pytest(output: str) -> dict[str, int]:
    counts = {"passed": 0, "failed": 0, "errors": 0, "skipped": 0}
    lines = [ln for ln in output.splitlines() if re.search(r"\d+ (passed|failed|error)", ln)]
    if lines:
        for n, kind in _COUNT.findall(lines[-1]):
            counts["errors" if kind.startswith("error") else kind] = int(n)
    return counts


@dataclass
class TestEnv:
    """A venv outside the repo (so it is never committed) with the repo's deps + pytest."""

    repo: Path
    venv: Path
    log: list[str] = field(default_factory=list)

    def python(self) -> str:
        return str(self.venv / "bin" / "python")

    def _pyproject(self) -> dict:
        f = self.repo / "pyproject.toml"
        if not f.exists():
            return {}
        import tomllib

        try:
            return tomllib.loads(f.read_text())
        except tomllib.TOMLDecodeError:
            return {}

    def python_version(self) -> str:
        """HOIST_TEST_PYTHON, else the lowest version the repo's requires-python allows, else 3.12."""
        if os.environ.get("HOIST_TEST_PYTHON"):
            return os.environ["HOIST_TEST_PYTHON"]
        req = self._pyproject().get("project", {}).get("requires-python", "")
        m = re.search(r">=?\s*(3\.\d+)", req)
        return m.group(1) if m else "3.12"

    def ensure(self) -> None:
        if not (self.venv / "bin" / "python").exists():
            self._run(["uv", "venv", str(self.venv), "--python", self.python_version(), "--seed"])
        pkgs = ["pytest"]
        pp = self._pyproject()
        pyproject = str(self.repo / "pyproject.toml")
        # test tools often live in a PEP 735 dependency group (e.g. pytest-django in `dev`)
        for name in ("test", "tests", "dev"):
            if name in pp.get("dependency-groups", {}):
                pkgs += ["--group", f"{pyproject}:{name}"]
        if (self.repo / "requirements.txt").exists():
            pkgs += ["-r", str(self.repo / "requirements.txt")]
        for extra in ("requirements-dev.txt", "requirements_test.txt", "requirements/test.txt",
                      "requirements/dev.txt"):
            if (self.repo / extra).exists():
                pkgs += ["-r", str(self.repo / extra)]
        if pp.get("project") and "build-system" not in pp:
            pkgs += ["-r", pyproject]  # an app, not a package: install its dependencies only
        elif (self.repo / "pyproject.toml").exists() or (self.repo / "setup.py").exists():
            pkgs += ["-e", str(self.repo)]
        self._run(["uv", "pip", "install", "--python", self.python(), *pkgs])

    def _run(self, cmd: list[str]) -> None:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=900)
        self.log.append(" ".join(cmd) + "\n" + p.stdout[-2000:] + p.stderr[-2000:])
        if p.returncode != 0:
            raise RuntimeError(f"{' '.join(cmd[:3])} failed: {p.stderr[-500:]}")


def run_tests(repo: str | Path, venv_dir: str | Path, command: list[str] | None = None,
              recorder: Recorder | None = None, label: str = "tests") -> TestRun:
    repo = Path(repo).resolve()
    rec = recorder or null_recorder()
    te = TestEnv(repo, Path(venv_dir).resolve())
    te.ensure()
    from hoist.settings import get_settings

    s = get_settings()
    cmd = command or [te.python(), "-m", "pytest", "-q", "-p", "no:cacheprovider", *shlex.split(s.hoist_test_args)]
    env = {k: v for k, v in os.environ.items() if not k.startswith(("FLAGSMITH_", "HOIST_"))}
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    if s.hoist_test_setup:
        sp = subprocess.run(s.hoist_test_setup, shell=True, cwd=repo, capture_output=True, text=True,
                            timeout=600, env=env)
        rec.record("info", f"{label}_setup", {"command": s.hoist_test_setup},
                   (sp.stdout + sp.stderr)[-300:], ok=sp.returncode == 0)
    t0 = time.perf_counter()
    p = subprocess.run(cmd, cwd=repo, capture_output=True, text=True, timeout=1800, env=env)
    dur = time.perf_counter() - t0
    out = p.stdout + p.stderr
    tr = TestRun(command=" ".join(Path(c).name if i == 0 else c for i, c in enumerate(cmd)),
                 exit_code=p.returncode, duration_s=round(dur, 1), tail=out[-1500:],
                 **parse_pytest(out))
    rec.record("info", label, {"command": tr.command},
               {"passed": tr.passed, "failed": tr.failed, "errors": tr.errors,
                "exit_code": tr.exit_code, "duration_s": tr.duration_s}, ok=tr.ok)
    return tr


# --------------------------------------------------------------------------- output


def _fmt(v: Any) -> str:
    if v is None:
        return "—(missing)"
    return f"`{v!r}`" if not isinstance(v, bool) else ("on" if v else "off")


def parity_markdown(report: ParityReport) -> str:
    lines = [
        f"**Parity: {report.matched}/{len(report.rows)} rows match** "
        f"({report.evaluated_with}).", "",
        "| Flag | Environment | Identity | Before (old code) | After (Flagsmith) | Match |",
        "|---|---|---|---|---|---|",
    ]
    # user-list rows are many; show listed ids and a count for the sampled non-listed ids
    sampled: dict[tuple[str, str], list[bool]] = {}
    for r in report.rows:
        if r.identity is not None and r.old is False:
            sampled.setdefault((r.flag, r.env), []).append(r.match)
            continue
        lines.append(f"| `{r.flag}` | {r.env} | {r.identity or ''} | {_fmt(r.old)} | {_fmt(r.new)} | "
                     f"{'✅' if r.match else '❌'} |")
    for (flag, env), ms in sorted(sampled.items()):
        lines.append(f"| `{flag}` | {env} | {len(ms)} random non-listed ids | off | "
                     f"{sum(ms)}/{len(ms)} off | {'✅' if all(ms) else '❌'} |")
    for label, t in (("before", report.tests_before), ("after", report.tests_after)):
        if t:
            lines += ["", f"**Repo tests {label} migration:** `{t.command}` → {t.passed} passed, "
                          f"{t.failed} failed, {t.errors} errors ({t.duration_s}s)"]
    return "\n".join(lines) + "\n"


def write_report(report: ParityReport, out_dir: str | Path = "artifacts") -> Path:
    d = Path(out_dir) / report.plan_id
    d.mkdir(parents=True, exist_ok=True)
    data = report.model_dump()
    data.update(matched=report.matched, total=len(report.rows), all_match=report.all_match,
                ready_for_pr=report.ready_for_pr)
    import json

    (d / "parity.json").write_text(json.dumps(data, indent=2, default=str))
    (d / "parity.md").write_text(parity_markdown(report))
    return d / "parity.json"


class InMemoryEvaluator:
    """Adapter so tests can run parity against InMemoryFlagsmith."""

    def __init__(self, fake, env: str) -> None:
        self.fake, self.env = fake, env

    def environment(self, names):
        return {n: self.fake.evaluate(self.env, n) for n in names}

    def identity(self, identifier, traits, name):
        return self.fake.evaluate(self.env, name, traits)
