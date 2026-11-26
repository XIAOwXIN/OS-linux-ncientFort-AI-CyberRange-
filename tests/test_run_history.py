from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from engine import webapp


class TestRunHistory(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.runs = Path(tmp.name)
        for name, value in (("RUNS", self.runs), ("CURRENT", {"run": None}),
                            ("AGENT_MATCH", {"match": None}), ("RUN_WORKERS", {})):
            p = patch.object(webapp, name, value)
            p.start()
            self.addCleanup(p.stop)

    def make_run(self, name, meta=None, events=None, result=None):
        out = self.runs / name
        out.mkdir()
        if meta is not None:
            (out / "meta.json").write_text(json.dumps(meta), encoding="utf-8")
        if events is not None:
            (out / "events.jsonl").write_text(
                "\n".join(json.dumps(e) for e in events), encoding="utf-8")
        if result is not None:
            (out / "result.json").write_text(json.dumps(result), encoding="utf-8")
        return out

    def meta(self, **extra):
        return {"seed": 7, "teams": 2, "ticks": 4, **extra}

    def started(self):
        return {"seq": 1, "type": "MATCH_STARTED", "payload": {
            "seed": 7, "teams": ["t001", "t002"], "kind": "agent"}}

    def test_only_explicit_official_records_are_listed_without_deleting(self):
        cases = {
            "正式_测试": self.meta(run_type="official"),
            "agent_official": self.meta(run_type="official"),
            "agent_test": self.meta(run_type="test"),
            "legacy_测试": self.meta(),
            "_route_check": self.meta(),
            "unclassified": self.meta(),
        }
        for name, meta in cases.items():
            self.make_run(name, meta, result=self.meta(digest="abc"))
        self.make_run("agent_legacy", events=[self.started()])
        self.assertEqual({r["run"] for r in webapp.list_runs()},
                         {"正式_测试", "agent_official"})
        self.assertEqual({p.name for p in self.runs.iterdir()}, set(cases) | {"agent_legacy"})
        self.assertEqual(webapp.run_summary("agent_legacy")["runType"], "unknown")
        self.assertEqual(webapp.run_summary("legacy_测试")["runType"], "test")

    def test_status_is_consistent_across_read_apis(self):
        for name, events, result, expected in (
            ("ended_event", [self.started(), {"seq": 2, "type": "MATCH_ENDED"}], None, "ended"),
            ("ended_result", [], self.meta(), "ended"),
            ("orphan", [self.started()], None, "interrupted"),
            ("no_evidence", [], None, "unknown"),
        ):
            with self.subTest(name=name):
                self.make_run(name, self.meta(run_type="official"), events, result)
                row = next(r for r in webapp.list_runs() if r["run"] == name)
                full = webapp.build_payload(name)["meta"]
                summary = webapp.run_summary(name)
                live = webapp.live_events(name, 99)
                for data in (row, full, summary, live):
                    self.assertEqual(data.get("status"), expected)
                    self.assertEqual(data["done"], expected == "ended")

    def test_current_agent_pending_running_closed_and_ended(self):
        out = self.make_run("agent_official", self.meta(run_type="official"), [self.started()])
        match = SimpleNamespace(match_id=out.name, out=out, _closed=False,
                                ended=None, st=SimpleNamespace(tick=1))
        webapp.AGENT_MATCH["match"] = match
        for tick, closed, ended, expected in (
            (1, False, None, "pending"), (2, False, None, "running"),
            (2, True, None, "interrupted"), (2, True, ("t001", "max_ticks"), "ended"),
        ):
            with self.subTest(expected=expected):
                match.st.tick, match._closed, match.ended = tick, closed, ended
                self.assertEqual(webapp.run_summary(out.name).get("status"), expected)

    def test_current_pointer_alone_does_not_prove_running(self):
        self.make_run("live_old", self.meta(run_type="official"), [self.started()])
        webapp.CURRENT["run"] = "live_old"
        self.assertEqual(webapp.run_summary("live_old").get("status"), "interrupted")

    def test_runs_current_never_points_to_filtered_or_missing_record(self):
        self.make_run("official", self.meta(run_type="official"))
        self.make_run("hidden", self.meta(run_type="test"))
        handler = object.__new__(webapp.Handler)
        handler.path = "/api/runs"
        handler._json = Mock()
        for current in ("hidden", "missing", None, "official"):
            webapp.CURRENT["run"] = current
            handler.do_GET()
            data = handler._json.call_args.args[0]
            self.assertEqual(data["current"], "official")

    def test_live_creation_records_type_and_tracks_actual_worker(self):
        import threading

        entered, release = threading.Event(), threading.Event()
        workers = []

        def run(*args, **kwargs):
            workers.append(threading.current_thread())
            entered.set()
            release.wait(5)

        with patch.object(webapp, "run_match", side_effect=run):
            try:
                created = webapp.start_match({"seed": 7, "teams": 2})
                self.assertTrue(entered.wait(2))
                meta = json.loads((self.runs / created["run"] / "meta.json").read_text())
                self.assertEqual(meta.get("run_type"), "official")
                self.assertEqual(webapp.run_summary(created["run"]).get("status"), "running")
            finally:
                release.set()
                for worker in workers:
                    worker.join(3)
        self.assertEqual(webapp.run_summary(created["run"]).get("status"), "interrupted")

    def test_invalid_result_is_not_terminal_evidence(self):
        out = self.make_run("broken", self.meta(run_type="official"))
        (out / "result.json").write_text("[]", encoding="utf-8")
        self.assertEqual(webapp.run_summary(out.name).get("status"), "unknown")
        self.assertFalse(webapp.live_events(out.name, 0)["done"])

    def test_agent_creation_persists_explicit_classification(self):
        handler = object.__new__(webapp.Handler)
        handler.path = "/api/agent-match/start"
        handler._require_admin = Mock(return_value=True)
        handler._json = Mock()
        with patch.object(webapp, "_log"):
            try:
                for run_type in ("official", "test"):
                    handler._body = Mock(return_value={"seed": 7, "teams": 2,
                                                       "run_type": run_type})
                    handler.do_POST()
                    created = handler._json.call_args.args[0]
                    self.assertIn("run", created)
                    out = self.runs / created["run"]
                    meta = json.loads((out / "meta.json").read_text(encoding="utf-8"))
                    self.assertEqual(meta["run_type"], run_type)
                    self.assertEqual(webapp.run_summary(out.name)["status"], "pending")
                    self.assertEqual(out.name in {r["run"] for r in webapp.list_runs()},
                                     run_type == "official")
                rows = webapp.list_runs()
                self.assertEqual(webapp._selected_run(rows), rows[0]["run"])
            finally:
                webapp._close_agent_match()

    def test_invalid_creation_type_creates_no_directory(self):
        with self.assertRaisesRegex(ValueError, "invalid run_type"):
            webapp.start_match({"run_type": "unknown"})
        self.assertEqual(list(self.runs.iterdir()), [])

    def test_filtered_only_history_has_no_current(self):
        self.make_run("hidden", self.meta(run_type="test"))
        webapp.CURRENT["run"] = "hidden"
        self.assertIsNone(webapp._selected_run(webapp.list_runs()))


if __name__ == "__main__":
    unittest.main()
