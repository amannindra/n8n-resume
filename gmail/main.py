"""Single-user local Gmail and Google Sheets reader. Only the signed-in browser can read messages."""
import hashlib
from contextlib import asynccontextmanager
from datetime import date
import json
import re
import secrets
import tempfile
import threading
from pathlib import Path

import requests
from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from google.auth.exceptions import GoogleAuthError
from google.auth.transport.requests import AuthorizedSession
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import Flow
from oauthlib.oauth2 import OAuth2Error

if __package__:
    from . import tracker
else:
    import swelist
    import tracker

OUTBOX = Path("/submissions")


@asynccontextmanager
async def lifespan(app):
    stop = threading.Event()
    worker = threading.Thread(target=sync_loop, args=(stop,), daemon=True)
    worker.start()
    yield
    stop.set()


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
ORIGIN = "http://localhost:8001"
CALLBACK = ORIGIN + "/auth/google/callback"
SCOPE = "https://www.googleapis.com/auth/gmail.readonly"
SHEETS_SCOPE = "https://www.googleapis.com/auth/spreadsheets"
SHEETS_API = "https://sheets.googleapis.com/v4/spreadsheets"
CLIENT = Path("/data/client.json")
TOKEN = Path("/data/token.json")
API = "https://gmail.googleapis.com/gmail/v1/users/me/messages"
lock = threading.Lock()


@app.middleware("http")
async def local_only(request: Request, call_next):
    if request.headers.get("host") != "localhost:8001":
        return HTMLResponse("Open http://localhost:8001/auth/google", 400)
    response = await call_next(request)
    response.headers["Cache-Control"] = "no-store"
    # Browsers send Origin: null on form POSTs from a no-referrer page.
    # Keep the OAuth callback URL (including its code) out of all referrers.
    form_page = request.method == "GET" and request.url.path == "/auth/google"
    response.headers["Referrer-Policy"] = "same-origin" if form_page else "no-referrer"
    response.headers["Content-Security-Policy"] = "default-src 'none'; frame-ancestors 'none'; base-uri 'none'"
    return response


def flow(sheets=False, **kwargs):
    try:
        web = json.loads(CLIENT.read_text())["web"]
        config = {"web": {
            "client_id": web["client_id"], "client_secret": web["client_secret"],
            "auth_uri": "https://accounts.google.com/o/oauth2/auth",
            "token_uri": "https://oauth2.googleapis.com/token",
        }}
    except (OSError, ValueError, TypeError, KeyError):
        raise HTTPException(503, "Save the Google Web application client JSON as .google/client.json.")
    scopes = [SCOPE, SHEETS_SCOPE] if sheets else [SCOPE]
    return Flow.from_client_config(config, scopes=scopes, redirect_uri=CALLBACK, **kwargs)


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def session(request):
    cookie = request.cookies.get("gmail_session")
    if not cookie or not TOKEN.exists():
        return None
    data = json.loads(TOKEN.read_text())
    return data if secrets.compare_digest(data["session"], digest(cookie)) else None


def save(credentials, session_hash, sheet_id=None):
    # Atomic replacement with owner-only permissions, including after refresh.
    with tempfile.NamedTemporaryFile("w", dir=TOKEN.parent, delete=False) as tmp:
        json.dump({"session": session_hash, "sheet_id": sheet_id, "credentials": json.loads(credentials.to_json())}, tmp)
    Path(tmp.name).replace(TOKEN)


