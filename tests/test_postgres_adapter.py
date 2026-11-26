from __future__ import annotations

import os
import unittest

from engine.postgres_challenge_store import PostgresChallengeStore


class TestPostgresAdapter(unittest.TestCase):
    def test_missing_driver_reports_optional_dependency(self):
        if os.environ.get("DATABASE_URL"):
            self.skipTest("PostgreSQL integration is configured")
        with self.assertRaises(RuntimeError):
            PostgresChallengeStore("postgresql://invalid")


if __name__ == "__main__":
    unittest.main()
