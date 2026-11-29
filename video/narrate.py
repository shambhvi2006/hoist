import json, sys
import numpy as np, soundfile as sf
from kokoro_onnx import Kokoro
sys.path.insert(0, sys.argv[1])
from script import SCRIPT
M = sys.argv[2]
k = Kokoro(f"{M}/kokoro-v1.0.onnx", f"{M}/voices-v1.0.bin")
SR, LEAD, GAP, TAIL = 24000, 0.45, 0.32, 0.75
out = {}
for scene, sents in SCRIPT:
    buf, t, items = [np.zeros(int(LEAD * SR))], LEAD, []
    for spoken, sub in sents:
        s, sr = k.create(spoken, voice="af_heart", speed=1.06, lang="en-us")
        assert sr == SR
        d = len(s) / SR
        items.append({"s": round(t, 3), "e": round(t + d, 3), "text": sub or spoken})
        buf += [s, np.zeros(int(GAP * SR))]
        t += d + GAP
    total = t - GAP + TAIL
    a = np.concatenate(buf)
    a = np.concatenate([a, np.zeros(max(0, int(total * SR) - len(a)))])[: int(total * SR)]
    sf.write(f"{sys.argv[1]}/build/{scene}.wav", a, SR)
    out[scene] = {"dur": round(total, 3), "sents": items}
    print(scene, round(total, 1), flush=True)
json.dump(out, open(f"{sys.argv[1]}/build/timings.json", "w"), indent=1)
print("total", round(sum(v["dur"] for v in out.values()), 1))
