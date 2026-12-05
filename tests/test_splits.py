import unittest
from split_service import (
    compute_shares,
    compute_member_balances,
    simplify_debts_min_transactions,
    build_upi_deep_link,
)


class TestSplitService(unittest.TestCase):
    def test_equal_percentage_custom_splits(self):
        eq = compute_shares(100.0, "equal", [1, 2, 3])
        self.assertAlmostEqual(sum(v[0] for v in eq.values()), 100.0, places=2)

        pct = compute_shares(1000.0, "percentage", [1, 2], {1: 70, 2: 30})
        self.assertEqual(pct[1][0], 700.0)
        self.assertEqual(pct[2][0], 300.0)

        cust = compute_shares(500.0, "custom", [1, 2], {1: 350, 2: 150})
        self.assertEqual(cust[1][0], 350.0)
        self.assertEqual(cust[2][0], 150.0)

    def test_minimum_transactions_settle_up_clears_all_debts(self):
        # 4 members: Alice(1), Bob(2), Charlie(3), Dave(4)
        # Expense 1: Alice pays 1200 split equally (300 each)
        # Expense 2: Bob pays 400 split equally (100 each)
        # Net balances: Alice = +800, Bob = 0, Charlie = -400, Dave = -400
        expenses = [
            {
                "paid_by_member_id": 1,
                "amount": 1200.0,
                "shares": [{"member_id": m, "share_amount": 300.0} for m in [1, 2, 3, 4]],
            },
            {
                "paid_by_member_id": 2,
                "amount": 400.0,
                "shares": [{"member_id": m, "share_amount": 100.0} for m in [1, 2, 3, 4]],
            },
        ]
        balances = compute_member_balances([1, 2, 3, 4], expenses, [])
        self.assertEqual(balances[1], 800.0)
        self.assertEqual(balances[2], 0.0)
        self.assertEqual(balances[3], -400.0)
        self.assertEqual(balances[4], -400.0)

        member_info = {
            1: {"name": "Alice", "upi_id": "alice@okicici"},
            2: {"name": "Bob", "upi_id": "bob@upi"},
            3: {"name": "Charlie", "upi_id": ""},
            4: {"name": "Dave", "upi_id": ""},
        }
        plan = simplify_debts_min_transactions(balances, member_info=member_info, group_name="Goa Trip")
        # Minimum transactions should be exactly 2 (Charlie->Alice 400, Dave->Alice 400)
        self.assertEqual(len(plan), 2)
        for p in plan:
            self.assertEqual(p["to_member_id"], 1)
            self.assertEqual(p["amount"], 400.0)
            self.assertTrue(p["upi_link"].startswith("upi://pay?"))
            self.assertIn("alice%40okicici", p["upi_link"])

        # Applying settlements brings all balances to 0
        settled_balances = compute_member_balances([1, 2, 3, 4], expenses, plan)
        for b in settled_balances.values():
            self.assertAlmostEqual(b, 0.0, places=2)

    def test_upi_deep_link_format(self):
        link = build_upi_deep_link("Rohan Sharma", "rohan@ybl", 250.5, note="Dinner")
        self.assertTrue(link.startswith("upi://pay?"))
        self.assertIn("am=250.50", link)
        self.assertIn("cu=INR", link)

    def test_custom_split_mismatch_rejected(self):
        with self.assertRaises(ValueError):
            compute_shares(500.0, "custom", [1, 2], {1: 300.0, 2: 199.0})

    def test_group_membership_authorization_and_transactions(self):
        import sqlite3
        from database import SqliteCompatConnection, transaction
        from app import _get_authorized_split_group

        raw = sqlite3.connect(":memory:")
        raw.row_factory = sqlite3.Row
        raw.execute("PRAGMA foreign_keys = ON")
        conn = SqliteCompatConnection(raw)

        conn.execute("CREATE TABLE users (id INTEGER PRIMARY KEY AUTOINCREMENT, email TEXT NOT NULL)")
        conn.execute("CREATE TABLE split_groups (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, name TEXT NOT NULL, type TEXT NOT NULL DEFAULT 'trip')")
        conn.execute("CREATE TABLE split_members (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, group_id INTEGER NOT NULL REFERENCES split_groups(id) ON DELETE CASCADE, name TEXT NOT NULL, email TEXT, upi_id TEXT, is_self INTEGER DEFAULT 0)")
        conn.execute("CREATE TABLE split_expenses (id INTEGER PRIMARY KEY AUTOINCREMENT, group_id INTEGER NOT NULL REFERENCES split_groups(id) ON DELETE CASCADE, user_id INTEGER NOT NULL, title TEXT NOT NULL, amount REAL NOT NULL CHECK (amount > 0), paid_by_member_id INTEGER NOT NULL REFERENCES split_members(id) ON DELETE CASCADE, split_type TEXT NOT NULL, expense_date TEXT NOT NULL)")
        conn.execute("CREATE TABLE split_shares (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, split_expense_id INTEGER NOT NULL REFERENCES split_expenses(id) ON DELETE CASCADE, member_id INTEGER NOT NULL REFERENCES split_members(id) ON DELETE CASCADE, share_amount REAL NOT NULL CHECK (share_amount >= 0), share_pct REAL, UNIQUE(split_expense_id, member_id))")
        conn.execute("CREATE TABLE split_settlements (id INTEGER PRIMARY KEY AUTOINCREMENT, group_id INTEGER NOT NULL REFERENCES split_groups(id) ON DELETE CASCADE, user_id INTEGER NOT NULL, from_member_id INTEGER NOT NULL REFERENCES split_members(id) ON DELETE CASCADE, to_member_id INTEGER NOT NULL REFERENCES split_members(id) ON DELETE CASCADE, amount REAL NOT NULL CHECK (amount > 0), settled_date TEXT NOT NULL, CHECK (from_member_id <> to_member_id))")

        conn.execute("INSERT INTO users (id, email) VALUES (1, 'alice@example.com')")
        conn.execute("INSERT INTO users (id, email) VALUES (2, 'bob@example.com')")
        conn.execute("INSERT INTO users (id, email) VALUES (3, 'eve@example.com')")

        with transaction(conn):
            gid = conn.execute("INSERT INTO split_groups (user_id, name, type) VALUES (1, 'Goa', 'trip') RETURNING id").fetchone()["id"]
            m1 = conn.execute("INSERT INTO split_members (user_id, group_id, name, email, is_self) VALUES (1, %s, 'Alice', 'alice@example.com', %s) RETURNING id", (gid, True)).fetchone()["id"]
            m2 = conn.execute("INSERT INTO split_members (user_id, group_id, name, email, is_self) VALUES (1, %s, 'Bob', 'bob@example.com', %s) RETURNING id", (gid, False)).fetchone()["id"]

        # Owner (1) and invited member by email (2) are authorized; outsider (3) is denied
        self.assertIsNotNone(_get_authorized_split_group(conn, gid, 1, "alice@example.com"))
        self.assertIsNotNone(_get_authorized_split_group(conn, gid, 2, "BOB@example.com"))
        self.assertIsNone(_get_authorized_split_group(conn, gid, 3, "eve@example.com"))

        # Transaction rolls back expense + shares if share sum != expense total
        with self.assertRaises(ValueError):
            with transaction(conn):
                eid = conn.execute(
                    "INSERT INTO split_expenses (group_id, user_id, title, amount, paid_by_member_id, split_type, expense_date) VALUES (%s, 1, 'Dinner', 200.0, %s, 'custom', '2026-12-04') RETURNING id",
                    (gid, m1),
                ).fetchone()["id"]
                conn.execute("INSERT INTO split_shares (user_id, split_expense_id, member_id, share_amount, share_pct) VALUES (1, %s, %s, 100.0, 50.0)", (eid, m1))
                conn.execute("INSERT INTO split_shares (user_id, split_expense_id, member_id, share_amount, share_pct) VALUES (1, %s, %s, 50.0, 25.0)", (eid, m2))
                total_shares = conn.execute("SELECT COALESCE(SUM(share_amount), 0.0) FROM split_shares WHERE split_expense_id = %s", (eid,)).fetchone()[0]
                if abs(float(total_shares) - 200.0) > 0.01:
                    raise ValueError("Split shares must sum to expense total.")

        self.assertEqual(conn.execute("SELECT COUNT(*) FROM split_expenses").fetchone()[0], 0)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM split_shares").fetchone()[0], 0)

        # Settlement rejects same-member via CHECK constraint and commits valid settlement in single transaction
        with self.assertRaises(Exception):
            with transaction(conn):
                conn.execute("INSERT INTO split_settlements (group_id, user_id, from_member_id, to_member_id, amount, settled_date) VALUES (%s, 1, %s, %s, 100.0, '2026-12-04')", (gid, m2, m2))

        with transaction(conn):
            conn.execute("INSERT INTO split_settlements (group_id, user_id, from_member_id, to_member_id, amount, settled_date) VALUES (%s, 1, %s, %s, 100.0, '2026-12-04')", (gid, m2, m1))
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM split_settlements").fetchone()[0], 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
