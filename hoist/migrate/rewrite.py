"""Rewrite the repo's flag reads to the Flagsmith SDK (spec 8.3).

1. Generate `hoist_flags.py` (one client, default handler returning the OLD values exactly).
2. Replace each read with `hoist_flags.is_enabled(...)` / `hoist_flags.value(...)`. Code does this
   from the tree-sitter node of each occurrence. Definitions (NAME = os.getenv(...), settings
   literals) stay, so imports keep working; their reads are what get replaced.
3. Anything code cannot rewrite safely may be handed to the LLM as exact find/replace pairs. An
   edit is applied only if its `find` matches exactly once; the file must re-parse and compile.
4. Whatever is left is listed under "Needs a human" in the PR.
"""

from __future__ import annotations

import pprint
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from hoist.llm import LLM
from hoist.models import FlagCandidate, FlagKind, MigrationPlan, Occurrence
from hoist.scan.candidates import CODE_DEFAULT
from hoist.scan.python_scanner import _PARSER, EnvRead, is_settings_file, scan_python, text, walk

USAGE_PATTERNS = {"constant", "settings.attr", 'app.config["X"]', "app.config.get"}
TEMPLATE = Path(__file__).with_name("hoist_flags_template.py")
CODE_REFS_WORKFLOW = """name: Flagsmith Code References
on:
  push:
    branches: [main]
jobs:
  collect-code-references:
    name: Collect
    uses: Flagsmith/ci/.github/workflows/collect-code-references.yml@v1.0.0
    permissions:
      contents: read
    with:
      flagsmith_project_id: ${{ vars.FLAGSMITH_PROJECT_ID }}
    secrets:
      flagsmith_admin_api_key: ${{ secrets.FLAGSMITH_ADMIN_API_KEY }}
"""
REQUIREMENT = "flagsmith>=6.3.0"


@dataclass
class NeedsHuman:
    flag: str
    file: str
    line: int
    snippet: str
    why: str


@dataclass
class RewriteResult:
    helper_path: str
    helper_import: str
    files_changed: list[str] = field(default_factory=list)
    replaced: int = 0
    by_llm: int = 0
    needs_human: list[NeedsHuman] = field(default_factory=list)
    requirements_file: str | None = None
    workflow_path: str | None = None
    # commit groups for the PR: (message, [paths])
    groups: list[tuple[str, list[str]]] = field(default_factory=list)

    def summary(self) -> dict[str, Any]:
        return {"files_changed": len(self.files_changed), "replaced": self.replaced,
                "by_llm": self.by_llm, "needs_human": len(self.needs_human),
                "helper": self.helper_path, "requirements": self.requirements_file}


# --------------------------------------------------------------------------- targets


def is_env_read(o: Occurrence) -> bool:
    return any(k in o.pattern for k in ("environ", "getenv"))


def targets(c: FlagCandidate) -> list[Occurrence]:
    """The occurrences to replace with a helper call."""
    if c.kind == FlagKind.USER_LIST:
        return [o for o in c.occurrences if " in " in o.pattern]
    usages = [o for o in c.occurrences if o.pattern in USAGE_PATTERNS]
    if usages:
        # A bare constant inside a settings module runs once, at import, and reads the module's own
        # variable (tests reload the module with a patched env). Leave those; rewrite runtime reads.
        return [o for o in usages if not (o.pattern == "constant" and is_settings_file(o.file))]
    return [o for o in c.occurrences if is_env_read(o)]  # inline reads with no constant


def helper_call(c: FlagCandidate, o: Occurrence, q: str) -> str:
    name = f"{q}{c.flagsmith_name}{q}"
    if c.kind == FlagKind.USER_LIST:
        left = re.split(r"\s+(?:not\s+)?in\s+", o.snippet, maxsplit=1)[0].strip()
        neg = re.search(r"\snot\s+in\s", o.snippet) is not None
        call = f"hoist_flags.is_enabled({name}, user={left})"
        return f"not {call}" if neg else call
    if c.value_type == "bool":
        return f"hoist_flags.is_enabled({name})"
    return f"hoist_flags.value({name})"


