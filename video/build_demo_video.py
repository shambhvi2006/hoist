"""Build the Hoist demo video: Chrome-rendered cards + replay screenshots, `say` narration, ffmpeg."""

import html
import json
import subprocess
from pathlib import Path

D = Path(__file__).parent
SHOTS, OUT = D / "shots", D / "build"
OUT.mkdir(exist_ok=True)
CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
W, H = 1440, 900
VOICE, RATE = "Samantha", "178"

CSS = """
*{box-sizing:border-box;margin:0}
body{width:1440px;height:900px;font-family:-apple-system,'Helvetica Neue',sans-serif;background:#0f172a;color:#f8fafc;
display:flex;flex-direction:column;justify-content:center;padding:90px 110px}
h1{font-size:76px;font-weight:800;letter-spacing:-1px} h2{font-size:44px;font-weight:700;margin-bottom:28px}
p{font-size:30px;line-height:1.45;color:#cbd5e1;margin-top:22px} .g{color:#4ade80} .r{color:#f87171} .y{color:#fbbf24}
.logo{display:inline-flex;width:84px;height:84px;border-radius:18px;background:#16a34a;align-items:center;justify-content:center;
font-size:52px;margin-right:24px;vertical-align:middle}
pre{background:#020617;border:1px solid #334155;border-radius:14px;padding:26px 30px;font:22px/1.55 Menlo,monospace;color:#e2e8f0;margin-top:18px}
.k{color:#93c5fd} .s{color:#fca5a5} .c{color:#64748b} .tag{display:inline-block;background:#7c3aed;color:#fff;font-weight:700;
font-size:20px;padding:6px 14px;border-radius:8px;letter-spacing:.5px}
.steps{font-size:30px;color:#e2e8f0;margin-top:30px;font-weight:600}
"""

CARDS = {
    "title": """<h1><span class="logo">⇡</span>Hoist</h1>
<p style="font-size:38px;color:#e2e8f0">Finds the feature flags hiding in a Python repo, moves them into Flagsmith,
proves nothing changed, and runs the first experiment.</p>
<p>A human approves every change. Toggle Wars · Track 02: AI Agents and Feature Flags</p>""",
    "source": """<h2>linkding: a real open-source app, real hidden flags</h2>
<pre><span class="c"># bookmarks/settings/base.py  (shambhvi2006/linkding @ 27b7303)</span>
LD_DISABLE_URL_VALIDATION = os.getenv(<span class="s">"LD_DISABLE_URL_VALIDATION"</span>, False) in (True, ...
LD_DISABLE_BACKGROUND_TASKS = os.getenv(<span class="s">"LD_DISABLE_BACKGROUND_TASKS"</span>, False) in (...
SESSION_COOKIE_AGE = int(os.getenv(<span class="s">"LD_SESSION_COOKIE_AGE"</span>, 1209600))
LD_DISABLE_LOGIN_FORM = os.getenv(<span class="s">"LD_DISABLE_LOGIN_FORM"</span>, False) in (...
LD_ENABLE_OIDC = os.getenv(<span class="s">"LD_ENABLE_OIDC"</span>, False) in (True, "True", "true", "1")
LD_ENABLE_SNAPSHOTS = os.getenv(<span class="s">"LD_ENABLE_SNAPSHOTS"</span>, False) in (...

<span class="c"># bookmarks/views/contexts.py</span>
self.snapshots_enabled = settings.LD_ENABLE_SNAPSHOTS</pre>
<p>No targeting, no per-environment view, no audit log, no experiments. Changing one means a redeploy.</p>""",
    "cleanup": """<h2>Cleanup PR: <span class="r">refused</span>, on purpose</h2>
<p>Hoist removed <code>ld_enable_snapshots</code> from the code (snapshots are now always on) and re-ran linkding's tests.</p>
<p><span class="r">1369 passed, 11 failed</span>, against 3 failing before. The 8 new failures are tests written for
snapshots switched <em>off</em>.</p>
<p class="y">Hoist never opens a PR with new test failures and never rewrites tests itself. A human updates those 8 tests.</p>""",
    "end": """<h1><span class="logo">⇡</span>Hoist</h1>
<div class="steps">Find → Migrate ✋ → Prove → PR ✋ → Experiment ✋ → Review → Ship ✋ → Cleanup ✋</div>
<p>Every Flagsmith write through the Flagsmith MCP server (Admin API fallbacks logged).
Experiment traffic <span class="tag">SIMULATED</span> and labelled everywhere.</p>
<p style="color:#e2e8f0">github.com/shambhvi2006/hoist &nbsp;·&nbsp; PR: github.com/shambhvi2006/linkding/pull/1</p>""",
}