@app.get("/auth/google", response_class=HTMLResponse)
def home(request: Request):
    data = session(request)
    connect = """<h2>Google Sheets</h2>
        <p>Gmail stays read-only. Google grants permission to view, edit, create and delete all your spreadsheets.
        Choose the same Google account to keep using your current inbox.</p>
        <form method="post" action="/auth/google?sheets=true"><button>Connect Gmail and Google Sheets</button></form>"""
    if data:
        if has_sheets(data):
            default = TOKEN.with_name("tracker_id")
            target = data.get("sheet_id") or (default.read_text().strip() if default.is_file() else "")
            if not re.fullmatch(r"[a-zA-Z0-9_-]+", target):
                target = ""
            connect = f"""<h2>Google Sheets</h2>
                <form method="post" action="/sheets/connect">
                <label>Spreadsheet link or ID <input name="spreadsheet" value="{target}" required size="55"></label>
                <button>Connect spreadsheet</button></form>
                <p>Connecting enables automatic recording of jobs you mark submitted on the Applications tab.</p>"""
            if data.get("sheet_id"):
                connect += f"""<p><a href="/sheets/preview">Preview connected spreadsheet</a></p>
                <p><a href="https://docs.google.com/spreadsheets/d/{data['sheet_id']}/edit">Open tracker</a></p>
                <p>Pending submissions: {len(list(OUTBOX.glob("*.json")))}</p>
                <h3>Log a job you already applied to</h3>
                <form method="post" action="/sheets/record">
                <p><label>Date applied <input type="date" name="applied" required></label></p>
                <p><label>Company <input name="company" required></label></p>
                <p><label>Role <input name="title" required></label></p>
                <p><label>Posting link <input type="url" name="job_url" required></label></p>
                <p><label>Location <input name="location"></label></p>
                <p><label>Resume file <input name="resume_file"></label></p>
                <p><label>Projects included <input name="projects"></label></p>
                <label><input type="checkbox" name="submitted" required>I submitted this application</label>
                <button>Record submission</button></form>"""
        return f"""<h1>Gmail connected</h1><p>Gmail access is read-only.</p>
        <p><a href="/gmail/messages">View five recent inbox headers</a></p>
        {connect}
        <form method="post" action="/auth/logout"><button>Disconnect Google account</button></form>"""
    if not CLIENT.exists():
        return f"""<h1>Connect Gmail</h1>
        <p>Enable the <a href="https://console.cloud.google.com/apis/library/gmail.googleapis.com">Gmail API</a>
        and add your account as a test user in Google Auth Platform.</p>
        <p>Create a <a href="https://console.cloud.google.com/auth/clients">Web application client</a>
        with this authorized redirect URI</p><pre>{CALLBACK}</pre>
        <p>Save the downloaded JSON file as <code>.google/client.json</code> in the project and reload.</p>"""
    return """<h1>Connect Gmail</h1><p>Allow this local app to read Gmail. It cannot send or modify mail.</p>
    <form method="post" action="/auth/google"><button>Sign in with Google</button></form>""" + connect


def require_local_form(request):
    if request.headers.get("origin") != ORIGIN:
        raise HTTPException(403, "Use the local Gmail page.")


@app.post("/auth/google")
def start(request: Request, sheets: bool = False):
    require_local_form(request)
    oauth = flow(sheets)
    url, state = oauth.authorization_url(access_type="offline", prompt="consent select_account")
    response = RedirectResponse(url, 303)
    response.set_cookie("gmail_flow", state + "." + str(int(sheets)) + "." + oauth.code_verifier, max_age=600,
                        path="/auth/google/callback", httponly=True, samesite="lax")
    return response


@app.get("/auth/google/callback")
def callback(request: Request, state: str = "", code: str = ""):
    expected, _, pending = request.cookies.get("gmail_flow", "").partition(".")
    mode, _, verifier = pending.partition(".")
    if not verifier or not secrets.compare_digest(expected.encode(), state.encode()):
        raise HTTPException(400, "Invalid or expired sign-in. Restart at /auth/google.")
    if not code:
        raise HTTPException(400, "Google access was not granted. Restart at /auth/google.")
    oauth = flow(mode == "1", state=state, code_verifier=verifier)
    try:
        oauth.fetch_token(code=code, timeout=15)
        credentials = oauth.credentials
    except (OAuth2Error, requests.RequestException, ValueError, Warning):
        raise HTTPException(502, "Google sign-in failed. Check the client settings and retry.")
    if not credentials.refresh_token or not credentials.has_scopes(oauth.oauth2session.scope):
        raise HTTPException(403, "Grant Gmail read and Google Sheets edit permissions and try again.")
    key = secrets.token_urlsafe(32)
    with lock:
        save(credentials, digest(key))
    response = RedirectResponse("/auth/google", 303)
    response.delete_cookie("gmail_flow", path="/auth/google/callback")
    response.set_cookie("gmail_session", key, max_age=30 * 86400, httponly=True, samesite="lax")
    return response


@app.get("/auth/status")
def status(request: Request):
    data = session(request)
    return {"configured": CLIENT.exists(), "connected": bool(data),
            "sheets_authorized": has_sheets(data), "spreadsheet_connected": bool(data and data.get("sheet_id"))}


def has_sheets(data):
    return bool(data and SHEETS_SCOPE in data["credentials"].get("scopes", []))


def get_json(client, url, **params):
    response = client.get(url, params=params, timeout=15)
    response.raise_for_status()
    return response.json()


@app.get("/gmail/messages")
def messages(request: Request):
    with lock:
        data = session(request)
        if not data:
            raise HTTPException(401, "Connect Gmail at /auth/google.")
        credentials = Credentials.from_authorized_user_info(data["credentials"])
        try:
            with AuthorizedSession(credentials) as client:
                page = get_json(client, API, labelIds="INBOX", maxResults=5)
                results = []
                for item in page.get("messages", []):
                    message = get_json(client, API + "/" + item["id"], format="metadata",
                                       metadataHeaders=["From", "Subject", "Date"])
                    results.append({"id": item["id"], "headers": message["payload"].get("headers", [])})
            save(credentials, data["session"], data.get("sheet_id"))
            return {"messages": results}
        except GoogleAuthError:
            raise HTTPException(401, "Google authorization failed. Disconnect and reconnect Gmail.")
        except requests.RequestException:
            raise HTTPException(502, "Gmail request failed. Check the Gmail API and access permissions.")