# --------------------------------------------------------------------------- helper module


def _helper_location(repo: Path, files: list[str]) -> tuple[str, str]:
    """(path of hoist_flags.py, import line). Inside the app package when all files share one."""
    tops = {f.split("/")[0] for f in files if "/" in f}
    if len(tops) == 1 and all("/" in f for f in files):
        pkg = tops.pop()
        if (repo / pkg / "__init__.py").exists() or _imports_package(repo, pkg):
            return f"{pkg}/hoist_flags.py", f"from {pkg} import hoist_flags"
    return "hoist_flags.py", "import hoist_flags"


def _imports_package(repo: Path, pkg: str) -> bool:
    pat = re.compile(rf"^\s*(from|import)\s+{re.escape(pkg)}[\s.]", re.MULTILINE)
    return any(pat.search(p.read_text(errors="ignore")) for p in (repo / pkg).rglob("*.py"))


def _env_spec(r: EnvRead) -> dict[str, Any]:
    default = r.default if r.has_default else None
    compare = [r.compare[0], list(r.compare[1]) if r.compare[0] in ("in", "not in") else r.compare[1]] \
        if r.compare else None
    return {"env": r.env_name, "has_default": r.has_default, "default": default,
            "str_ops": r.str_ops, "cast": r.cast, "compare": compare, "truthy": r.truthy}


def render_helper(plan: MigrationPlan, reads: list[EnvRead]) -> str:
    by_env: dict[str, EnvRead] = {}
    for r in sorted(reads, key=lambda r: (r.alias is None, r.file, r.line)):
        by_env.setdefault(r.env_name, r)
    env_reads, settings, user_lists, types, attrs = {}, {}, {}, {}, {}
    for c in plan.flags:
        n = c.flagsmith_name
        types[n] = c.value_type
        if c.kind == FlagKind.USER_LIST:
            user_lists[n] = c.user_ids or []
        elif c.source_name in by_env:
            env_reads[n] = _env_spec(by_env[c.source_name])
            if by_env[c.source_name].alias:
                attrs[n] = by_env[c.source_name].alias
        else:
            vals = dict(c.values)
            default = next((c.values[e] for e, s in c.value_sources.items()
                            if s.startswith(CODE_DEFAULT)), c.values.get("development"))
            settings[n] = {"default": default, **vals}

    def lit(d: Any) -> str:
        return pprint.pformat(d, sort_dicts=True, width=100)

    src = TEMPLATE.read_text()
    for k, v in {"__ENV_READS__": env_reads, "__SETTINGS__": settings,
                 "__USER_LISTS__": user_lists, "__TYPES__": types,
                 "__SETTINGS_ATTRS__": attrs}.items():
        src = src.replace(k, lit(v))
    return src.replace("__PLAN_ID__", plan.id).replace("__COMMIT__", plan.commit_sha[:12])


# --------------------------------------------------------------------------- source edits


def _valid(src: str, path: str) -> str | None:
    tree = _PARSER.parse(src.encode())
    if tree.root_node.has_error:
        return "does not parse (tree-sitter)"
    try:
        compile(src, path, "exec")
    except SyntaxError as e:
        return f"does not compile: {e.msg} (line {e.lineno})"
    return None


def _find_node(root, o: Occurrence):
    want = (o.line - 1, o.col - 1)
    for n in walk(root):
        if (n.start_point[0], n.start_point[1]) == want and text(n) == o.snippet:
            return n
    return None


def _quote_for(node) -> str:
    p = node.parent
    while p is not None:
        if p.type == "string":
            start = text(p).lstrip("rbfuRBFU")
            return "'" if start.startswith('"') else '"'
        p = p.parent
    return '"'


