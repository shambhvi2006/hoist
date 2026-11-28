"""Group scanner hits into FlagCandidates with exact per-environment values.

Value per environment, in order:
  1. env var set in a config file for that environment -> what the code computes from it
  2. setting defined for that environment (config class / settings module)
  3. the code default (os.getenv default, generic setting) -> source "code default"
  4. otherwise None (shown in the UI as missing, never guessed)
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from hoist.models import FlagCandidate, FlagKind, Occurrence
from hoist.naming import to_flagsmith_name
from hoist.redact import redact_text
from hoist.scan.classify import Decision, LLMClassifier, classify
from hoist.scan.env_values import EnvValues, read_env_values
from hoist.scan.python_scanner import EnvRead, Hit, Membership, ScanResult, SettingDef, scan_python
from hoist.settings import ENVIRONMENTS

LLM_WORKERS = 8

CODE_DEFAULT = "code default"


@dataclass
class ScanOutput:
    flags: list[FlagCandidate]
    excluded: list[FlagCandidate]
    files_scanned: int
    env_files: list[str]
    notes: list[str] = field(default_factory=list)


@dataclass
class _Group:
    name: str
    reads: list[EnvRead] = field(default_factory=list)
    defs: list[SettingDef] = field(default_factory=list)
    usages: list[Hit] = field(default_factory=list)
    members: list[Membership] = field(default_factory=list)


def _occ(h: Hit) -> Occurrence:
    return Occurrence(file=h.file, line=h.line, col=h.col, snippet=h.snippet, pattern=h.pattern)


def _value_type(values: list[Any], reads: list[EnvRead]) -> str:
    vals = [v for v in values if v is not None]
    if vals and all(isinstance(v, bool) for v in vals):
        return "bool"
    if vals and all(isinstance(v, int) and not isinstance(v, bool) for v in vals):
        return "int"
    if vals and all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in vals):
        return "float"
    if vals:
        return "str"
    for r in reads:
        if r.bool_use:
            return "bool"
        if r.cast in ("int", "float"):
            return r.cast
    return "str"


def _group(scan: ScanResult) -> dict[str, _Group]:
    groups: dict[str, _Group] = {}
    alias_to_env: dict[str, str] = {}

    def g(name: str) -> _Group:
        return groups.setdefault(name, _Group(name))

    for r in scan.env_reads:
        g(r.env_name).reads.append(r)
        if r.alias:
            alias_to_env[r.alias] = r.env_name
    for u in scan.usages:
        g(alias_to_env.get(u.name, u.name)).usages.append(u)
    for d in scan.setting_defs:
        if d.name in alias_to_env:
            continue  # NAME = os.getenv(...) is already the env read
        if d.name in groups or any(u.name == d.name for u in scan.usages):
            g(d.name).defs.append(d)
    for m in scan.memberships:
        g(m.name).members.append(m)
    # settings literals nobody reads outside their definition are framework config, not flags
    return {
        k: v for k, v in groups.items()
        if v.reads or v.members or (v.defs and v.usages)
    }


def _env_read_values(grp: _Group, ev: EnvValues) -> tuple[dict, dict, list[str]]:
    notes: list[str] = []
    # primary read: the one assigned to a constant / in a settings module, else the first
    reads = sorted(grp.reads, key=lambda r: (r.alias is None, r.file, r.line))
    primary = reads[0]
    values: dict[str, Any] = {}
    sources: dict[str, str] = {}
    for env in ENVIRONMENTS:
        raw = ev.get(env, primary.env_name)
        if raw is not None:
            values[env], sources[env] = primary.evaluate(raw), ev.sources[env][primary.env_name]
        elif primary.has_default:
            values[env], sources[env] = primary.evaluate(None), CODE_DEFAULT
        else:
            values[env] = None
        # every read site must compute the same value, otherwise a human decides
        for other in reads[1:]:
            if other.evaluate(raw) != values[env]:
                notes.append(
                    f"{other.file}:{other.line} reads {primary.env_name} differently "
                    f"({other.pattern} vs {primary.pattern})"
                )
                break
    return values, sources, sorted(set(notes))


def _setting_values(grp: _Group) -> tuple[dict, dict]:
    generic = [d for d in grp.defs if d.env is None]
    values: dict[str, Any] = {}
    sources: dict[str, str] = {}
    for env in ENVIRONMENTS:
        specific = [d for d in grp.defs if d.env == env]
        pick = specific[-1] if specific else (generic[-1] if generic else None)
        values[env] = pick.value if pick else None
        if pick:
            sources[env] = f"{pick.file}:{pick.line}" if specific else f"{CODE_DEFAULT} ({pick.file}:{pick.line})"
    return values, sources


def build_candidates(
    scan: ScanResult, ev: EnvValues, llm: LLMClassifier | None = None
) -> tuple[list[FlagCandidate], list[FlagCandidate], list[str]]:
    flags: list[FlagCandidate] = []
    excluded: list[FlagCandidate] = []
    notes: list[str] = []
    used_names: dict[str, str] = {}

    prepared = []
    for name, grp in sorted(_group(scan).items()):
        user_ids: list[str] | None = None
        inconsistent: list[str] = []
        if grp.members:
            ids = sorted({i for m in grp.members for i in m.ids})
            user_ids = ids
            values = {env: False for env in ENVIRONMENTS}
            sources = {env: "segment override for listed ids" for env in ENVIRONMENTS}
            value_type = "bool"
        elif grp.reads:
            values, sources, inconsistent = _env_read_values(grp, ev)
            value_type = _value_type(list(values.values()), grp.reads)
        else:
            values, sources = _setting_values(grp)
            value_type = _value_type(list(values.values()), [])

        hits: list[Hit] = [*grp.reads, *grp.usages, *grp.members]
        occurrences = sorted((_occ(h) for h in hits), key=lambda o: (o.file, o.line, o.col))
        def_occ = [
            Occurrence(file=d.file, line=d.line, col=1, snippet=f"{d.name} = {d.value!r}",
                       pattern="settings literal")
            for d in grp.defs
        ]
        occurrences += def_occ
        prepared.append((name, grp, user_ids, values, sources, value_type, inconsistent, occurrences))

    # Borderline names go to the LLM; run those calls side by side (each one can take tens of seconds).
    def _decide(item: tuple) -> Decision:
        name, _, user_ids, _, _, value_type, _, occurrences = item
        return classify(name, value_type, bool(user_ids), [o.snippet for o in occurrences], llm=llm)

    if llm is None:
        decisions = [_decide(it) for it in prepared]
    else:
        with ThreadPoolExecutor(max_workers=LLM_WORKERS) as pool:
            decisions = list(pool.map(_decide, prepared))

    for (name, grp, user_ids, values, sources, value_type, inconsistent, occurrences), d in zip(
        prepared, decisions, strict=True
    ):
        reason = d.reason
        confidence = d.confidence
        if inconsistent:
            confidence = min(confidence, 0.7)
            reason += " Read in inconsistent ways: " + "; ".join(inconsistent)
        if any(m.negated for m in grp.members):
            confidence = min(confidence, 0.8)
            reason += " Used as a blocklist (not in); check the segment logic."

        fname = to_flagsmith_name(name)
        if fname in used_names and used_names[fname] != name:
            fname = f"{fname}_{len(used_names)}"
            notes.append(f"Name clash: {name} renamed to {fname}")
        used_names[fname] = name

        cand = FlagCandidate(
            source_name=name,
            flagsmith_name=fname,
            kind=d.kind or (FlagKind.RELEASE if value_type == "bool" else FlagKind.CONFIG),
            value_type=value_type,  # type: ignore[arg-type]
            values=values,
            value_sources=sources,
            user_ids=user_ids,
            occurrences=occurrences,
            confidence=confidence,
            reason=reason.strip(),
            excluded=d.excluded,
        )
        if d.excluded:
            # values of excluded items never leave the scanner (rule 5)
            cand.values, cand.value_sources = {}, {}
            for o in cand.occurrences:
                o.snippet = redact_text(o.snippet)
            excluded.append(cand)
        else:
            flags.append(cand)
    return flags, excluded, notes


def scan_repo(repo: str | Path, llm: LLMClassifier | None = None) -> ScanOutput:
    scan = scan_python(repo)
    ev = read_env_values(repo)
    flags, excluded, notes = build_candidates(scan, ev, llm=llm)
    notes = [*scan.skipped, *notes]
    return ScanOutput(flags, excluded, scan.files_scanned, ev.files, notes)
