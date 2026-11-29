"""Debug: screenshot a scene at given times.  still.py scene t1,t2,..."""
import asyncio, json, sys
from pathlib import Path
from playwright.async_api import async_playwright
D = Path(__file__).parent; TIM = json.loads((D / "build/timings.json").read_text())
async def main(name, ts):
    async with async_playwright() as p:
        br = await p.chromium.launch(executable_path="/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
        pg = await br.new_page(viewport={"width": 1920, "height": 1080})
        errs = []; pg.on("pageerror", lambda e: errs.append(str(e)))
        await pg.goto((D / "stage.html").as_uri())
        await pg.evaluate("([n, d]) => window.__init(n, d)", [name, TIM[name]])
        for t in ts:
            await pg.evaluate(f"window.__seek({t})")
            await pg.screenshot(path=str(D / f"build/still_{name}_{t}.jpg"), type="jpeg", quality=80)
        print(name, TIM[name]["dur"], [ (s["s"], s["e"]) for s in TIM[name]["sents"]], errs)
        await br.close()
asyncio.run(main(sys.argv[1], [float(x) for x in sys.argv[2].split(",")]))
