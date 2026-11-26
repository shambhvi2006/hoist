"""The interface the rest of Hoist uses to talk to Flagsmith.

Code outside hoist/flagsmith/ never sees MCP tool names or Admin API paths. `McpFlagsmith`
(mcp_client.py) is the real implementation; `InMemoryFlagsmith` is an offline fake used only by
tests (it is never used to produce demo data — rule 4).
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from typing import Any, Protocol


class FlagsmithError(RuntimeError):
    pass


@dataclass
class Env:
    name: str
    id: int
    api_key: str  # client-side environment key (what MCP tools call environment_api_key)


class FlagsmithBackend(Protocol):
    def environments(self) -> dict[str, Env]: ...
    def find_feature(self, name: str) -> dict | None: ...
    def create_feature(self, name: str, description: str, tag_ids: list[int],
                       initial_value: Any = None) -> dict: ...
    def feature_state(self, feature: dict, env: Env) -> dict: ...
    def set_env_state(self, feature: dict, env: Env, enabled: bool, value: Any = None) -> dict: ...
    def tags(self) -> dict[str, int]: ...
    def create_tag(self, label: str, colour: str) -> int: ...
    def tag_flag(self, feature: dict, tag_ids: list[int]) -> dict: ...
    def find_segment(self, name: str) -> dict | None: ...
    def create_segment(self, name: str, rules: list[dict], description: str = "") -> dict: ...
    def segment_overrides(self, feature: dict, env: Env) -> list[dict]: ...
    def add_segment_override(self, feature: dict, env: Env, segment_id: int, enabled: bool,
                             value: Any = None) -> dict: ...
    def variants(self, feature: dict) -> list[dict]: ...
    def add_variant(self, feature: dict, value: str, key: str) -> dict: ...
    def set_variant_weights(self, feature: dict, env: Env, weights: dict[int, float]) -> dict: ...
    def find_metric(self, env: Env, name: str) -> dict | None: ...
    def create_metric(self, env: Env, name: str, event: str, direction: str,
                      description: str = "") -> dict: ...
    def create_experiment(self, env: Env, feature: dict, name: str, hypothesis: str,
                          metrics: list[dict], rollout: dict) -> dict: ...
    def start_experiment(self, env: Env, experiment_id: int) -> dict: ...
    def experiment(self, env: Env, experiment_id: int) -> dict: ...
    def experiment_exposures(self, env: Env, experiment_id: int) -> Any: ...
    def experiment_results(self, env: Env, experiment_id: int) -> Any: ...
    def refresh_experiment_results(self, env: Env, experiment_id: int) -> Any: ...


# --------------------------------------------------------------------------- value helpers


def typed_value(value: Any) -> dict:
    """Flagsmith's typed feature_state_value object."""
    if isinstance(value, bool):
        return {"type": "bool", "boolean_value": value}
    if isinstance(value, int):
        return {"type": "int", "integer_value": value}
    return {"type": "unicode", "string_value": "" if value is None else str(value)}


def user_list_rules(trait: str, ids: list[str]) -> list[dict]:
    """Segment rules: trait IN [ids]. Flagsmith's IN operator takes a comma-separated string."""
    return [{
        "type": "ALL",
        "rules": [{
            "type": "ANY",
            "conditions": [{"operator": "IN", "property": trait, "value": ",".join(ids)}],
        }],
    }]


# --------------------------------------------------------------------------- offline fake


