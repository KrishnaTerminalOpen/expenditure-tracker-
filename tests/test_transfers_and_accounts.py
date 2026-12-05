import os
import sqlite3
import tempfile
import threading
import unittest

import app
from database import SqliteCompatConnection, execute_transfer


def _setup_accounts_db(path=":memory:"):
    raw = sqlite3.connect(path, timeout=15, check_same_thread=False)
    raw.row_factory = sqlite3.Row
    conn = SqliteCompatConnection(raw)
    conn.execute(
        """
        CREATE TABLE accounts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            name TEXT NOT NULL,
            type TEXT NOT NULL DEFAULT 'bank',
            opening_balance REAL NOT NULL DEFAULT 0.0,
            current_balance REAL NOT NULL DEFAULT 0.0,
            is_default INTEGER DEFAULT 0
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE transfers (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            from_account_id INTEGER NOT NULL,
            to_account_id INTEGER NOT NULL,
            amount REAL NOT NULL CHECK (amount > 0),
            transfer_date TEXT NOT NULL,
            notes TEXT,
            CHECK (from_account_id <> to_account_id)
        )
        """
    )
    conn.execute(
        "INSERT INTO accounts (id, user_id, name, type, opening_balance, current_balance) VALUES (1, 1, 'Bank', 'bank', 10000.0, 10000.0)"
    )
    conn.execute(
        "INSERT INTO accounts (id, user_id, name, type, opening_balance, current_balance) VALUES (2, 1, 'Wallet', 'wallet', 1000.0, 1000.0)"
    )
    conn.commit()
    return conn


class TestTransfersAndAccounts(unittest.TestCase):
    def test_successful_transfer_and_net_worth_preservation(self):
        conn = _setup_accounts_db()
        tid = execute_transfer(conn, 1, 1, 2, 2500.0, "2026-12-04", "Top up")
        self.assertIsNotNone(tid)

        accs = conn.execute("SELECT id, type, current_balance FROM accounts WHERE user_id = %s ORDER BY id", (1,)).fetchall()
        self.assertEqual(accs[0]["current_balance"], 7500.0)
        self.assertEqual(accs[1]["current_balance"], 3500.0)

        nw, assets, liab = app.compute_net_worth_summary(accs)
        self.assertEqual(nw, 11000.0)
        self.assertEqual(assets, 11000.0)
        self.assertEqual(liab, 0.0)

    def test_rejects_negative_and_same_account_transfer(self):
        conn = _setup_accounts_db()
        with self.assertRaises(ValueError):
            execute_transfer(conn, 1, 1, 2, -50.0, "2026-12-04")
        with self.assertRaises(ValueError):
            execute_transfer(conn, 1, 1, 2, 0.0, "2026-12-04")
        with self.assertRaises(ValueError):
            execute_transfer(conn, 1, 1, 1, 500.0, "2026-12-04")

    def test_rollback_on_failure(self):
        conn = _setup_accounts_db()
        orig_execute = conn.execute

        def failing_execute(sql, params=()):
            if "current_balance + %s" in sql:
                raise RuntimeError("Simulated DB failure on credit")
            return orig_execute(sql, params)

        conn.execute = failing_execute
        with self.assertRaises(RuntimeError):
            execute_transfer(conn, 1, 1, 2, 1500.0, "2026-12-04", "Should rollback")

        conn.execute = orig_execute
        tr_count = conn.execute("SELECT COUNT(*) FROM transfers WHERE user_id = %s", (1,)).fetchone()[0]
        self.assertEqual(tr_count, 0)
        b1 = conn.execute("SELECT current_balance FROM accounts WHERE id = %s", (1,)).fetchone()["current_balance"]
        b2 = conn.execute("SELECT current_balance FROM accounts WHERE id = %s", (2,)).fetchone()["current_balance"]
        self.assertEqual(b1, 10000.0)
        self.assertEqual(b2, 1000.0)

    def test_concurrent_transfers(self):
        fd, db_path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        try:
            setup_conn = _setup_accounts_db(db_path)
            setup_conn.close()

            lock = threading.Lock()
            errors = []

            def worker(amount):
                raw = sqlite3.connect(db_path, timeout=15, check_same_thread=False)
                raw.row_factory = sqlite3.Row
                c = SqliteCompatConnection(raw)
                try:
                    with lock:
                        execute_transfer(c, 1, 1, 2, amount, "2026-12-04", "Concurrent")
                except Exception as exc:
                    errors.append(exc)
                finally:
                    c.force_close()

            threads = [threading.Thread(target=worker, args=(100.0,)) for _ in range(10)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()

            self.assertEqual(errors, [])
            raw_chk = sqlite3.connect(db_path)
            raw_chk.row_factory = sqlite3.Row
            chk = SqliteCompatConnection(raw_chk)
            b1 = chk.execute("SELECT current_balance FROM accounts WHERE id = %s", (1,)).fetchone()["current_balance"]
            b2 = chk.execute("SELECT current_balance FROM accounts WHERE id = %s", (2,)).fetchone()["current_balance"]
            cnt = chk.execute("SELECT COUNT(*) FROM transfers").fetchone()[0]
            chk.force_close()

            self.assertEqual(cnt, 10)
            self.assertEqual(b1, 9000.0)
            self.assertEqual(b2, 2000.0)
            self.assertEqual(b1 + b2, 11000.0)
        finally:
            try:
                os.remove(db_path)
            except OSError:
                pass


if __name__ == "__main__":
    unittest.main(verbosity=2)