def _unsafe(node) -> str | None:
    p = node.parent
    if p is not None and p.type in ("assignment", "augmented_assignment") and \
            p.child_by_field_name("left") == node:
        return "assigned to, not read"
    if p is not None and p.type == "delete_statement":
        return "deleted"
    return None


def _add_import(src: str, line: str) -> str:
    if re.search(rf"^{re.escape(line)}\s*$", src, re.MULTILINE):
        return src
    tree = _PARSER.parse(src.encode())
    last_end = None
    for stmt in tree.root_node.named_children:
        if stmt.type in ("import_statement", "import_from_statement", "future_import_statement"):
            last_end = stmt.end_byte
        elif stmt.type == "expression_statement" and stmt.named_children and \
                stmt.named_children[0].type == "string" and last_end is None:
            last_end = stmt.end_byte  # module docstring
        elif stmt.type != "comment":
            break
    b = src.encode()
    if last_end is None:
        return f"{line}\n{src}"
    return (b[:last_end] + f"\n{line}".encode() + b[last_end:]).decode()


def _rewrite_file(repo: Path, rel: str, items: list[tuple[FlagCandidate, Occurrence]],
                  import_line: str, res: RewriteResult) -> list[tuple[FlagCandidate, Occurrence, str]]:
    """Deterministic rewrite. Returns the occurrences left for the LLM / a human."""
    path = repo / rel
    src = path.read_text()
    root = _PARSER.parse(src.encode()).root_node
    edits: list[tuple[int, int, str]] = []
    left: list[tuple[FlagCandidate, Occurrence, str]] = []
    for c, o in items:
        node = _find_node(root, o)
        if node is None:
            left.append((c, o, "occurrence not found at its recorded position"))
            continue
        why = _unsafe(node)
        if why:
            left.append((c, o, why))
            continue
        edits.append((node.start_byte, node.end_byte, helper_call(c, o, _quote_for(node))))
    if not edits:
        return left
    b = src.encode()
    for start, end, new in sorted(edits, reverse=True):
        b = b[:start] + new.encode() + b[end:]
    new_src = _add_import(b.decode(), import_line)
    problem = _valid(new_src, rel)
    if problem:
        return left + [(c, o, f"rewrite {problem}") for c, o in items
                       if not any(x[1] is o for x in left)]
    path.write_text(new_src)
    res.replaced += len(edits)
    res.files_changed.append(rel)
    return left


def apply_exact_edits(src: str, edits: list[dict]) -> tuple[str, list[dict], list[tuple[dict, str]]]:
    """Apply find/replace pairs whose `find` occurs exactly once in the ORIGINAL source and does
    not overlap another edit. Returns (new src, applied, rejected)."""
    spans: list[tuple[int, int, dict]] = []
    rejected: list[tuple[dict, str]] = []
    for e in edits:
        find = e.get("find", "")
        n = src.count(find) if find else 0
        if n != 1:
            rejected.append((e, f"find text matches {n} times"))
            continue
        start = src.index(find)
        end = start + len(find)
        if any(start < s_end and s_start < end for s_start, s_end, _ in spans):
            rejected.append((e, "overlaps another edit"))
            continue
        spans.append((start, end, e))
    out = src
    for start, end, e in sorted(spans, key=lambda t: t[0], reverse=True):
        out = out[:start] + e.get("replace", "") + out[end:]
    return out, [e for _, _, e in sorted(spans, key=lambda t: t[0])], rejected


