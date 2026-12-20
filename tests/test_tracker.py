import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient
from api import main as api
from gmail import main, tracker


class TrackerTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        folder = Path(tmp.name)
        self.enterContext(patch.object(api, "OUTBOX", folder))
        self.enterContext(patch.multiple(main, OUTBOX=folder, TOKEN=folder / "token"))
        self.job = dict(company="Example", title="Intern", job_url="https://example.org/job?id=3")
        self.event = dict(status="submitted", job=dict(self.job, date_applied="2026-12-19"))

    def test_submission_only_and_retry(self):
        client = TestClient(api.app)
        task = {"status": "running", "job": self.job}
        task_id = "abcdef123456"
        self.enterContext(patch.dict(api.tasks, {task_id: task}))
        route = f"/tasks/{task_id}/mark-submitted"
        self.assertEqual(client.post(route).status_code, 409)
        self.assertEqual(list(api.OUTBOX.iterdir()), [])
        task["status"] = "ready_for_review"
        self.assertEqual(client.post(route, json={"projects": "Test"}).status_code, 200)
        self.assertEqual(client.post(route).status_code, 409)
        event = api.OUTBOX / f"{task_id}.json"
        self.assertEqual(json.loads(event.read_text())["job"]["projects"], "Test")
        main.sync_pending()
        self.assertTrue(event.exists())
        main.TOKEN.write_text(json.dumps({"credentials": {"scopes": [main.SHEETS_SCOPE]}, "sheet_id":"test"}))
        with patch.object(main, "record_event", side_effect=[TimeoutError(), {"status":"recorded"}]):
            with self.assertRaises(TimeoutError):
                main.sync_pending()
            self.assertTrue(event.exists())
            main.sync_pending()
            self.assertFalse(event.exists())

    def test_append_and_duplicate(self):
        client = Mock()
        rows = [tracker.HEADER]
        client.get.return_value.json.side_effect = [{"values": rows}, {"values": [["2026-12-19", "Example",
            "Intern", "", self.job["job_url"], "", "", "Under review"]]}]
        client.post.return_value.json.return_value = {"updates":{"updatedRange":"Applications!A2:K2"}}
        self.assertEqual(tracker.record(client, "test", self.event)["status"], "recorded")
        self.assertEqual(client.post.call_args.kwargs["params"]["valueInputOption"], "RAW")
        rows.append(client.post.call_args.kwargs["json"]["values"][0])
        client.get.return_value.json.side_effect = [{"values":rows}]
        self.event["job"]["job_url"] += "&utm_source=swelist"
        self.assertEqual(tracker.record(client, "test", self.event)["status"], "already_recorded")
        client.post.assert_called_once()

    def test_no_write_for_lead_or_wrong_tab(self):
        client = Mock()
        with self.assertRaises(ValueError):
            tracker.record(client, "test", {"status":"ready_for_review"})
        client.get.return_value.json.return_value = {"values":[["Other"]]}
        with self.assertRaises(ValueError):
            tracker.record(client, "test", self.event)
        client.post.assert_not_called()
