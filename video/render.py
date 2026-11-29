"""Render each scene frame by frame in headless Chrome (deterministic seek), encode, then mux narration."""
import asyncio, json, math, subprocess, sys
from pathlib import Path
from playwright.async_api import async_playwright

D = Path(__file__).parent
B = D / "build"
FPS = int(sys.argv[2]) if len(sys.argv) > 2 else 60
only = sys.argv[1].split(",") if len(sys.argv) > 1 and sys.argv[1] != "all" else None
TIM = json.loads((B / "timings.json").read_text())
CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"


async def scene(browser, name, sem):
    async with sem:
        info = TIM[name]
        n = math.ceil(info["dur"] * FPS)
        page = await browser.new_page(viewport={"width": 1920, "height": 1080})
        await page.goto((D / "stage.html").as_uri())
        await page.evaluate("([n, d]) => window.__init(n, d)", [name, info])
        await page.evaluate("document.fonts.ready")
        out = B / f"v_{name}.mp4"
        ff = subprocess.Popen(["ffmpeg", "-y", "-loglevel", "error", "-f", "image2pipe", "-framerate", str(FPS), "-c:v", "mjpeg",
                               "-i", "-", "-c:v", "libx264", "-preset", "medium", "-crf", "18", "-pix_fmt", "yuv420p",
                               "-r", str(FPS), str(out)], stdin=subprocess.PIPE)
        for i in range(n):
            await page.evaluate(f"window.__seek({i / FPS})")
            ff.stdin.write(await page.screenshot(type="jpeg", quality=93))
        ff.stdin.close(); ff.wait()
        await page.close()
        print(f"{name}: {n} frames", flush=True)


async def main():
    names = only or list(TIM)
    async with async_playwright() as p:
        br = await p.chromium.launch(executable_path=CHROME, args=["--force-color-profile=srgb", "--hide-scrollbars"])
        sem = asyncio.Semaphore(6)
        await asyncio.gather(*(scene(br, n, sem) for n in names))
        await br.close()

asyncio.run(main())
