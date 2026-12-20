# n8n-resume

## Run Qwen3-VL with Ollama

The agent and benchmark default to `qwen3-vl:4b-instruct`. Start Ollama with
`ollama serve` if needed. In a second terminal, download the model and test
one synthetic screenshot without controlling the desktop.

```sh
ollama pull qwen3-vl:4b-instruct
python3 -m venv .venv
.venv/bin/python -m pip install 'pydantic>=2,<3' requests pillow
PYTHONPATH=. .venv/bin/python tests/ollama_check.py
```

The host client defaults to `http://127.0.0.1:11434`. Compose uses
`http://host.docker.internal:11434`. Set `OLLAMA_URL` to override the base URL.
Use a trusted endpoint because it receives screenshots and candidate data.

On native Linux, a loopback-only Ollama server is unreachable from the
desktop container. If you trust the containers on your Docker bridge, you
can forward the bridge port to local Ollama while running the agent.
On systems with systemd, run this in a separate terminal and stop it with
Ctrl+C when finished.

```sh
bridge_ip=$(ip -4 -o addr show docker0 | awk '{print $4}' | cut -d/ -f1)
test -n "$bridge_ip" && systemd-socket-activate -l "$bridge_ip:11434" \
  /usr/lib/systemd/systemd-socket-proxyd 127.0.0.1:11434
```

Start the desktop and verify inference from inside the container.

```sh
docker compose up -d --build
docker compose exec desktop python3 /app/tests/ollama_check.py
```

## Connect one Gmail account

The separate Gmail service only publishes on the local host. Open it in your
regular browser. The desktop agent and n8n do not receive your mailbox or
Google credentials. This service is for a trusted, single-user machine.

1. In [Google Cloud](https://console.cloud.google.com/apis/library/gmail.googleapis.com),
   choose a project and enable Gmail API.
2. Configure Google Auth Platform branding and audience. For a personal Gmail
   account, choose External and add your address under Audience → Test users.
   Add `https://www.googleapis.com/auth/gmail.readonly` under Data Access.
3. Create a [Web application OAuth client](https://console.cloud.google.com/auth/clients)
   with authorized redirect URI `http://localhost:8001/auth/google/callback`.
4. Run `mkdir -p -m 700 .google` from the project root before starting Compose.
   Save the downloaded client JSON as `.google/client.json` and run
   `chmod 600 .google/client.json`. Compose defaults to UID and GID 1000.
   Set LOCAL_UID and LOCAL_GID if your host IDs differ.
5. Run `docker compose up -d --build gmail`. Open
   [Connect Gmail](http://localhost:8001/auth/google) and sign in.
   Use localhost consistently. The browser session expires after 30 days.

The inbox preview fetches five messages' sender, subject and date on demand.
Google's read-only scope permits reading the full mailbox. The service saves
tokens in an unencrypted, owner-only local file under `.google/`. Keep the
directory private. Disconnect Gmail on the sign-in page to delete the local
token and request revocation. If the session is lost, revoke access in
[Google Account connections](https://myaccount.google.com/connections).
External apps in Testing may need fresh consent after seven days.

For offline tests, install `gmail/requirements.txt` and `httpx` in the project
virtual environment and run
`.venv/bin/python -m unittest discover -s tests -p test_gmail.py`.

## Record confirmed applications in Google Sheets

Enable the [Google Sheets API](https://console.cloud.google.com/apis/library/sheets.googleapis.com)
in the Gmail project. Add `https://www.googleapis.com/auth/spreadsheets` under
Google Auth Platform → Data Access. The scope grants access to all spreadsheets.
Gmail remains read-only. Reuse the same OAuth client and redirect URI.

Run `mkdir -p -m 700 submissions` before `docker compose up -d --build` on a new
checkout. Both containers need write access to this private directory.
Open [Google sign-in](http://localhost:8001/auth/google), choose **Connect Gmail
and Google Sheets** and grant both permissions. Connect the existing tracker
using its URL or ID. The app verifies Applications!A1:K1 before saving the ID.
The optional .google/tracker_id file prefills the ID on this machine.

- After a successful submission, call `POST /tasks/{task_id}/mark-submitted`
  on port 8000. Send company and title if absent from the job. Optional fields
  include location, resume_file, projects and portal. The application date uses
  the confirmation time in America/Los_Angeles. Only call this after submitting.
- For jobs submitted outside the agent, use **Record submission** on the
  Google sign-in page with the actual application date.
- Confirmed agent records wait in submissions/ until the Google service can
  sync them. Every 30 seconds it checks the queue and writes to the currently
  connected tracker. Keep the same account and tracker connected while pending.
  Check the pending count on the page or use `docker compose logs gmail`.
- The service skips existing posting URLs after removing UTM parameters,
  appends new applications with status Under review and verifies the row.
  Different URLs for one opening may still result in duplicate records.
  No email digest or ready-for-review task triggers a write.

## Export SWE List internships

After Gmail sign-in, run the script on the host from the project root.

```sh
.venv/bin/python -m pip install -r gmail/requirements.txt
.venv/bin/python gmail/swelist.py
# Or select a specific UTC delivery date
.venv/bin/python gmail/swelist.py --date 2026-12-19
```

The script searches Gmail for the latest "New Internships Posted Today" email
from noreply@swelist.com. It reads the HTML internship rows and checks the count
against the subject before exporting. Repeated titles are kept in email order.
It never follows links, marks mail read, or writes to Google Sheets.

Each run replaces that date's CSV and JSON in `exports/swelist/` (override with
`--output-dir`). The JSON array contains `company`, `title`, and `job_url` for
each listing. Run it again for each new digest.
