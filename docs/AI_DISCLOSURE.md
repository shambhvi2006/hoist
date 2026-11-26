# AI disclosure

- **What the team decided:** idea, scope, architecture, hard rules, thresholds in the reviewer, demo repo.
- **What Claude Code wrote:** (fill in as we go)
- **What a person verified:** (fill in as we go)
- **AI inside Hoist at runtime:** the LLM only classifies borderline flag candidates, proposes code rewrites
  (applied only after exact-match, parse, compile and test checks), and writes plain-language explanations
  from computed check results. It never decides a verdict.
