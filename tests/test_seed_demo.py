import os
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

import database
from scripts.seed_demo import DEFAULT_DEMO_EMAIL, seed_demo


class TestSeedDemo(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmp_dir.name, "test_seed.db")
        self.patch_db_path = patch.object(database, "get_db_path", return_value=self.db_path)
        self.patch_db_url = patch.object(database, "get_database_url", return_value=None)
        self.patch_turso = patch.object(database, "get_turso_raw", return_value=None)
        self.patch_db_path.start()
        self.patch_db_url.start()
        self.patch_turso.start()

        database.init_db(force=True)
        # Clear default seeded user from init_db if any so we control exact user state
        raw = sqlite3.connect(self.db_path)
        raw.row_factory = sqlite3.Row
        self.conn = database.SqliteCompatConnection(raw)
        self.conn.execute("DELETE FROM users")
        self.conn.commit()

    def tearDown(self):
        self.conn.close()
        self.patch_turso.stop()
        self.patch_db_url.stop()
        self.patch_db_path.stop()
        self.tmp_dir.cleanup()

    def test_seed_demo_is_idempotent_and_refuses_real_users_without_force(self):
        # First run on clean DB
        s1 = seed_demo(self.conn)
        self.assertEqual(s1["accounts"], 2)
        self.assertEqual(s1["expenses"], 23)
        self.assertEqual(s1["income"], 4)
        self.assertEqual(s1["subscriptions"], 1)
        self.assertEqual(s1["goals"], 1)
        self.assertEqual(s1["groups"], 1)

        # Second run is safe/idempotent (no duplicate rows)
        s2 = seed_demo(self.conn)
        uid = s2["user_id"]
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM users WHERE email = %s", (DEFAULT_DEMO_EMAIL,)).fetchone()[0], 1)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM accounts WHERE user_id = %s", (uid,)).fetchone()[0], 2)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM expenses WHERE user_id = %s", (uid,)).fetchone()[0], 23)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM income WHERE user_id = %s", (uid,)).fetchone()[0], 4)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM subscriptions WHERE user_id = %s", (uid,)).fetchone()[0], 1)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM savings_goals WHERE user_id = %s", (uid,)).fetchone()[0], 1)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM split_groups WHERE user_id = %s", (uid,)).fetchone()[0], 1)

        # Insert a real user -> seed_demo must refuse unless force=True
        self.conn.execute(
            "INSERT INTO users (name, email, password_hash) VALUES ('Real User', 'real@example.com', 'hash')"
        )
        self.conn.commit()

        with self.assertRaises(RuntimeError):
            seed_demo(self.conn, force=False)

        # With force=True, succeeds and preserves real user
        seed_demo(self.conn, force=True)
        self.assertEqual(
            self.conn.execute("SELECT COUNT(*) FROM users WHERE email = 'real@example.com'").fetchone()[0],
            1,
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
