"""Render mock-site states to PNG + ground-truth bounding boxes using headless Chrome.

Benchmark tooling only. The real agent never uses a DOM; it only sees pixels.
Usage: python3 -I bench/render.py            (renders every scenario at every resolution)
"""
import json
import re
import subprocess
import sys
import threading
import http.server
import socketserver
import functools
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
RESOLUTIONS = {"1024x768": (1024, 768), "1280x800": (1280, 800)}
PORT = 8765
CHROME_UI_PAD = 87  # headless --window-size includes ~87px of browser chrome; layout viewport = window - 87


def serve():
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(ROOT / "mock_site"))
    handler.log_message = lambda *a, **k: None
    socketserver.TCPServer.allow_reuse_address = True
    srv = socketserver.TCPServer(("127.0.0.1", PORT), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def chrome(args, timeout=60):
    # throwaway profile dir keeps this away from the user's real Chrome profile
    base = [CHROME, "--headless=new", "--disable-gpu", "--hide-scrollbars", "--no-first-run",
            "--user-data-dir=/tmp/iaa-bench-chrome", "--virtual-time-budget=2500"]
    return subprocess.run(base + args, capture_output=True, text=True, timeout=timeout)


def render(query: str, res: str, out_png: Path):
    w, h = RESOLUTIONS[res]
    url = f"http://127.0.0.1:{PORT}/index.html?{query}"
    # Both runs use window height h+pad so the layout viewport is exactly w x h; the PNG is then cropped to h.
    chrome([f"--window-size={w},{h + CHROME_UI_PAD}", f"--screenshot={out_png}", url])
    from PIL import Image
    im = Image.open(out_png); im.crop((0, 0, w, h)).save(out_png)
    r = chrome([f"--window-size={w},{h + CHROME_UI_PAD}", "--dump-dom", url + "&dump=1"])
    m = re.search(r'<pre id="__boxes">(.*?)</pre>', r.stdout, re.S)
    if not m:
        raise RuntimeError(f"no boxes for {query}: {r.stderr[-300:]}")
    boxes = json.loads(m.group(1).replace("&quot;", '"').replace("&amp;", "&"))
    return boxes


def main():
    sys.path.insert(0, str(ROOT))
    from bench.scenarios import SCENARIOS
    srv = serve()
    (ROOT / "bench/screens").mkdir(exist_ok=True)
    only = sys.argv[1:]  # optional scenario ids
    for s in SCENARIOS:
        if only and s["id"] not in only:
            continue
        for res in RESOLUTIONS:
            png = ROOT / f"bench/screens/{s['id']}_{res}.png"
            boxes = render(s["query"], res, png)
            (ROOT / f"bench/screens/{s['id']}_{res}.json").write_text(json.dumps(boxes))
            print(f"{s['id']} {res} ok  png={png.stat().st_size//1024}KB targets={len(boxes['boxes'])}")
    srv.shutdown()


if __name__ == "__main__":
    main()
