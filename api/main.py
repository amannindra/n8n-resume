"""Task API that n8n calls. Runs inside the desktop container next to the controller.

POST /prepare-application -> 202 {task_id}; poll GET /tasks/{id}. One application at a time (single desktop).
Tasks live in memory only.
"""
import glob
import json
import os
import queue
import threading
import uuid
from pathlib import Path
from zoneinfo import ZoneInfo
from datetime import datetime, timezone

from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel, HttpUrl

from agent.controller import run
from agent.prompts import APPLICATION_GOAL

CONFIG = "/app/config"
TERMINAL = {"ready_for_review", "failed", "cancelled", "submitted"}

app = FastAPI(title="Internship application agent")
tasks: dict[str, dict] = {}
cancels: dict[str, threading.Event] = {}
jobs: "queue.Queue[tuple[str, bool]]" = queue.Queue()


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
submission_lock = threading.Lock()


def load_profile() -> dict:
    for name in ("candidate_profile.json", "candidate_profile.example.json"):
        path = os.path.join(CONFIG, name)
        if os.path.exists(path):
            return json.load(open(path))
    raise RuntimeError(f"no candidate profile in {CONFIG}")


def resume_path():
    # shortcut: uses the first PDF in /files/resumes; resume selection is out of scope for the prototype
    pdfs = sorted(glob.glob("/files/resumes/*.pdf"))
    return pdfs[0] if pdfs else None


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def worker():
    while True:
        task_id, resume = jobs.get()
        t = tasks[task_id]
        if t["status"] == "cancelled":
            continue
        t.update(status="running", updated_at=now())
        try:
            res = run(APPLICATION_GOAL, load_profile(), resume_path=resume_path(),
                      start_url=None if resume else t["job"]["job_url"],
                      cancel=cancels[task_id], log=lambda m: t["log"].append(m))
            t.update(status=res["status"], reason=res["reason"], steps=t["steps"] + res["steps"])
        except Exception as e:  # keep the worker alive; surface the error on the task
            t.update(status="failed", reason=f"{type(e).__name__}: {e}")
        t["updated_at"] = now()


threading.Thread(target=worker, daemon=True).start()


@app.get("/health")
def health():
    busy = [k for k, t in tasks.items() if t["status"] in ("queued", "running")]
    return {"ok": True, "busy": busy, "resume": resume_path(), "viewer": "http://127.0.0.1:6080/vnc.html"}


@app.post("/prepare-application", status_code=202)
def prepare(job: Job):
    task_id = uuid.uuid4().hex[:12]
    tasks[task_id] = {"task_id": task_id, "status": "queued", "reason": None, "steps": 0,
                      "job": {**job.model_dump(), "job_url": str(job.job_url)},
                      "created_at": now(), "updated_at": now(), "log": []}
    cancels[task_id] = threading.Event()
    jobs.put((task_id, False))
    return {"task_id": task_id, "status": "queued"}


def get(task_id):
    if task_id not in tasks:
        raise HTTPException(404, "unknown task")
    return tasks[task_id]


@app.get("/tasks/{task_id}")
def status(task_id: str):
    return get(task_id)


@app.post("/tasks/{task_id}/resume")
def resume(task_id: str):
    """After a human handled the CAPTCHA/login/question in the viewer, continue from the current page."""
    t = get(task_id)
    if t["status"] != "waiting_for_human":
        raise HTTPException(409, f"task is {t['status']}, not waiting_for_human")
    t.update(status="queued", updated_at=now())
    jobs.put((task_id, True))
    return {"task_id": task_id, "status": "queued"}


@app.post("/tasks/{task_id}/cancel")
def cancel(task_id: str):
    t = get(task_id)
    if t["status"] in TERMINAL:
        raise HTTPException(409, f"task is already {t['status']}")
    cancels[task_id].set()
    if t["status"] != "running":  # running tasks stop at their next step
        t.update(status="cancelled", reason="cancelled by user", updated_at=now())
    return {"task_id": task_id, "status": t["status"]}


@app.post("/tasks/{task_id}/mark-submitted")
def mark_submitted(task_id: str, request: Request, details: Submission | None = None):
    """Call only after the human submits. Queue just the confirmed application fields."""
    if request.headers.get("sec-fetch-site") in ("cross-site", "same-site"):
        raise HTTPException(403, "Use the local task API to confirm submission.")
    with submission_lock:
        t = get(task_id)
        if t["status"] != "ready_for_review":
            raise HTTPException(409, f"task is {t['status']}, not ready_for_review")
        job = {**t["job"], **(details.model_dump(exclude_none=True) if details else {})}
        if not all((job.get(k) or "").strip() for k in ("company", "title")):
            raise HTTPException(422, "Provide the company and title in the confirmation body.")
        job["date_applied"] = datetime.now(ZoneInfo("America/Los_Angeles")).date().isoformat()
        pending = OUTBOX / f"{task_id}.json"
        tmp = pending.with_suffix(".tmp")
        tmp.write_text(json.dumps({"status": "submitted", "job": job}))
        tmp.replace(pending)
        t.update(status="submitted", updated_at=now())
        return {"task_id": task_id, "status": "submitted", "tracker": "queued"}
