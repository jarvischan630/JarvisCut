import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import HTTPException
from fastapi.testclient import TestClient

from app import api
from app.store import write


class ExportJobDismissalTest(unittest.TestCase):
    def setUp(self):
        work = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(api.config, "WORK", work))
        self.enterContext(patch.dict(api.JOBS, clear=True))
        self.folder = work / "jobs"

    def add_job(self, job_id, status, kind="export"):
        row = {"id": job_id, "kind": kind, "status": status, "lines": ["导出日志"]}
        write(self.folder / f"{job_id}.json", row)
        return row

    def test_dismissed_jobs_stay_out_of_list_after_restart(self):
        failed = "j-000000000001"
        interrupted = "j-000000000002"
        api.JOBS[failed] = self.add_job(failed, "error")
        self.add_job(interrupted, "interrupted", kind="review")

        client = TestClient(api.app)
        self.assertTrue(client.get("/api/jobs").json()[0]["can_dismiss"])
        self.assertEqual(client.post(f"/api/jobs/{failed}/dismiss").status_code, 200)
        api.dismiss_job(interrupted)
        self.assertEqual(api.jobs(), [])
        api.JOBS.clear()
        api.dismiss_job(failed)
        self.assertEqual(api.jobs(), [])
        self.assertEqual(api.job(failed)["lines"], ["导出日志"])

    def test_only_failed_or_interrupted_exports_and_reviews_can_be_dismissed(self):
        for job_id, status, kind in (
            ("j-000000000001", "running", "export"),
            ("j-000000000002", "done", "review"),
            ("j-000000000003", "error", "analyze"),
        ):
            self.add_job(job_id, status, kind)
            with self.assertRaises(HTTPException) as error:
                api.dismiss_job(job_id)
            self.assertEqual(error.exception.status_code, 409)
        self.assertEqual(len(api.jobs()), 3)