# (name, image or card, narration, caption, pan_from, pan_to)  pan in source-image pixels at width 1440
SCENES = [
    ("title", "card:title",
     "This is Hoist. It finds feature flags hiding in a Python codebase, moves them into Flagsmith, "
     "proves nothing changed, and runs the first experiment. A human approves every change.", None, 0, 0),
    ("source", "card:source",
     "Here's linkding, a real open source bookmark manager. Its feature flags are environment variables, "
     "read with o s dot get env and scattered through settings. No targeting, no audit log, no experiments.", None, 0, 0),
    ("plan", "03_plan",
     "Hoist parses the repo with tree-sitter. It found twelve flags in eleven files, and left thirty-five values alone, "
     "because secrets and infrastructure are never migrated. Code makes the decisions. Gemini only helps with borderline "
     "names, after secrets are redacted. A person reviews this plan and approves it.",
     "1 · Find: 12 flags, 35 values left out (secrets, infra)", 0, 700),
    ("migrate", "04_migrate",
     "On approval, every Flagsmith write goes through the Flagsmith M C P server, and the timeline on the right logs each call. "
     "Hoist then rewrites twenty reads to use a small helper that falls back to the old value if Flagsmith is unreachable.",
     "2 · Migrate ✋: writes via the Flagsmith MCP server", 0, 0),
    ("parity", "05_parity",
     "Then it proves it. The Flagsmith SDK reads every flag in every environment and compares it with the old code. "
     "Thirty-six of thirty-six match. Linkding's own test suite gives the same result before and after: "
     "thirteen seventy-seven passed, and the same three tests that already fail upstream.",
     "3 · Prove: parity 36/36, tests unchanged", 0, 1300),
    ("pr", "06_pr",
     "After a second approval, Hoist opens a pull request with the flag table and the parity proof. "
     "Hoist never merges. That stays with a human.",
     "4 · PR ✋: opened on the fork, never merged by Hoist", 0, 700),
    ("experiment", "07_experiment",
     "Next, one release toggle, enable snapshots, becomes a Flagsmith experiment. Control versus treatment, fifty fifty, "
     "conversion as the metric and errors as a guardrail. This traffic is simulated, and labelled simulated everywhere. "
     "Each simulated user really asks Flagsmith for its variant.",
     "5 · Experiment ✋: SIMULATED traffic, labelled", 0, 0),
    ("broken", "08_broken",
     "In the broken run, treatment looks like a winner, at ninety-nine point nine percent. But Hoist's checks catch two problems. "
     "Two hundred ninety-one treatment users crashed before exposure, so the split is off. And errors rose from one percent "
     "to six. Verdict: don't trust this.",
     "6 · Review: broken run → don't trust (split + error guardrail)", 0, 300),
    ("healthy", "09_healthy",
     "In the healthy run, with twelve thousand users, every check passes. Hoist recommends shipping, and after one more "
     "approval it sets treatment to one hundred percent through the M C P server.",
     "7 · Ship ✋: healthy run → treatment to 100%", 0, 450),
    ("cleanup", "card:cleanup",
     "Last, the cleanup. Hoist removed the flag from the code and ran the tests again. Eight tests written for snapshots "
     "switched off now fail, so Hoist refused to open the pull request. Those tests need a human.", None, 0, 0),
    ("end", "card:end",
     "Hoist. Find, migrate, prove, experiment, ship, with a person approving every change. The code and the run logs are on GitHub.",
     None, 0, 0),
]