def _llm_pass(repo: Path, rel: str, items: list[tuple[FlagCandidate, Occurrence, str]],
              import_line: str, llm: LLM, res: RewriteResult) -> list[tuple[FlagCandidate, Occurrence, str]]:
    path = repo / rel
    src = path.read_text()
    lines = [
        f"- line {o.line}: `{o.snippet}` reads flag `{c.flagsmith_name}` "
        f"({'on/off' if c.value_type == 'bool' or c.kind == FlagKind.USER_LIST else c.value_type} value). "
        f"Replace the read with `{helper_call(c, o, chr(34))}`. Code skipped it because: {why}."
        for c, o, why in items
    ]
    instructions = (
        "Replace each feature-flag read listed below with the given helper call from the "
        f"`hoist_flags` module (imported with `{import_line}`). If a listed line writes to the "
        "value rather than reading it, leave it unchanged.\n" + "\n".join(lines)
    )
    try:
        out = llm.propose_edits(rel, src, instructions)
    except Exception as e:  # noqa: BLE001
        return [(c, o, f"{why}; LLM failed ({type(e).__name__})") for c, o, why in items]
    new_src, applied, _rejected = apply_exact_edits(src, out.get("edits", []))
    if not applied:
        return items
    new_src = _add_import(new_src, import_line)
    if _valid(new_src, rel):
        return items
    covered = [(c, o, w) for c, o, w in items if o.snippet not in new_src or
               any(o.snippet in e["find"] for e in applied)]
    path.write_text(new_src)
    res.by_llm += len(covered)
    if rel not in res.files_changed:
        res.files_changed.append(rel)
    return [x for x in items if x not in covered]


def _add_requirement(repo: Path) -> str | None:
    for name in ("requirements.txt", "requirements/base.txt", "requirements/prod.txt",
                 "requirements/production.txt"):
        p = repo / name
        if p.exists():
            body = p.read_text()
            if not re.search(r"^flagsmith\b", body, re.MULTILINE | re.IGNORECASE):
                p.write_text(body.rstrip("\n") + f"\n{REQUIREMENT}\n")
            return name
    py = repo / "pyproject.toml"
    if py.exists():
        body = py.read_text()
        if re.search(r"['\"]flagsmith", body):
            return "pyproject.toml"
        m = re.search(r"^dependencies\s*=\s*\[", body, re.MULTILINE)
        if m:
            py.write_text(body[: m.end()] + f'\n    "{REQUIREMENT}",' + body[m.end():])
            return "pyproject.toml"
    return None


def rewrite_repo(repo: str | Path, plan: MigrationPlan, llm: LLM | None = None,
                 add_workflow: bool = True) -> RewriteResult:
    repo = Path(repo)
    helper_path, import_line = _helper_location(repo, plan.files_to_change)
    reads = scan_python(repo).env_reads
    (repo / helper_path).write_text(render_helper(plan, reads))
    res = RewriteResult(helper_path=helper_path, helper_import=import_line)
    res.groups.append(("Add hoist_flags helper backed by Flagsmith", [helper_path]))

    per_file: dict[str, list[tuple[FlagCandidate, Occurrence]]] = {}
    for c in plan.flags:
        for o in targets(c):
            per_file.setdefault(o.file, []).append((c, o))

    for rel, items in sorted(per_file.items()):
        if rel == helper_path:
            continue
        left = _rewrite_file(repo, rel, items, import_line, res)
        if left and llm is not None:
            left = _llm_pass(repo, rel, left, import_line, llm, res)
        res.needs_human += [NeedsHuman(c.flagsmith_name, o.file, o.line, o.snippet, why)
                            for c, o, why in left]
    if res.files_changed:
        res.groups.append(("Read feature flags through Flagsmith", sorted(res.files_changed)))

    res.requirements_file = _add_requirement(repo)
    if res.requirements_file:
        res.groups.append((f"Add {REQUIREMENT}", [res.requirements_file]))
    else:
        res.needs_human.append(NeedsHuman("-", "-", 0, "-", f"no requirements file found; add {REQUIREMENT}"))

    if add_workflow:
        wf = ".github/workflows/flagsmith-code-references.yml"
        (repo / wf).parent.mkdir(parents=True, exist_ok=True)
        (repo / wf).write_text(CODE_REFS_WORKFLOW)
        res.workflow_path = wf
        res.groups.append(("Add Flagsmith Code References workflow", [wf]))
    return res
