"""Run with conda run -n n8n-resume python -m unittest discover -s tests -p test_gmail.py"""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import requests
from fastapi.testclient import TestClient

from gmail import main


def google(session, request, **kwargs):
    response = requests.Response()
    response.status_code = 200
    response.request = request
    response.url = request.url
    if request.url.endswith("/token"):
        data = {"access_token": "test", "expires_in": 3600, "token_type": "Bearer", "scope": main.SCOPE}
        if "grant_type=authorization_code" in str(request.body):
            if "code=sheets" in str(request.body):
                data["scope"] += " " + main.SHEETS_SCOPE
            assert "code_verifier=" in str(request.body)
            data["refresh_token"] = "offline"
        else:
            assert "refresh_token=offline" in str(request.body)
    elif request.url.startswith(main.API + "?"):
        data = {"messages": [{"id": "123"}]}
    elif request.url.startswith(main.API + "/123?"):
        assert "format=metadata" in request.url
        data = {"payload": {"headers": [{"name": "Subject", "value": "Example"}]}}
    elif request.url == main.SHEETS_API + "/test_ID/values/Applications!A1:K5":
        data = {"range": "Applications!A1:K5", "values": [main.tracker.HEADER]}
    elif request.url.endswith("/revoke"):
        data = {}
    else:
        raise AssertionError(request.url)
    response._content = json.dumps(data).encode()
    return response


class GmailTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        folder = Path(tmp.name)
        self.enterContext(patch.multiple(main, CLIENT=folder / "client.json", TOKEN=folder / "token.json"))
        self.enterContext(patch.object(requests.Session, "send", google))
        self.client = TestClient(main.app, base_url=main.ORIGIN, follow_redirects=False)
        self.headers = {"Origin": main.ORIGIN}

    def test_form_origin_policy(self):
        page = self.client.get("/auth/google")
        self.assertEqual(page.headers["referrer-policy"], "same-origin")
        callback = self.client.get(main.CALLBACK)
        self.assertEqual(callback.headers["referrer-policy"], "no-referrer")
        for origin in ("null", "https://example.org"):
            res = self.client.post("/auth/google", headers={"Origin": origin})
            self.assertEqual(res.status_code, 403)

    def test_denied(self):
        self.assertEqual(self.client.get("/gmail/messages").status_code, 401)
        self.assertEqual(self.client.post("/auth/google").status_code, 403)
        self.assertEqual(self.client.post("/auth/google", headers=self.headers).status_code, 503)
        self.assertEqual(self.client.get(main.CALLBACK + "?state=bad&code=abc").status_code, 400)

    def test_connect_refresh_disconnect(self):
        main.CLIENT.write_text(json.dumps({"web": {"client_id": "abc", "client_secret": "example"}}))
        res = self.client.post("/auth/google", headers=self.headers)
        params = parse_qs(urlsplit(res.headers["location"]).query)
        self.assertEqual(params["redirect_uri"], [main.CALLBACK])
        self.assertEqual(params["scope"], [main.SCOPE])
        self.assertEqual(params["code_challenge_method"], ["S256"])
        res = self.client.get(main.CALLBACK, params={"state": params["state"][0], "code": "sample"})
        self.assertEqual(res.status_code, 303, res.text)
        self.assertEqual(main.TOKEN.stat().st_mode & 0o777, 0o600)
        self.assertTrue(self.client.get("/auth/status").json()["connected"])
        other = TestClient(main.app, base_url=main.ORIGIN)
        self.assertEqual(other.get("/gmail/messages").status_code, 401)
        saved = json.loads(main.TOKEN.read_text())
        saved["credentials"]["expiry"] = "2020-01-01T00:00:00Z"
        main.TOKEN.write_text(json.dumps(saved))
        res = self.client.get("/gmail/messages")
        self.assertEqual(res.json()["messages"][0]["headers"][0]["value"], "Example")
        self.assertEqual(self.client.post("/auth/logout", headers=self.headers).status_code, 303)
        self.assertFalse(main.TOKEN.exists())

    def test_sheets(self):
        main.CLIENT.write_text(json.dumps({"web": {"client_id": "abc", "client_secret": "example"}}))
        self.assertEqual(self.client.get("/sheets/preview").status_code, 401)
        res = self.client.post("/auth/google?sheets=true", headers=self.headers)
        params = parse_qs(urlsplit(res.headers["location"]).query)
        self.assertEqual(params["scope"][0].split(), [main.SCOPE, main.SHEETS_SCOPE])
        res = self.client.get(main.CALLBACK, params={"state": params["state"][0], "code": "sheets"})
        self.assertEqual(res.status_code, 303, res.text)
        self.assertTrue(self.client.get("/auth/status").json()["sheets_authorized"])
        self.assertEqual(self.client.get("/sheets/preview").status_code, 400)
        def connect(link):
            return self.client.post("/sheets/connect", headers=self.headers, data={"spreadsheet": link})
        self.assertEqual(connect("https://example.org/abc").status_code, 400)
        self.assertEqual(connect("https://docs.google.com/spreadsheets/d/test_ID/edit#gid=2").status_code, 303)
        self.assertTrue(self.client.get("/auth/status").json()["spreadsheet_connected"])
        self.assertEqual(self.client.get("/gmail/messages").status_code, 200)
        self.assertEqual(self.client.get("/sheets/preview").json()["values"], [main.tracker.HEADER])
