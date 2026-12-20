"""Task API for the local Python workflow. Runs inside the desktop container next to the controller.

POST /prepare-application -> 202 {task_id}; poll GET /tasks/{id}. One task per isolated display.
Only unstarted tasks may restart automatically.
"""
from html import escape
import json
import os
import queue
import threading
import uuid
from pathlib import Path
from zoneinfo import ZoneInfo
from datetime import datetime, timezone

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, HttpUrl

from agent.controller import run
from agent.prompts import APPLICATION_GOAL
from agent.resume import RESUME
from computer.desktop import select_display

CONFIG = "/app/config"
TERMINAL = {"failed", "cancelled", "submitted", "unknown"}

app = FastAPI(title="Internship application agent")
tasks: dict[str, dict] = {}
cancels: dict[str, threading.Event] = {}
jobs: queue.Queue[str] = queue.Queue()
desktop = threading.Condition()
WORKERS = int(os.getenv("BROWSER_WORKERS", "1"))
QUEUE_DIR = Path(os.environ["QUEUE_DIR"]) if os.getenv("QUEUE_DIR") else None


def viewer(index):
    return f"http://127.0.0.1:{6080 + index}/vnc.html"


def persist(task):
    """Atomic snapshots keep the waiting backlog through a desktop restart."""
    if QUEUE_DIR is None:
        return
    path = QUEUE_DIR / (task["task_id"] + ".json")
    record = {k: task[k] for k in ("task_id", "job", "status", "steps", "created_at", "updated_at")}
    if task.get("worker") is not None and record["status"] == "queued":
        record["status"] = "running"  # a resumed page cannot survive a restart
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(record))
    tmp.replace(path)


def restore():
    if QUEUE_DIR is None:
        return
    records = [json.loads(path.read_text()) for path in QUEUE_DIR.glob("*.json")]
    for record in sorted(records, key=lambda t: t["created_at"]):
        key = record["task_id"]
        record.update(log=[], reason=None, worker=None, viewer=None)
        if record["status"] == "queued":
            jobs.put(key)
        elif record["status"] not in TERMINAL:
            record.update(status="unknown", reason="Browser session lost during restart. Inspect manually.")
        tasks[key] = record
        cancels[key] = threading.Event()


class Job(BaseModel):
    job_url: HttpUrl          # trust boundary: only http(s) URLs reach the browser
    title: str | None = None
    company: str | None = None
    job_id: str | None = None
    location: str | None = None


class Submission(BaseModel):
    company: str | None = None
    title: str | None = None
    location: str | None = None
    resume_file: str | None = None
    projects: str | None = None
    portal: str | None = None


OUTBOX = Path("/submissions")


def profile_configured():
    try:
        with open(os.path.join(CONFIG, "candidate_profile.json")) as file:
            profile = json.load(file)
        with open(os.path.join(CONFIG, "candidate_profile.example.json")) as file:
            example = json.load(file)
        return isinstance(profile, dict) and bool(profile) and profile != example
    except (OSError, ValueError):
        return False


def load_profile() -> dict:
    with open(os.path.join(CONFIG, "candidate_profile.json")) as file:
        return json.load(file)


def resume_path():
    path = Path("/files") / RESUME
    return str(path) if path.is_file() else None


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def process_task(task_id, index=0):
    """Hold this worker’s browser through human input, resume and final review."""
    select_display(index)
    t = tasks[task_id]
    resume = False
    while True:
        with desktop:
            if t["status"] == "cancelled":
                return
            t.update(status="running", updated_at=now(), worker=index + 1, viewer=viewer(index))
            persist(t)
        try:
            profile, resume_file = load_profile(), resume_path()
            if not resume_file:
                raise RuntimeError(f"Missing selected PDF: {RESUME}")
            res = run(APPLICATION_GOAL, profile, resume_path=resume_file,
                      start_url=None if resume else t["job"]["job_url"],
                      cancel=cancels[task_id], log=lambda m: t["log"].append(m))
        except Exception as exc:
            res = dict(status="failed", reason=f"{type(exc).__name__}: {exc}", steps=0)
        with desktop:
            state = "cancelled" if cancels[task_id].is_set() else res["status"]
            t.update(status=state, reason=res["reason"], steps=t["steps"] + res["steps"], updated_at=now())
            persist(t)
            desktop.wait_for(lambda: t["status"] not in ("waiting_for_human", "ready_for_review"))
            if t["status"] != "queued":
                return
            resume = True


def worker(index):
    while True:
        key = jobs.get()
        try:
            with desktop:
                while tasks[key]["status"] == "queued" and (not profile_configured() or not resume_path()):
                    desktop.wait(timeout=10)
            process_task(key, index)
        except OSError:
            with desktop:
                tasks[key].update(status="unknown", reason="Could not save queue state. Check /queue.")
        finally:
            jobs.task_done()


restore()
for index in range(WORKERS):
    threading.Thread(target=worker, args=(index,), daemon=True, name=f"browser-{index+1}").start()


@app.get("/health")
def health():
    busy = [k for k, t in tasks.copy().items() if t["status"] not in TERMINAL]
    return {"ok": True, "profile_configured": profile_configured(),
            "busy": busy, "resume": resume_path(), "viewer": viewer(0),
            "viewers": [viewer(i) for i in range(WORKERS)]}


