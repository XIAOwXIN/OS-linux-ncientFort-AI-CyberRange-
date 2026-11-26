import shutil
import subprocess
import unittest
from pathlib import Path


class TestAdminFrontend(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "需要 Node.js")
    def test_run_history_interactions(self):
        result = subprocess.run(["node", "--test", "tests/run_history_frontend_test.js"],
                                cwd=Path(__file__).resolve().parents[1],
                                capture_output=True, text=True, encoding="utf-8", timeout=20)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_pages_load_shared_api_helper(self):
        root = Path(__file__).resolve().parents[1]
        for page in ("index.html", "player.html", "admin.html", "admin_login.html"):
            html = (root / "web" / page).read_text(encoding="utf-8")
            self.assertIn('<script src="ui.js"></script>', html, page)

    @unittest.skipUnless(shutil.which("node"), "需要 Node.js")
    def test_playbook_interactions(self):
        result = subprocess.run(["node", "tests/admin_playbook_test.js"],
                                cwd=Path(__file__).resolve().parents[1],
                                capture_output=True, text=True, encoding="utf-8", timeout=20)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    @unittest.skipUnless(shutil.which("node"), "需要 Node.js")
    def test_agent_console_interactions(self):
        result = subprocess.run(["node", "tests/admin_agent_test.js"],
                                cwd=Path(__file__).resolve().parents[1],
                                capture_output=True, text=True, encoding="utf-8", timeout=20)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    @unittest.skipUnless(shutil.which("node"), "需要 Node.js")
    def test_player_console_interactions(self):
        result = subprocess.run(["node", "tests/player_console_test.js"],
                                cwd=Path(__file__).resolve().parents[1],
                                capture_output=True, text=True, encoding="utf-8", timeout=20)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
