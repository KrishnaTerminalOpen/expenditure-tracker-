import unittest
from datetime import date, timedelta
import app
from app import advance_subscription_due_date, process_user_subscriptions
from financial_analytics import compute_financial_health_score
from subscription_service import (
    add_billing_cycle,
    advance_one_cycle,
    compute_next_due_date,
    process_user_subscriptions as service_process_subs,
)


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

    def test_subscription_month_end_dates(self):
        # 31st -> Feb 28 -> Mar 31 (preserving anchor day 31)
        d1 = add_billing_cycle(31, date(2026, 1, 31), "monthly")
        self.assertEqual(d1, date(2026, 2, 28))
        d2 = add_billing_cycle(31, d1, "monthly")
        self.assertEqual(d2, date(2026, 3, 31))

        # compute_next_due_date from Jan 31 with today = Mar 15 -> Mar 31
        next_d = compute_next_due_date("2026-01-31", "monthly", today_date=date(2026, 3, 15))
        self.assertEqual(next_d, date(2026, 3, 31))

    def test_subscription_stale_anchor_date_rolls_forward(self):
        # Netflix stale anchor 2026-02-12 on today 2026-12-01 -> 2026-12-12, NOT overdue 292d
        raw = [
            {
                "id": 10,
                "name": "Netflix",
                "amount": 199,
                "billing_cycle": "monthly",
                "status": "active",
                "next_due_date": "2026-02-12",
            }
        ]
        subs, mrc, annual, active_cnt, next_due = service_process_subs(raw, today_date=date(2026, 12, 1))
        self.assertEqual(len(subs), 1)
        self.assertEqual(subs[0]["next_due_date"], "2026-12-12")
        self.assertEqual(subs[0]["due_status"], "future")
        self.assertEqual(subs[0]["status_label"], "Next due 2026-12-12")

    def test_subscription_paid_vs_unpaid_current_cycle(self):
        today = date(2026, 12, 1)
        raw = [
            {
                "id": 11,
                "name": "Spotify",
                "amount": 119,
                "billing_cycle": "monthly",
                "status": "active",
                "next_due_date": "2026-11-28",
            }
        ]
        # Unpaid: 3 days overdue for current cycle only
        unpaid_subs, _, _, _, _ = service_process_subs(raw, user_expenses=[], today_date=today)
        self.assertEqual(unpaid_subs[0]["due_status"], "overdue")
        self.assertEqual(unpaid_subs[0]["days_until"], -3)
        self.assertEqual(unpaid_subs[0]["status_label"], "Overdue by 3 days")

        # Paid via matching expense in current cycle -> rolls forward to 2026-12-28
        expenses = [
            {"id": 101, "title": "Spotify Monthly", "amount": 119, "expense_date": "2026-11-28"}
        ]
        paid_subs, _, _, _, _ = service_process_subs(raw, user_expenses=expenses, today_date=today)
        self.assertEqual(paid_subs[0]["next_due_date"], "2026-12-28")
        self.assertEqual(paid_subs[0]["due_status"], "future")

        # Paid via last_paid_date -> rolls forward to 2026-12-28
        raw_paid = [dict(raw[0], last_paid_date="2026-11-28")]
        paid_subs_2, _, _, _, _ = service_process_subs(raw_paid, user_expenses=[], today_date=today)
        self.assertEqual(paid_subs_2[0]["next_due_date"], "2026-12-28")
        self.assertEqual(paid_subs_2[0]["due_status"], "future")


if __name__ == "__main__":
    unittest.main(verbosity=2)
