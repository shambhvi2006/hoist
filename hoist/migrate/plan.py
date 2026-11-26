"""Scan output -> MigrationPlan, user edits, and plan storage in artifacts/plans/."""

from __future__ import annotations

import re
import subprocess
import uuid
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from hoist.models import FlagCandidate, FlagKind, MigrationPlan
from hoist.scan.candidates import ScanOutput

PLANS_DIR = Path("artifacts/plans")
NAME_RE = re.compile(r"^[a-z][a-z0-9_]{0,99}$")


def git_sha(repo: Path) -> str:
    try:
        return subprocess.run(
            ["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True, check=True
        ).stdout.strip()
    except (subprocess.CalledProcessError, FileNotFoundError):
        return "unknown"


def build_plan(repo: str | Path, out: ScanOutput, repo_name: str = "") -> MigrationPlan:
    repo = Path(repo)
    files = sorted({o.file for c in out.flags for o in c.occurrences})
    return MigrationPlan(
        id=f"plan-{uuid.uuid4().hex[:10]}",
        repo=repo_name or repo.resolve().name,
        commit_sha=git_sha(repo),
        flags=out.flags,
        excluded=out.excluded,
        files_to_change=files,
    )


def remove_after_tag(plan: MigrationPlan, today: date | None = None) -> str:
    d = (today or date.today()) + timedelta(days=plan.remove_after_days)
    return f"remove-after-{d.isoformat()}"


class FlagEdit(BaseModel):
    source_name: str
    flagsmith_name: str | None = None
    kind: FlagKind | None = None
    include: bool | None = None  # False = untick (moves to excluded with reason)


class PlanEdits(BaseModel):
    flags: list[FlagEdit] = []
    remove_after_days: int | None = None


class PlanEditError(ValueError):
    pass


def apply_edits(plan: MigrationPlan, edits: PlanEdits) -> MigrationPlan:
    by_name: dict[str, FlagCandidate] = {c.source_name: c for c in plan.flags + plan.excluded}
    for e in edits.flags:
        c = by_name.get(e.source_name)
        if c is None:
            raise PlanEditError(f"unknown flag {e.source_name!r}")
        if e.flagsmith_name is not None:
            if not NAME_RE.match(e.flagsmith_name):
                raise PlanEditError(f"invalid Flagsmith name {e.flagsmith_name!r} (snake_case)")
            c.flagsmith_name = e.flagsmith_name
        if e.kind is not None:
            if c.kind == FlagKind.USER_LIST or e.kind == FlagKind.USER_LIST:
                if c.kind != e.kind:
                    raise PlanEditError("user lists cannot change kind")
            elif c.value_type == "bool" and e.kind == FlagKind.CONFIG:
                raise PlanEditError("a boolean cannot become a config value")
            elif c.value_type != "bool" and e.kind in (FlagKind.RELEASE, FlagKind.OPS):
                raise PlanEditError("a non-boolean must stay a config value")
            c.kind = e.kind
        if e.include is not None:
            if e.include and c.excluded and c.values == {} and "secret" in c.reason.lower():
                raise PlanEditError("secrets can never be migrated (rule 5)")
            if e.include and c.excluded:
                raise PlanEditError("excluded items cannot be re-included; rescan instead")
            if not e.include and not c.excluded:
                c.excluded = True
                c.reason = f"Unticked by a person. {c.reason}"
    if edits.remove_after_days is not None:
        if not 1 <= edits.remove_after_days <= 365:
            raise PlanEditError("remove_after_days must be 1..365")
        plan.remove_after_days = edits.remove_after_days
    flags = [c for c in by_name.values() if not c.excluded]
    names = [c.flagsmith_name for c in flags]
    dupes = {n for n in names if names.count(n) > 1}
    if dupes:
        raise PlanEditError(f"duplicate Flagsmith names: {sorted(dupes)}")
    plan.flags = sorted(flags, key=lambda c: c.source_name)
    plan.excluded = sorted((c for c in by_name.values() if c.excluded), key=lambda c: c.source_name)
    plan.files_to_change = sorted({o.file for c in plan.flags for o in c.occurrences})
    return plan


def save_plan(plan: MigrationPlan, plans_dir: Path = PLANS_DIR) -> Path:
    plans_dir.mkdir(parents=True, exist_ok=True)
    p = plans_dir / f"{plan.id}.json"
    p.write_text(plan.model_dump_json(indent=2))
    return p


def load_plan(plan_id: str, plans_dir: Path = PLANS_DIR) -> MigrationPlan:
    if not re.match(r"^plan-[a-f0-9]{10}$", plan_id):
        raise FileNotFoundError(plan_id)
    return MigrationPlan.model_validate_json((plans_dir / f"{plan_id}.json").read_text())


def summary(plan: MigrationPlan) -> dict[str, Any]:
    kinds: dict[str, int] = {}
    for c in plan.flags:
        kinds[c.kind.value] = kinds.get(c.kind.value, 0) + 1
    return {
        "flags": len(plan.flags),
        "excluded": len(plan.excluded),
        "files": len(plan.files_to_change),
        "occurrences": sum(len(c.occurrences) for c in plan.flags),
        "by_kind": kinds,
        "needs_check": sum(1 for c in plan.flags if c.confidence < 1.0),
    }
