"""No real browser, Gmail, application or spreadsheet requests."""
import queue
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from api import main as api
from computer import desktop
from gmail import swelist
import run


class PoolTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.pending = queue.Queue()
        self.enterContext(patch.multiple(api, tasks={}, cancels={}, jobs=self.pending,
                                        QUEUE_DIR=Path(tmp.name), WORKERS=5))
        self.enterContext(patch.object(api, "profile_configured", return_value=True))
        self.enterContext(patch.object(api, "load_profile", return_value={}))
        self.enterContext(patch.object(api, "resume_path", return_value=str(run.RESUME)))

    def enqueue(self, i):
        return api.prepare(api.Job(job_url=f"https://example.org/{i}", company="Example",
                                   title=f"Job {i}"))["task_id"]

    def test_pool(self):
        ids = [self.enqueue(i) for i in range(500)]
        seen = set()
        displays = set()
        barrier = threading.Barrier(5, timeout=10)
        lock = threading.Lock()

        def fake_controller(*args, start_url, resume_path, **kwargs):
            with lock:
                first = len(seen) < 5
                seen.add(start_url)
                displays.add(desktop._display.get())
            if first:
                barrier.wait()
            assert resume_path == "resumes/Aman_Nindra_Nivida_email.pdf"
            return dict(status="failed", reason="synthetic", steps=1)

        def drain(index):
            while True:
                try:
                    task = self.pending.get_nowait()
                except queue.Empty:
                    return
                api.process_task(task, index)

        with patch.object(api, "run", side_effect=fake_controller), ThreadPoolExecutor(5) as pool:
            list(pool.map(drain, range(5)))
        self.assertEqual(len(seen), 500)
        self.assertEqual(displays, {":99", ":100", ":101", ":102", ":103"})
        self.assertEqual(len(api.task_states()), 500)
        self.assertTrue(all(api.get(k)["reason"] == "synthetic" for k in ids))

    def test_restart(self):
        queued, started, cancelled = [self.enqueue(i) for i in range(3)]
        api.tasks[started].update(worker=1, status="ready_for_review")
        api.persist(api.tasks[started])
        api.cancel(cancelled)
        with patch.multiple(api, tasks={}, cancels={}, jobs=queue.Queue()):
            api.restore()
            self.assertEqual(api.jobs.get_nowait(), queued)
            self.assertTrue(api.jobs.empty())
            self.assertEqual(api.tasks[started]["status"], "unknown")
            self.assertEqual(api.tasks[cancelled]["status"], "cancelled")

    def test_review_holds_one_worker(self):
        one, two = self.enqueue(1), self.enqueue(2)
        done = threading.Event()

        def controller(*args, start_url, **kwargs):
            if start_url.endswith("/2"):
                done.set()
                return dict(status="failed", reason="synthetic", steps=1)
            return dict(status="ready_for_review", reason="review", steps=2)

        with patch.object(api, "run", side_effect=controller), ThreadPoolExecutor(2) as pool:
            first = pool.submit(api.process_task, one, 0)
            try:
                pool.submit(api.process_task, two, 1).result(2)
                self.assertTrue(done.is_set())
                self.assertFalse(first.done())
                self.assertIn("6080", api.get(one)["viewer"])
                self.assertIn("6081", api.get(two)["viewer"])
            finally:
                api.cancel(one)
            first.result(2)

    def test_swelist_paths(self):
        entries = [{"company": "Example", "title": "Intern", "job_url": url} for url in (
            "https://simplify.jobs/p/abc?utm_source=swelist", "https://simplify.jobs/p/def",
            "https://example.com/p/other")]
        with patch.object(swelist, "digests", return_value=[("2026-12-19", entries)]), \
                patch.object(swelist, "AuthorizedSession"), patch.object(swelist, "Credentials"), \
                patch.object(Path, "read_text", return_value='{"credentials":{}}'):
            jobs = list(run.swelist_jobs(1))
        self.assertEqual([j["jobId"] for j in jobs], ["swelist-abc", "swelist-def"])
