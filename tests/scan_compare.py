"""Compare a scan with a hand-made expected file (used by tests and scripts/acceptance.py A1)."""
from __future__ import annotations

import json
from pathlib import Path

from hoist.scan.candidates import ScanOutput


def compare(out: ScanOutput, expected_path: str | Path) -> list[str]:
    exp = json.loads(Path(expected_path).read_text())
    problems: list[str] = []
    got = {c.source_name: c for c in out.flags}
    for name, e in exp["flags"].items():
        c = got.get(name)
        if c is None:
            problems.append(f"missing flag {name}")
            continue
        for k in ("flagsmith_name", "value_type", "values", "user_ids"):
            if getattr(c, k) != e[k]:
                problems.append(f"{name}.{k}: got {getattr(c, k)!r}, expected {e[k]!r}")
        if c.kind.value != e["kind"]:
            problems.append(f"{name}.kind: got {c.kind.value}, expected {e['kind']}")
        if (c.confidence == 1.0) != e["rule_match"]:
            problems.append(f"{name}: rule_match mismatch (confidence {c.confidence})")
    for name in got.keys() - exp["flags"].keys():
        problems.append(f"unexpected flag {name} (false positive)")
    got_ex = sorted(c.source_name for c in out.excluded)
    if got_ex != exp["excluded"]:
        problems.append(f"excluded: got {got_ex}, expected {exp['excluded']}")
    return problems
