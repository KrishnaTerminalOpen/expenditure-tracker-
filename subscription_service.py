"""
SpendWise Shared Subscription Service (Bug Fix + Auto-Log)
Single source of truth for:
- Dynamic next due date calculation from anchor date (weekly / monthly / yearly, month-end safe)
- Uniform status evaluation (upcoming <=7d, due_today, overdue max 1 cycle if unpaid, active)
- Auto-logging due subscriptions
"""
import calendar
from datetime import date, datetime, timedelta


def _parse_date(val, fallback=None):
    if isinstance(val, datetime):
        return val.date()
    if isinstance(val, date):
        return val
    s = str(val or "").strip().split(" ")[0].split("T")[0]
    try:
        return datetime.strptime(s, "%Y-%m-%d").date()
    except ValueError:
        return fallback


def add_billing_cycle(anchor_day: int, current_d: date, billing_cycle: str) -> date:
    """
    Advances current_d by one billing cycle while preserving anchor_day for month-end dates (e.g. 31st).
    """
    bcycle = (billing_cycle or "monthly").strip().lower()
    if bcycle == "weekly":
        return current_d + timedelta(days=7)
    if bcycle == "yearly":
        next_y = current_d.year + 1
        max_d = calendar.monthrange(next_y, current_d.month)[1]
        return date(next_y, current_d.month, min(anchor_day, max_d))
    # Default: monthly
    month = current_d.month + 1
    year = current_d.year
    if month > 12:
        month = 1
        year += 1
    max_d = calendar.monthrange(year, month)[1]
    return date(year, month, min(anchor_day, max_d))


def compute_next_due_date(anchor_date, billing_cycle: str, today_date: date | None = None) -> date:
    """
    Computes the next due date >= today_date by adding billing cycles to anchor_date.
    """
    today = today_date or date.today()
    anchor = _parse_date(anchor_date, fallback=today)
    anchor_day = anchor.day
    cur = anchor
    while cur < today:
        cur = add_billing_cycle(anchor_day, cur, billing_cycle)
    return cur


def advance_one_cycle(anchor_date, billing_cycle: str, today_date: date | None = None) -> str:
    """
    Rolls the due date strictly past today_date by at least one billing cycle (used after logging expense).
    """
    today = today_date or date.today()
    anchor = _parse_date(anchor_date, fallback=today)
    anchor_day = anchor.day
    cur = add_billing_cycle(anchor_day, anchor, billing_cycle)
    while cur <= today:
        cur = add_billing_cycle(anchor_day, cur, billing_cycle)
    return cur.strftime("%Y-%m-%d")


def _cycle_days(billing_cycle: str) -> int:
    b = (billing_cycle or "monthly").strip().lower()
    if b == "weekly":
        return 7
    if b == "yearly":
        return 365
    return 31


def _is_cycle_paid(sub_dict: dict, cycle_due: date, user_expenses: list | None) -> bool:
    """Checks if last_paid_date or an expense matching this subscription exists on/after cycle_due."""
    last_paid = _parse_date(sub_dict.get("last_paid_date"))
    if last_paid and last_paid >= cycle_due:
        return True

    sub_name = (sub_dict.get("name") or "").strip().lower()
    if not sub_name or not user_expenses:
        return False

    for exp in user_expenses:
        exp_date = _parse_date(exp.get("expense_date") if isinstance(exp, dict) else exp["expense_date"])
        if not exp_date or exp_date < cycle_due:
            continue
        title = str((exp.get("title") if isinstance(exp, dict) else exp["title"]) or "").lower()
        notes = str((exp.get("notes") if isinstance(exp, dict) else exp["notes"]) or "").lower()
        if sub_name in title or (sub_name in notes and "subscription" in notes):
            return True
    return False


def process_user_subscriptions(raw_subs, user_expenses=None, today_date: date | None = None):
    """
    Shared helper used across Dashboard, Subscriptions, Insights, and Notifications.
    Evaluates each subscription dynamically from its anchor date and paid status:
      - overdue: current cycle's due date passed (< 1 cycle ago) AND no expense logged in that cycle
      - due_today: next due date == today
      - upcoming: next due date within 1..7 days
      - future (Active): otherwise, display 'Next due YYYY-MM-DD'
    """
    today = today_date or date.today()
    subs = []
    monthly_cost = 0.0
    annual_cost = 0.0
    active_count = 0

    for r in raw_subs:
        d = dict(r)
        amt = float(d.get("amount") or 0.0)
        bcycle = (d.get("billing_cycle") or "monthly").lower()
        status = (d.get("status") or "active").lower()

        if status == "active":
            active_count += 1
            if bcycle == "yearly":
                monthly_cost += amt / 12.0
                annual_cost += amt
            elif bcycle == "weekly":
                monthly_cost += amt * 4.33
                annual_cost += amt * 52
            else:
                monthly_cost += amt
                annual_cost += amt * 12

        anchor = _parse_date(d.get("next_due_date"), fallback=today)
        next_due = compute_next_due_date(anchor, bcycle, today_date=today)
        days_since_anchor = (today - anchor).days
        max_cycle = _cycle_days(bcycle)

        # Overdue ONLY if anchor is within the current unpaid cycle (< 1 cycle old) and unpaid
        if status == "active" and 0 < days_since_anchor < max_cycle and not _is_cycle_paid(d, anchor, user_expenses):
            effective_due = anchor
            days_until = -days_since_anchor
            due_status = "overdue"
            status_label = f"Overdue by {days_since_anchor} day{'s' if days_since_anchor != 1 else ''}"
        else:
            # Current cycle is paid or anchor rolled forward to next_due >= today
            if next_due == today and _is_cycle_paid(d, next_due, user_expenses):
                next_due = add_billing_cycle(anchor.day, next_due, bcycle)
            effective_due = next_due
            days_until = (effective_due - today).days
            if days_until == 0:
                due_status = "due_today"
                status_label = "Due today"
            elif 1 <= days_until <= 7:
                due_status = "upcoming"
                status_label = f"Upcoming in {days_until} day{'s' if days_until != 1 else ''}"
            else:
                due_status = "future"
                status_label = f"Next due {effective_due.strftime('%Y-%m-%d')}"

        d["next_due_date"] = effective_due.strftime("%Y-%m-%d")
        d["days_until"] = days_until
        d["due_status"] = due_status
        d["status_label"] = status_label
        subs.append(d)

    active_subs = [s for s in subs if (s.get("status") or "").lower() == "active"]

    def urgency_key(s):
        st = s["due_status"]
        if st == "overdue":
            return (0, s["days_until"])
        if st == "due_today":
            return (1, 0)
        if st == "upcoming":
            return (2, s["days_until"])
        return (3, s["days_until"])

    next_due_sub = min(active_subs, key=urgency_key) if active_subs else None
    return subs, round(monthly_cost, 2), round(annual_cost, 2), active_count, next_due_sub
