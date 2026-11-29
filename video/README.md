# Demo video

Animated split-screen demo: an explainer animation on the left and screenshots of the replay UI
(`HOIST_MODE=replay`, real run `plan-89b90182e4`) on the right. Narration uses Kokoro TTS (voice `af_heart`).
Experiment traffic is SIMULATED and is labelled that way on screen and in the narration.

```bash
# one-off: a venv with kokoro-onnx, soundfile, playwright, plus the Kokoro model files
#   https://github.com/thewh1teagle/kokoro-onnx/releases/tag/model-files-v1.0
python narrate.py "$PWD" /path/to/kokoro-models   # writes build/*.wav + build/timings.json
python render.py all 60                           # frame-by-frame render in headless Chrome
python mux.py 60                                  # adds narration -> hoist_demo.mp4 (gitignored)
python still.py find 5,12                         # debug: stills of one scene
```

`script.py` holds the narration and subtitles; `stage.html` holds every scene's animation, keyed to sentence timings.
