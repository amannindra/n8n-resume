"""Run inside the desktop container:  docker compose exec desktop python3 /app/tests/sandbox_check.py
Drives real Chromium with xdotool only (no model). Page state is read from the window title (?probe=1)."""
import json
import os
import sys
import time

sys.path.insert(0, "/app")
from computer import desktop as d

BASE = "http://127.0.0.1:8765/index.html?probe=1"


def probe():
    for t in d.titles():
        if t.startswith("IAA:"):
            return json.loads(t[4:].rsplit(" - Chromium", 1)[0])
    return None


def wait_probe(cond, what, timeout=8):
    end = time.time() + timeout
    while time.time() < end:
        p = probe()
        if p and cond(p):
            return p
        time.sleep(0.3)
    raise AssertionError(f"timed out: {what}; titles={d.titles()}")


def goto(query):
    d.key("ctrl+l")
    d.type_text(BASE + query)
    d.key("Return")
    time.sleep(1.5)


def test_screenshot():
    png = d.screenshot()
    assert png[:8] == b"\x89PNG\r\n\x1a\n", "not a PNG"
    assert len(png) > 5000, "screenshot looks empty"
    print("ok screenshot", d.size(), len(png), "bytes")


def test_click_and_type():
    goto("&page=1")
    p = wait_probe(lambda p: "first_name" in p["at"], "page 1 loaded")
    x, y = p["at"]["first_name"]
    d.click(x, y)
    d.type_text("Alex")
    wait_probe(lambda p: p["vals"].get("first_name") == "Alex", "typed text reached the field")
    print("ok click + type at", (x, y))


def test_scroll():
    goto("&page=2")
    wait_probe(lambda p: "next_btn" in p["at"], "page 2 loaded")
    d.click(640, 400)  # focus the page, then wheel
    d.scroll(5)
    wait_probe(lambda p: p["sy"] > 0, "page scrolled down")
    d.scroll(-20)
    wait_probe(lambda p: p["sy"] == 0, "page scrolled back up")
    print("ok scroll")


def test_upload_dialog():
    pdf = "/tmp/synthetic_resume.pdf"
    open(pdf, "wb").write(b"%PDF-1.4\n%synthetic test file\n")
    goto("&page=3")
    p = wait_probe(lambda p: "upload_btn" in p["at"], "page 3 loaded")
    d.click(*p["at"]["upload_btn"])
    def dialog():
        return any(("Open" in t or "Upload" in t) and "IAA" not in t for t in d.titles())
    for _ in range(27):
        if dialog():
            break
        time.sleep(0.3)
    assert dialog(), f"no file dialog: {d.titles()}"
    d.key("ctrl+l")
    d.type_text(pdf)
    time.sleep(0.8)
    w, h = d.size()
    d.click(w - 128, h - 29)  # the dialog's Open button; Return in the path box closes the dialog WITHOUT choosing the file
    wait_probe(lambda p: p["file"] == os.path.basename(pdf), "file chosen via dialog")
    print("ok upload dialog")


if __name__ == "__main__":
    for t in (test_screenshot, test_click_and_type, test_scroll, test_upload_dialog):
        t()
    print("ALL SANDBOX CHECKS PASSED")
