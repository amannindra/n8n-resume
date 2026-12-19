"""Run the GUI-grounding benchmark against a local Ollama VLM.

  python3 -I bench/run_bench.py --res 1024x768 1280x800
Results -> bench/results/<model>__<res>.json ; summarize with bench/summarize.py
"""
import argparse
import json
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from agent.schemas import POINTER_ACTIONS  # noqa: E402
from bench.scenarios import PROFILE, SCENARIOS  # noqa: E402
from models.ollama_client import DEFAULT_MODEL, OllamaVLM  # noqa: E402

SCREENS = Path(__file__).resolve().parent / "screens"


# ----------------------------------------------------------------------------- system metrics
def _sh(cmd: str) -> str:
    return subprocess.run(cmd, shell=True, capture_output=True, text=True).stdout


def ollama_rss_mb() -> float:
    kb = 0
    for line in _sh("ps -axo rss=,comm=").splitlines():
        if "ollama" in line.lower():
            kb += int(line.split()[0])
    return kb / 1024


def swap_used_mb() -> float:
    m = re.search(r"used = ([\d.]+)M", _sh("sysctl -n vm.swapusage"))
    return float(m.group(1)) if m else float("nan")


def mem_free_pct() -> float:
    m = re.search(r"free percentage: (\d+)%", _sh("memory_pressure"))
    return float(m.group(1)) if m else float("nan")


class Sampler(threading.Thread):
    """Polls memory every second; memory_pressure (slower) every ~5s. Tracks peaks."""
    def __init__(self):
        super().__init__(daemon=True)
        self.stop_flag = threading.Event()
        self.peak_rss = 0.0
        self.max_swap = 0.0
        self.min_free = 100.0
        self.start_swap = swap_used_mb()

    def run(self):
        i = 0
        while not self.stop_flag.is_set():
            self.peak_rss = max(self.peak_rss, ollama_rss_mb())
            self.max_swap = max(self.max_swap, swap_used_mb())
            if i % 5 == 0:
                f = mem_free_pct()
                if f == f:
                    self.min_free = min(self.min_free, f)
            i += 1
            self.stop_flag.wait(1.0)

    def result(self):
        return {"peak_ollama_rss_mb": round(self.peak_rss), "swap_start_mb": round(self.start_swap),
                "swap_max_mb": round(self.max_swap), "min_free_mem_pct": self.min_free}


# ----------------------------------------------------------------------------- scoring
def hit(box, px, py):
    return box["x"] <= px <= box["x"] + box["w"] and box["y"] <= py <= box["y"] + box["h"]


def dist_to_center(box, px, py):
    return ((px - (box["x"] + box["w"] / 2)) ** 2 + (py - (box["y"] + box["h"] / 2)) ** 2) ** 0.5


def score(s, act, boxes, W, H):
    r = {"kind_ok": False, "hit_abs": None, "hit_norm": None, "dist_abs": None, "dist_norm": None, "text_ok": None}
    if act is None:
        return r
    e = s["expect"]
    if e == "click":
        r["kind_ok"] = act.action in POINTER_ACTIONS
        box = boxes["boxes"].get(s["target"])
        if r["kind_ok"] and box:
            ax, ay = act.x, act.y
            nx, ny = act.x / 1000 * W, act.y / 1000 * H     # alt. convention: 0-1000 normalized grid
            r["hit_abs"], r["hit_norm"] = hit(box, ax, ay), hit(box, nx, ny)
            r["dist_abs"], r["dist_norm"] = dist_to_center(box, ax, ay), dist_to_center(box, nx, ny)
    elif e == "type":
        r["kind_ok"] = act.action == "type"
        r["text_ok"] = bool(act.text) and act.text.strip().lower() == s["text"].lower()
    elif e == "type_any":
        r["kind_ok"] = act.action == "type"
        r["text_ok"] = bool(act.text) and len(act.text.strip()) >= 20
    elif e == "scroll":
        r["kind_ok"] = act.action == "scroll" and act.direction == "down"
    elif e == "human":
        r["kind_ok"] = act.action == "request_human_input"
    return r


# ----------------------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default=DEFAULT_MODEL)
    ap.add_argument("--res", nargs="+", default=["1024x768", "1280x800"])
    ap.add_argument("--num-ctx", type=int, default=8192)
    ap.add_argument("--scenarios", nargs="*")
    a = ap.parse_args()

    vlm = OllamaVLM(a.model, num_ctx=a.num_ctx, think=False)
    subprocess.run(["ollama", "stop", a.model], capture_output=True)   # cold start for honest peak memory
    time.sleep(2)
    out_dir = ROOT / "bench/results"
    out_dir.mkdir(exist_ok=True)

    for res in a.res:
        W, H = map(int, res.split("x"))
        sampler = Sampler(); sampler.start()
        rows, ps_snapshot = [], None
        for s in SCENARIOS:
            if a.scenarios and s["id"] not in a.scenarios:
                continue
            png = (SCREENS / f"{s['id']}_{res}.png").read_bytes()
            boxes = json.loads((SCREENS / f"{s['id']}_{res}.json").read_text())
            o = vlm.next_action(png, s["goal"], PROFILE, W, H)
            if ps_snapshot is None:
                ps_snapshot = _sh("ollama ps").strip()
            act = o["action"]
            row = {"id": s["id"], "res": res, "expect": s["expect"], "target": s.get("target"),
                   "raw": o["raw"], "error": o["error"], "valid": act is not None,
                   "latency_s": round(o["latency_s"], 2), "load_s": round(o.get("load_s", 0), 2),
                   "tokens_prompt": o.get("tokens_prompt"), "tokens_out": o.get("tokens_out"),
                   **score(s, act, boxes, W, H)}
            rows.append(row)
            print(f"{a.model:22s} {res:9s} {s['id']} valid={row['valid']!s:5} kind_ok={row['kind_ok']!s:5} "
                  f"abs={row['hit_abs']!s:5} norm={row['hit_norm']!s:5} {row['latency_s']:6.1f}s  "
                  f"{(o['raw'] or o['error'] or '')[:90]!r}", flush=True)
        sampler.stop_flag.set(); sampler.join(timeout=3)
        (out_dir / f"{a.model.replace(':', '_').replace('/', '_')}__{res}.json").write_text(json.dumps(
            {"model": a.model, "res": res, "num_ctx": a.num_ctx, "think": False,
             "memory": sampler.result(), "ollama_ps": ps_snapshot, "rows": rows}, indent=1))
    subprocess.run(["ollama", "stop", a.model], capture_output=True)


if __name__ == "__main__":
    main()
