"""Append human-confirmed applications to the existing tracker."""
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

API = "https://sheets.googleapis.com/v4/spreadsheets"
APPLICATIONS = ["Date Applied", "Company", "Role", "Location", "Posting Link",
                "Resume File", "Projects Included", "Status"]


def url_key(value):
    parts = urlsplit(value.strip())
    query = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True)
             if not k.lower().startswith("utm_")]
    return urlunsplit((parts.scheme, parts.netloc.lower(), parts.path.rstrip("/"),
                       urlencode(query), parts.fragment))


def read_rows(client, base, cell_range):
    response = client.get(f"{base}/values/{cell_range}", timeout=30)
    response.raise_for_status()
    return response.json().get("values", [])


def check_header(rows, header, tab):
    if not rows or rows[0][:len(header)] != header:
        raise ValueError(f"Unexpected {tab} headers. Check the selected spreadsheet.")


HEADER = APPLICATIONS + ["Portal", "Notes", "Job ID"]


def record(client, sheet_id, event):
    if event.get("status") != "submitted":
        raise ValueError("Only confirmed submissions can be logged.")
    job = event["job"]
    link = job["job_url"]
    if urlsplit(link).scheme not in ("http", "https") or not urlsplit(link).hostname:
        raise ValueError("Invalid posting link.")
    base = f"{API}/{sheet_id}"
    existing = read_rows(client, base, "Applications!A:K")
    check_header(existing, HEADER, "Applications")
    key = url_key(link)
    for index, row in enumerate(existing[1:], 2):
        if len(row) > 4 and row[4] and url_key(row[4]) == key:
            return {"status": "already_recorded", "row": index}
    values = [job["date_applied"], job["company"], job["title"], job.get("location"),
              link, job.get("resume_file"), job.get("projects"), "Under review",
              job.get("portal"), "", job.get("job_id")]
    values = [str(value or "") for value in values]
    response = client.post(f"{base}/values/Applications!A:N:append",
                           params={"valueInputOption": "RAW", "insertDataOption": "INSERT_ROWS"},
                           json={"values": [values]}, timeout=30)
    response.raise_for_status()
    written = response.json()["updates"]["updatedRange"]
    actual = read_rows(client, base, written)
    if len(actual) != 1 or actual[0] + [""] * (len(values) - len(actual[0])) != values:
        raise ValueError("Could not verify the new application. Check the tracker.")
    return {"status": "recorded", "range": written}
