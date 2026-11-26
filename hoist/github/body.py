"""Generated PR bodies. Every number comes from artifacts (rule 7)."""

from __future__ import annotations

from typing import Any

from hoist.github.pr import FOOTER
from hoist.migrate.parity import ParityReport, parity_markdown
from hoist.migrate.rewrite import RewriteResult
from hoist.models import FlagKind, MigrationPlan


def _v(v: Any) -> str:
    if v is None:
        return "—"
    if isinstance(v, bool):
        return "on" if v else "off"
    return f"`{v}`"


def plan_table(plan: MigrationPlan) -> str:
    rows = ["| Flagsmith flag | Was | Kind | development | staging | production | Reads |",
            "|---|---|---|---|---|---|---|"]
    for c in plan.flags:
        if c.kind == FlagKind.USER_LIST:
            vals = [f"{len(c.user_ids or [])} ids (segment)"] * 3
        else:
            vals = [_v(c.values.get(e)) for e in ("development", "staging", "production")]
        check = "" if c.confidence >= 1.0 else " ⚠️ check"
        rows.append(f"| `{c.flagsmith_name}`{check} | `{c.source_name}` | {c.kind.value} | "
                    f"{' | '.join(vals)} | {len(c.occurrences)} |")
    return "\n".join(rows)


def migration_pr_body(plan: MigrationPlan, apply_summary: dict, rw: RewriteResult,
                      parity: ParityReport, flagsmith_url: str, open_anyway: bool = False) -> str:
    kinds: dict[str, int] = {}
    for c in plan.flags:
        kinds[c.kind.value] = kinds.get(c.kind.value, 0) + 1
    parts = []
    if open_anyway:
        parts.append("> [!WARNING]\n> A person chose **open anyway**: parity or tests did not fully pass. "
                     "Review the tables below before merging.\n")
    parts += [
        "## What this does",
        f"Moves **{len(plan.flags)} hand-rolled feature flags** "
        f"({', '.join(f'{n} {k}' for k, n in sorted(kinds.items()))}) into "
        f"[Flagsmith]({flagsmith_url}), and reads them through `{rw.helper_path}` "
        f"({rw.replaced} reads rewritten in {len(rw.files_changed)} files). "
        "If Flagsmith is unreachable, every flag falls back to exactly what the old code computed.",
        "",
        f"Scanned commit `{plan.commit_sha[:12]}`. {len(plan.excluded)} values were left out "
        "(secrets and infrastructure config are never migrated).",
        "",
        "## Flags", plan_table(plan), "",
        "## Parity", parity_markdown(parity),
        "## Flagsmith changes (via the Flagsmith MCP server)",
        f"- Features created: {apply_summary.get('features_created', 0)} "
        f"(already present: {apply_summary.get('features_existing', 0)})",
        f"- Environment states set: {apply_summary.get('states_set', 0)}",
        f"- Segments created: {apply_summary.get('segments_created', 0)}, "
        f"segment overrides: {apply_summary.get('overrides_created', 0)}",
        f"- Tags created: {apply_summary.get('tags_created', 0)}",
        "",
    ]
    if rw.needs_human:
        parts += ["## Needs a human", "Hoist did not change these; please review:", ""]
        parts += [f"- `{n.file}:{n.line}` `{n.snippet}` ({n.flag}): {n.why}" for n in rw.needs_human]
        parts.append("")
    if plan.excluded:
        parts += ["<details><summary>Left out on purpose</summary>", ""]
        parts += [f"- `{c.source_name}`: {c.reason}" for c in plan.excluded]
        parts += ["", "</details>", ""]
    parts += [
        "## Before merging",
        "- Set `FLAGSMITH_ENVIRONMENT_KEY` (server-side key) for each deployment.",
        "- For Code References, add repo variable `FLAGSMITH_PROJECT_ID` and secret "
        "`FLAGSMITH_ADMIN_API_KEY`.",
        "",
        "---",
        FOOTER,
    ]
    return "\n".join(parts)


def cleanup_pr_body(flag: str, winner: str, verdict_summary: str, rw_files: list[str],
                    needs_human: list[str], tests: Any) -> str:
    parts = [
        "## What this does",
        f"The experiment on `{flag}` finished with **{winner}** as the winner (see the verdict below). "
        f"This removes the losing branch from the code in {len(rw_files)} file(s).",
        "",
        "## Verdict", verdict_summary, "",
        "The flag stays in Flagsmith, tagged `experiment-done`, until a person archives it.",
        "",
    ]
    if tests:
        parts += [f"**Repo tests:** `{tests.command}` → {tests.passed} passed, {tests.failed} failed, "
                  f"{tests.errors} errors", ""]
    if needs_human:
        parts += ["## Needs a human", *[f"- {n}" for n in needs_human], ""]
    parts += ["Experiment traffic was **SIMULATED** by Hoist's labelled simulator.", "", "---", FOOTER]
    return "\n".join(parts)
