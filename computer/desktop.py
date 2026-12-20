"""Thin xdotool/scrot driver for the sandbox display. No model logic here."""
from contextvars import ContextVar
import os
import subprocess
import tempfile

_display = ContextVar("display", default=os.environ.get("DISPLAY", ":99"))


def select_display(index):
    """Route every desktop subprocess for this worker to its own X server."""
    _display.set(f":{99 + index}")


def _run(*a):
    return subprocess.run(a, env={**os.environ, "DISPLAY": _display.get()}, check=True, capture_output=True).stdout


def size():
    w, h = _run("xdotool", "getdisplaygeometry").split()
    return int(w), int(h)


def to_px(x, y):
    """Qwen-VL emits 0-1000 normalised coords; scale to the real screen."""
    w, h = size()
    return round(x / 1000 * w), round(y / 1000 * h)


def screenshot() -> bytes:
    with tempfile.TemporaryDirectory() as d:
        f = os.path.join(d, "s.png")
        _run("scrot", "-o", f)
        return open(f, "rb").read()


def click(x, y, n=1):
    _run("xdotool", "mousemove", str(x), str(y), "click", "--repeat", str(n), "--delay", "80", "1")


def type_text(t):
    _run("xdotool", "type", "--delay", "20", "--", t)


def key(k):
    _run("xdotool", "key", k)


def scroll(clicks):
    """clicks > 0 scrolls down, < 0 up. Wheel goes to the window under the pointer, so park it mid-screen."""
    w, h = size()
    _run("xdotool", "mousemove", str(w // 2), str(h // 2), "click", "--repeat", str(abs(clicks)), "--delay", "50", "5" if clicks > 0 else "4")


def titles():
    """Names of all visible windows (page title, file dialog, ...)."""
    ids = _run("xdotool", "search", "--onlyvisible", "--name", ".").split()
    return [_run("xdotool", "getwindowname", i).decode().strip() for i in ids]
