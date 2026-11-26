# AI disclosure

- **What the team decided:** the idea, scope, five-stage flow, hard rules, reviewer thresholds, demo repo,
  and the call to make rewrites and verdicts deterministic code rather than LLM output.
- **What Claude Code wrote:** most of the code in `hoist/`, `ui/`, `scripts/` and `tests/`, plus the
  docs scaffolding, working from the team's spec (CLAUDE.md). Claude Code also checked the Flagsmith
  SDK, CLI and MCP tool schemas against the real installed tools and recorded the results in
  docs/FLAGSMITH_NOTES.md.
- **What a person verified:** _fill in as you check: the demo run, the PRs, the parity tables, the video._
- **AI inside Hoist at runtime:** the LLM:
  - classifies only borderline flag candidates (confidence capped below 1.0, shown with a "check" badge);
  - may propose find/replace edits only for reads that code could not rewrite, and an edit is applied only if
    its find text matches exactly once and the file re-parses and compiles;
  - writes the verdict explanation from the computed check numbers only.

  It never decides values, parity or the verdict. Every prompt is redacted first.
