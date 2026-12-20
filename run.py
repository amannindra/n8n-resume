"""Local internship workflow. The desktop API owns all browser actions."""
import argparse
import logging
import json
import os
import re
import sqlite3
import sys
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

import requests
from dotenv import load_dotenv
from pypdf import PdfReader

from agent.resume import RESUME
from jobright import URL, fetch_jobs, normalize_jobs

ROOT = Path(__file__).resolve().parent
log = logging.getLogger("workflow")
ACTIVE = ("queued", "running", "waiting_for_human", "ready_for_review")
STATES = (*ACTIVE, "failed", "cancelled", "submitted", "unknown")


def load_config(argv=None):
    load_dotenv(ROOT / ".env")
    parser = argparse.ArgumentParser(description=__doc__)
    for flag, env, default in (("count", "JOB_COUNT", "50"), ("position", "JOB_POSITION", "0")):
        parser.add_argument("--" + flag, type=int, default=os.getenv(env, default))
    parser.add_argument("--source", choices=["jobright", "swelist"], default="jobright")
    parser.add_argument("--digests", type=int, default=1, help="Recent SWE List emails to read")
    limit = parser.add_mutually_exclusive_group()
    limit.add_argument("--limit", type=int, default=os.getenv("JOB_LIMIT", "1"))
    limit.add_argument("--all", action="store_true", help="Select all eligible jobs in this batch")
    parser.add_argument("--category", default=os.getenv("JOB_CATEGORY", "intern:us:ml_ai"))
    parser.add_argument("--resume-dir", type=Path, default=os.getenv("RESUME_DIR", str(RESUME.parent)))
    parser.add_argument("--backend-url", default=os.getenv("BACKEND_URL", "http://localhost:8000"))
    parser.add_argument("--jobright-api-url", default=os.getenv("JOBRIGHT_API_URL", URL))
    parser.add_argument("--db", type=Path, default=os.getenv("JOB_DB", "./.local/jobs.sqlite3"))
    parser.add_argument("--retry-failed", action="store_true", help="Include confirmed failures in this batch")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="Preview without backend calls or DB writes")
    mode.add_argument("--status", action="store_true", help="Refresh saved task states without queueing")
    args = parser.parse_args(argv)
    if args.digests < 1 or args.count < 1 or args.limit < 1 or args.position < 0 or not args.category.strip():
        parser.error("Specify a category, positive count and limit, and nonnegative position.")
    args.backend_url = args.backend_url.rstrip("/")
    return args


def load_resumes(resume_dir):
    path = Path(resume_dir) / RESUME.name
    try:
        with path.open("rb") as stream:
            pdf = PdfReader(stream)
            text = "\n".join(page.extract_text() or "" for page in pdf.pages)
            if not text.strip():
                log.warning("Selected PDF contains no extractable text.")
            return [dict(filename=path.name, path=str(path), text=text,
                         num_pages=len(pdf.pages), metadata=dict(pdf.metadata or {}))]
    except Exception as exc:
        raise ValueError(f"Cannot read {RESUME.name} in the resume directory ({type(exc).__name__}).") from None


def open_history(path, dry_run):
    if dry_run and path.is_file():
        return sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    if not dry_run:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    db = sqlite3.connect(":memory:" if dry_run else path)
    db.execute("""CREATE TABLE IF NOT EXISTS jobs (
        job_id TEXT PRIMARY KEY, company TEXT, title TEXT, job_url TEXT, posted_at TEXT,
        processed_at TEXT, task_id TEXT, status TEXT, error TEXT)""")
    return db


