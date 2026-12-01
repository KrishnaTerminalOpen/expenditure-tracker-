import unittest
from datetime import date, timedelta
from financial_analytics import (
    compute_month_end_forecast,
    detect_spending_anomalies,
    compute_financial_health_score,
)


class TestFinancialAnalytics(unittest.TestCase):
    def test_forecast_falls_back_to_simple_under_30_days(self):
        today = date(2026, 11, 15)
        history = [
            ("2026-11-05", 500),
            ("2026-11-10", 1000),
            ("2026-11-14", 1500),
        ]
        res = compute_month_end_forecast(history, current_month_total=3000, monthly_budget=5000, today_date=today)
        self.assertEqual(res["method"], "simple_average")
        self.assertEqual(res["projected_month_end"], 6000.0)
        self.assertLessEqual(res["forecast_low"], res["projected_month_end"])
        self.assertGreaterEqual(res["forecast_high"], res["projected_month_end"])
        self.assertIsNotNone(res["exceed_day"])
        self.assertIn("around day", res["exceed_warning"])

    def test_forecast_uses_day_of_week_with_30_plus_days(self):
        today = date(2026, 11, 15)
        # Build 45 days of data with higher weekend spending
        history = []
        for i in range(45):
            d = today - timedelta(days=i)
            amt = 1200.0 if d.weekday() in (5, 6) else 200.0
            history.append((d.strftime("%Y-%m-%d"), amt))

        res = compute_month_end_forecast(history, current_month_total=7000, monthly_budget=15000, today_date=today)
        self.assertEqual(res["method"], "day_of_week")
        self.assertGreaterEqual(res["span_days"], 30)
        self.assertGreater(res["projected_month_end"], 7000.0)
        self.assertLessEqual(res["forecast_low"], res["projected_month_end"])
        self.assertGreaterEqual(res["forecast_high"], res["projected_month_end"])

    def test_detect_category_spike_and_duplicate_and_new_large_merchant(self):
        today = date(2026, 11, 20)
        rows = [
            # Normal Food & Dining transactions (5 baseline items ~200-250)
            {"title": "Swiggy", "amount": 200, "category": "Food & Dining", "expense_date": "2026-10-05"},
            {"title": "Swiggy", "amount": 220, "category": "Food & Dining", "expense_date": "2026-10-12"},
            {"title": "Zomato", "amount": 210, "category": "Food & Dining", "expense_date": "2026-10-18"},
            {"title": "Cafe", "amount": 230, "category": "Food & Dining", "expense_date": "2026-10-25"},
            {"title": "Swiggy", "amount": 240, "category": "Food & Dining", "expense_date": "2026-11-02"},
            # Huge spike in Food & Dining
            {"title": "Luxury Banquet", "amount": 4500, "category": "Food & Dining", "expense_date": "2026-11-18"},
            # Duplicate charge within 1 day
            {"title": "Metro Card", "amount": 500, "category": "Transport", "expense_date": "2026-11-15"},
            {"title": "Metro Card", "amount": 500, "category": "Transport", "expense_date": "2026-11-16"},
            # Large new merchant
            {"title": "Apple Store Online", "amount": 12000, "category": "Shopping", "expense_date": "2026-11-19"},
        ]

        anomalies = detect_spending_anomalies(rows, today_date=today)
        types = {a["type"] for a in anomalies}
        self.assertIn("category_spike", types)
        self.assertIn("duplicate_charge", types)
        self.assertIn("new_large_merchant", types)

    def test_financial_health_score_bounds_and_tips(self):
        fhs = compute_financial_health_score(
            monthly_budget=20000,
            total_expenses=12000,
            total_income=50000,
            mrc_total=2000,
            recent_daily_totals=[400, 450, 380, 420, 410],
        )
        self.assertGreaterEqual(fhs["score"], 0)
        self.assertLessEqual(fhs["score"], 100)
        self.assertEqual(len(fhs["breakdown"]), 4)
        self.assertEqual(len(fhs["tips"]), 3)

    def test_forecast_day_1_with_one_expense(self):
        today = date(2026, 12, 1)
        history = [("2026-12-01", 1155.0)]
        # Without prior month history -> insufficient data, never 35,805 overrun alarm
        res = compute_month_end_forecast(history, current_month_total=1155.0, monthly_budget=25000.0, today_date=today)
        self.assertTrue(res["insufficient_data"])
        self.assertIsNone(res["projected_month_end"])
        self.assertEqual(res["status_label"], "Not enough data yet")
        self.assertIsNone(res["exceed_warning"])

        # With prior month history (Nov daily avg = 300/day -> 9000/30) -> blended, realistic projection
        history_with_prev = history + [("2026-11-10", 4500.0), ("2026-11-20", 4500.0)]
        res_blended = compute_month_end_forecast(
            history_with_prev, current_month_total=1155.0, monthly_budget=25000.0, today_date=today
        )
        self.assertFalse(res_blended["insufficient_data"])
        self.assertEqual(res_blended["method"], "blended_average")
        self.assertLess(res_blended["projected_month_end"], 25000.0)
        self.assertEqual(res_blended["status_label"], "On track")

    def test_forecast_mid_month_with_upcoming_subscription(self):
        today = date(2026, 12, 15)
        history = [("2026-12-01", 1500.0), ("2026-12-08", 1500.0), ("2026-12-15", 1500.0)]
        subs = [
            {"name": "Netflix", "amount": 500.0, "status": "active", "next_due_date": "2026-12-20"},
            {"name": "JanSub", "amount": 999.0, "status": "active", "next_due_date": "2027-01-05"},
        ]
        # 4500 / 15 = 300/day; 16 days remaining -> 4500 + 300*16 + 500 = 9800
        res = compute_month_end_forecast(
            history, current_month_total=4500.0, monthly_budget=15000.0, today_date=today, upcoming_subscriptions=subs
        )
        self.assertEqual(res["upcoming_subs_total"], 500.0)
        self.assertEqual(res["projected_month_end"], 9800.0)
        self.assertEqual(res["status_label"], "On track")

    def test_forecast_month_end(self):
        today = date(2026, 12, 31)
        history = [(f"2026-12-{d:02d}", 200.0) for d in range(1, 32)]
        res = compute_month_end_forecast(history, current_month_total=6200.0, monthly_budget=10000.0, today_date=today)
        self.assertEqual(res["days_remaining"], 0)
        self.assertEqual(res["projected_month_end"], 6200.0)
        self.assertEqual(res["status_label"], "On track")

    def test_forecast_zero_data(self):
        today = date(2026, 12, 10)
        res = compute_month_end_forecast([], current_month_total=0.0, monthly_budget=25000.0, today_date=today)
        self.assertTrue(res["insufficient_data"])
        self.assertIsNone(res["projected_month_end"])
        self.assertEqual(res["status_label"], "Not enough data yet")
        self.assertIsNone(res["exceed_warning"])

    def test_forecast_high_spend_overrun_risk(self):
        today = date(2026, 12, 10)
        history = [(f"2026-12-{d:02d}", 1000.0) for d in range(1, 11)]
        # 10000 / 10 = 1000/day; 21 days left -> 31000 > 20000 budget -> exceeds around day 21
        res = compute_month_end_forecast(history, current_month_total=10000.0, monthly_budget=20000.0, today_date=today)
        self.assertFalse(res["insufficient_data"])
        self.assertEqual(res["status_label"], "Budget Overrun Risk")
        self.assertEqual(res["projected_month_end"], 31000.0)
        self.assertEqual(res["exceed_day"], 21)
        self.assertIn("day 21", res["exceed_warning"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
