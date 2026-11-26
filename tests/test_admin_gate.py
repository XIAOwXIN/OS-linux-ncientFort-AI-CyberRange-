"""管理台门禁：口令会话登录、admin.html 不下发未登录浏览器、登出与会话复用。"""
from __future__ import annotations

import http.cookies
import json
import os
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from engine import webapp


class TestAdminGate(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self._runs = webapp.RUNS
        webapp.RUNS = Path(self.tmp.name)
        webapp._admin_sessions.clear()
        self._rate_admin_login = webapp.RATE_ADMIN_LOGIN
        webapp.RATE_ADMIN_LOGIN = type(webapp.RATE_ADMIN_LOGIN)(6, 60.0)
        self.patches = [patch.object(webapp, "ADMIN_TOKEN", "gate-secret"),
                        patch.object(webapp, "_RUNTIME_ADMIN_TOKEN", {"value": "", "printed": False})]
        for p in self.patches:
            p.start()
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), webapp.Handler)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        webapp.RUNS = self._runs
        webapp._admin_sessions.clear()
        webapp.RATE_ADMIN_LOGIN = self._rate_admin_login
        for p in reversed(self.patches):
            p.stop()
        self.tmp.cleanup()

    def _req(self, path, method="GET", body=None, headers=None):
        req = urllib.request.Request(self.base + path, method=method, headers=dict(headers or {}),
                                     data=json.dumps(body).encode() if body is not None else None)
        try:
            resp = urllib.request.urlopen(req, timeout=5)
        except urllib.error.HTTPError as exc:
            resp = exc
        with resp:
            raw = resp.read()
            ctype = resp.headers.get("Content-Type", "")
            payload = json.loads(raw) if "json" in ctype else raw.decode("utf-8")
            return resp.code, payload, resp.headers

    def _login(self, token="gate-secret"):
        code, data, headers = self._req("/api/admin/login", "POST", {"token": token})
        set_cookie = headers.get("Set-Cookie")
        cookie = ""
        if set_cookie:
            cookie = http.cookies.SimpleCookie(set_cookie)[webapp.ADMIN_SESSION_COOKIE].value
        return code, data, cookie

    def test_login_issues_httponly_session(self):
        code, data, cookie = self._login()
        self.assertEqual(code, 200)
        self.assertTrue(data["ok"])
        self.assertTrue(cookie)
        self.assertIn("HttpOnly", self._req("/api/admin/login", "POST", {"token": "gate-secret"})[2]["Set-Cookie"])
        code, data, _ = self._req("/api/admin/session", headers={"Cookie": f"{webapp.ADMIN_SESSION_COOKIE}={cookie}"})
        self.assertEqual(code, 200)
        self.assertTrue(data["loggedIn"])
        self.assertTrue(data["authRequired"])

    def test_cross_origin_login_issues_secure_cookie(self):
        with patch.dict(os.environ, {"YL_CORS_ORIGINS": "https://app.example.com"}):
            code, _, headers = self._req(
                "/api/admin/login", "POST", {"token": "gate-secret"},
                headers={"Origin": "https://app.example.com"})
        self.assertEqual(code, 200)
        cookie = headers["Set-Cookie"]
        self.assertIn("SameSite=None", cookie)
        self.assertIn("Secure", cookie)
        self.assertIn("HttpOnly", cookie)
        self.assertEqual(headers["Access-Control-Allow-Origin"], "https://app.example.com")
        self.assertEqual(headers["Access-Control-Allow-Credentials"], "true")

    def test_wrong_token_rejected(self):
        code, data, cookie = self._login("nope")
        self.assertEqual(code, 401)
        self.assertEqual(data["code"], "401_BAD_TOKEN")
        self.assertEqual(cookie, "")

    def test_admin_page_requires_session(self):
        code, html, _ = self._req("/admin.html")
        self.assertEqual(code, 200)
        self.assertIn("管理口令", html)
        self.assertNotIn("agent-seed", html, "未登录不得下发管理台本体")
        code, data, _ = self._req("/admin.js")
        self.assertEqual(code, 403)
        _, _, cookie = self._login()
        code, html, _ = self._req("/admin.html", headers={"Cookie": f"{webapp.ADMIN_SESSION_COOKIE}={cookie}"})
        self.assertEqual(code, 200)
        self.assertIn("agent-seed", html)
        code, _, _ = self._req("/admin.js", headers={"Cookie": f"{webapp.ADMIN_SESSION_COOKIE}={cookie}"})
        self.assertEqual(code, 200)

    def test_session_grants_admin_api_and_logout_revokes(self):
        code, _, _ = self._req("/api/agent-match/status")
        self.assertEqual(code, 401)
        _, _, cookie = self._login()
        code, _, _ = self._req("/api/agent-match/status", headers={"Cookie": f"{webapp.ADMIN_SESSION_COOKIE}={cookie}"})
        self.assertEqual(code, 200)
        code, data, _ = self._req("/api/admin/logout", "POST", {}, headers={"Cookie": f"{webapp.ADMIN_SESSION_COOKIE}={cookie}"})
        self.assertEqual(code, 200)
        code, _, _ = self._req("/api/agent-match/status", headers={"Cookie": f"{webapp.ADMIN_SESSION_COOKIE}={cookie}"})
        self.assertEqual(code, 401, "登出后会话应立即失效")

    def test_header_token_still_accepted(self):
        code, _, _ = self._req("/api/agent-match/status", headers={"X-Admin-Token": "gate-secret"})
        self.assertEqual(code, 200)
        code, _, _ = self._req("/api/agent-match/status", headers={"X-Admin-Token": "wrong"})
        self.assertEqual(code, 401)

    def test_runtime_token_generated_when_env_missing(self):
        with patch.object(webapp, "ADMIN_TOKEN", ""), \
                patch.object(webapp, "_RUNTIME_ADMIN_TOKEN", {"value": "", "printed": False}):
            token = webapp._ensure_admin_token()
            self.assertTrue(token)
            self.assertEqual(webapp._admin_token(), token)
            # 同一进程内重复调用不再生成新口令
            self.assertEqual(webapp._ensure_admin_token(), token)
            code, _, _ = self._req("/api/agent-match/status")
            self.assertEqual(code, 401, "未配置环境变量时也不得裸奔放行")
            code, data, _ = self._req("/api/admin/login", "POST", {"token": token})
            self.assertEqual(code, 200)


if __name__ == "__main__":
    unittest.main()
