"""
Idempotent demo data seeder for SpendWise.
Creates a demo user with ~3 months of realistic expenses, income, two accounts,
one subscription, one savings goal (with contributions), and one split group.

Refuses to run if non-demo users already exist unless --force is passed.
"""
import argparse
import os
import sys
from datetime import timedelta

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from avatars import get_avatar_for_user
from database import get_db, hash_pw, sync_account_balance, transaction
from period_summary import DEFAULT_TIMEZONE, get_user_today

DEFAULT_DEMO_EMAIL = "demo@spendwise.local"

DEFAULT_CATEGORIES = [
    ("Food & Dining", "utensils", "#f97316", 8000.00),
    ("Shopping", "shopping-bag", "#ec4899", 6000.00),
    ("Transport", "car", "#3b82f6", 4000.00),
    ("Bills & Utilities", "receipt", "#10b981", 7000.00),
    ("Entertainment", "film", "#8b5cf6", 3000.00),
    ("Education", "graduation-cap", "#6366f1", 0.00),
    ("Health", "heart-pulse", "#ef4444", 3000.00),
    ("Others", "layer-group", "#64748b", 2000.00),
]

DEFAULT_PAYMENT_METHODS = [
    ("UPI", "mobile-screen"),
    ("Cash", "money-bill-wave"),
    ("Debit Card", "credit-card"),
    ("Credit Card", "credit-card"),
    ("Bank Transfer", "landmark"),
    ("Others", "ellipsis"),
]


def _delete_user_cascade(conn, uid: int):
    conn.execute("DELETE FROM split_shares WHERE split_expense_id IN (SELECT id FROM split_expenses WHERE user_id = %s)", (uid,))
    conn.execute("DELETE FROM split_expenses WHERE user_id = %s", (uid,))
    conn.execute("DELETE FROM split_settlements WHERE user_id = %s", (uid,))
    conn.execute("DELETE FROM split_members WHERE group_id IN (SELECT id FROM split_groups WHERE user_id = %s)", (uid,))
    conn.execute("DELETE FROM split_groups WHERE user_id = %s", (uid,))
    conn.execute("DELETE FROM receipts WHERE user_id = %s", (uid,))
    conn.execute("DELETE FROM category_training_data WHERE user_id = %s", (uid,))
    conn.execute("DELETE FROM ai_chat_messages WHERE user_id = %s", (uid,))
    conn.execute("DELETE FROM ai_rate_limits WHERE user_id = %s", (uid,))
    conn.execute("DELETE FROM transfers WHERE user_id = %s", (uid,))
    conn.execute("DELETE FROM income WHERE user_id = %s", (uid,))
    conn.execute("DELETE FROM expenses WHERE user_id = %s", (uid,))
    conn.execute("DELETE FROM accounts WHERE user_id = %s", (uid,))
    conn.execute("DELETE FROM savings_contributions WHERE user_id = %s", (uid,))
    conn.execute("DELETE FROM savings_goals WHERE user_id = %s", (uid,))
    conn.execute("DELETE FROM subscriptions WHERE user_id = %s", (uid,))
    conn.execute("DELETE FROM notifications WHERE user_id = %s", (uid,))
    conn.execute("DELETE FROM categories WHERE user_id = %s", (uid,))
    conn.execute("DELETE FROM payment_methods WHERE user_id = %s", (uid,))
    conn.execute("DELETE FROM user_sessions WHERE user_id = %s", (uid,))
    conn.execute("DELETE FROM audit_logs WHERE user_id = %s", (uid,))
    conn.execute("DELETE FROM api_keys WHERE user_id = %s", (uid,))
    conn.execute("DELETE FROM users WHERE id = %s", (uid,))


