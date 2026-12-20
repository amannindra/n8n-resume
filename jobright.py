"""Fetch one public Jobright batch and adapt it to application preparation."""
import logging
import re
import time
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

import requests

URL = "https://jobright.ai/swan/mini-sites/list"
log = logging.getLogger(__name__)


def retry_delay(header, attempt):
    delay = 2 ** attempt
    if header:
        try:
            seconds = int(header)
        except ValueError:
            try:
                seconds = (parsedate_to_datetime(header) - datetime.now(timezone.utc)).total_seconds()
            except (ValueError, OverflowError, TypeError):
                return delay
        if seconds > 60:
            raise ValueError("Jobright requested a long delay. Try again later.")
        delay = max(delay, seconds)
    return delay


def fetch_jobs(category, count=50, position=0, url=URL):
    """Retry only this read operation. Resume and profile data never enter the request."""
    for attempt in range(3):
        header = None
        try:
            response = requests.post(url, params={"count": count, "position": position},
                                     json={"category": category}, timeout=30)
            if response.status_code not in (408, 429, 500, 502, 503, 504) or attempt == 2:
                response.raise_for_status()
                break
            header = response.headers.get("Retry-After")
        except (requests.Timeout, requests.ConnectionError):
            if attempt == 2:
                raise
        delay = retry_delay(header, attempt)
        log.warning("Temporary Jobright failure. Retrying in %s seconds.", delay)
        time.sleep(delay)

    try:
        data = response.json()
    except ValueError:
        raise ValueError("Jobright returned invalid JSON.") from None
    if not isinstance(data, dict) or data.get("success") is not True:
        raise ValueError("Jobright did not report success.")
    result = data.get("result")
    if not isinstance(result, dict) or not isinstance(result.get("jobList"), list):
        raise ValueError("Expected a list at result.jobList.")
    return result["jobList"]


def convert_timestamp(value):
    try:
        if isinstance(value, str) and not value.lstrip("-").isdigit():
            stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
            if stamp.tzinfo is None:
                stamp = stamp.replace(tzinfo=timezone.utc)
        elif isinstance(value, (int, float, str)) and not isinstance(value, bool):
            stamp = datetime.fromtimestamp(float(value) / 1000, timezone.utc)
        else:
            return None
        return stamp.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    except (ValueError, OverflowError, OSError):
        return None


def normalize_job(job):
    identifier = job.get("jobId") if isinstance(job, dict) else None
    if type(identifier) not in (int, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", str(identifier).strip()):
        raise ValueError("missing or invalid jobId")
    job_id = str(identifier).strip()
    p = job.get("properties")
    if not isinstance(p, dict):
        p = {}
    normalized = {name: p.get(name) for name in
                  ("title", "company", "location", "salary", "workModel", "qualifications",
                   "hireTime", "graduateTime")}
    for field in ("title", "company", "location"):
        if not isinstance(normalized[field], str):
            normalized[field] = None
    return dict(normalized, jobId=job_id, jobUrl=f"https://jobright.ai/jobs/info/{job_id}",
                industry=p["industry"] if isinstance(p.get("industry"), list) else [],
                categories=job["tabCategory"] if isinstance(job.get("tabCategory"), list) else [],
                postedAt=convert_timestamp(job.get("postedAt")))


def normalize_jobs(jobs):
    result = []
    for index, job in enumerate(jobs, 1):
        try:
            result.append(normalize_job(job))
        except ValueError as exc:
            log.warning("Skipping job %d (%s).", index, exc)
    return result