@app.post("/auth/logout")
def logout(request: Request):
    require_local_form(request)
    with lock:
        data = session(request)
        if not data:
            raise HTTPException(401, "No active Gmail session.")
        TOKEN.unlink()
        try:
            response = requests.post("https://oauth2.googleapis.com/revoke",
                                     data={"token": data["credentials"]["refresh_token"]}, timeout=10)
            response.raise_for_status()
        except requests.RequestException:
            raise HTTPException(502, "Removed locally. Revoke access at https://myaccount.google.com/connections.")
    result = RedirectResponse("/auth/google", 303)
    result.delete_cookie("gmail_session")
    return result


def read_sheet(request, selected=None):
    with lock:
        data = session(request)
        if not has_sheets(data):
            raise HTTPException(401, "Connect Gmail and Google Sheets at /auth/google first.")
        sheet_id = selected or data.get("sheet_id")
        if not sheet_id:
            raise HTTPException(400, "Enter a spreadsheet link at /auth/google first.")
        credentials = Credentials.from_authorized_user_info(data["credentials"])
        try:
            with AuthorizedSession(credentials) as client:
                result = get_json(client, f"{SHEETS_API}/{sheet_id}/values/Applications!A1:K5")
                tracker.check_header(result.get("values", []), tracker.HEADER, "Applications")
        except ValueError as exc:
            raise HTTPException(422, str(exc))
        except GoogleAuthError:
            raise HTTPException(401, "Reconnect Google Sheets at /auth/google.")
        except requests.RequestException as exc:
            if exc.response is not None and exc.response.status_code in (400, 403, 404):
                raise HTTPException(403, "Check the spreadsheet link, account access and Google Sheets API activation.")
            raise HTTPException(502, "Google Sheets request failed. Try again.")
        save(credentials, data["session"], sheet_id)
        return {"range": result["range"], "values": result.get("values", [])}


@app.post("/sheets/connect")
def connect_sheet(request: Request, spreadsheet: str = Form(max_length=2048)):
    require_local_form(request)
    # Only interpolate an ID into the fixed Google API endpoint.
    match = re.fullmatch(r"(?:https://docs\.google\.com/spreadsheets/(?:u/\d+/)?d/)?"
                         r"([A-Za-z0-9_-]+)(?:[/?#].*)?", spreadsheet.strip())
    if not match:
        raise HTTPException(400, "Paste a Google Sheets link or spreadsheet ID.")
    read_sheet(request, match[1])
    return RedirectResponse("/auth/google", 303)


@app.get("/sheets/preview")
def preview(request: Request):
    return read_sheet(request)


def record_event(data, event):
    credentials = Credentials.from_authorized_user_info(data["credentials"])
    with AuthorizedSession(credentials) as client:
        result = tracker.record(client, data["sheet_id"], event)
    save(credentials, data["session"], data["sheet_id"])
    return result


def sync_pending():
    for path in sorted(OUTBOX.glob("*.json")):
        with lock:
            if not TOKEN.is_file():
                return
            data = json.loads(TOKEN.read_text())
            if not has_sheets(data) or not data.get("sheet_id"):
                return
            if path.is_symlink() or not re.fullmatch(r"[a-f0-9]{12}\.json", path.name):
                continue
            record_event(data, json.loads(path.read_text()))
            path.unlink()


def sync_loop(stop):
    while not stop.wait(30):
        try:
            sync_pending()
        except (OSError, ValueError, KeyError, GoogleAuthError, requests.RequestException) as exc:
            print(f"Tracker sync pending ({type(exc).__name__}). Check Google access and Applications headers.",
                  flush=True)


@app.post("/sheets/record")
def manual_submission(request: Request, applied: date = Form(), company: str = Form(),
                      title: str = Form(), job_url: str = Form(), submitted: bool = Form(),
                      location: str = Form(""), resume_file: str = Form(""), projects: str = Form("")):
    require_local_form(request)
    if not submitted or not company.strip() or not title.strip():
        raise HTTPException(422, "Confirm submission and specify the company and role.")
    with lock:
        data = session(request)
        if not has_sheets(data) or not data.get("sheet_id"):
            raise HTTPException(401, "Connect the application tracker first.")
        job = dict(date_applied=applied.isoformat(), company=company.strip(), title=title.strip(),
                   job_url=job_url.strip(), location=location, resume_file=resume_file, projects=projects)
        try:
            return record_event(data, {"status": "submitted", "job": job})
        except (GoogleAuthError, requests.RequestException):
            raise HTTPException(502, "Check Google authorization and spreadsheet edit access.")
        except ValueError as exc:
            raise HTTPException(422, str(exc))