def chrome(html_text: str, out: Path, h: int = H, transparent: bool = False) -> None:
    src = OUT / (out.stem + ".html")
    src.write_text(html_text)
    args = [CHROME, "--headless=new", "--disable-gpu", "--hide-scrollbars", f"--window-size={W},{h}",
            f"--user-data-dir={D / 'prof3'}", f"--screenshot={out}", "--virtual-time-budget=2000"]
    if transparent:
        args.append("--default-background-color=00000000")
    subprocess.run([*args, src.as_uri()], check=True, capture_output=True)


def caption_png(text: str, out: Path, top: bool = False) -> None:
    where = "top:24px" if top else "bottom:36px"
    chrome(f"""<html><head><style>*{{margin:0}}body{{width:{W}px;height:{H}px;background:transparent;
font-family:-apple-system,'Helvetica Neue',sans-serif}}
div{{position:absolute;left:40px;{where};background:rgba(15,23,42,.92);color:#fff;font-size:30px;font-weight:700;
padding:16px 26px;border-radius:14px;border-left:8px solid #16a34a;box-shadow:0 8px 30px rgba(0,0,0,.35)}}
</style></head><body><div>{html.escape(text)}</div></body></html>""", out, transparent=True)


def dur(p: Path) -> float:
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "json", str(p)],
                       capture_output=True, text=True, check=True)
    return float(json.loads(r.stdout)["format"]["duration"])


segs, total = [], 0.0
for name, img, vo, cap, y0, y1 in SCENES:
    aud = OUT / f"{name}.aiff"
    subprocess.run(["say", "-v", VOICE, "-r", RATE, "-o", str(aud), vo], check=True)
    d = dur(aud) + 0.9
    if img.startswith("card:"):
        src = OUT / f"{name}_card.png"
        chrome(f"<html><head><meta charset=utf-8><style>{CSS}</style></head><body>{CARDS[img[5:]]}</body></html>", src)
    else:
        src = SHOTS / f"{img}.png"
    inputs = ["-loop", "1", "-framerate", "30", "-t", f"{d:.2f}", "-i", str(src)]
    span = y1 - y0
    move = f"{y0}+{span}*max(0\\,min(1\\,(t-1.2)/({d:.2f}-2.4)))" if span else str(y0)
    fc = f"[0:v]scale={W}:-2,crop={W}:{H}:0:'{move}',setsar=1,format=yuv420p[v0]"
    if cap:
        cp = OUT / f"{name}_cap.png"
        caption_png(cap, cp, top=(name == "broken"))
        inputs += ["-loop", "1", "-framerate", "30", "-t", f"{d:.2f}", "-i", str(cp)]
        fc = (f"[0:v]scale={W}:-2,crop={W}:{H}:0:'{move}',setsar=1[b];[1:v]format=rgba[c];"
              f"[b][c]overlay=0:0,format=yuv420p[v0]")
    seg = OUT / f"seg_{len(segs):02d}_{name}.mp4"
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", *inputs, "-i", str(aud), "-filter_complex", fc,
                    "-map", "[v0]", "-map", f"{2 if cap else 1}:a", "-af", "apad", "-t", f"{d:.2f}",
                    "-c:v", "libx264", "-preset", "medium", "-crf", "20", "-r", "30",
                    "-c:a", "aac", "-b:a", "160k", "-ar", "48000", "-ac", "2", str(seg)], check=True)
    segs.append(seg)
    total += d
    print(f"{name:11s} {d:5.1f}s  total {total:6.1f}s")

lst = OUT / "list.txt"
lst.write_text("".join(f"file '{s}'\n" for s in segs))
final = D / "hoist_demo.mp4"
subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", str(lst),
                "-c", "copy", "-movflags", "+faststart", str(final)], check=True)
print("wrote", final, f"{dur(final):.1f}s")
