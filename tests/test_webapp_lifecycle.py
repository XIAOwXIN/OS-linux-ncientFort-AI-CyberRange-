from __future__ import annotations

import sqlite3
import subprocess
import sys
import unittest
from contextlib import ExitStack
from unittest.mock import Mock, patch

from engine import webapp
from engine.playbook import PlaybookStore


class TestWebappLifecycle(unittest.TestCase):
    def test_import_does_not_open_sqlite_connection(self):
        result = subprocess.run(
            [sys.executable, "-W", "always::ResourceWarning", "-c",
             "from unittest.mock import patch; "
             "p = patch('sqlite3.connect'); c = p.start(); "
             "import engine.webapp; assert c.call_count == 0, c.call_count"],
            capture_output=True, text=True, cwd=str(webapp.ROOT),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("unclosed database", result.stderr)

    def run_server(self, store, server, factory_error=None):
        with ExitStack() as stack:
            stack.enter_context(patch.object(webapp, "PLAYBOOKS", None))
            stack.enter_context(patch.object(webapp, "PlaybookStore", return_value=store))
            stack.enter_context(patch.object(webapp, "ThreadingHTTPServer",
                                             return_value=server, side_effect=factory_error))
            stack.enter_context(patch.object(webapp.config, "load", return_value={}))
            stack.enter_context(patch.object(webapp, "cleanup_runs"))
            stack.enter_context(patch.object(webapp, "_log"))
            stack.enter_context(patch("builtins.print"))
            webapp.serve()
            self.assertIsNone(webapp.PLAYBOOKS)

    def make_store(self):
        store = PlaybookStore(":memory:")
        self.addCleanup(store.close)
        return store

    def assert_closed(self, store):
        with self.assertRaises(sqlite3.ProgrammingError):
            store.db.execute("SELECT 1")

    def test_serve_closes_playbook_store_on_shutdown(self):
        store = self.make_store()
        server = Mock()
        server.serve_forever.side_effect = KeyboardInterrupt()
        self.run_server(store, server)
        server.server_close.assert_called_once()
        self.assert_closed(store)

    def test_serve_closes_store_when_bind_fails(self):
        store = self.make_store()
        with self.assertRaisesRegex(OSError, "bind failed"):
            self.run_server(store, Mock(), OSError("bind failed"))
        self.assert_closed(store)

    def test_serve_closes_store_when_server_close_fails(self):
        store = self.make_store()
        server = Mock()
        server.server_close.side_effect = OSError("close failed")
        with self.assertRaisesRegex(OSError, "close failed"):
            self.run_server(store, server)
        self.assert_closed(store)

    def test_serve_closes_store_when_loop_fails(self):
        store = self.make_store()
        server = Mock()
        server.serve_forever.side_effect = RuntimeError("loop failed")
        with self.assertRaisesRegex(RuntimeError, "loop failed"):
            self.run_server(store, server)
        self.assert_closed(store)

    def test_repeated_serve_creates_fresh_store(self):
        stores = [self.make_store(), self.make_store()]
        with patch.object(webapp, "PLAYBOOKS", None), \
                patch.object(webapp, "PlaybookStore", side_effect=stores) as factory, \
                patch.object(webapp, "ThreadingHTTPServer", return_value=Mock()), \
                patch.object(webapp.config, "load", return_value={}), \
                patch.object(webapp, "cleanup_runs"), \
                patch.object(webapp, "_log"), patch("builtins.print"):
            webapp.serve()
            webapp.serve()
            self.assertEqual(factory.call_count, 2)
            self.assertIsNone(webapp.PLAYBOOKS)
        for store in stores:
            self.assert_closed(store)


if __name__ == "__main__":
    unittest.main()
