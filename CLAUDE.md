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
Python 3.11+ (uv), FastAPI, React+Vite UI in `ui/`, tree-sitter-python, flagsmith>=6.3.0,
MCP Python SDK (stdio), httpx, scipy, pytest (`-m live` for network tests).

## Commands
- `uv sync` — install
- `uv run pytest` — unit tests (live tests excluded by default)
- `uv run uvicorn hoist.api:app --reload` — backend

## Learned since the spec
- (add verified facts here)
