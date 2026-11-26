"""Create flags, segments, remote config and tags in Flagsmith from an approved plan (spec 8.3).

Order: tags -> features -> per-environment state -> user-list segments + overrides -> tag flags.
Idempotent: everything is looked up by name first, so re-running updates instead of duplicating.
All writes go through the FlagsmithBackend (MCP; Admin API only for logged gaps).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import Any

from hoist.flagsmith.backend import FlagsmithBackend, user_list_rules
from hoist.migrate.plan import remove_after_tag
from hoist.models import FlagCandidate, FlagKind, MigrationPlan
from hoist.naming import coerce

KIND_TAGS = {
    FlagKind.RELEASE: "release-toggle",
    FlagKind.OPS: "ops-switch",
    FlagKind.CONFIG: "config",
    FlagKind.USER_LIST: "user-list",
}
TAG_COLOURS = {
    "release-toggle": "#3d4db6", "ops-switch": "#ef4d56", "config": "#0aaddf",
    "user-list": "#7b51fb", "migrated-by-hoist": "#27ab95", "experiment-done": "#6b7280",
}
REMOVE_AFTER_COLOUR = "#f5a623"
USER_TRAIT = "user_id"


@dataclass
class ApplyResult:
    features_created: list[str] = field(default_factory=list)
    features_existing: list[str] = field(default_factory=list)
    states_set: int = 0
    segments_created: list[str] = field(default_factory=list)
    overrides_created: int = 0
    tags_created: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)  # env values that were missing
    feature_ids: dict[str, int] = field(default_factory=dict)

    def summary(self) -> dict[str, Any]:
        return {
            "features_created": len(self.features_created),
            "features_existing": len(self.features_existing),
            "states_set": self.states_set,
            "segments_created": len(self.segments_created),
            "overrides_created": self.overrides_created,
            "tags_created": len(self.tags_created),
            "skipped": self.skipped,
        }


def segment_name(c: FlagCandidate) -> str:
    return f"{c.flagsmith_name}_users"


def _description(c: FlagCandidate) -> str:
    n = len(c.occurrences)
    return f"Migrated from {c.source_name} by Hoist; was read in {n} place{'s' if n != 1 else ''}."


def _initial_value(c: FlagCandidate) -> Any:
    if c.kind != FlagKind.CONFIG:
        return None
    for env in ("development", "staging", "production"):
        if c.values.get(env) is not None:
            return c.values[env]
    return None


def _ensure_tags(fs: FlagsmithBackend, labels: list[str], res: ApplyResult) -> dict[str, int]:
    existing = fs.tags()
    for label in labels:
        if label not in existing:
            colour = TAG_COLOURS.get(label, REMOVE_AFTER_COLOUR)
            existing[label] = fs.create_tag(label, colour)
            res.tags_created.append(label)
    return existing


def apply_plan(plan: MigrationPlan, fs: FlagsmithBackend, today: date | None = None) -> ApplyResult:
    res = ApplyResult()
    envs = fs.environments()
    missing_envs = [e for e in ("development", "staging", "production") if e not in envs]
    if missing_envs:
        raise RuntimeError(f"Flagsmith project lacks environments: {missing_envs}")

    expiry = remove_after_tag(plan, today)
    needed = {"migrated-by-hoist", *(KIND_TAGS[c.kind] for c in plan.flags)}
    if any(c.kind == FlagKind.RELEASE for c in plan.flags):
        needed.add(expiry)
    tag_ids = _ensure_tags(fs, sorted(needed), res)

    for c in plan.flags:
        name = c.flagsmith_name
        wanted_tags = [tag_ids["migrated-by-hoist"], tag_ids[KIND_TAGS[c.kind]]]
        if c.kind == FlagKind.RELEASE:
            wanted_tags.append(tag_ids[expiry])

        feature = fs.find_feature(name)
        if feature is None:
            feature = fs.create_feature(name, _description(c), wanted_tags, _initial_value(c))
            res.features_created.append(name)
        else:
            res.features_existing.append(name)
        res.feature_ids[name] = feature["id"]

        if c.kind == FlagKind.USER_LIST:
            seg = fs.find_segment(segment_name(c))
            if seg is None:
                seg = fs.create_segment(
                    segment_name(c), user_list_rules(USER_TRAIT, c.user_ids or []),
                    description=f"Users hard-coded in {c.source_name} (migrated by Hoist)",
                )
                res.segments_created.append(segment_name(c))
            for env in envs.values():
                if env.name not in ("development", "staging", "production"):
                    continue
                fs.set_env_state(feature, env, False)
                res.states_set += 1
                existing = fs.segment_overrides(feature, env)
                if not any(_override_segment(o) == seg["id"] for o in existing):
                    fs.add_segment_override(feature, env, seg["id"], True)
                    res.overrides_created += 1
        else:
            for env_name in ("development", "staging", "production"):
                raw = c.values.get(env_name)
                if raw is None:
                    res.skipped.append(f"{name}/{env_name}: no value in the repo")
                    continue
                v = coerce(raw, c.value_type)
                if c.value_type == "bool":
                    fs.set_env_state(feature, envs[env_name], bool(v))
                else:
                    fs.set_env_state(feature, envs[env_name], True, v)
                res.states_set += 1

        have = set(feature.get("tags") or [])
        if not set(wanted_tags) <= have:
            fs.tag_flag(feature, wanted_tags)
    return res


def _override_segment(o: dict) -> int | None:
    seg = o.get("segment")
    if isinstance(seg, dict):
        return seg.get("id")
    if seg is not None:
        return seg
    fs_ = o.get("feature_segment")
    if isinstance(fs_, dict):
        return fs_.get("segment")
    return None
