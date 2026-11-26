"""Remove the losing branch of an experiment flag from the code (spec 8.8).

After the migration the code reads the flag as `hoist_flags.is_enabled('<flag>')`; treatment means
"on", control means "off". Code does the cleanup from the tree-sitter nodes:
  * `if <flag>:` / `if not <flag>:` with an else (no elif)  -> keep only the winning body
  * `if <flag>:` with no else, flag off                        -> drop the statement
  * `a if <flag> else b`                                       -> keep the winning side
  * anything else                                             -> replace the call with True/False
Every file must re-parse and compile; a file that does not is left unchanged ("Needs a human").
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from hoist.migrate.rewrite import _valid
from hoist.scan.python_scanner import _PARSER, iter_python_files, literal, text, walk


@dataclass
class CleanupResult:
    flag: str
    winner: str
    files_changed: list[str] = field(default_factory=list)
    branches_removed: int = 0
    literals: int = 0
    needs_human: list[str] = field(default_factory=list)


def _is_flag_call(n, flag: str) -> bool:
    if n.type != "call":
        return False
    fn = n.child_by_field_name("function")
    if fn is None or not text(fn).endswith("hoist_flags.is_enabled"):
        return False
    args = [a for a in n.child_by_field_name("arguments").named_children]
    return len(args) == 1 and literal(args[0]) == flag


def _cond_value(cond, call, on: bool) -> bool | None:
    """Truth of an if-condition that is exactly the call, `not call`, or parenthesised forms."""
    node, neg = cond, False
    while True:
        if node == call or (node.start_byte == call.start_byte and node.end_byte == call.end_byte):
            return on != neg
        if node.type == "parenthesized_expression" and node.named_children:
            node = node.named_children[0]
        elif node.type == "not_operator":
            neg = not neg
            node = node.child_by_field_name("argument")
        else:
            return None


def _reindent(src: str, block, target_col: int) -> str | None:
    lines = src.splitlines(keepends=True)
    first, last = block.start_point[0], block.end_point[0]
    body_col = block.start_point[1]
    if lines[first][:body_col].strip():  # body on the same line as the `if`
        return None
    shift = body_col - target_col
    out = []
    for ln in lines[first:last + 1]:
        if ln.strip() and not ln[:shift].isspace():
            return None
        out.append(ln[shift:] if ln.strip() else ln)
    return "".join(out).rstrip("\n") + "\n"


def _line_span(src: str, node) -> tuple[int, int]:
    """Byte span of the whole lines a statement occupies."""
    b = src.encode()
    start = b.rfind(b"\n", 0, node.start_byte) + 1
    end = b.find(b"\n", node.end_byte)
    return start, (len(b) if end == -1 else end + 1)


def _one_edit(src: str, flag: str, on: bool) -> tuple[str, str] | None:
    """Apply one cleanup step. Returns (new src, kind) or None when nothing is left."""
    root = _PARSER.parse(src.encode()).root_node
    call = next((n for n in walk(root) if _is_flag_call(n, flag)), None)
    if call is None:
        return None
    b = src.encode()
    # climb to the enclosing if / conditional expression
    p = call.parent
    while p is not None and p.type in ("parenthesized_expression", "not_operator"):
        p = p.parent
    if p is not None and p.type == "if_statement" and p.child_by_field_name("condition") is not None:
        val = _cond_value(p.child_by_field_name("condition"), call, on)
        alts = p.children_by_field_name("alternative")
        has_elif = any(a.type == "elif_clause" for a in alts)
        if val is not None and not has_elif:
            col = p.start_point[1]
            if val:
                keep = _reindent(src, p.child_by_field_name("consequence"), col)
            else:
                els = next((a for a in alts if a.type == "else_clause"), None)
                keep = _reindent(src, els.child_by_field_name("body"), col) if els else ""
            if keep is not None:
                start, end = _line_span(src, p)
                if keep == "" and _only_statement(p):
                    keep = " " * col + "pass\n"
                kept = p.child_by_field_name("consequence") if val else (
                    els.child_by_field_name("body") if els else None)
                if kept is not None and _ends_flow(kept):
                    end = _unreachable_end(src, p, end)
                return (b[:start] + keep.encode() + b[end:]).decode(), "branch"
    if p is not None and p.type == "conditional_expression":
        kids = p.named_children  # body, condition, alternative
        if len(kids) == 3:
            val = _cond_value(kids[1], call, on)
            if val is not None:
                keep = text(kids[0] if val else kids[2])
                return (b[:p.start_byte] + f"({keep})".encode() + b[p.end_byte:]).decode(), "branch"
    lit = "True" if on else "False"
    return (b[:call.start_byte] + lit.encode() + b[call.end_byte:]).decode(), "literal"


def _ends_flow(block) -> bool:
    last = block.named_children[-1] if block.named_children else None
    return last is not None and last.type in ("return_statement", "raise_statement",
                                              "continue_statement", "break_statement")


def _unreachable_end(src: str, stmt, end: int) -> int:
    """Statements after `stmt` in the same block can never run once the kept body exits."""
    parent = stmt.parent
    if parent is None or parent.type != "block":
        return end
    sibs = parent.named_children
    after = sibs[sibs.index(stmt) + 1:]
    if not after:
        return end
    return _line_span(src, after[-1])[1]


def _only_statement(stmt) -> bool:
    parent = stmt.parent
    return parent is not None and parent.type == "block" and len(parent.named_children) == 1


def _drop_unused_import(src: str) -> str:
    if len(re.findall(r"\bhoist_flags\b", src)) == 1:
        src = re.sub(r"^\s*(from\s+\S+\s+)?import\s+hoist_flags\s*\n", "", src, count=1, flags=re.MULTILINE)
    return src


def cleanup_repo(repo: str | Path, flag: str, winner: str) -> CleanupResult:
    repo = Path(repo)
    on = winner == "treatment"
    res = CleanupResult(flag=flag, winner=winner)
    pattern = re.compile(rf"hoist_flags\.is_enabled\(\s*['\"]{re.escape(flag)}['\"]\s*\)")
    for path, rel in iter_python_files(repo):
        if path.name == "hoist_flags.py":
            continue
        src = path.read_text()
        if not pattern.search(src):
            continue
        new, branches, lits = src, 0, 0
        for _ in range(200):
            step = _one_edit(new, flag, on)
            if step is None:
                break
            new, kind = step
            branches += kind == "branch"
            lits += kind == "literal"
        new = _drop_unused_import(new)
        problem = _valid(new, rel)
        if problem:
            res.needs_human.append(f"`{rel}`: cleanup {problem}; left unchanged")
            continue
        path.write_text(new)
        res.files_changed.append(rel)
        res.branches_removed += branches
        res.literals += lits
    return res
