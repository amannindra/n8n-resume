"""Run on an idle desktop container only. Uses local mock forms and synthetic data."""
import os
import threading
from concurrent.futures import ThreadPoolExecutor

import requests

from computer import desktop as d
from models.ollama_client import OllamaVLM
from sandbox_check import goto, wait_probe

count = int(os.getenv("BROWSER_WORKERS", "1"))
barrier = threading.Barrier(count, timeout=30)


def check(i):
    d.select_display(i)
    name = f"Sample{i}"
    goto("&page=1")
    form = wait_probe(lambda p: "first_name" in p["at"], "local form")
    d.click(*form["at"]["first_name"])
    d.type_text(name)
    barrier.wait()
    wait_probe(lambda p: p["vals"].get("first_name") == name, "isolated first name")
    screen = d.screenshot()
    client = OllamaVLM()
    barrier.wait()
    result = client.next_action(screen, "The first name is complete. Click the empty Last name field.",
                                {"first_name": name, "last_name": "Example"}, *d.size())
    assert result["action"] is not None, result["error"]
    print(f"Browser {i+1}: independent input, model returned {result['action'].action} in {result['latency_s']:.1f}s")


if __name__ == "__main__":
    if requests.get("http://127.0.0.1:8000/health", timeout=5).json()["busy"]:
        raise SystemExit("Desktop is in use")
    with ThreadPoolExecutor(count) as pool:
        list(pool.map(check, range(count)))
