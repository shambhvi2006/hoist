"""Pydantic models shared by every stage. All are written to artifacts/ as JSON."""

from __future__ import annotations

from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, Field


class FlagKind(str, Enum):
    RELEASE = "release_toggle"  # temporary; gets a remove-after date
    OPS = "ops_switch"  # permanent kill switch
    CONFIG = "config_value"  # non-boolean value -> remote config
    USER_LIST = "user_list"  # hard-coded ids -> segment


ValueType = Literal["bool", "int", "float", "str"]


class Occurrence(BaseModel):
    file: str
    line: int
    col: int
    snippet: str  # exact source text
    pattern: str  # e.g. "os.environ.get==", "settings.attr", "user.id in list"


class FlagCandidate(BaseModel):
    source_name: str
    flagsmith_name: str
    kind: FlagKind
    value_type: ValueType
    values: dict[str, Any] = Field(default_factory=dict)  # env -> value; missing env = None
    value_sources: dict[str, str] = Field(default_factory=dict)  # env -> file / "code default"
    user_ids: list[str] | None = None
    occurrences: list[Occurrence] = Field(default_factory=list)
    confidence: float = 1.0  # 1.0 for rule matches; LLM-classified < 1.0
    reason: str = ""
    excluded: bool = False


class MigrationPlan(BaseModel):
    id: str
    repo: str
    commit_sha: str
    flags: list[FlagCandidate] = Field(default_factory=list)
    excluded: list[FlagCandidate] = Field(default_factory=list)
    files_to_change: list[str] = Field(default_factory=list)
    remove_after_days: int = 30


class ParityRow(BaseModel):
    flag: str
    env: str
    old: Any
    new: Any
    match: bool
    identity: str | None = None


class CheckResult(BaseModel):
    name: str
    passed: bool
    numbers: dict[str, Any] = Field(default_factory=dict)
    rule: str
    explanation: str = ""
    blocking: bool = True


class Verdict(BaseModel):
    decision: Literal["ship", "keep_running", "dont_trust"]
    winner: str | None = None
    checks: list[CheckResult] = Field(default_factory=list)
    explanation: str = ""  # LLM-written, from the checks only
    exposure_source: Literal["flagsmith_results", "simulator_log"] = "simulator_log"
    simulated: bool = True


class TimelineEvent(BaseModel):
    ts: float
    run_id: str
    kind: Literal["mcp", "cli", "admin_api", "sdk", "github", "llm", "approval", "info"]
    action: str
    args: dict[str, Any] = Field(default_factory=dict)  # secrets redacted
    result: Any = None
    ok: bool = True
    duration_ms: float = 0.0