def reserve(db, job, retry):
    # Commit before POST. A crash or lost response must never trigger a duplicate POST.
    with db:
        cursor = db.execute("""INSERT INTO jobs VALUES (?, ?, ?, ?, ?, ?, NULL, 'unknown', 'Dispatch unconfirmed')
            ON CONFLICT(job_id) DO UPDATE SET processed_at=excluded.processed_at,
            status='unknown', task_id=NULL, error=excluded.error, company=excluded.company,
            title=excluded.title, job_url=excluded.job_url, posted_at=excluded.posted_at
            WHERE jobs.status='failed' AND ?""",
            (job["jobId"], job["company"], job["title"], job["jobUrl"], job["postedAt"],
             datetime.now(timezone.utc).isoformat(), retry))
        return cursor.rowcount == 1


def refresh(db, backend):
    active = [r for r in db.execute("SELECT job_id,task_id,status FROM jobs") if r[2] in ACTIVE]
    bulk = None
    if len(active) > 1:
        try:
            response = requests.get(f"{backend}/tasks", timeout=10)
            response.raise_for_status()
            bulk = response.json()
            if not isinstance(bulk, dict):
                raise ValueError
        except (requests.RequestException, ValueError):
            log.warning("Bulk status unavailable. Keeping previous states.")
            return
    updates = []
    for job_id, task, previous in active:
        try:
            if bulk is None:
                response = requests.get(f"{backend}/tasks/{task}", timeout=10)
                if response.status_code != 404:
                    response.raise_for_status()
                    status = response.json()["status"]
                else:
                    status = None
            else:
                status = bulk.get(task)
            if status is None:
                status, error = "unknown", "Backend no longer has this task"
            else:
                if status not in STATES:
                    raise ValueError
                # Raw task logs/reasons can contain personal form data.
                error = "Preparation failed. Inspect task locally." if status == "failed" else None
        except (requests.RequestException, ValueError, KeyError, TypeError):
            log.warning("Could not refresh task %s. Keeping previous state.", task)
            continue
        if status != previous:
            updates.append((status, error, job_id, task, previous))
    with db:
        db.executemany("UPDATE jobs SET status=?, error=? WHERE job_id=? AND task_id=? AND status=?", updates)