def seed_demo(conn, demo_email: str = DEFAULT_DEMO_EMAIL, password: str | None = None, force: bool = False) -> dict:
    """
    Seeds realistic demo data for `demo_email` inside a single transaction.
    Raises RuntimeError if non-demo users exist and `force` is False.
    """
    email = (demo_email or DEFAULT_DEMO_EMAIL).strip().lower()
    other_users = conn.execute(
        "SELECT COUNT(*) FROM users WHERE LOWER(email) <> LOWER(%s)",
        (email,),
    ).fetchone()[0]
    if int(other_users or 0) > 0 and not force:
        raise RuntimeError(
            f"Refusing to seed: {other_users} existing non-demo user(s) found. Pass --force to override."
        )

    pw_plain = password or os.environ.get("DEMO_USER_PASSWORD") or "DemoPass#2026"
    pw_hash = hash_pw(pw_plain)
    avatar = get_avatar_for_user("Demo User", email)
    today = get_user_today(DEFAULT_TIMEZONE)

    with transaction(conn):
        existing = conn.execute(
            "SELECT id FROM users WHERE LOWER(email) = LOWER(%s)",
            (email,),
        ).fetchone()
        if existing:
            _delete_user_cascade(conn, existing["id"])

        uid = conn.execute(
            """
            INSERT INTO users (name, email, password_hash, monthly_budget, currency, theme, avatar)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            RETURNING id
            """,
            ("Demo User", email, pw_hash, 35000.00, "₹", "dark", avatar),
        ).fetchone()["id"]

        for cname, cicon, ccolor, climit in DEFAULT_CATEGORIES:
            conn.execute(
                "INSERT INTO categories (user_id, name, icon, color, budget_limit) VALUES (%s, %s, %s, %s, %s)",
                (uid, cname, cicon, ccolor, climit),
            )

        for pname, picon in DEFAULT_PAYMENT_METHODS:
            conn.execute(
                "INSERT INTO payment_methods (user_id, name, icon) VALUES (%s, %s, %s)",
                (uid, pname, picon),
            )

        bank_id = conn.execute(
            """
            INSERT INTO accounts (user_id, name, type, opening_balance, current_balance, is_default)
            VALUES (%s, %s, %s, %s, %s, %s)
            RETURNING id
            """,
            (uid, "Primary Bank Account", "Bank", 45000.00, 45000.00, True),
        ).fetchone()["id"]

        wallet_id = conn.execute(
            """
            INSERT INTO accounts (user_id, name, type, opening_balance, current_balance, is_default)
            VALUES (%s, %s, %s, %s, %s, %s)
            RETURNING id
            """,
            (uid, "UPI Wallet", "Wallet", 5000.00, 5000.00, False),
        ).fetchone()["id"]

        # ~3 months of income (3 monthly salaries + 1 freelance payout)
        income_items = [
            ("Monthly Salary", 65000.00, "Salary", (today - timedelta(days=75)).strftime("%Y-%m-%d")),
            ("Monthly Salary", 65000.00, "Salary", (today - timedelta(days=45)).strftime("%Y-%m-%d")),
            ("Freelance UI Audit", 12000.00, "Freelance", (today - timedelta(days=25)).strftime("%Y-%m-%d")),
            ("Monthly Salary", 65000.00, "Salary", (today - timedelta(days=15)).strftime("%Y-%m-%d")),
        ]
        for title, amt, src, idate in income_items:
            conn.execute(
                """
                INSERT INTO income (user_id, title, amount, source, income_date, notes, account_id)
                VALUES (%s, %s, %s, %s, %s, %s, %s)
                """,
                (uid, title, amt, src, idate, "Demo seeded income", bank_id),
            )

        # ~3 months of realistic expenses (24 entries spanning 85 days)
        expense_templates = [
            ("Electricity Bill", 2450.00, "Bills & Utilities", "Bank Transfer", bank_id, 85),
            ("Swiggy Dinner", 420.00, "Food & Dining", "UPI", wallet_id, 81),
            ("Metro Card Recharge", 600.00, "Transport", "UPI", wallet_id, 77),
            ("BigBasket Groceries", 1850.00, "Food & Dining", "Debit Card", bank_id, 72),
            ("Broadband Internet", 999.00, "Bills & Utilities", "Bank Transfer", bank_id, 66),
            ("Uber Airport Ride", 780.00, "Transport", "UPI", wallet_id, 62),
            ("BookMyShow Tickets", 640.00, "Entertainment", "Credit Card", bank_id, 58),
            ("Pharmacy & Vitamins", 520.00, "Health", "UPI", wallet_id, 54),
            ("Electricity Bill", 2310.00, "Bills & Utilities", "Bank Transfer", bank_id, 52),
            ("Cafe Coffee Day", 310.00, "Food & Dining", "UPI", wallet_id, 48),
            ("Amazon Headphones", 2499.00, "Shopping", "Debit Card", bank_id, 43),
            ("Zomato Lunch", 360.00, "Food & Dining", "UPI", wallet_id, 39),
            ("Broadband Internet", 999.00, "Bills & Utilities", "Bank Transfer", bank_id, 35),
            ("Fuel Refill", 1500.00, "Transport", "Debit Card", bank_id, 31),
            ("DMart Groceries", 2240.00, "Food & Dining", "Debit Card", bank_id, 27),
            ("Electricity Bill", 2180.00, "Bills & Utilities", "Bank Transfer", bank_id, 22),
            ("Myntra Apparel", 1799.00, "Shopping", "Credit Card", bank_id, 18),
            ("Uber Commute", 290.00, "Transport", "UPI", wallet_id, 14),
            ("Health Checkup", 1400.00, "Health", "Debit Card", bank_id, 10),
            ("Broadband Internet", 999.00, "Bills & Utilities", "Bank Transfer", bank_id, 6),
            ("Swiggy Lunch", 385.00, "Food & Dining", "UPI", wallet_id, 3),
            ("Movie Night Snacks", 450.00, "Entertainment", "UPI", wallet_id, 1),
            ("Morning Coffee", 180.00, "Food & Dining", "UPI", wallet_id, 0),
        ]
        for title, amt, cat, pm, aid, days_ago in expense_templates:
            edate = (today - timedelta(days=days_ago)).strftime("%Y-%m-%d 12:30")
            conn.execute(
                """
                INSERT INTO expenses (user_id, title, amount, category, payment_method, expense_date, notes, account_id)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (uid, title, amt, cat, pm, edate, "Demo seeded expense", aid),
            )

        # One subscription
        sub_anchor = (today - timedelta(days=60)).strftime("%Y-%m-%d")
        conn.execute(
            """
            INSERT INTO subscriptions (user_id, name, amount, billing_cycle, next_due_date, category, payment_method, auto_log, status)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (uid, "Spotify Premium", 119.00, "monthly", sub_anchor, "Entertainment", "UPI", True, "active"),
        )

        # One savings goal + contributions
        goal_deadline = (today + timedelta(days=180)).strftime("%Y-%m-%d")
        goal_id = conn.execute(
            """
            INSERT INTO savings_goals (user_id, title, target_amount, current_amount, target_date, icon, color)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            RETURNING id
            """,
            (uid, "Emergency Fund", 100000.00, 25000.00, goal_deadline, "piggy-bank", "#10b981"),
        ).fetchone()["id"]
        conn.execute(
            "INSERT INTO savings_contributions (goal_id, user_id, amount, contribution_date, notes) VALUES (%s, %s, %s, %s, %s)",
            (goal_id, uid, 15000.00, (today - timedelta(days=30)).strftime("%Y-%m-%d"), "Initial emergency deposit"),
        )
        conn.execute(
            "INSERT INTO savings_contributions (goal_id, user_id, amount, contribution_date, notes) VALUES (%s, %s, %s, %s, %s)",
            (goal_id, uid, 10000.00, (today - timedelta(days=5)).strftime("%Y-%m-%d"), "Monthly savings top-up"),
        )

        # One split group + members + shared expense
        grp_id = conn.execute(
            "INSERT INTO split_groups (user_id, name, type) VALUES (%s, %s, %s) RETURNING id",
            (uid, "Goa Weekend Trip", "trip"),
        ).fetchone()["id"]
        m_self = conn.execute(
            "INSERT INTO split_members (user_id, group_id, name, email, is_self) VALUES (%s, %s, %s, %s, %s) RETURNING id",
            (uid, grp_id, "Demo User", email, True),
        ).fetchone()["id"]
        m_aarav = conn.execute(
            "INSERT INTO split_members (user_id, group_id, name, email, is_self) VALUES (%s, %s, %s, %s, %s) RETURNING id",
            (uid, grp_id, "Aarav", "aarav@example.com", False),
        ).fetchone()["id"]
        m_priya = conn.execute(
            "INSERT INTO split_members (user_id, group_id, name, email, is_self) VALUES (%s, %s, %s, %s, %s) RETURNING id",
            (uid, grp_id, "Priya", "priya@example.com", False),
        ).fetchone()["id"]

        split_exp_id = conn.execute(
            """
            INSERT INTO split_expenses (group_id, user_id, title, amount, paid_by_member_id, split_type, expense_date)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            RETURNING id
            """,
            (grp_id, uid, "Hotel Booking", 3000.00, m_self, "equal", (today - timedelta(days=12)).strftime("%Y-%m-%d")),
        ).fetchone()["id"]
        for mid in (m_self, m_aarav, m_priya):
            conn.execute(
                """
                INSERT INTO split_shares (user_id, split_expense_id, member_id, share_amount, share_pct)
                VALUES (%s, %s, %s, %s, %s)
                """,
                (uid, split_exp_id, mid, 1000.00, 33.33),
            )

        sync_account_balance(bank_id, conn)
        sync_account_balance(wallet_id, conn)

    return {
        "user_id": uid,
        "email": email,
        "accounts": 2,
        "expenses": len(expense_templates),
        "income": len(income_items),
        "subscriptions": 1,
        "goals": 1,
        "groups": 1,
    }


def main():
    parser = argparse.ArgumentParser(description="Seed SpendWise demo user and sample financial data.")
    parser.add_argument("--force", action="store_true", help="Allow seeding even if non-demo users already exist.")
    parser.add_argument("--email", default=DEFAULT_DEMO_EMAIL, help=f"Demo user email (default: {DEFAULT_DEMO_EMAIL}).")
    parser.add_argument("--password", default=None, help="Optional demo user password (or DEMO_USER_PASSWORD env var).")
    args = parser.parse_args()

    conn = get_db()
    try:
        summary = seed_demo(conn, demo_email=args.email, password=args.password, force=args.force)
        print(
            f"Demo seed complete for {summary['email']} (user_id={summary['user_id']}): "
            f"{summary['accounts']} accounts, {summary['expenses']} expenses, {summary['income']} income, "
            f"{summary['subscriptions']} subscription, {summary['goals']} goal, {summary['groups']} group."
        )
    except RuntimeError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        sys.exit(1)
    finally:
        conn.close()


if __name__ == "__main__":
    main()
