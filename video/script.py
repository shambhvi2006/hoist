"""Narration script: (scene, [sentences]). Each sentence = (spoken text, subtitle text)."""

SCRIPT = [
    ("hook", [
        ("Most Python apps already have feature flags.", None),
        ("They're just hiding, in environment variables.", None),
        ("Hoist finds them, moves them into Flagsmith, and proves nothing broke.", None),
    ]),
    ("problem", [
        ("Meet linkding, a real open-source bookmark manager.", None),
        ("Its switches are read with O S dot get env, scattered across settings.", "Its switches are read with os.getenv, scattered across settings."),
        ("Changing one means a redeploy. No targeting, no audit log, no experiments.", None),
    ]),
    ("pipeline", [
        ("Hoist runs one pipeline.", None),
        ("Find. Migrate. Prove. Pull request. Experiment. Review. Ship.", None),
        ("Every hand is a human approval. Hoist never writes anything without a click.", None),
    ]),
    ("find", [
        ("Step one: find. Hoist parses all ninety-two Python files with tree-sitter.", "Step one: find. Hoist parses all 92 Python files with tree-sitter."),
        ("Code sorts every value it reads.", None),
        ("Twelve are real flags. Thirty-five stay out, because secrets and infrastructure are never migrated.", "12 are real flags. 35 stay out, because secrets and infrastructure are never migrated."),
        ("An L L M only helps with borderline names, and it only ever sees redacted text.", "An LLM only helps with borderline names, and it only ever sees redacted text."),
        ("A person reviews the plan, and approves it.", None),
    ]),
    ("migrate", [
        ("Step two: migrate.", None),
        ("Every write goes through the Flagsmith M C P server. Twelve features, thirty-six environment values.", "Every write goes through the Flagsmith MCP server. 12 features, 36 environment values."),
        ("Then code rewrites twenty reads to call one small helper.", "Then code rewrites 20 reads to call one small helper."),
        ("If Flagsmith is ever unreachable, the helper falls back to exactly the old value.", None),
    ]),
    ("prove", [
        ("Step three: prove it.", None),
        ("The Flagsmith S D K reads every flag in every environment, and compares it with the old code.", "The Flagsmith SDK reads every flag in every environment, and compares it with the old code."),
        ("Thirty-six out of thirty-six match.", "36 out of 36 match."),
        ("And linkding's own tests agree: thirteen seventy-seven pass before and after, with the same three failures that already exist upstream.",
         "And linkding's own tests agree: 1,377 pass before and after, with the same 3 failures that already exist upstream."),
    ]),
    ("pr", [
        ("After a second approval, Hoist opens a pull request with the flag table and the parity proof.", None),
        ("It even warns about those three upstream failures, right at the top.", "It even warns about those 3 upstream failures, right at the top."),
        ("And Hoist never merges. That stays with a human.", None),
    ]),
    ("experiment", [
        ("Now the fun part. One release toggle, enable snapshots, becomes a Flagsmith experiment.", "Now the fun part. One release toggle, ld_enable_snapshots, becomes a Flagsmith experiment."),
        ("Control versus treatment, fifty-fifty. Conversion is the goal, and errors are the guardrail.", "Control versus treatment, 50/50. Conversion is the goal, and errors are the guardrail."),
        ("The traffic is simulated, and labelled simulated everywhere. But every simulated user really asks Flagsmith for its variant.",
         "The traffic is SIMULATED, and labelled SIMULATED everywhere. But every simulated user really asks Flagsmith for its variant."),
    ]),
    ("broken", [
        ("First, a broken run. Treatment looks like a winner, at ninety-nine point nine percent.", "First, a broken run. Treatment looks like a winner, at 99.9%."),
        ("But Hoist checks the experiment before it trusts the result.", None),
        ("Two hundred ninety-one treatment users crashed before they were counted, so the split is off.", "291 treatment users crashed before they were counted, so the split is off."),
        ("And errors jumped from one percent to six.", "And errors jumped from 1% to 6%."),
        ("Verdict: don't trust this.", None),
    ]),
    ("healthy", [
        ("Now a healthy run, with twelve thousand simulated users.", "Now a healthy run, with 12,000 simulated users."),
        ("Sample size, split, error guardrail, segments, winner. All five checks pass.", None),
        ("Hoist recommends shipping. After one more approval, treatment goes to one hundred percent, through the M C P server.",
         "Hoist recommends shipping. After one more approval, treatment goes to 100%, through the MCP server."),
    ]),
    ("cleanup", [
        ("Last, cleanup. Hoist removes the flag from the code, so snapshots are simply on.", None),
        ("Then it reruns the tests. Eight tests were written for snapshots switched off, and now they fail.", "Then it reruns the tests. 8 tests were written for snapshots switched off, and now they fail."),
        ("So Hoist refuses to open that pull request. Those tests need a human.", None),
    ]),
    ("outro", [
        ("That's Hoist. Find, migrate, prove, experiment, ship, with a person approving every step.", None),
        ("The code and every run log are on GitHub.", None),
    ]),
]
