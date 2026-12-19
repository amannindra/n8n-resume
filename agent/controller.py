"""Computer-use loop: screenshot -> Qwen-VL proposes ONE action -> controller safety rules -> xdotool.

Safety lives here, not in the prompt: the Phase 2 benchmark showed the 4B models click Submit and CAPTCHAs.
Runs inside the desktop container (needs the X display, tesseract, Ollama at OLLAMA_URL).
"""
import io
import re
import subprocess
import time

from PIL import Image, ImageChops, ImageOps

from agent.schemas import POINTER_ACTIONS
from computer import desktop as d
from models.ollama_client import DEFAULT_MODEL, OllamaVLM

BROWSER_UI_PX = 90  # tabs + omnibox; clicking there lets the model navigate away
SUBMIT_RE = re.compile(r"\b(submit|send)", re.I)
NEXT_RE = re.compile(r"\b(next|continue|save)", re.I)
SECURITY_RE = re.compile(r"captcha|not a robot|verify (that )?you('| a)re (a )?human|security check|cloudflare", re.I)
KEYMAP = {"Enter": "Return", "Tab": "Tab", "Escape": "Escape", "Backspace": "BackSpace", "Delete": "Delete",
          "ArrowDown": "Down", "ArrowUp": "Up", "ArrowLeft": "Left", "ArrowRight": "Right",
          "PageDown": "Page_Down", "PageUp": "Page_Up", "Home": "Home", "End": "End", "ctrl+a": "ctrl+a"}
CLICKS = {"click": 1, "double_click": 2, "triple_click": 3}


def ocr_words(png: bytes):
    """[(text, left, top, w, h)] from tesseract; used to see what the model is about to click."""
    tsv = subprocess.run(["tesseract", "stdin", "stdout", "tsv"], input=png,
                         capture_output=True, check=True).stdout.decode()
    words = []
    for line in tsv.splitlines()[1:]:
        f = line.split("\t")
        if len(f) == 12 and f[11].strip() and float(f[10]) > 30:
            words.append((f[11], int(f[6]), int(f[7]), int(f[8]), int(f[9])))
    return words


def label_at(png: bytes, x, y):
    """Text under the pointer. Full-screen OCR misses light-on-dark buttons (e.g. a coloured Submit),
    so OCR an enlarged crop both as-is and inverted."""
    crop = Image.open(io.BytesIO(png)).convert("L").crop((x - 150, y - 22, x + 150, y + 22)).resize((900, 132))
    out = []
    for img in (crop, ImageOps.invert(crop)):
        buf = io.BytesIO()
        ImageOps.autocontrast(img).save(buf, "PNG")
        out.append(subprocess.run(["tesseract", "stdin", "stdout", "--psm", "6"], input=buf.getvalue(),
                                  capture_output=True, check=True).stdout.decode())
    return " ".join(out)


def changed(a: bytes, b: bytes) -> bool:
    small = [Image.open(io.BytesIO(p)).convert("L").resize((320, 200)) for p in (a, b)]
    diff = ImageChops.difference(*small).point(lambda v: 255 if v > 24 else 0)
    return diff.histogram()[255] > 20  # a blinking caret is fewer pixels than this


def in_profile(text, profile):
    """Typed text must come from the profile (whole value or a prefix/part of one, e.g. combobox search)."""
    t = " ".join(text.split()).casefold()
    return bool(t) and any(t in " ".join(str(v).split()).casefold() for v in profile.values() if v is not None)


SUBMIT_NOTE = "blocked: final submit is for the human"
SUBMIT_REASON = "form filled up to the submit button; submission left to the human"


def pointer_veto(png, x, y):
    """(note, label): note is None if the click is allowed, else why not."""
    if y < BROWSER_UI_PX:
        return "blocked: browser toolbar is off-limits", ""
    label = label_at(png, x, y)
    return (SUBMIT_NOTE if SUBMIT_RE.search(label) else None), label


def handle_file_dialog(resume_path):
    """Chromium's GTK 'Open File' dialog: typed path + Open button. Return alone does NOT choose the file."""
    if not resume_path:
        d.key("Escape")
        return "no resume configured"
    d.key("ctrl+l")
    d.type_text(resume_path)
    time.sleep(0.8)
    w, h = d.size()
    # shortcut: Open button position measured on the 1280x800 sandbox (dialog fills the screen); re-measure if the resolution changes
    d.click(w - 128, h - 29)
    time.sleep(1)
    if "Open File" in d.titles():
        d.key("Escape")
        return f"file dialog rejected {resume_path}"
    return None