@dataclass
class InMemoryFlagsmith:
    """Behaves like a small Flagsmith project. Tests only."""

    env_names: tuple[str, ...] = ("development", "staging", "production")
    features: dict[int, dict] = field(default_factory=dict)
    states: dict[tuple[int, str], dict] = field(default_factory=dict)  # (feature id, env) -> state
    segments: dict[int, dict] = field(default_factory=dict)
    overrides: dict[tuple[int, str], list[dict]] = field(default_factory=dict)
    tag_ids: dict[str, int] = field(default_factory=dict)
    options: dict[int, list[dict]] = field(default_factory=dict)
    mv_weights: dict[tuple[int, str], dict[int, float]] = field(default_factory=dict)
    metrics: dict[str, dict] = field(default_factory=dict)
    experiments: dict[int, dict] = field(default_factory=dict)
    writes: list[tuple[str, Any]] = field(default_factory=list)
    _next: int = 100

    def _id(self) -> int:
        self._next += 1
        return self._next

    def environments(self) -> dict[str, Env]:
        return {n: Env(n, i + 1, f"key-{n}") for i, n in enumerate(self.env_names)}

    def find_feature(self, name: str) -> dict | None:
        return next((f for f in self.features.values() if f["name"] == name), None)

    def create_feature(self, name, description, tag_ids, initial_value=None):
        if self.find_feature(name):
            raise FlagsmithError(f"feature {name} exists")
        f = {"id": self._id(), "name": name, "description": description, "tags": list(tag_ids),
             "initial_value": initial_value, "type": "STANDARD"}
        self.features[f["id"]] = f
        for env in self.env_names:
            self.states[(f["id"], env)] = {"id": self._id(), "enabled": False, "value": initial_value}
        self.writes.append(("create_feature", name))
        return f

    def feature_state(self, feature, env):
        return self.states[(feature["id"], env.name)]

    def set_env_state(self, feature, env, enabled, value=None):
        st = self.states[(feature["id"], env.name)]
        st["enabled"] = enabled
        if value is not None:
            st["value"] = value
        self.writes.append(("set_env_state", (feature["name"], env.name, enabled, value)))
        return st

    def tags(self):
        return dict(self.tag_ids)

    def create_tag(self, label, colour):
        if label in self.tag_ids:
            raise FlagsmithError(f"tag {label} exists")
        self.tag_ids[label] = self._id()
        self.writes.append(("create_tag", label))
        return self.tag_ids[label]

    def tag_flag(self, feature, tag_ids):
        feature["tags"] = sorted(set(feature["tags"]) | set(tag_ids))
        self.writes.append(("tag_flag", feature["name"]))
        return feature

    def find_segment(self, name):
        return next((s for s in self.segments.values() if s["name"] == name), None)

    def create_segment(self, name, rules, description=""):
        if self.find_segment(name):
            raise FlagsmithError(f"segment {name} exists")
        s = {"id": self._id(), "name": name, "rules": rules}
        self.segments[s["id"]] = s
        self.writes.append(("create_segment", name))
        return s

    def segment_overrides(self, feature, env):
        return self.overrides.get((feature["id"], env.name), [])

    def add_segment_override(self, feature, env, segment_id, enabled, value=None):
        ov = {"segment": segment_id, "enabled": enabled, "value": value}
        self.overrides.setdefault((feature["id"], env.name), []).append(ov)
        self.writes.append(("add_segment_override", (feature["name"], env.name)))
        return ov

    def variants(self, feature):
        return self.options.get(feature["id"], [])

    def add_variant(self, feature, value, key):
        o = {"id": self._id(), "string_value": value, "key": key, "default_percentage_allocation": 0}
        self.options.setdefault(feature["id"], []).append(o)
        feature["type"] = "MULTIVARIATE"
        self.writes.append(("add_variant", (feature["name"], key)))
        return o

    def set_variant_weights(self, feature, env, weights):
        ids = {o["id"] for o in self.variants(feature)}
        if set(weights) != ids:
            raise FlagsmithError("weights must list every variant")
        self.mv_weights[(feature["id"], env.name)] = dict(weights)
        self.writes.append(("set_variant_weights", (feature["name"], env.name, dict(weights))))
        return {"ok": True}

    def find_metric(self, env, name):
        return self.metrics.get(f"{env.name}:{name}")

    def create_metric(self, env, name, event, direction, description=""):
        m = {"id": self._id(), "uuid": f"m-{name}", "name": name, "event": event, "direction": direction}
        self.metrics[f"{env.name}:{name}"] = m
        self.writes.append(("create_metric", name))
        return m

    def create_experiment(self, env, feature, name, hypothesis, metrics, rollout):
        e = {"id": self._id(), "name": name, "feature": feature["id"], "hypothesis": hypothesis,
             "metrics": metrics, "experiment_rollout": rollout, "status": "created"}
        self.experiments[e["id"]] = e
        self.writes.append(("create_experiment", name))
        return e

    def start_experiment(self, env, experiment_id):
        self.experiments[experiment_id]["status"] = "running"
        return self.experiments[experiment_id]

    def experiment(self, env, experiment_id):
        return self.experiments[experiment_id]

    def experiment_exposures(self, env, experiment_id):
        return None

    def experiment_results(self, env, experiment_id):
        return self.experiments[experiment_id].get("results")

    def refresh_experiment_results(self, env, experiment_id):
        return {"ok": True}

    # evaluation the way an SDK would see it (used by parity tests)
    def evaluate(self, env: str, name: str, traits: dict[str, Any] | None = None) -> tuple[bool, Any]:
        f = self.find_feature(name)
        if f is None:
            raise FlagsmithError(f"no feature {name}")
        st = self.states[(f["id"], env)]
        for ov in self.overrides.get((f["id"], env), []):
            seg = self.segments[ov["segment"]]
            if traits and _matches(seg["rules"], traits):
                return ov["enabled"], ov["value"] if ov["value"] is not None else st["value"]
        return st["enabled"], st["value"]

    def variant_for(self, env: str, name: str, identifier: str) -> str:
        f = self.find_feature(name)
        weights = self.mv_weights.get((f["id"], env), {})
        bucket = int(hashlib.md5(f"{f['id']}{identifier}".encode()).hexdigest(), 16) % 10000 / 100
        acc = 0.0
        for o in self.variants(f):
            acc += weights.get(o["id"], 0)
            if bucket < acc:
                return o["key"]
        return "control"


def _matches(rules: list[dict], traits: dict[str, Any]) -> bool:
    def cond(c: dict) -> bool:
        if c["operator"] != "IN":
            raise NotImplementedError(c["operator"])
        return str(traits.get(c["property"])) in c["value"].split(",")

    def rule(r: dict) -> bool:
        parts = [cond(c) for c in r.get("conditions", [])] + [rule(x) for x in r.get("rules", [])]
        if r["type"] == "ALL":
            return all(parts)
        if r["type"] == "ANY":
            return any(parts)
        return not any(parts)

    return all(rule(r) for r in rules)
