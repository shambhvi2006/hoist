# CLAUDE.md — Hoist

Full build spec: `Hoist-CLAUDE.pdf` (kept locally, not committed). This file holds the rules
and anything learned since. If reality differs from the spec, reality wins and this file is updated.

Toggle Wars (WeMakeDevs × Flagsmith), Track 02: AI Agents and Feature Flags.
Build window Nov 26 08:00 IST → Nov 29 20:00 IST. **Feature freeze Nov 29 12:00 IST. Submit by 18:00 IST.**

## Hard rules
1. No project code before Nov 26 08:00 IST.
2. A human approves every change: no flag write, PR, experiment start or ship without a single-use
   approval token minted by a UI click (`hoist/approvals.py`). Hoist never merges a PR.
3. Code decides; the LLM assists. LLM only: classify borderline candidates, write code rewrites,
   write explanations. It never overrules a check.
4. No invented data. Real public demo repo. Only experiment traffic is simulated, and it is
   labelled `SIMULATED` in UI, files, README and video.
5. Secrets never leave the machine. Redact (`hoist/redact.py`) before any LLM call; secrets are
   never sent to Flagsmith.
6. Every Flagsmith write goes through the Flagsmith MCP server. Admin API fallback only for missing
   tools, each logged in `docs/MCP_FALLBACKS.md`.
7. Never type results by hand: README numbers come from `artifacts/` via `scripts/sync_readme.py`.
8. Verify, don't assume: every endpoint/CLI/MCP name marked VERIFY is checked and recorded in
   `docs/FLAGSMITH_NOTES.md`.
9. Do not push to `main` without the user's go-ahead. Small commits.

## Pipeline
Find → Migrate ✋ → Prove (parity + tests) → PR ✋ → Experiment ✋ → Review → Ship ✋ + cleanup PR ✋.

## Stack
Python 3.11+ (uv), FastAPI, plain HTML+JS UI in `ui/`, tree-sitter-python, flagsmith>=6.3.0,
MCP Python SDK (stdio), httpx, scipy, pytest (`-m live` for network tests).

## Commands
- `uv sync --extra gemini` — install (the extra is needed when `HOIST_LLM_PROVIDER=gemini`; plain `uv sync` removes it)
- `uv run pytest` — unit tests (live tests excluded by default)
- `uv run uvicorn hoist.api:app --reload` — backend

## Layout notes (where things differ from the spec's file list)
- Redaction lives in `hoist/redact.py` (used by `hoist/llm.py`, the classifier and the run log).
- `hoist/services.py` holds the outside-world clients; tests and `tests/ui_dev_server.py` swap in fakes.
- `hoist/store.py` owns the artifacts layout and the run bundle the UI renders (live and replay).
- UI is plain HTML + JS in `ui/` (spec allows this when time is short), served by FastAPI at `/`.
- `tests/ui_dev_server.py` = UI development only, fake Flagsmith, temp dir. **Never record the demo from it.**

## Learned since the spec (verified 2026-11-26; details in docs/FLAGSMITH_NOTES.md)
- MCP server v3.4.11 has 54 tools but **no tag tools and no experiment start/refresh** → Admin API fallback, logged in docs/MCP_FALLBACKS.md.
- MCP token must be an Organisation ("Master") API key. `create_metric.direction` accepts `down`.
- CLI v2 has **no experiment commands**; per-env state is `flagsmith flag update`. CLI `FLAGSMITH_API_URL` is the bare host (no `/api/v1/`). Headless auth: `FLAGSMITH_API_KEY` in `prefix.secret` form.
- SDK 6.7.0: default handler param is `default_flag_handler`; `get_experiment_flag` only records an exposure when the identity gets a **variant** → both arms are explicit variants (`control`, `treatment`).
- Rewrites are done by **code** from tree-sitter nodes (exact). The LLM only gets what code skipped, under exact-once + parse + compile checks.
- MCP server logs to stdout: start it with `LOG_LEVEL=ERROR` or stdio breaks. Gemini: `gemini-2.5-*` are closed to new users; Hoist tries 3.5-flash → 3.1-flash-lite → 3.8-flash, 45 s each.
- Healthy scenario at N=4,000 reaches 95% win probability only ~50% of the time; the UI defaults healthy to N=12,000. The simulator uses local evaluation so variant lookups don't use up the free plan's request quota.