def prepare_application(job, backend):
    payload = dict(job_url=job["jobUrl"], title=job["title"], company=job["company"],
                   job_id=job["jobId"], location=job["location"])
    response = requests.post(backend + "/prepare-application", json=payload,
                             timeout=30, allow_redirects=False)
    if response.status_code != 202:
        state = "failed" if 400 <= response.status_code < 500 and response.status_code != 408 else "unknown"
        return None, state, f"Backend HTTP {response.status_code}"
    result = response.json()
    task, state = result["task_id"], result["status"]
    if not isinstance(task, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", task) or state != "queued":
        raise ValueError("Unexpected queue response")
    return task, state, None


def dispatch(db, job, backend):
    try:
        task, state, error = prepare_application(job, backend)
    except (requests.exceptions.ConnectTimeout, requests.exceptions.InvalidURL) as exc:
        task, state, error = None, "failed", type(exc).__name__
    except (requests.RequestException, ValueError, KeyError, TypeError) as exc:
        task, state, error = None, "unknown", f"Unconfirmed POST ({type(exc).__name__})"
    with db:
        db.execute("UPDATE jobs SET task_id=?,status=?,error=? WHERE job_id=?",
                   (task, state, error, job["jobId"]))
    if error:
        log.warning("%s. Status: %s.", error, state)
    else:
        log.info("Application preparation queued. Task ID: %s", task)
    return state


def swelist_jobs(limit):
    from gmail import swelist
    from gmail.tracker import url_key

    try:
        info = json.loads((ROOT / ".google/token.json").read_text())["credentials"]
        with swelist.AuthorizedSession(swelist.Credentials.from_authorized_user_info(info)) as client:
            for day, entries in swelist.digests(client, limit=limit):
                log.info("SWE List %s: %d listings.", day, len(entries))
                for entry in entries:
                    link = url_key(entry["job_url"])
                    # Email is untrusted. Only allow the posting paths in SWE List digests.
                    match = re.fullmatch(r"https://simplify[.]jobs/p/([A-Za-z0-9_-]+)", link)
                    if not match:
                        log.warning("Skipping unsupported email link.")
                        continue
                    yield dict(jobId="swelist-" + match[1], jobUrl=link, title=entry["title"],
                               company=entry["company"], location=None, postedAt=None)
    except (FileNotFoundError, swelist.GoogleAuthError, KeyError):
        raise ValueError("Connect Gmail at http://localhost:8001/auth/google first.") from None


def process(args, db):
    if not args.dry_run:
        refresh(db, args.backend_url)
    if args.status:
        for row in db.execute("SELECT job_id,task_id,status,error FROM jobs ORDER BY processed_at"):
            print(*[v or "-" for v in row])
        return 0
    resumes = load_resumes(args.resume_dir)
    log.info("Loaded the selected resume. Fetching jobs from %s.", args.source)
    if args.source == "swelist":
        jobs = list(swelist_jobs(args.digests))
        fetched = len(jobs)
    else:
        raw = fetch_jobs(args.category, args.count, args.position, args.jobright_api_url)
        jobs = normalize_jobs(raw)
        fetched = len(raw)
    log.info("Retrieved %d jobs. Normalized %d.", fetched, len(jobs))
    known = dict(db.execute("SELECT job_id,status FROM jobs"))
    selected = []
    duplicates = 0
    for job in jobs:
        key = job["jobId"]
        if key in known and not (args.retry_failed and known[key] == "failed"):
            duplicates += 1
            continue
        known[key] = "selected"
        selected.append(job)
        if not args.all and len(selected) == args.limit:
            break

    if selected and not args.dry_run:
        health = requests.get(args.backend_url + "/health", timeout=10)
        health.raise_for_status()
        info = health.json()
        if not isinstance(info, dict) or "profile_configured" not in info:
            raise ValueError("Unexpected backend health response. Check BACKEND_URL and restart the desktop API.")
        if not info["profile_configured"]:
            raise ValueError("Configure config/candidate_profile.json before preparing real jobs.")
        if Path(info.get("resume") or "").name != RESUME.name:
            raise ValueError("Selected resume missing from the desktop. Check RESUME_DIR and recreate the desktop.")
    counts = dict(queued=0, failed=0, unknown=0)
    for index, job in enumerate(selected, 1):
        label = f"{job['company'] or '?'} - {job['title'] or '?'}"
        log.info("[%d/%d] %s%s (%s)", index, len(selected), "Preview: " if args.dry_run else "",
                 "".join(c for c in label if c.isprintable())[:180], job["jobUrl"])
        if args.dry_run:
            continue
        if not reserve(db, job, args.retry_failed):
            duplicates += 1
            continue
        counts[dispatch(db, job, args.backend_url)] += 1
    print(f"Execution summary\nResumes loaded: {len(resumes)}\nJobs fetched: {fetched}"
          f"\nJobs selected: {len(selected)}\nJobs queued: {counts['queued']}\nJobs failed: {counts['failed']}"
          f"\nUnconfirmed: {counts['unknown']}\nDuplicates skipped: {duplicates}")
    if counts["queued"]:
        print(f"Review browsers: {args.backend_url}/workers")
    return int(bool(counts["failed"] or counts["unknown"]))


def main(argv=None):
    logging.basicConfig(level=logging.INFO, format="[%(levelname)s] %(message)s")
    logging.getLogger("pypdf").setLevel(logging.ERROR)
    args = load_config(argv)
    try:
        with closing(open_history(args.db, args.dry_run)) as db:
            return process(args, db)
    except requests.RequestException as exc:
        log.error("HTTP request failed (%s). Check connectivity and service configuration.", type(exc).__name__)
        return 1
    except (ValueError, OSError, sqlite3.Error) as exc:
        log.error("%s", exc if type(exc) is ValueError else type(exc).__name__)
        return 1


if __name__ == "__main__":
    sys.exit(main())