@app.post("/prepare-application", status_code=202)
def prepare(job: Job):
    if not profile_configured() or not resume_path():
        raise HTTPException(409, f"Configure candidate_profile.json and {RESUME} first.")
    task_id = uuid.uuid4().hex[:12]
    task = {"task_id": task_id, "status": "queued", "reason": None, "steps": 0,
                      "job": {**job.model_dump(), "job_url": str(job.job_url)},
                      "created_at": datetime.now(timezone.utc).isoformat(), "updated_at": now(), "log": [],
                      "worker": None, "viewer": None}
    persist(task)
    with desktop:
        tasks[task_id] = task
        cancels[task_id] = threading.Event()
        jobs.put(task_id)
    return {"task_id": task_id, "status": "queued"}


def get(task_id):
    if task_id not in tasks:
        raise HTTPException(404, "unknown task")
    return tasks[task_id]


@app.get("/tasks")
def task_states():
    """Bulk status without form contents, profile data or action logs."""
    return {key: t["status"] for key, t in tasks.copy().items()}


@app.get("/workers", response_class=HTMLResponse)
def workers():
    with desktop:
        active = {t["worker"]: t.copy() for t in tasks.copy().values()
                  if t.get("worker") and t["status"] not in TERMINAL}
        waiting = sum(t["status"] == "queued" and not t.get("worker") for t in tasks.copy().values())
    rows = []
    for index in range(WORKERS):
        t = active.get(index + 1, {})
        job = t.get("job", {})
        label = " — ".join(filter(None, [job.get("company"), job.get("title")]))
        key = t.get("task_id", "")
        controls = ""
        if key:
            options = ["cancel"]
            if t["status"] == "waiting_for_human":
                options.insert(0, "resume")
            if t["status"] == "ready_for_review":
                options.insert(0, "mark-submitted")
            for action in options:
                text = {"resume": "Resume", "cancel": "Cancel",
                        "mark-submitted": "I submitted this application"}[action]
                controls += f'<button data-path="/tasks/{key}/{action}">{text}</button>'
        rows.append(f'<tr><td><a target="_blank" rel="noopener" href="{viewer(index)}">Browser {index+1}</a></td>'
                    f'<td>{escape(label)}</td><td>{t.get("status", "idle")}</td><td>{key}</td><td>{controls}</td></tr>')
    return HTMLResponse("""<!doctype html><title>Application workers</title>
    <style>body{font:16px system-ui;margin:4%;color:#182c42}table{border-collapse:collapse;width:100%}
    th,td{padding:14px;text-align:left;border-bottom:1px solid #ddd}th{background:#eef3f8}
    button{cursor:pointer;padding:8px;margin:3px}a{color:#065aab}</style>
    <h1>Application workers</h1><p>Review and submit in the browser before recording a submission.</p>
    <p>Waiting in queue: """ + str(waiting) + """</p>
    <table><tr><th>Viewer</th><th>Job</th><th>Status</th><th>Task ID</th><th>Actions</th></tr>
    """ + "".join(rows) + """</table><script>
    const timer = setTimeout(() => location.reload(), 10000);
    document.querySelectorAll('button').forEach(b => b.onclick = async () => {
      if (!confirm(b.textContent + ' for ' + b.closest('tr').cells[1].textContent + '?')) return;
      clearTimeout(timer);
      b.disabled = true;
      const response = await fetch(b.dataset.path, {method:'POST'});
      if (!response.ok) alert(await response.text());
      location.reload();
    });
    </script>""", headers={"X-Frame-Options": "DENY", "Cache-Control": "no-store"})


@app.get("/tasks/{task_id}")
def status(task_id: str):
    return get(task_id)


@app.post("/tasks/{task_id}/resume")
def resume(task_id: str):
    """After a human handled the CAPTCHA/login/question in the viewer, continue from the current page."""
    with desktop:
        t = get(task_id)
        if t["status"] != "waiting_for_human":
            raise HTTPException(409, f"task is {t['status']}, not waiting_for_human")
        t.update(status="queued", updated_at=now())
        persist(t)
        desktop.notify_all()
        return {"task_id": task_id, "status": "queued"}


@app.post("/tasks/{task_id}/cancel")
def cancel(task_id: str):
    with desktop:
        t = get(task_id)
        if t["status"] in TERMINAL:
            raise HTTPException(409, f"task is already {t['status']}")
        cancels[task_id].set()
        if t["status"] != "running":  # running tasks stop at their next step
            t.update(status="cancelled", reason="cancelled by user", updated_at=now())
        persist(t)
        desktop.notify_all()
        return {"task_id": task_id, "status": t["status"]}


@app.post("/tasks/{task_id}/mark-submitted")
def mark_submitted(task_id: str, request: Request, details: Submission | None = None):
    """Call only after the human submits. Queue just the confirmed application fields."""
    if request.headers.get("sec-fetch-site") in ("cross-site", "same-site"):
        raise HTTPException(403, "Use the local task API to confirm submission.")
    with desktop:
        t = get(task_id)
        if t["status"] != "ready_for_review":
            raise HTTPException(409, f"task is {t['status']}, not ready_for_review")
        job = {**t["job"], **(details.model_dump(exclude_none=True) if details else {})}
        if not all((job.get(k) or "").strip() for k in ("company", "title")):
            raise HTTPException(422, "Provide the company and title in the confirmation body.")
        if not job.get("resume_file"):
            job["resume_file"] = RESUME.name
        job["date_applied"] = datetime.now(ZoneInfo("America/Los_Angeles")).date().isoformat()
        pending = OUTBOX / f"{task_id}.json"
        tmp = pending.with_suffix(".tmp")
        tmp.write_text(json.dumps({"status": "submitted", "job": job}))
        tmp.replace(pending)
        t.update(status="submitted", updated_at=now())
        persist(t)
        desktop.notify_all()
        return {"task_id": task_id, "status": "submitted", "tracker": "queued"}
