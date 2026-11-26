"""Read raw env var values per environment from the repo's config files (spec 8.1).

Sources: .env.example, .env, .env.*, docker-compose*.yml (environment:), app.json, fly.toml,
render.yaml, Helm values*.yaml. Files map to environments by name (.env.production ->
production). Deploy manifests (app.json, fly.toml, render.yaml) map to production unless their
name says otherwise. Anything else -> development. Test files are ignored.

Missing values are never guessed: a variable absent for an environment is simply absent here.
Values are returned raw (strings); the scanner's EnvRead.evaluate turns them into what the code
computes.
"""

from __future__ import annotations

import json
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from hoist.scan.python_scanner import SKIP_DIRS, env_for_name, is_test_name
from hoist.settings import ENVIRONMENTS

DEPLOY_MANIFESTS = {"app.json", "fly.toml", "render.yaml"}
# lower rank = applied first, so later (more specific) files win
_RANK_TEMPLATE, _RANK_GENERIC, _RANK_SPECIFIC = 0, 1, 2


@dataclass
class EnvValues:
    # env -> var -> raw value
    values: dict[str, dict[str, str]] = field(
        default_factory=lambda: {e: {} for e in ENVIRONMENTS}
    )
    # env -> var -> file the value came from
    sources: dict[str, dict[str, str]] = field(
        default_factory=lambda: {e: {} for e in ENVIRONMENTS}
    )
    files: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)  # config files that failed to parse

    def get(self, env: str, var: str) -> str | None:
        return self.values.get(env, {}).get(var)


def _env_of(rel: str) -> tuple[str | None, int]:
    """(environment, rank) for a config file, or (None, _) to skip it."""
    name = Path(rel).name
    lowered = name.lower()
    if is_test_name(lowered.replace(".env", "")) or "ci" in re.split(r"[._-]", lowered):
        return None, 0
    template = any(t in lowered for t in ("example", "sample", "template", "dist"))
    env = env_for_name(lowered.replace("docker-compose", "").replace(".env", ""))
    if env is None and name in DEPLOY_MANIFESTS:
        env = "production"
    if env is None:
        return "development", _RANK_TEMPLATE if template else _RANK_GENERIC
    return env, _RANK_TEMPLATE if template else _RANK_SPECIFIC


def _str(v: Any) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    return str(v)


def parse_dotenv(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].lstrip()
        if "=" not in line:
            continue
        k, v = line.split("=", 1)
        k, v = k.strip(), v.strip()
        if v[:1] in ("'", '"') and v[-1:] == v[:1] and len(v) >= 2:
            v = v[1:-1]
        else:
            v = re.split(r"\s+#", v, maxsplit=1)[0].strip()
        if re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", k):
            out[k] = v
    return out


def _env_block(env: Any) -> dict[str, str]:
    """docker-compose / k8s style env: dict, ["K=V"], or [{name, value}]."""
    out: dict[str, str] = {}
    if isinstance(env, dict):
        for k, v in env.items():
            if v is not None and not isinstance(v, (dict, list)):
                out[str(k)] = _str(v)
    elif isinstance(env, list):
        for item in env:
            if isinstance(item, str) and "=" in item:
                k, v = item.split("=", 1)
                out[k.strip()] = v.strip()
            elif isinstance(item, dict):
                k = item.get("name") or item.get("key")
                if k and "value" in item and not isinstance(item["value"], (dict, list)):
                    out[str(k)] = _str(item["value"])
    return out


def parse_compose(text: str) -> dict[str, str]:
    doc = yaml.safe_load(text) or {}
    out: dict[str, str] = {}
    for svc in (doc.get("services") or {}).values():
        if isinstance(svc, dict):
            out.update(_env_block(svc.get("environment")))
    return out


def parse_app_json(text: str) -> dict[str, str]:
    doc = json.loads(text)
    out: dict[str, str] = {}
    for k, v in (doc.get("env") or {}).items():
        if isinstance(v, dict):
            if "value" in v:
                out[k] = _str(v["value"])
        elif v is not None:
            out[k] = _str(v)
    return out


def parse_fly(text: str) -> dict[str, str]:
    doc = tomllib.loads(text)
    return {k: _str(v) for k, v in (doc.get("env") or {}).items()}


def parse_render(text: str) -> dict[str, str]:
    doc = yaml.safe_load(text) or {}
    out: dict[str, str] = {}
    for svc in doc.get("services") or []:
        if isinstance(svc, dict):
            out.update(_env_block(svc.get("envVars")))
    return out


def parse_helm_values(text: str) -> dict[str, str]:
    out: dict[str, str] = {}

    def visit(node: Any) -> None:
        if isinstance(node, dict):
            for k, v in node.items():
                if k in ("env", "envVars", "environment", "extraEnv") and isinstance(v, (dict, list)):
                    out.update(_env_block(v))
                else:
                    visit(v)
        elif isinstance(node, list):
            for v in node:
                visit(v)

    for doc in yaml.safe_load_all(text):
        visit(doc)
    return out


def _parser_for(name: str):
    n = name.lower()
    if n == ".env" or n.startswith(".env.") or n.endswith(".env"):
        return parse_dotenv
    if n.startswith(("docker-compose", "compose")) and n.endswith((".yml", ".yaml")):
        return parse_compose
    if n == "app.json":
        return parse_app_json
    if n == "fly.toml":
        return parse_fly
    if n == "render.yaml":
        return parse_render
    if n.startswith("values") and n.endswith((".yml", ".yaml")):
        return parse_helm_values
    return None


def read_env_values(repo: str | Path) -> EnvValues:
    repo = Path(repo)
    found: list[tuple[int, str, str, Any]] = []
    for p in sorted(repo.rglob("*")):
        if not p.is_file():
            continue
        rel = p.relative_to(repo).as_posix()
        if any(part in SKIP_DIRS or (part.startswith(".") and part not in (".github",))
               for part in rel.split("/")[:-1]):
            continue
        parser = _parser_for(p.name)
        if parser is None:
            continue
        env, rank = _env_of(rel)
        if env is None:
            continue
        found.append((rank, rel, env, parser))

    ev = EnvValues()
    for rank, rel, env, parser in sorted(found, key=lambda t: (t[0], t[1])):
        try:
            parsed = parser((repo / rel).read_text(errors="replace"))
        except Exception as e:  # noqa: BLE001 - malformed config files are skipped, not fatal
            ev.skipped.append(f"{rel}: {type(e).__name__}")
            continue
        ev.files.append(rel)
        for k, v in parsed.items():
            if rank == _RANK_TEMPLATE and v == "":
                continue  # blank in a template means "set me", not ""
            ev.values[env][k] = v
            ev.sources[env][k] = rel
    return ev
