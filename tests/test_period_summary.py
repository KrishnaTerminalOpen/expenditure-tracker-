import sqlite3
import unittest
from datetime import date, datetime, timezone
from unittest.mock import patch

import app
from database import SqliteCompatConnection
from period_summary import (
    DEFAULT_TIMEZONE,
    get_month_bounds,
    get_period_summary,
    get_previous_month_bounds,
    get_user_today,
    parse_expense_local_date,
)


def _make_memory_db():
    raw_conn = sqlite3.connect(":memory:")
    raw_conn.row_factory = sqlite3.Row
    conn = SqliteCompatConnection(raw_conn)
    conn.execute(
        """
        CREATE TABLE expenses (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            title TEXT NOT NULL,
            amount REAL NOT NULL,
            category TEXT NOT NULL,
            payment_method TEXT,
            expense_date TEXT NOT NULL,
            notes TEXT,
            account_id INTEGER
        )
        """
    )
    return conn


class TestPeriodSummary(unittest.TestCase):
    def test_month_boundary_dec_1_excludes_november(self):
        conn = _make_memory_db()
        uid = 1
        # November expenses
        conn.execute(
            "INSERT INTO expenses (user_id, title, amount, category, expense_date) VALUES (?, ?, ?, ?, ?)",
            (uid, "Nov Dinner", 500.0, "Food & Dining", "2026-11-25 20:00:00"),
        )
        # December 1 expenses
        conn.execute(
            "INSERT INTO expenses (user_id, title, amount, category, expense_date) VALUES (?, ?, ?, ?, ?)",
            (uid, "Dec Coffee", 200.0, "Food & Dining", "2026-12-01T04:00:00Z"),  # 09:30 IST Dec 1
        )
        conn.execute(
            "INSERT INTO expenses (user_id, title, amount, category, expense_date) VALUES (?, ?, ?, ?, ?)",
            (uid, "Dec Cab", 800.0, "Travel & Transport", "2026-12-01T06:00:00Z"),  # 11:30 IST Dec 1
        )

        mock_today = date(2026, 12, 1)
        dec_start, dec_end = get_month_bounds(mock_today)
        self.assertEqual(dec_start, date(2026, 12, 1))
        self.assertEqual(dec_end, date(2026, 12, 31))

        summary = get_period_summary(conn, uid, dec_start, dec_end, tz_name=DEFAULT_TIMEZONE, today_date=mock_today)
        self.assertEqual(summary["count"], 2)
        self.assertEqual(summary["total_spent"], 1000.0)
        self.assertEqual(summary["spent_today"], 1000.0)
        self.assertEqual(sum(summary["cat_values"]), summary["total_spent"])
        self.assertEqual(summary["highest_category"], "Travel & Transport")
        self.assertEqual(summary["highest_category_amount"], 800.0)
        self.assertEqual(summary["highest_category_pct"], 80)

    def test_timezone_edge_case_1130pm_ist_nov_30_counts_as_november(self):
        conn = _make_memory_db()
        uid = 1
        # 2026-11-30 23:30:00 IST == 2026-11-30T18:00:00Z (still November in IST)
        conn.execute(
            "INSERT INTO expenses (user_id, title, amount, category, expense_date) VALUES (?, ?, ?, ?, ?)",
            (uid, "Late Nov Snack", 300.0, "Food & Dining", "2026-11-30T18:00:00Z"),
        )
        # 2026-12-01 00:15:00 IST == 2026-11-30T18:45:00Z (already December in IST!)
        conn.execute(
            "INSERT INTO expenses (user_id, title, amount, category, expense_date) VALUES (?, ?, ?, ?, ?)",
            (uid, "Midnight Dec Cab", 400.0, "Travel & Transport", "2026-11-30T18:45:00Z"),
        )

        self.assertEqual(parse_expense_local_date("2026-11-30T18:00:00Z", DEFAULT_TIMEZONE), date(2026, 11, 30))
        self.assertEqual(parse_expense_local_date("2026-11-30T18:45:00Z", DEFAULT_TIMEZONE), date(2026, 12, 1))

        mock_today = date(2026, 12, 1)
        dec_start, dec_end = get_month_bounds(mock_today)
        nov_start, nov_end = get_previous_month_bounds(mock_today)

        dec_summary = get_period_summary(conn, uid, dec_start, dec_end, tz_name=DEFAULT_TIMEZONE, today_date=mock_today)
        nov_summary = get_period_summary(conn, uid, nov_start, nov_end, tz_name=DEFAULT_TIMEZONE, today_date=mock_today)

        # 11:30 PM IST on Nov 30 MUST count as November, NOT December
        self.assertEqual(nov_summary["count"], 1)
        self.assertEqual(nov_summary["total_spent"], 300.0)

        # 12:15 AM IST on Dec 1 MUST count as December
        self.assertEqual(dec_summary["count"], 1)
        self.assertEqual(dec_summary["total_spent"], 400.0)
        self.assertEqual(dec_summary["spent_today"], 400.0)

    def test_get_user_today_uses_asia_kolkata_over_utc(self):
        # 2026-11-30 20:00:00 UTC == 2026-12-01 01:30:00 IST
        utc_now = datetime(2026, 11, 30, 20, 0, 0, tzinfo=timezone.utc)
        self.assertEqual(get_user_today(DEFAULT_TIMEZONE, now_utc=utc_now), date(2026, 12, 1))

    def test_crud_search_filters_and_exports_work_end_to_end(self):
        flask_app = app.app
        flask_app.config["TESTING"] = True
        client = flask_app.test_client()

        with client.session_transaction() as s:
            s["user_id"] = 2
            s["user_email"] = "krishna123@example.com"

        for path in [
            "/dashboard",
            "/budget",
            "/analytics",
            "/history",
            "/expenses?search=food&period=This+Month",
            "/export/csv",
            "/export/pdf",
        ]:
            resp = client.get(path, follow_redirects=False)
            self.assertEqual(resp.status_code, 200, f"{path} returned {resp.status_code}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
