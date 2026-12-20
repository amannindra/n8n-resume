import sqlite3
from contextlib import closing
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import requests

import jobright
import run
from api import main as api


def response(data, code=200):
    result = Mock(status_code=code, headers={})
    result.json.return_value = data
    if code >= 400:
        result.raise_for_status.side_effect = requests.HTTPError()
    return result


def listing(key):
    return {"jobId": key, "properties": {"company": "Example", "title": "Intern", "location": "NY"}}


class FetchTests(unittest.TestCase):
    def test_shape(self):
        jobs = jobright.normalize_jobs([None, {}, {"jobId": "bad/id"}, {"jobId": 77, "properties": None}])
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0]["jobId"], "77")
        self.assertEqual(jobs[0]["industry"], [])
        self.assertEqual(jobright.convert_timestamp(1797690048000), "2026-12-19T14:20:48.000Z")
        self.assertEqual(jobright.convert_timestamp("2026-01-01T04:00:00+04:00"), "2026-01-01T00:00:00.000Z")
        for item in (None, "bad", False, [], 1e100):
            self.assertIsNone(jobright.convert_timestamp(item))

    @patch("jobright.time.sleep")
    @patch("requests.post")
    def test_fetch_retry(self, post, sleep):
        limited = response({}, 429)
        limited.headers["Retry-After"] = "5"
        post.side_effect = [requests.Timeout(), limited,
                            response({"success": True, "errorCode": 10000, "result": {"jobList": []}})]
        self.assertEqual(jobright.fetch_jobs("test"), [])
        self.assertEqual([c.args[0] for c in sleep.call_args_list], [1, 5])
        self.assertEqual(post.call_count, 3)

    @patch("requests.post")
    def test_bad_responses(self, post):
        invalid = response(None)
        invalid.json.side_effect = ValueError()
        post.side_effect = [invalid, response({"success": False}), response({"success": True, "result": {}})]
        for _ in range(3):
            with self.assertRaises(ValueError):
                jobright.fetch_jobs("test")


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "test.sqlite3"
        self.post = self.enterContext(patch("requests.post"))
        self.get = self.enterContext(patch("requests.get"))
        self.get.return_value = response({"profile_configured": True, "resume": run.RESUME.name})
        self.enterContext(patch("run.load_resumes", return_value=[{"text": "private"}] * 5))
        self.enterContext(patch("builtins.print"))
        self.batch = response({"success": True, "errorCode": 10000,
                               "result": {"jobList": [listing("a"), listing("a"), listing("b")]}})
        self.accepted = response({"task_id": "task1", "status": "queued"}, 202)

    def execute(self, *args):
        return run.main(["--db", str(self.path), "--limit", "1", "--category", "test", *args])

    def test_dry_run(self):
        self.post.return_value = self.batch
        self.assertEqual(self.execute("--dry-run"), 0)
        self.get.assert_not_called()
        self.post.assert_called_once()
        self.assertEqual(self.post.call_args.kwargs["json"], {"category": "test"})
        self.assertFalse(self.path.exists())

    def test_next_job_and_lost_response(self):
        self.post.side_effect = [self.batch, requests.ReadTimeout(), self.accepted, self.batch]
        self.assertEqual(run.main(["--db", str(self.path), "--all"]), 1)
        self.assertEqual(self.post.call_args_list[1].kwargs["json"]["job_id"], "a")
        self.assertEqual(self.post.call_args_list[2].kwargs["json"]["job_id"], "b")
        self.get.return_value = response({}, 404)
        self.assertEqual(self.execute("--retry-failed"), 0)
        self.assertEqual(self.post.call_count, 4)
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("SELECT status FROM jobs").fetchall(), [("unknown",), ("unknown",)])

    def test_explicit_retry_after_failure(self):
        self.post.side_effect = [self.batch, self.accepted, self.batch, self.accepted, self.batch, self.accepted]
        self.assertEqual(self.execute(), 0)
        self.get.side_effect = [response({"status": "failed"}), self.get.return_value,
                                response({"status": "ready_for_review"}), self.get.return_value]
        self.assertEqual(self.execute(), 0)
        self.assertEqual(self.execute("--retry-failed"), 0)
        self.assertEqual([c.kwargs["json"]["job_id"] for c in self.post.call_args_list[1::2]], ["a", "b", "a"])

    def test_preview_respects_history_without_refresh(self):
        self.post.side_effect = [self.batch, self.accepted, self.batch]
        self.execute()
        self.get.reset_mock()
        before = self.path.read_bytes()
        with self.assertLogs("workflow", level="INFO") as logs:
            self.assertEqual(self.execute("--dry-run"), 0)
        self.assertIn("/jobs/info/b", logs.output[-1])
        self.assertEqual(before, self.path.read_bytes())
        self.get.assert_not_called()

    def test_invalid_acknowledgement_is_not_retried(self):
        self.post.side_effect = [self.batch, response({"status": "queued"}, 202), self.accepted]
        self.assertEqual(run.main(["--db", str(self.path), "--all"]), 1)
        self.assertEqual(self.post.call_count, 3)
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(dict(db.execute("SELECT job_id,status FROM jobs")),
                             {"a": "unknown", "b": "queued"})

    def test_example_profile_stops_before_dispatch(self):
        self.post.return_value = self.batch
        self.get.return_value = response({"profile_configured": False})
        self.assertEqual(self.execute(), 1)
        self.post.assert_called_once()


class DesktopTests(unittest.TestCase):
    @patch.object(api, "resume_path", return_value="example.pdf")
    @patch.object(api, "load_profile", return_value={})
    @patch.object(api, "run")
    def test_reservation(self, controller, *_):
        controller.side_effect = [dict(status=s, reason="test", steps=1)
                                  for s in ("waiting_for_human", "ready_for_review")]
        task = dict(job={"job_url": "https://example.org"}, log=[], steps=0, status="queued")
        with patch.dict(api.tasks, {"stub": task}), patch.dict(api.cancels, {"stub": threading.Event()}):
            worker = threading.Thread(target=api.process_task, args=("stub",), daemon=True)
            worker.start()
            try:
                for expected in ("waiting_for_human", "ready_for_review"):
                    for _ in range(100):
                        if task["status"] == expected:
                            break
                        time.sleep(.01)
                    self.assertEqual(task["status"], expected)
                    self.assertTrue(worker.is_alive())
                    if expected == "waiting_for_human":
                        api.resume("stub")
                self.assertIsNone(controller.call_args.kwargs["start_url"])
            finally:
                api.cancel("stub")
                worker.join(1)
            self.assertFalse(worker.is_alive())
