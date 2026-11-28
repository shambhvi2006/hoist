"""Find hand-rolled flags in Python source with tree-sitter.

Patterns (spec 8.1):
  * env reads: os.environ.get("X", d), os.environ["X"], os.getenv("X", d), getenv("X"),
    and what wraps them: == "true", in ("1", "true"), .lower(), bool(), strtobool(), int(), float()
  * settings.X / config.X / app.config["X"] / app.config.get("X") where X is defined as a literal
    (or an env read) in a settings module or config class
  * membership tests against literal id/email collections: user.id in [4821, 77],
    request.user.email in BETA_USERS (BETA_USERS a literal collection)
  * module-level constants read from env: MAX_UPLOAD_MB = int(os.getenv("MAX_UPLOAD_MB", 50))

The scanner only reports what it sees. Classification and value resolution happen elsewhere.
Every computed value here is exact: `EnvRead.evaluate(raw)` reproduces what the code does.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import tree_sitter_python as tsp
from tree_sitter import Language, Node, Parser, Query, QueryCursor

PY = Language(tsp.language())
_PARSER = Parser(PY)

SKIP_DIRS = {
    ".git", ".venv", "venv", "env", "node_modules", "site-packages", "__pycache__", "build",
    "dist", ".tox", ".mypy_cache", ".pytest_cache", "migrations", "tests", "test", "docs",
}
STR_METHODS = {"lower", "upper", "strip", "casefold", "lstrip", "rstrip"}
BOOL_FUNCS = {"bool", "strtobool", "str2bool", "to_bool", "as_bool", "parse_bool", "asbool"}
CAST_FUNCS = {"int": "int", "float": "float", "str": "str"}
SETTINGS_OBJS = {"settings", "config", "conf", "cfg", "app_settings", "Config", "Settings"}
ID_ATTRS = {"id", "pk", "email", "username", "user_id", "uid", "login", "user_email"}
UPPER_RE = re.compile(r"^[A-Z][A-Z0-9_]*$")

_MISSING = object()

# Seed query: every call/subscript that could be an env read. Filtering is done in code.
_ENV_QUERY = Query(
    PY,
    """
    (call function: [(attribute) (identifier)] @fn
          arguments: (argument_list . (string) @name)) @read
    (subscript value: (attribute) @fn subscript: (string) @name) @read
    (subscript value: (identifier) @fn subscript: (string) @name) @read
    """,
)
_ENV_FUNCS = {"os.environ.get", "environ.get", "os.getenv", "getenv"}
_ENV_MAPS = {"os.environ", "environ"}


def text(n: Node) -> str:
    return n.text.decode("utf-8", errors="replace")


def literal(n: Node | None) -> Any:
    """Python literal value of a node, or _MISSING."""
    if n is None:
        return _MISSING
    if n.type == "string" and any(c.type == "interpolation" for c in n.children):
        return _MISSING
    try:
        return ast.literal_eval(text(n))
    except (ValueError, SyntaxError, MemoryError, RecursionError):
        return _MISSING


def walk(n: Node) -> Iterator[Node]:
    stack = [n]
    while stack:
        cur = stack.pop()
        yield cur
        stack.extend(reversed(cur.children))


def _pos(n: Node) -> tuple[int, int]:
    return n.start_point[0] + 1, n.start_point[1] + 1


# --------------------------------------------------------------------------- results


@dataclass
class Hit:
    """One place in the code where a flag-like value is read."""

    name: str  # env var / setting / constant name
    file: str
    line: int
    col: int
    snippet: str
    pattern: str


@dataclass
class EnvRead(Hit):
    env_name: str = ""
    default: Any = _MISSING  # literal default, _MISSING if none (os.environ["X"])
    has_default: bool = False
    str_ops: list[str] = field(default_factory=list)  # .lower() etc, in order
    cast: str | None = None  # "bool" | "int" | "float" | "str"
    compare: tuple[str, Any] | None = None  # ("==", "true") / ("in", ("1","true"))
    truthy: bool = False  # used directly in a boolean context
    alias: str | None = None  # NAME in `NAME = <this read>`

    def evaluate(self, raw: str | None) -> Any:
        """What the code computes when the env var is `raw` (None = unset)."""
        if raw is None:
            if not self.has_default:
                return None  # os.environ["X"] would raise; report as missing
            val: Any = self.default
        else:
            val = raw
        if isinstance(val, str):
            for op in self.str_ops:
                val = getattr(val, op)()
        if self.cast == "bool":
            if isinstance(val, str):
                s = val.strip().lower()
                if s in {"y", "yes", "t", "true", "on", "1"}:
                    val = True
                elif s in {"n", "no", "f", "false", "off", "0"}:
                    val = False
                else:
                    return None  # strtobool would raise
            else:
                val = bool(val)
        elif self.cast in ("int", "float"):
            try:
                val = int(val) if self.cast == "int" else float(val)
            except (TypeError, ValueError):
                return None
        elif self.cast == "str":
            val = str(val)
        if self.compare:
            op, lit = self.compare
            if op == "==":
                val = val == lit
            elif op == "!=":
                val = val != lit
            elif op == "in":
                val = val in lit
            elif op == "not in":
                val = val not in lit
        elif self.truthy:
            val = bool(val)
        return val

    @property
    def bool_use(self) -> bool:
        return self.cast == "bool" or self.compare is not None or self.truthy


@dataclass
class Membership(Hit):
    ids: list[str] = field(default_factory=list)
    negated: bool = False


@dataclass
class SettingDef:
    """NAME = <literal> in a settings module or config class."""

    name: str
    value: Any
    env: str | None  # development/staging/production, None = applies to all
    file: str
    line: int


@dataclass
class FileScan:
    path: str
    env_reads: list[EnvRead] = field(default_factory=list)
    setting_defs: list[SettingDef] = field(default_factory=list)
    collections: dict[str, list] = field(default_factory=dict)  # module-level literal lists
    imported: set[str] = field(default_factory=set)
    tree: Any = None
    source: bytes = b""
    skipped: list[str] = field(default_factory=list)  # env reads Hoist cannot evaluate


@dataclass
class ScanResult:
    env_reads: list[EnvRead]
    setting_defs: list[SettingDef]
    usages: list[Hit]  # settings.X / constant uses
    memberships: list[Membership]
    files_scanned: int
    skipped: list[str] = field(default_factory=list)


# --------------------------------------------------------------------------- env mapping


def env_for_name(name: str) -> str | None:
    """production/staging/development from a file or class name, None if generic."""
    n = name.lower()
    if re.search(r"prod|live", n):
        return "production"
    if re.search(r"stag|preprod|uat", n):
        return "staging"
    if re.search(r"dev|local", n):
        return "development"
    return None


def is_test_name(name: str) -> bool:
    return bool(re.search(r"(^|[^a-z])test", name.lower()))


def is_settings_file(rel: str) -> bool:
    p = Path(rel)
    stem = p.stem.lower()
    parents = {x.lower() for x in p.parts[:-1]}
    return (
        stem.startswith(("settings", "config", "conf"))
        or stem in {"flags", "features", "feature_flags", "constants"}
        or bool(parents & {"settings", "config", "conf"})
    )


# --------------------------------------------------------------------------- pass 1


class NonLiteralDefault(Exception):
    pass


def _env_read_from(read: Node, fn: Node, name_node: Node, rel: str) -> EnvRead | None:
    fn_text = text(fn).replace(" ", "")
    env_name = literal(name_node)
    if not isinstance(env_name, str) or not env_name:
        return None
    default: Any = _MISSING
    if read.type == "call":
        if fn_text not in _ENV_FUNCS:
            return None
        args = [a for a in read.child_by_field_name("arguments").named_children]
        if len(args) > 1:
            d = args[1]
            if d.type == "keyword_argument":
                d = d.child_by_field_name("value")
            default = literal(d)
            if default is _MISSING:
                # non-literal default: values can't be computed exactly, so report it instead of guessing
                raise NonLiteralDefault(env_name)
        else:
            default = None  # getenv("X") -> None when unset
    else:
        if fn_text not in _ENV_MAPS:
            return None
    line, col = _pos(read)
    r = EnvRead(
        name=env_name, file=rel, line=line, col=col, snippet="", pattern="",
        env_name=env_name, default=default, has_default=read.type == "call",
    )
    cur = read
    while cur.parent is not None:
        p = cur.parent
        if p.type == "attribute" and p.child_by_field_name("object") == cur:
            attr = text(p.child_by_field_name("attribute"))
            gp = p.parent
            if attr in STR_METHODS and gp is not None and gp.type == "call":
                r.str_ops.append(attr)
                cur = gp
                continue
            break
        if p.type == "parenthesized_expression":
            cur = p
            continue
        if p.type == "argument_list" and p.parent is not None and p.parent.type == "call":
            fname = text(p.parent.child_by_field_name("function")).rsplit(".", 1)[-1]
            if len(p.named_children) != 1 and fname not in BOOL_FUNCS:
                break
            if fname in BOOL_FUNCS:
                r.cast = "bool"
            elif fname in CAST_FUNCS:
                r.cast = CAST_FUNCS[fname]
            else:
                break
            cur = p.parent
            continue
        if p.type == "comparison_operator":
            ops = [text(c) for c in p.children if not c.is_named]
            operands = p.named_children
            if len(operands) != 2 or operands[0] != cur:
                break
            op = " ".join(ops)
            lit = literal(operands[1])
            if op in ("==", "!=", "in", "not in") and lit is not _MISSING:
                if op in ("in", "not in"):
                    if not isinstance(lit, (list, tuple, set, frozenset)):
                        break
                    lit = tuple(lit)
                r.compare = (op, lit)
                cur = p
            break
        bool_ctx = ("if_statement", "elif_clause", "while_statement", "not_operator",
                    "boolean_operator", "conditional_expression")
        if p.type in bool_ctx and (
            p.type != "conditional_expression" or p.child_by_field_name("condition") == cur
        ):
            r.truthy = r.cast != "bool"
        break
    # constant assignment: NAME = <read>
    p = cur.parent
    if p is not None and p.type == "assignment" and p.child_by_field_name("right") == cur:
        left = p.child_by_field_name("left")
        if left is not None and left.type == "identifier" and UPPER_RE.match(text(left)):
            r.alias = text(left)
    r.snippet = text(cur)
    parts = ["os.environ[]" if read.type == "subscript" else fn_text]
    parts += [f".{o}()" for o in r.str_ops]
    if r.cast:
        parts.insert(0, f"{r.cast}(")
    if r.compare:
        parts.append(r.compare[0])
    elif r.truthy:
        parts.append("truthy")
    r.pattern = "".join(parts)
    return r


def _scan_file(path: Path, rel: str) -> FileScan:
    src = path.read_bytes()
    tree = _PARSER.parse(src)
    fs = FileScan(path=rel, tree=tree, source=src)
    root = tree.root_node

    caps = QueryCursor(_ENV_QUERY).matches(root)
    seen: set[int] = set()
    for _, cap in caps:
        read, fn, name = cap["read"][0], cap["fn"][0], cap["name"][0]
        if read.id in seen:
            continue
        seen.add(read.id)
        try:
            r = _env_read_from(read, fn, name, rel)
        except NonLiteralDefault as e:
            line, _ = _pos(read)
            fs.skipped.append(f"{e.args[0]} ({rel}:{line}): default is not a literal, so Hoist can't "
                              "compute its value; left for a human")
            continue
        if r:
            fs.env_reads.append(r)

    settings_file = is_settings_file(rel) and not is_test_name(Path(rel).stem)
    file_env = env_for_name(Path(rel).stem) if settings_file else None

    for stmt in root.named_children:
        # module-level NAME = literal
        assign = _assignment(stmt)
        if assign:
            name, value_node, line = assign
            val = literal(value_node)
            if val is not _MISSING:
                if isinstance(val, (list, tuple, set, frozenset)):
                    fs.collections[name] = list(val)
                if settings_file and _is_flag_literal(val):
                    fs.setting_defs.append(SettingDef(name, val, file_env, rel, line))
        if stmt.type == "class_definition" and settings_file:
            cname = text(stmt.child_by_field_name("name"))
            if is_test_name(cname):
                continue
            cenv = env_for_name(cname) or file_env
            body = stmt.child_by_field_name("body")
            for s in body.named_children:
                a = _assignment(s)
                if not a:
                    continue
                val = literal(a[1])
                if _is_flag_literal(val):
                    fs.setting_defs.append(SettingDef(a[0], val, cenv, rel, a[2]))
        if stmt.type == "import_from_statement":
            for c in stmt.named_children[1:]:
                n = c.child_by_field_name("alias") or c.child_by_field_name("name") or c
                fs.imported.add(text(n))
    return fs


def _assignment(stmt: Node) -> tuple[str, Node, int] | None:
    if stmt.type != "expression_statement" or not stmt.named_children:
        return None
    a = stmt.named_children[0]
    if a.type != "assignment":
        return None
    left, right = a.child_by_field_name("left"), a.child_by_field_name("right")
    if left is None or right is None or left.type != "identifier":
        return None
    name = text(left)
    if not UPPER_RE.match(name):
        return None
    return name, right, _pos(a)[0]


def _is_flag_literal(v: Any) -> bool:
    return isinstance(v, (bool, int, float, str))


# --------------------------------------------------------------------------- pass 2


def _usages(fs: FileScan, known: set[str], aliases: set[str], alias_files: set[tuple[str, str]],
            collections: dict[str, list], def_lines: set[tuple[str, int]]
            ) -> tuple[list[Hit], list[Membership]]:
    usages: list[Hit] = []
    members: list[Membership] = []
    rel = fs.path
    for n in walk(fs.tree.root_node):
        t = n.type
        if t == "attribute":
            attr = n.child_by_field_name("attribute")
            obj = n.child_by_field_name("object")
            name = text(attr)
            if name in known and _is_settings_obj(obj):
                usages.append(_hit(n, name, rel, "settings.attr"))
        elif t == "subscript":
            val = n.child_by_field_name("value")
            key = literal(n.child_by_field_name("subscript"))
            if isinstance(key, str) and key in known and text(val).endswith("config"):
                usages.append(_hit(n, key, rel, 'app.config["X"]'))
        elif t == "call":
            fn = n.child_by_field_name("function")
            args = n.child_by_field_name("arguments")
            if (
                fn.type == "attribute"
                and text(fn).endswith("config.get")
                and args.named_children
            ):
                key = literal(args.named_children[0])
                if isinstance(key, str) and key in known:
                    usages.append(_hit(n, key, rel, "app.config.get"))
        elif t == "identifier":
            name = text(n)
            if name not in aliases or (rel, _pos(n)[0]) in def_lines:
                continue
            p = n.parent
            if p is not None and p.type == "attribute" and p.child_by_field_name("attribute") == n:
                continue  # handled as settings.attr
            if p is not None and p.type in ("import_from_statement", "dotted_name", "aliased_import"):
                continue
            if p is not None and p.type == "keyword_argument" and p.child_by_field_name("name") == n:
                continue
            if name in fs.imported or (rel, name) in alias_files:
                usages.append(_hit(n, name, rel, "constant"))
        elif t == "comparison_operator":
            m = _membership(n, rel, collections, fs)
            if m:
                members.append(m)
    return usages, members


def _is_settings_obj(obj: Node) -> bool:
    last = text(obj).rsplit(".", 1)[-1]
    return last in SETTINGS_OBJS or last.endswith(("Config", "Settings"))


def _hit(n: Node, name: str, rel: str, pattern: str) -> Hit:
    line, col = _pos(n)
    return Hit(name=name, file=rel, line=line, col=col, snippet=text(n), pattern=pattern)


def _membership(n: Node, rel: str, collections: dict[str, list], fs: FileScan) -> Membership | None:
    ops = " ".join(text(c) for c in n.children if not c.is_named)
    if ops not in ("in", "not in") or len(n.named_children) != 2:
        return None
    left, right = n.named_children
    left_last = re.split(r"[.\[\]\"']+", text(left).strip("]\"'"))[-1].lower()
    if not (left_last in ID_ATTRS or left_last.endswith(("_id", "_email"))):
        return None
    ids = literal(right)
    if ids is not _MISSING:
        name = f"{Path(rel).stem.upper()}_L{_pos(n)[0]}_{left_last.upper()}_ALLOWLIST"
        pattern = f"{left_last} in literal"
    else:
        ref = text(right).rsplit(".", 1)[-1]
        if ref in fs.collections:
            ids = fs.collections[ref]
        elif ref in collections:
            ids = collections[ref]
        else:
            return None
        name = ref
        pattern = f"{left_last} in {ref}"
    if not isinstance(ids, (list, tuple, set, frozenset)) or not ids:
        return None
    if not all(isinstance(i, (int, str)) and not isinstance(i, bool) for i in ids):
        return None
    line, col = _pos(n)
    return Membership(name=name, file=rel, line=line, col=col, snippet=text(n),
                      pattern=pattern, ids=[str(i) for i in ids], negated=ops == "not in")


# --------------------------------------------------------------------------- entry


def iter_python_files(repo: Path) -> Iterator[tuple[Path, str]]:
    for p in sorted(repo.rglob("*.py")):
        rel = p.relative_to(repo).as_posix()
        parts = rel.split("/")
        if any(part in SKIP_DIRS or part.startswith(".") for part in parts[:-1]):
            continue
        if parts[-1].startswith("test_") or parts[-1].endswith("_test.py") or parts[-1] == "conftest.py":
            continue
        yield p, rel


def scan_python(repo: str | Path) -> ScanResult:
    repo = Path(repo)
    files = [_scan_file(p, rel) for p, rel in iter_python_files(repo)]

    env_reads = [r for f in files for r in f.env_reads]
    setting_defs = [d for f in files for d in f.setting_defs]

    alias_files: set[tuple[str, str]] = set()
    aliases: set[str] = set()
    def_lines: set[tuple[str, int]] = set()
    for r in env_reads:
        if r.alias:
            aliases.add(r.alias)
            alias_files.add((r.file, r.alias))
            def_lines.add((r.file, r.line))
    for d in setting_defs:
        def_lines.add((d.file, d.line))
    # settings literals are reachable as settings.X; env-read aliases too
    known = {d.name for d in setting_defs} | aliases

    collections: dict[str, list] = {}
    for f in files:
        collections.update(f.collections)

    usages: list[Hit] = []
    memberships: list[Membership] = []
    for f in files:
        u, m = _usages(f, known, aliases, alias_files, collections, def_lines)
        usages.extend(u)
        memberships.extend(m)
    # an identifier on its own definition line (NAME = ...) is not a usage
    usages = [u for u in usages if (u.file, u.line) not in def_lines or u.pattern != "constant"]
    skipped = [s for f in files for s in f.skipped]
    return ScanResult(env_reads, setting_defs, usages, memberships, len(files), skipped)
