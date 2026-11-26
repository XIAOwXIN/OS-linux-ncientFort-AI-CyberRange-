"""对局服务 API 契约：健康检查、开局、读盘与实时事件流。"""
from __future__ import annotations

import json
import os
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from engine import webapp


class TestAPI(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self._runs = webapp.RUNS
        webapp.RUNS = Path(self.tmp.name)
        self.admin_token = "api-test-admin"
        admin_patch = patch.object(webapp, "ADMIN_TOKEN", self.admin_token)
        admin_patch.start()
        self.addCleanup(admin_patch.stop)
        webapp.CURRENT["run"] = None
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), webapp.Handler)
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        webapp.RUNS = self._runs
        self.tmp.cleanup()

    def _get(self, path: str) -> dict:
        with urllib.request.urlopen(self.base + path, timeout=10) as resp:
            self.assertEqual(resp.status, 200)
            return json.loads(resp.read().decode("utf-8"))

    def _post(self, path: str, body: dict) -> dict:
        req = urllib.request.Request(
            self.base + path, data=json.dumps(body).encode("utf-8"),
            headers={"Content-Type": "application/json", "X-Admin-Token": self.admin_token}, method="POST")
        with urllib.request.urlopen(req, timeout=10) as resp:
            self.assertEqual(resp.status, 200)
            return json.loads(resp.read().decode("utf-8"))

    def test_health(self):
        data = self._get("/api/health")
        self.assertTrue(data["ok"])
        self.assertEqual(data["version"], webapp.VERSION)
        self.assertEqual(len(data["configHash"]), 16)
        self.assertEqual(data["runs"], 0)

    def test_start_read_and_live(self):
        started = self._post("/api/start",
                             {"seed": 5, "teams": 2, "ticks": 4, "pace": 0})
        run = started["run"]
        payload = started["payload"]
        self.assertEqual(len(payload["points"]), 30)
        self.assertEqual(len(payload["teams"]), 2)
        self.assertEqual(payload["meta"]["seed"], 5)

        run_dir = Path(self.tmp.name) / run
        deadline = time.time() + 10
        while not (run_dir / "result.json").exists() and time.time() < deadline:
            time.sleep(0.05)
        self.assertTrue((run_dir / "result.json").exists())

        full = self._get(f"/api/run?run={run}")
        self.assertIsNotNone(full["result"])
        self.assertIn(full["result"]["champion"], {"t001", "t002"})
        self.assertTrue(any(e["type"] == "MATCH_STARTED" for e in full["events"]))
        self.assertTrue(any(e["type"] == "MATCH_ENDED" for e in full["events"]))

        live = self._get(f"/api/live?run={run}&after=0")
        self.assertTrue(live["done"])
        self.assertTrue(live["events"])

        board = self._get("/api/season")
        self.assertEqual(board["season"]["runs"], 1)
        self.assertEqual(len(board["rows"]), 2)
        self.assertTrue(all("seasonScore" in r for r in board["rows"]))

    def test_unknown_run_404(self):
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self._get("/api/run?run=..%2Fetc")
        self.assertEqual(ctx.exception.code, 404)
        ctx.exception.close()

    def test_allowed_origin_receives_cors_headers(self):
        with patch.dict(os.environ, {"YL_CORS_ORIGINS": "https://app.example.com"}):
            req = urllib.request.Request(
                self.base + "/api/health", headers={"Origin": "https://app.example.com"})
            with urllib.request.urlopen(req, timeout=10) as resp:
                self.assertEqual(resp.headers["Access-Control-Allow-Origin"],
                                 "https://app.example.com")
                self.assertEqual(resp.headers["Access-Control-Allow-Credentials"], "true")
                self.assertEqual(resp.headers["Vary"], "Origin")

    def test_cors_preflight_allows_agent_headers(self):
        with patch.dict(os.environ, {"YL_CORS_ORIGINS": "https://app.example.com"}):
            req = urllib.request.Request(
                self.base + "/agent/action", method="OPTIONS",
                headers={"Origin": "https://app.example.com",
                         "Access-Control-Request-Method": "POST",
                         "Access-Control-Request-Headers": "authorization,content-type,x-agent-signature"})
            with urllib.request.urlopen(req, timeout=10) as resp:
                self.assertEqual(resp.status, 204)
                self.assertEqual(resp.headers["Access-Control-Allow-Origin"],
                                 "https://app.example.com")
                self.assertIn("POST", resp.headers["Access-Control-Allow-Methods"])
                allowed = resp.headers["Access-Control-Allow-Headers"].lower()
                for header in ("authorization", "content-type", "x-trace-id",
                               "x-agent-timestamp", "x-agent-nonce", "x-agent-signature"):
                    self.assertIn(header, allowed)

    def test_disallowed_origin_preflight_is_rejected(self):
        with patch.dict(os.environ, {"YL_CORS_ORIGINS": "https://app.example.com"}):
            req = urllib.request.Request(
                self.base + "/api/health", method="OPTIONS",
                headers={"Origin": "https://evil.example.com",
                         "Access-Control-Request-Method": "GET"})
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(req, timeout=10)
            self.assertEqual(ctx.exception.code, 403)
            self.assertIsNone(ctx.exception.headers["Access-Control-Allow-Origin"])
            ctx.exception.close()


if __name__ == "__main__":
    unittest.main()
