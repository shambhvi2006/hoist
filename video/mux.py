import json, subprocess, math, sys
from pathlib import Path
D = Path(__file__).parent; B = D / "build"; FPS = int(sys.argv[1]) if len(sys.argv) > 1 else 60
TIM = json.loads((B / "timings.json").read_text())
segs = []
for name, info in TIM.items():
    n = math.ceil(info["dur"] * FPS); dur = n / FPS
    seg = B / f"s_{name}.mp4"
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(B / f"v_{name}.mp4"), "-i", str(B / f"{name}.wav"),
                    "-map", "0:v", "-map", "1:a", "-c:v", "copy", "-af", f"loudnorm=I=-16:TP=-1.5:LRA=11,apad,atrim=0:{dur:.4f}", "-c:a", "aac", "-b:a", "192k",
                    "-ar", "48000", "-ac", "2", "-t", f"{dur:.4f}", str(seg)], check=True)
    segs.append(seg)
(B / "list.txt").write_text("".join(f"file '{s}'\n" for s in segs))
out = D / "hoist_demo.mp4"
subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", str(B / "list.txt"), "-c", "copy",
                "-movflags", "+faststart", str(out)], check=True)
print("wrote", out)
