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


if __name__ == "__main__":
    unittest.main(verbosity=2)
