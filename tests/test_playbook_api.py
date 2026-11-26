from __future__ import annotations

import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from engine import webapp
from engine.playbook import PlaybookStore


class TestPlaybookAPI(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = PlaybookStore(Path(self.tmp.name) / "pb.sqlite3")
        self.match = SimpleNamespace(playbook_match_id="m-1", st=SimpleNamespace(
            teams={"t001": object(), "t002": object()}), set_playbook_state=lambda *args: None)
        self.patches = [patch.object(webapp, "PLAYBOOKS", self.store),
                        patch.object(webapp, "ADMIN_TOKEN", "test-admin"),
                        patch.object(webapp, "AGENT_MATCH", {"match": self.match})]
        for p in self.patches:
            p.start()
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), webapp.Handler)
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.httpd.server_port}"
        self.item = self.store.submit("m-1", "t001", "正文", "agent", "one")

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join()
        for p in reversed(self.patches):
            p.stop()
        self.store.close()
        self.tmp.cleanup()

    def request(self, path, method="GET", body=None, headers=None):
        req = urllib.request.Request(self.base + path, method=method, headers=headers or {},
                                     data=json.dumps(body).encode() if body is not None else None)
        try:
            response = urllib.request.urlopen(req, timeout=5)
        except urllib.error.HTTPError as exc:
            response = exc
        with response:
            return response.code, json.loads(response.read())

    def test_get_auth_and_routes(self):
        paths = ["/api/admin/playbooks?matchId=m-1",
                 f"/api/admin/playbook?matchId=m-1&playbookId={self.item['playbookId']}"]
        for path in paths:
            for headers in ({}, {"X-Admin-Token": "wrong"}):
                with self.subTest(path=path, headers=headers):
                    self.assertEqual(self.request(path, headers=headers)[0], 401)
            for headers in ({"X-Admin-Token": "test-admin"},
                            {"Authorization": "Bearer test-admin"}):
                with self.subTest(path=path, headers=headers):
                    code, data = self.request(path, headers=headers)
                    self.assertEqual(code, 200)
                    self.assertTrue(data["ok"])
        code, data = self.request(paths[0], headers={"X-Admin-Token": "test-admin"})
        self.assertEqual(code, 200)
        self.assertIn("teamIds", data)
        self.assertEqual(data["teamIds"], ["t001", "t002"])
        self.assertNotIn("content", data["items"][0])
        code, data = self.request(paths[1], headers={"X-Admin-Token": "test-admin"})
        self.assertEqual(data["playbook"]["content"], "正文")

    def test_get_validates_parameters_and_match_scope(self):
        for path, expected in [("/api/admin/playbooks", 400),
                               ("/api/admin/playbook?matchId=m-1", 400),
                               (f"/api/admin/playbook?matchId=other&playbookId={self.item['playbookId']}", 404)]:
            with self.subTest(path=path):
                self.assertEqual(self.request(path, headers={"X-Admin-Token": "test-admin"})[0], expected)

    def test_freeze_requires_current_entire_roster(self):
        self.store.review("m-1", self.item["playbookId"], "APPROVED", "ok", "admin")
        body = {"matchId": "m-1", "expected": {"t001": self.item["playbookId"]}, "idempotencyKey": "freeze"}
        self.assertEqual(self.request("/api/admin/playbook/freeze", "POST", body,
                                     {"X-Admin-Token": "test-admin"})[0], 409)
        self.assertEqual(self.store.mine("m-1", "t001")["status"], "APPROVED")
        second = self.store.submit("m-1", "t002", "正文二", "agent", "two")
        self.store.review("m-1", second["playbookId"], "APPROVED", "ok", "admin")
        body["expected"]["t002"] = second["playbookId"]
        self.assertEqual(self.request("/api/admin/playbook/freeze", "POST", body,
                                     {"X-Admin-Token": "test-admin"})[0], 200)

    def test_mutations_require_admin(self):
        for path in ("/api/admin/playbook/review", "/api/admin/playbook/freeze"):
            self.assertEqual(self.request(path, "POST", {})[0], 401)
