"""Export the dashboard as PNG screenshots plus dashboard.pdf.

Starts the real Streamlit server, drives headless Google Chrome (or Chromium) over the DevTools
protocol, waits until the page has actually finished rendering (all metric tiles and charts present,
Streamlit no longer "running"), then captures it. One capture is unfiltered; one has filters applied
through the URL parameters app.py understands.

    python verification/export_dashboard.py       # after `python pipeline.py`

Writes dashboard_screenshots/*.png and dashboard.pdf at the repo root.
"""
import asyncio
import base64
import json
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

from PIL import Image
from websockets.asyncio.client import connect

ROOT = Path(__file__).resolve().parents[1]
SHOTS = ROOT / "dashboard_screenshots"
PDF = ROOT / "dashboard.pdf"
APP_PORT, CDP_PORT, WIDTH = 8765, 9333, 1500
VIEWS = [
    ("1_unfiltered", ""),
    ("2_filtered_france_mar_to_sep_2011", "?country=France&from=2011-03-01&to=2011-09-30"),
]
CHROME_CANDIDATES = ["/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
                     "google-chrome", "chromium", "chromium-browser"]
# The page is ready when every tile and chart exists and Streamlit's "running" indicator is gone.
READY_JS = """(() => {
  const tiles = document.querySelectorAll('[data-testid="stMetric"]').length;
  const charts = document.querySelectorAll('.vega-embed').length;
  const running = document.querySelector('[data-testid="stStatusWidget"]') !== null;
  return tiles >= 7 && charts >= 3 && !running;
})()"""
HEIGHT_JS = """(() => {
  const main = document.querySelector('[data-testid="stMain"]');
  return Math.ceil(Math.max(main ? main.scrollHeight : 0, document.documentElement.scrollHeight));
})()"""


def find_chrome() -> str:
    for candidate in CHROME_CANDIDATES:
        if Path(candidate).exists() or shutil.which(candidate):
            return candidate
    sys.exit("Chrome/Chromium not found; take the screenshots by hand from `streamlit run app.py`.")


def wait_for(url: str, expected: bytes | None, timeout: int = 90) -> bytes:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            body = urllib.request.urlopen(url, timeout=2).read()
            if expected is None or body == expected:
                return body
        except OSError:
            pass
        time.sleep(0.5)
    sys.exit(f"Timed out waiting for {url}")


class Cdp:
    def __init__(self, ws):
        self.ws, self.next_id = ws, 0

    async def call(self, method: str, **params):
        self.next_id += 1
        await self.ws.send(json.dumps({"id": self.next_id, "method": method, "params": params}))
        while True:                                   # skip protocol events until our reply arrives
            msg = json.loads(await self.ws.recv())
            if msg.get("id") == self.next_id:
                if "error" in msg:
                    raise RuntimeError(f"{method}: {msg['error']}")
                return msg.get("result", {})

    async def evaluate(self, js: str):
        return (await self.call("Runtime.evaluate", expression=js, returnByValue=True))["result"].get("value")


async def capture(png: Path, url: str) -> None:
    targets = json.loads(urllib.request.urlopen(f"http://localhost:{CDP_PORT}/json/list").read())
    page = next(t for t in targets if t["type"] == "page")
    async with connect(page["webSocketDebuggerUrl"], max_size=None) as ws:
        await _capture(Cdp(ws), png, url)


async def _capture(cdp: "Cdp", png: Path, url: str) -> None:
    await cdp.call("Page.enable")
    await cdp.call("Emulation.setDeviceMetricsOverride", width=WIDTH, height=1200, deviceScaleFactor=1, mobile=False)
    await cdp.call("Page.navigate", url=url)
    deadline = time.time() + 90
    while not await cdp.evaluate(READY_JS):
        if time.time() > deadline:
            sys.exit(f"The page never finished rendering: {url}")
        await asyncio.sleep(0.5)
    await asyncio.sleep(1.5)                          # let the charts finish their animation
    height = min(max(int(await cdp.evaluate(HEIGHT_JS)), 900), 6000)
    await cdp.call("Emulation.setDeviceMetricsOverride", width=WIDTH, height=height, deviceScaleFactor=1, mobile=False)
    await asyncio.sleep(1.5)
    shot = await cdp.call("Page.captureScreenshot", format="png")
    png.write_bytes(base64.b64decode(shot["data"]))
    print(f"wrote {png.relative_to(ROOT)} ({WIDTH}x{height})")


def main() -> None:
    chrome = find_chrome()
    SHOTS.mkdir(exist_ok=True)
    profile = tempfile.mkdtemp()
    server = subprocess.Popen(
        [sys.executable, "-m", "streamlit", "run", "app.py", "--server.headless=true",
         f"--server.port={APP_PORT}", "--browser.gatherUsageStats=false"],
        cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    browser = subprocess.Popen(
        [chrome, "--headless=new", "--disable-gpu", "--hide-scrollbars", f"--remote-debugging-port={CDP_PORT}",
         f"--user-data-dir={profile}", "--no-first-run", "about:blank"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    pages = []
    try:
        wait_for(f"http://localhost:{APP_PORT}/_stcore/health", b"ok")
        wait_for(f"http://localhost:{CDP_PORT}/json/version", None)
        for name, query in VIEWS:
            png = SHOTS / f"{name}.png"
            png.unlink(missing_ok=True)
            asyncio.run(capture(png, f"http://localhost:{APP_PORT}/{query}"))
            pages.append(png)
    finally:
        browser.terminate()
        server.terminate()
        browser.wait(timeout=20)
        server.wait(timeout=20)
        shutil.rmtree(profile, ignore_errors=True)
    images = [Image.open(p).convert("RGB") for p in pages]
    images[0].save(PDF, save_all=True, append_images=images[1:], resolution=110)
    print(f"wrote {PDF.relative_to(ROOT)} ({len(images)} pages)")


if __name__ == "__main__":
    main()
