import unittest
from datetime import date, timedelta
import app
from app import advance_subscription_due_date, process_user_subscriptions
from financial_analytics import compute_financial_health_score


class TestBudgetAndSubscriptions(unittest.TestCase):
    def test_budget_math_remaining_and_overrun(self):
        # Under budget
        ok_res = compute_financial_health_score(
            monthly_budget=10000.0,
            total_expenses=6000.0,
            total_income=20000.0,
            mrc_total=1000.0,
            recent_daily_totals=[200, 200, 200, 200],
        )
        budget_comp = next(b for b in ok_res["breakdown"] if b["key"] == "budget")
        self.assertEqual(budget_comp["score"], 25)

        # Over budget
        over_res = compute_financial_health_score(
            monthly_budget=10000.0,
            total_expenses=15000.0,
            total_income=20000.0,
            mrc_total=1000.0,
            recent_daily_totals=[500, 500, 500, 500],
        )
        over_comp = next(b for b in over_res["breakdown"] if b["key"] == "budget")
        self.assertLess(over_comp["score"], 15)

    def test_subscription_rollover_cycles(self):
        today = date.today()
        # Overdue monthly subscription rolls forward past today
        old_due = (today - timedelta(days=65)).strftime("%Y-%m-%d")
        rolled_m = advance_subscription_due_date(old_due, "monthly")
        self.assertGreater(rolled_m, today.strftime("%Y-%m-%d"))

        # Weekly rollover
        today_str = today.strftime("%Y-%m-%d")
        rolled_w = advance_subscription_due_date(today_str, "weekly")
        self.assertEqual(rolled_w, (today + timedelta(days=7)).strftime("%Y-%m-%d"))

        # Yearly rollover
        rolled_y = advance_subscription_due_date(today_str, "yearly")
        self.assertEqual(rolled_y[:4], str(today.year + 1))

    def test_subscription_status_evaluation(self):
        today = date.today()
        raw = [
            {"id": 1, "name": "OverdueSub", "amount": 500, "billing_cycle": "monthly", "status": "active", "next_due_date": (today - timedelta(days=3)).strftime("%Y-%m-%d")},
            {"id": 2, "name": "TodaySub", "amount": 200, "billing_cycle": "monthly", "status": "active", "next_due_date": today.strftime("%Y-%m-%d")},
            {"id": 3, "name": "UpcomingSub", "amount": 300, "billing_cycle": "monthly", "status": "active", "next_due_date": (today + timedelta(days=4)).strftime("%Y-%m-%d")},
        ]
        subs, mrc, annual, active_cnt, next_due = process_user_subscriptions(raw)
        self.assertEqual(active_cnt, 3)
        self.assertEqual(mrc, 1000.0)
        self.assertEqual(annual, 12000.0)
        self.assertEqual(next_due["name"], "OverdueSub")
        self.assertEqual(next_due["due_status"], "overdue")
        statuses = {s["name"]: s["due_status"] for s in subs}
        self.assertEqual(statuses["TodaySub"], "due_today")
        self.assertEqual(statuses["UpcomingSub"], "upcoming")

    def test_openapi_docs_and_v1_auth_guard(self):
        flask_app = app.app
        flask_app.config["TESTING"] = True
        client = flask_app.test_client()

        r_spec = client.get("/api/openapi.json")
        self.assertEqual(r_spec.status_code, 200)
        spec = r_spec.get_json()
        self.assertEqual(spec["openapi"], "3.0.3")
        self.assertIn("/api/v1/expenses", spec["paths"])

        r_docs = client.get("/api/docs")
        self.assertEqual(r_docs.status_code, 200)
        self.assertIn("SwaggerUIBundle", r_docs.get_data(as_text=True))

        r_unauth = client.get("/api/v1/summary")
        self.assertEqual(r_unauth.status_code, 401)


if __name__ == "__main__":
    unittest.main(verbosity=2)