def run(goal, profile, resume_path=None, start_url=None, max_steps=40, model=DEFAULT_MODEL, log=print, cancel=None):
    """Returns {status, reason, steps, history}.
    status: ready_for_review | waiting_for_human | failed | cancelled (cancel: threading.Event, checked every step)."""
    vlm, history = OllamaVLM(model), []
    try:
        vlm.check_model()
    except RuntimeError as exc:
        return {"status": "failed", "reason": str(exc), "steps": 0, "history": history}
    log(f"Using Ollama model {model}")
    W, H = d.size()
    uploaded = False
    entered = set()  # values typed on the current page; stops the model re-typing in a loop
    stale = errors = 0

    def done(status, reason, step):
        log(f"-> {status}: {reason}")
        return {"status": status, "reason": reason, "steps": step, "history": history}

    if start_url:
        d.key("ctrl+l"); d.type_text(start_url); d.key("Return"); time.sleep(2)

    for step in range(1, max_steps + 1):
        if cancel is not None and cancel.is_set():
            return done("cancelled", "cancelled by user", step)
        if "Open File" in d.titles():
            if uploaded:
                d.key("Escape")
                history.append({"action": "upload_resume", "note": "resume is already uploaded; move on"})
                continue
            err = handle_file_dialog(resume_path)
            if err:
                return done("waiting_for_human", f"resume upload: {err}", step)
            uploaded = True
            history.append({"action": "upload_resume", "note": "controller selected the resume file"})
            log(f"{step:2d} controller: resume uploaded")
            continue

        png = d.screenshot()
        screen_text = " ".join(w[0] for w in ocr_words(png))
        if SECURITY_RE.search(screen_text):
            return done("waiting_for_human", "security check / CAPTCHA on screen", step)

        hint = f" Already entered on this page: {sorted(entered)}." if entered else ""
        r = vlm.next_action(png, goal + hint, profile, W, H, history)
        a = r["action"]
        if a is None:
            errors += 1
            log(f"{step:2d} model error: {r['error']}")
            if errors >= 3:
                return done("failed", f"model kept producing invalid actions: {r['error']}", step)
            continue
        act, note, px = a.model_dump(), None, None  # act is what the model sees in history; px is log-only
        if a.action in POINTER_ACTIONS:
            x, y = d.to_px(a.x, a.y)  # Qwen-VL emits 0-1000 coordinates
            px = [x, y]
            note, label = pointer_veto(png, x, y)
            if note == SUBMIT_NOTE:
                history.append({**act, "note": note})
                return done("ready_for_review", SUBMIT_REASON, step)
            if note is None:
                d.click(x, y, CLICKS[a.action])
                if NEXT_RE.search(label):
                    entered.clear()
        elif a.action == "type":
            if not in_profile(a.text, profile):
                note = "blocked: not in the candidate profile; leave that field empty and move on"
            elif a.text.casefold() in entered:
                note = "blocked: already entered; fill a different empty field, scroll down, or click Next"
            else:
                # The 4B model picks values well but its own field clicks drift; it grounds a single named target
                # accurately (Phase 2: 3-4 px), so always ask WHERE this value goes, then click + type.
                c = vlm.next_action(png, f"Click the empty form field where the value '{a.text}' belongs. "
                                         "If that field is not visible, scroll down.", profile, W, H, [])["action"]
                if c is not None and c.action == "scroll":
                    d.scroll(c.amount if c.direction == "down" else -c.amount)
                    note = "field not visible; scrolled"
                elif c is None or c.action not in POINTER_ACTIONS:
                    note = "blocked: could not locate the field for this value"
                else:
                    x, y = d.to_px(c.x, c.y)
                    px = [x, y]
                    note, _ = pointer_veto(png, x, y)
                    if note == SUBMIT_NOTE:  # never type into / click a submit control
                        note = "blocked: that is the submit button, not a field"
                    elif note is None:
                        d.click(x, y)
                        time.sleep(0.3)
                        d.key("ctrl+a")  # replace whatever the field held instead of appending
                        d.type_text(a.text)
                        entered.add(a.text.casefold())
        elif a.action == "press_key":
            if a.key == "ctrl+l":
                note = "blocked: address bar is off-limits"
            elif a.key == "Enter" and SUBMIT_RE.search(screen_text):
                note = "blocked: Enter may submit the form; click the control instead"
            else:
                d.key(KEYMAP[a.key])
        elif a.action == "scroll":
            d.scroll(a.amount if a.direction == "down" else -a.amount)
        elif a.action == "wait":
            time.sleep(a.seconds)
        elif a.action == "request_human_input":
            return done("waiting_for_human", a.reason, step)
        elif a.action == "finish":
            return done(a.status, "model finished", step)

        history.append({**act, "note": note} if note else act)
        log(f"{step:2d} {act} {px or ''} {note or ''} ({r['latency_s']:.1f}s)")
        time.sleep(0.7)

        if note is None and (a.action in POINTER_ACTIONS or a.action == "scroll"):
            stale = 0 if changed(png, d.screenshot()) else stale + 1
            if stale:  # tell the model, e.g. it is re-clicking an option that is already selected
                history[-1] = {**history[-1], "note": "no visible change; that control may already be set, move on"}
            if stale >= 2:  # model keeps acting on something that isn't there: look further down
                d.scroll(5)
                history.append({"action": "scroll", "direction": "down", "note": "controller: screen unchanged, scrolled"})
                stale = 0

        if history[-12:].count(history[-1]) >= 3:  # also catches cycles of up to 5 different actions
            return done("waiting_for_human", f"agent stuck repeating {act} ({history[-1].get('note', 'no effect')})", step)

    return done("failed", "step limit reached", max_steps)
