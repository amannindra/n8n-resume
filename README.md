# Internship application agent

## Run the internship workflow

Run from the repository root using Conda. The runner replaces
the manual n8n workflow. Docker still hosts the desktop, FastAPI and Chromium.
Jobright is the default source. SWE List uses the Gmail authorization described below.

```sh
conda env create -f environment.yml
conda activate n8n-resume
cp -n .env.example .env
mkdir -p -m 700 .local/queue submissions .google
python run.py --dry-run
```

Create the environment once. In subsequent terminals, run `conda activate n8n-resume`.
After dependencies change, run `conda env update -f environment.yml`.
For scripts without shell activation, use `conda run -n n8n-resume python run.py --dry-run`.
Docker services manage their own Python dependencies.

Dry runs read the chosen PDF and job history and contact the selected source.
They never call the desktop API or record processing. One successful request
fetches one batch, regardless of PDF count. Only the category, count and
position go to Jobright. The runner validates result.jobList, converts
millisecond timestamps to UTC, skips unusable IDs, and keeps the original order.

| Former workflow step | Python implementation |
| --- | --- |
| Manual trigger and settings | run.py main and load_config |
| Read files and extract PDFs | run.py load_resumes |
| Fetch and split listings | jobright.py fetch_jobs |
| Flatten properties and dates | jobright.py normalize_jobs and convert_timestamp |
| Limit and skip duplicates | run.py process and reserve |
| Dispatch and check status | run.py prepare_application and refresh |

Before live preparation, complete the Ollama setup below and create a private
`config/candidate_profile.json` using the keys in the example. Replace all
sample data. An absent, invalid, empty or unchanged example profile blocks
live dispatch by the runner. Preview the first role before starting a live run.
There is no eligibility filtering. Login and human checks can pause a task.

```sh
docker compose up -d --build desktop
curl -fsS http://localhost:8000/health
python run.py
python run.py --status
```

The default selects the first eligible ID in the current batch. These commands
are alternatives. Without --dry-run or --status they can queue real work.

```sh
python run.py --limit 5
python run.py --count 50 --limit 10
python run.py --category intern:us:swe --dry-run
python run.py --position 50 --all
python run.py --resume-dir ./resumes --dry-run
python run.py --retry-failed
```

Command-line options override environment variables and .env defaults.
See `.env.example` for the settings. Run `python run.py --help` for all flags.
The CLI and all workers use `resumes/Aman_Nindra_Nivida_email.pdf`, exactly
as spelled on disk. A missing file stops preparation. There is no ranking or
fallback. Change the relative path in `agent/resume.py` to select a different file. To change the Docker mount too, set RESUME_DIR in
.env, then run `docker compose up -d --force-recreate desktop` while idle.
A CLI directory override alone changes extraction only.

### Five parallel browsers

The desktop runs five independent X servers with separate Chromium profiles,
keyboard/mouse focus and noVNC viewers. These share a container and one
Ollama service. Set BROWSER_WORKERS from 1 to 5 in .env. Each browser holds
its page while waiting for you, and takes the next queued task when released.
When all five are paused, the queue waits. Open the
[worker dashboard](http://localhost:8000/workers) for viewer links on ports
6080–6084 and per-task actions. The dashboard refreshes every ten seconds.

To preview up to 500 distinct Simplify postings from ten recent SWE List emails,
then start with five jobs, use the following commands after connecting Gmail.

```sh
python run.py --source swelist --digests 10 --limit 500 --dry-run
python run.py --source swelist --limit 5
python run.py --status
```

To queue a larger batch, run `python run.py --source swelist --digests 10 --limit 500`.
This queues up to 500 new jobs across the chosen emails. It does not submit.
The CLI skips unsupported links and strips UTM parameters. It accepts only
HTTPS simplify.jobs/p/ posting URLs for the email source. A single digest is
the default. To test all displays while idle, use
`docker compose exec desktop python3 /app/tests/parallel_check.py`.
This opens local mock forms and sends synthetic screenshots to the model.

### Task lifecycle

The runner sends job_url, job_id, title, company and location to
`POST /prepare-application` and records the task ID. It exits after queueing.
The [task API](http://localhost:8000/docs) supports bulk status via GET /tasks.

- Use GET /tasks/{id} to inspect progress. After resolving a login or other
  question, use POST /tasks/{id}/resume.
- Review the form yourself. After you submit it, use POST /tasks/{id}/mark-submitted.
  Use POST /tasks/{id}/cancel to release an unwanted task without recording a submission.
- The runner never calls mark-submitted. The existing browser controller uses
  OCR to detect submission buttons, so supervise the browser on unfamiliar sites.

SQLite history lives in `.local/jobs.sqlite3`. A normal run or --status
refreshes pending tasks from the backend. Only --retry-failed makes confirmed
failures eligible again, in the current batch. --all processes the
current batch only. Deduplication uses Jobright or Simplify IDs on this machine. It does
not match historical applications in Google Sheets or on another computer.

A timed-out POST may already have started a task. Its ID stays reserved as
unknown. Queued tasks are saved under `.local/queue/` and start automatically
after restart when the profile and PDF are present. In-progress and paused
browsers are lost on restart, so their tasks become unknown to prevent replay. Inspect these manually before clearing an individual reservation.
Only the Jobright fetch automatically retries transient errors, up to twice.

### Offline workflow tests

```sh
conda activate n8n-resume
python -m unittest tests.test_parallel tests.test_workflow tests.test_tracker tests.test_swelist tests.test_gmail
```

## Run Qwen3-VL with Ollama

The agent and benchmark default to `qwen3-vl:4b-instruct`. Start Ollama with
`ollama serve` if needed. In a second terminal, download the model and test
one synthetic screenshot without controlling the desktop.

```sh
ollama pull qwen3-vl:4b-instruct
conda activate n8n-resume
PYTHONPATH=. python tests/ollama_check.py
```

Configure the **host Ollama server** with OLLAMA_NUM_PARALLEL=5.
For a systemd user service, use `systemctl --user edit ollama` and add
the following, then run `systemctl --user restart ollama` while idle.

```ini
[Service]
Environment="OLLAMA_NUM_PARALLEL=5"
```

This setting applies to all models served by that Ollama service. The desktop
uses AGENT_CONTEXT=4096 per request to limit memory use. Check `ollama ps`
after a test. Reduce concurrency or raise the context size if needed.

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
regular browser. The desktop agent does not receive your mailbox or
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

For offline tests, activate the Conda environment and run
`python -m unittest discover -s tests -p test_gmail.py`.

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
conda activate n8n-resume
python gmail/swelist.py
# Or select a specific UTC delivery date
python gmail/swelist.py --date 2026-12-19
```

The script searches Gmail for the latest "New Internships Posted Today" email
from noreply@swelist.com. It reads the HTML internship rows and checks the count
against the subject before exporting. Repeated titles are kept in email order.
It never follows links, marks mail read, or writes to Google Sheets.

Each run replaces that date's CSV and JSON in `exports/swelist/` (override with
`--output-dir`). The JSON array contains `company`, `title`, and `job_url` for
each listing. Run it again for each new digest.
