"""Export one daily SWE List internship digest using the app's Gmail OAuth grant."""
import argparse
import base64
import csv
import json
import re
from datetime import date, datetime, timezone
from email import policy
from email.parser import BytesParser
from email.utils import parseaddr
from pathlib import Path
from urllib.parse import urlsplit

import requests
from bs4 import BeautifulSoup
from google.auth.exceptions import GoogleAuthError
from google.auth.transport.requests import AuthorizedSession
from google.oauth2.credentials import Credentials

ROOT = Path(__file__).resolve().parents[1]
API = "https://gmail.googleapis.com/gmail/v1/users/me/messages"
SENDER = "noreply@swelist.com"
QUERY = f'from:{SENDER} subject:"New Internships Posted Today"'


def parse_digest(raw):
    message = BytesParser(policy=policy.default).parsebytes(raw)
    if parseaddr(str(message.get("From", "")))[1].lower() != SENDER:
        raise ValueError("Unexpected digest sender.")
    count = re.search(r"([\d,]+) New Internships Posted Today", str(message["Subject"]), re.I)
    body = message.get_body(preferencelist=("html",))
    if not count or body is None:
        raise ValueError("Expected a numbered SWE List digest with an HTML body.")
    expected = int(count[1].replace(",", ""))
    jobs = []
    for row in BeautifulSoup(body.get_content(), "html.parser").select("p.internship"):
        label, link = row.select_one("strong, b"), row.select_one("a[href]")
        company = label.get_text(" ", strip=True).rstrip(":").strip() if label else ""
        title = link.get_text(" ", strip=True) if link else ""
        url = link["href"].strip() if link else ""
        target = urlsplit(url)
        if not company or not title or target.scheme not in ("https", "http") or not target.hostname:
            raise ValueError(f"Invalid internship row {len(jobs) + 1}. No export written.")
        jobs.append({"company": company, "title": title, "job_url": url})
    if len(jobs) != expected:
        raise ValueError(f"Subject lists {expected} jobs but parsed {len(jobs)}. No export written.")
    return jobs


def digests(client, day=None, limit=1):
    query = QUERY
    if day:
        start = int(datetime.combine(day, datetime.min.time(), tzinfo=timezone.utc).timestamp())
        query += f" after:{start - 1} before:{start + 86400}"
    params = {"q": query, "maxResults": min(limit, 500)}
    while limit:
        response = client.get(API, params=params, timeout=30)
        response.raise_for_status()
        page = response.json()
        for message in page.get("messages", []):
            yield read_digest(client, message["id"])
            limit -= 1
            if not limit:
                return
        if not page.get("nextPageToken"):
            return
        params.update(pageToken=page["nextPageToken"], maxResults=min(limit, 500))


def fetch(client, day=None):
    result = next(digests(client, day), None)
    if result is None:
        raise ValueError("No matching SWE List internship email found.")
    return result


def read_digest(client, message_id):
    response = client.get(f"{API}/{message_id}", params={"format": "raw"}, timeout=30)
    response.raise_for_status()
    data = response.json()
    received = datetime.fromtimestamp(int(data["internalDate"]) / 1000, timezone.utc).date()
    return received, parse_digest(base64.urlsafe_b64decode(data["raw"]))


def export(jobs, day, folder):
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = folder / day.isoformat()
    path.with_suffix(".json").write_text(json.dumps(jobs, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    with path.with_suffix(".csv").open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=["company", "title", "job_url"])
        writer.writeheader()
        for job in jobs:
            # Keep email text from becoming a formula when opened in a spreadsheet.
            writer.writerow({k: "'" + v if v.lstrip().startswith(("=", "+", "-", "@")) else v
                             for k, v in job.items()})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--date", type=date.fromisoformat, help="UTC delivery date YYYY-MM-DD (default: latest)")
    parser.add_argument("--output-dir", type=Path, default=ROOT / "exports/swelist")
    args = parser.parse_args()
    token = ROOT / ".google/token.json"
    if not token.is_file():
        parser.error("Sign in at http://localhost:8001/auth/google first.")
    try:
        info = json.loads(token.read_text())["credentials"]
        with AuthorizedSession(Credentials.from_authorized_user_info(info)) as client:
            day, jobs = fetch(client, args.date)
        export(jobs, day, args.output_dir)
    except GoogleAuthError:
        parser.error("Reconnect Gmail at http://localhost:8001/auth/google.")
    except (requests.RequestException, ValueError, OSError, KeyError) as exc:
        parser.error(str(exc))
    print(f"Exported {len(jobs)} jobs to {args.output_dir}/{day}.json and {day}.csv")


if __name__ == "__main__":
    main()
