"""
SpendWise AI Assistant Service (Module 2)
Provides LLM function-calling over strictly scoped, parameterized backend queries.
Never allows raw SQL from the model. Expense creation always returns a confirmation draft.
"""
import os
import re
import json
import time
import calendar
from datetime import datetime, date, timedelta
import requests
from categorizer import SmartCategorizer
from period_summary import DEFAULT_TIMEZONE, get_user_today, parse_expense_local_date

RATE_LIMIT_PER_MINUTE = 15
RATE_LIMIT_PER_DAY = 100


def _sanitize_date_str(val, default_str):
    """Ensure YYYY-MM-DD format; fallback to default_str if invalid."""
    if not val or not isinstance(val, str):
        return default_str
    s = val.strip()[:10]
    try:
        datetime.strptime(s, "%Y-%m-%d")
        return s
    except ValueError:
        return default_str


def _is_pg_conn(conn) -> bool:
    return hasattr(conn, "_pg_conn") or type(conn).__name__ == "PgConnectionWrapper"


def check_and_record_rate_limit(conn, user_id):
    """
    Enforces per-user sliding-window rate limits in the database.
    Returns (allowed: bool, error_message: str | None).
    """
    is_pg = _is_pg_conn(conn)
    if is_pg:
        try:
            conn.execute("DELETE FROM ai_rate_limits WHERE created_at < NOW() - INTERVAL '24 hours'")
        except Exception:
            pass

        min_count = conn.execute(
            "SELECT COUNT(*) FROM ai_rate_limits WHERE user_id = %s AND created_at >= NOW() - INTERVAL '1 minute'",
            (user_id,),
        ).fetchone()[0]

        if min_count >= RATE_LIMIT_PER_MINUTE:
            return False, f"Rate limit reached ({RATE_LIMIT_PER_MINUTE} messages/minute). Please wait a moment and try again."

        day_count = conn.execute(
            "SELECT COUNT(*) FROM ai_rate_limits WHERE user_id = %s AND created_at >= NOW() - INTERVAL '24 hours'",
            (user_id,),
        ).fetchone()[0]

        if day_count >= RATE_LIMIT_PER_DAY:
            return False, f"Daily AI limit reached ({RATE_LIMIT_PER_DAY} messages/day). Please try again tomorrow."

        conn.execute(
            "INSERT INTO ai_rate_limits (user_id) VALUES (%s)",
            (user_id,),
        )
        conn.commit()
        return True, None

    now = int(time.time())
    one_min_ago = now - 60
    one_day_ago = now - 86400

    # Clean up entries older than 24h to keep table small
    try:
        conn.execute("DELETE FROM ai_rate_limits WHERE created_at < %s", (one_day_ago,))
    except Exception:
        pass

    min_count = conn.execute(
        "SELECT COUNT(*) FROM ai_rate_limits WHERE user_id = %s AND created_at >= %s",
        (user_id, one_min_ago),
    ).fetchone()[0]

    if min_count >= RATE_LIMIT_PER_MINUTE:
        return False, f"Rate limit reached ({RATE_LIMIT_PER_MINUTE} messages/minute). Please wait a moment and try again."

    day_count = conn.execute(
        "SELECT COUNT(*) FROM ai_rate_limits WHERE user_id = %s AND created_at >= %s",
        (user_id, one_day_ago),
    ).fetchone()[0]

    if day_count >= RATE_LIMIT_PER_DAY:
        return False, f"Daily AI limit reached ({RATE_LIMIT_PER_DAY} messages/day). Please try again tomorrow."

    conn.execute(
        "INSERT INTO ai_rate_limits (user_id, created_at) VALUES (%s, %s)",
        (user_id, now),
    )
    conn.commit()
    return True, None


# ==========================================
# PREDEFINED BACKEND TOOL FUNCTIONS
# ==========================================

def tool_get_spending_summary(conn, user_id, start_date=None, end_date=None, category=None):
    """Aggregates total spending, count, and category breakdown for a date range."""
    today = get_user_today(DEFAULT_TIMEZONE)
    default_start = today.replace(day=1).strftime("%Y-%m-%d")
    default_end = today.strftime("%Y-%m-%d")

    s_date = _sanitize_date_str(start_date, default_start)
    e_date = _sanitize_date_str(end_date, default_end)
    s_dt = datetime.strptime(s_date, "%Y-%m-%d").date()
    e_dt = datetime.strptime(e_date, "%Y-%m-%d").date()

    sql = "SELECT amount, category, expense_date FROM expenses WHERE user_id = %s"
    params = [user_id]
    if category and isinstance(category, str) and category.strip():
        sql += " AND LOWER(category) = LOWER(%s)"
        params.append(category.strip())

    rows = conn.execute(sql, params).fetchall()
    total_amt = 0.0
    cnt = 0
    cat_agg = {}
    for r in rows:
        d = parse_expense_local_date(r["expense_date"], DEFAULT_TIMEZONE)
        if not d or d < s_dt or d > e_dt:
            continue
        amt = float(r["amount"] or 0.0)
        cat = r["category"] or "Other"
        total_amt += amt
        cnt += 1
        bucket = cat_agg.setdefault(cat, {"total": 0.0, "count": 0})
        bucket["total"] += amt
        bucket["count"] += 1

    total_amt = round(total_amt, 2)
    by_category = sorted(
        [
            {"category": k, "total": round(v["total"], 2), "count": v["count"]}
            for k, v in cat_agg.items()
        ],
        key=lambda x: x["total"],
        reverse=True,
    )[:8]

    return {
        "start_date": s_date,
        "end_date": e_date,
        "category_filter": category or "All",
        "total_spent": total_amt,
        "transaction_count": cnt,
        "average_transaction": round(total_amt / cnt, 2) if cnt > 0 else 0.0,
        "by_category": by_category,
    }


def tool_list_expenses(
    conn,
    user_id,
    start_date=None,
    end_date=None,
    category=None,
    payment_method=None,
    search=None,
    sort_by="date_desc",
    limit=10,
):
    """Returns a minimal, capped list of matching expenses for the user."""
    try:
        safe_limit = max(1, min(int(limit or 10), 25))
    except (ValueError, TypeError):
        safe_limit = 10

    sql = """
        SELECT e.id, e.title, e.amount, e.category, e.payment_method,
               e.expense_date, a.name AS account_name
        FROM expenses e
        LEFT JOIN accounts a ON e.account_id = a.id
        WHERE e.user_id = %s
    """
    params = [user_id]

    s_dt = None
    if start_date:
        s_date = _sanitize_date_str(start_date, "")
        if s_date:
            s_dt = datetime.strptime(s_date, "%Y-%m-%d").date()

    e_dt = None
    if end_date:
        e_date = _sanitize_date_str(end_date, "")
        if e_date:
            e_dt = datetime.strptime(e_date, "%Y-%m-%d").date()

    if category and isinstance(category, str) and category.strip():
        sql += " AND LOWER(e.category) = LOWER(%s)"
        params.append(category.strip())

    if payment_method and isinstance(payment_method, str) and payment_method.strip():
        sql += " AND LOWER(e.payment_method) = LOWER(%s)"
        params.append(payment_method.strip())

    if search and isinstance(search, str) and search.strip():
        wild = f"%{search.strip()}%"
        sql += " AND (e.title ILIKE %s OR e.notes ILIKE %s)"
        params.extend([wild, wild])

    order_map = {
        "date_desc": "e.expense_date DESC, e.id DESC",
        "date_asc": "e.expense_date ASC, e.id ASC",
        "amount_desc": "e.amount DESC, e.expense_date DESC",
        "amount_asc": "e.amount ASC, e.expense_date DESC",
    }
    order_clause = order_map.get(sort_by, "e.expense_date DESC, e.id DESC")
    sql += f" ORDER BY {order_clause}"

    rows = conn.execute(sql, params).fetchall()
    filtered = []
    for r in rows:
        d = parse_expense_local_date(r["expense_date"], DEFAULT_TIMEZONE)
        if s_dt and (not d or d < s_dt):
            continue
        if e_dt and (not d or d > e_dt):
            continue
        filtered.append({
            "id": r["id"],
            "title": r["title"],
            "amount": round(float(r["amount"] or 0.0), 2),
            "category": r["category"],
            "payment_method": r["payment_method"],
            "date": d.strftime("%Y-%m-%d") if d else str(r["expense_date"] or "")[:10],
            "account": r["account_name"] or "Primary Bank Account",
        })
        if len(filtered) >= safe_limit:
            break

    return {
        "count": len(filtered),
        "expenses": filtered,
    }


def tool_get_budget_status(conn, user_id):
    """Returns overall monthly budget status, pace projection, and per-category limits."""
    today = get_user_today(DEFAULT_TIMEZONE)
    curr_month = today.strftime("%Y-%m")
    month_start = today.replace(day=1)
    days_in_month = calendar.monthrange(today.year, today.month)[1]
    days_elapsed = max(1, today.day)
    days_remaining = max(0, days_in_month - today.day)

    user_row = conn.execute(
        "SELECT monthly_budget FROM users WHERE id = %s", (user_id,)
    ).fetchone()
    monthly_budget = round(float(user_row["monthly_budget"] or 0.0), 2) if user_row else 0.0

    exp_rows = conn.execute(
        "SELECT category, amount, expense_date FROM expenses WHERE user_id = %s",
        (user_id,),
    ).fetchall()
    total_spent = 0.0
    spent_by_cat = {}
    for er in exp_rows:
        d = parse_expense_local_date(er["expense_date"], DEFAULT_TIMEZONE)
        if not d or d < month_start or d > today:
            continue
        amt = float(er["amount"] or 0.0)
        total_spent += amt
        c_name = er["category"] or "Other"
        spent_by_cat[c_name] = spent_by_cat.get(c_name, 0.0) + amt

    total_spent = round(total_spent, 2)
    daily_velocity = total_spent / days_elapsed
    projected_month_end = round(daily_velocity * days_in_month, 2)
    remaining_budget = round(monthly_budget - total_spent, 2) if monthly_budget > 0 else 0.0
    percent_used = round((total_spent / monthly_budget) * 100, 1) if monthly_budget > 0 else 0.0

    cat_rows = conn.execute(
        "SELECT name, budget_limit FROM categories WHERE user_id = %s",
        (user_id,),
    ).fetchall()

    categories_status = []
    for r in cat_rows:
        limit_val = round(float(r["budget_limit"] or 0.0), 2)
        spent_val = round(float(spent_by_cat.get(r["name"], 0.0)), 2)
        if limit_val > 0 or spent_val > 0:
            categories_status.append({
                "category": r["name"],
                "spent": spent_val,
                "budget_limit": limit_val,
                "percent_used": round((spent_val / limit_val) * 100, 1) if limit_val > 0 else None,
            })
    categories_status.sort(key=lambda x: x["spent"], reverse=True)

    on_track = True
    if monthly_budget > 0 and projected_month_end > monthly_budget:
        on_track = False

    return {
        "month": curr_month,
        "monthly_budget": monthly_budget,
        "total_spent": total_spent,
        "remaining_budget": remaining_budget,
        "percent_used": percent_used,
        "days_elapsed": days_elapsed,
        "days_remaining": days_remaining,
        "daily_velocity": round(daily_velocity, 2),
        "projected_month_end": projected_month_end,
        "on_track": on_track,
        "categories": categories_status,
    }


def tool_create_expense_draft(
    conn,
    user_id,
    title,
    amount,
    category="Others",
    payment_method="UPI",
    expense_date=None,
    account_name=None,
    notes="",
):
    """
    Validates expense fields and prepares a confirmation draft.
    DOES NOT insert into the database — the user must confirm via the UI preview card.
    """
    clean_title = str(title or "").strip()[:120]
    if not clean_title:
        return {"error": "Title is required to create an expense."}

    try:
        clean_amount = round(float(amount), 2)
    except (ValueError, TypeError):
        return {"error": "Amount must be a valid positive number."}

    if clean_amount <= 0:
        return {"error": "Amount must be greater than 0."}

    # Match category to user's configured categories (case-insensitive)
    cat_rows = conn.execute("SELECT name FROM categories WHERE user_id = %s", (user_id,)).fetchall()
    valid_cats = [r["name"] for r in cat_rows] or [
        "Food & Dining", "Shopping", "Transport", "Bills & Utilities",
        "Entertainment", "Education", "Health", "Others"
    ]
    matched_cat = "Others" if "Others" in valid_cats else valid_cats[0]
    req_cat = str(category or "").strip().lower()
    for vc in valid_cats:
        if vc.lower() == req_cat or (req_cat and req_cat in vc.lower()):
            matched_cat = vc
            break

    # Match payment method
    pm_rows = conn.execute("SELECT name FROM payment_methods WHERE user_id = %s", (user_id,)).fetchall()
    valid_pms = [r["name"] for r in pm_rows] or ["UPI", "Cash", "Debit Card", "Credit Card", "Bank Transfer", "Others"]
    matched_pm = "UPI" if "UPI" in valid_pms else valid_pms[0]
    req_pm = str(payment_method or "").strip().lower()
    for vp in valid_pms:
        if vp.lower() == req_pm or (req_pm and req_pm in vp.lower()):
            matched_pm = vp
            break

    # Match account (default to primary account)
    acc_rows = conn.execute(
        "SELECT id, name, is_default FROM accounts WHERE user_id = %s ORDER BY is_default DESC, id ASC",
        (user_id,),
    ).fetchall()
    matched_acc = acc_rows[0] if acc_rows else None
    if account_name and acc_rows:
        req_acc = str(account_name).strip().lower()
        for a in acc_rows:
            if a["name"].lower() == req_acc or req_acc in a["name"].lower():
                matched_acc = a
                break

    today_str = date.today().strftime("%Y-%m-%d")
    clean_date = _sanitize_date_str(expense_date, today_str)

    draft = {
        "title": clean_title,
        "amount": clean_amount,
        "category": matched_cat,
        "payment_method": matched_pm,
        "expense_date": clean_date,
        "account_id": matched_acc["id"] if matched_acc else None,
        "account_name": matched_acc["name"] if matched_acc else "Primary Bank Account",
        "notes": str(notes or "").strip()[:200],
    }

    return {
        "requires_confirmation": True,
        "status": "pending_user_confirmation",
        "expense_draft": draft,
        "message": "Draft prepared. Present this summary concisely and ask the user to confirm using the preview card.",
    }


# ==========================================
# GEMINI TOOL DECLARATIONS & RUNNER
# ==========================================

GEMINI_TOOLS = [
    {
        "functionDeclarations": [
            {
                "name": "get_spending_summary",
                "description": "Get total spending, transaction count, and category breakdown for a date range (YYYY-MM-DD). Use for questions like 'How much did I spend on food last week?' or 'Total spent this month'.",
                "parameters": {
                    "type": "OBJECT",
                    "properties": {
                        "start_date": {"type": "STRING", "description": "Start date in YYYY-MM-DD format."},
                        "end_date": {"type": "STRING", "description": "End date in YYYY-MM-DD format."},
                        "category": {"type": "STRING", "description": "Optional category name filter (e.g. 'Food & Dining')."},
                    },
                },
            },
            {
                "name": "list_expenses",
                "description": "List matching expense transactions. Use for finding specific expenses, recent expenses, or biggest/smallest expenses (using sort_by='amount_desc').",
                "parameters": {
                    "type": "OBJECT",
                    "properties": {
                        "start_date": {"type": "STRING", "description": "Optional start date YYYY-MM-DD."},
                        "end_date": {"type": "STRING", "description": "Optional end date YYYY-MM-DD."},
                        "category": {"type": "STRING", "description": "Optional category filter."},
                        "payment_method": {"type": "STRING", "description": "Optional payment method filter (e.g. 'UPI', 'Cash')."},
                        "search": {"type": "STRING", "description": "Optional keyword to match in title or notes."},
                        "sort_by": {
                            "type": "STRING",
                            "description": "Sort order: 'date_desc', 'date_asc', 'amount_desc', or 'amount_asc'.",
                        },
                        "limit": {"type": "INTEGER", "description": "Max items to return (1-25, default 10)."},
                    },
                },
            },
            {
                "name": "get_budget_status",
                "description": "Get the user's current month overall budget, amount spent, remaining budget, projected month-end spend, and per-category budget limits.",
                "parameters": {
                    "type": "OBJECT",
                    "properties": {},
                },
            },
            {
                "name": "create_expense",
                "description": "Prepare a new expense draft for user confirmation when the user asks to log or record an expense (e.g. 'spent 250 on pizza via UPI yesterday'). Does not save until user clicks Confirm.",
                "parameters": {
                    "type": "OBJECT",
                    "properties": {
                        "title": {"type": "STRING", "description": "Short expense title/merchant (e.g. 'Pizza')."},
                        "amount": {"type": "NUMBER", "description": "Positive numeric amount in INR."},
                        "category": {"type": "STRING", "description": "Expense category (e.g. 'Food & Dining', 'Shopping', 'Transport', 'Bills & Utilities', 'Entertainment', 'Education', 'Health', 'Others')."},
                        "payment_method": {"type": "STRING", "description": "Payment method (e.g. 'UPI', 'Cash', 'Credit Card', 'Debit Card', 'Bank Transfer', 'Others')."},
                        "expense_date": {"type": "STRING", "description": "Date in YYYY-MM-DD format."},
                        "account_name": {"type": "STRING", "description": "Optional account name if specified by user."},
                        "notes": {"type": "STRING", "description": "Optional short note."},
                    },
                    "required": ["title", "amount"],
                },
            },
        ]
    }
]


def _execute_tool(conn, user_id, name, args):
    args = args or {}
    if name == "get_spending_summary":
        return tool_get_spending_summary(
            conn,
            user_id,
            start_date=args.get("start_date"),
            end_date=args.get("end_date"),
            category=args.get("category"),
        )
    if name == "list_expenses":
        return tool_list_expenses(
            conn,
            user_id,
            start_date=args.get("start_date"),
            end_date=args.get("end_date"),
            category=args.get("category"),
            payment_method=args.get("payment_method"),
            search=args.get("search"),
            sort_by=args.get("sort_by", "date_desc"),
            limit=args.get("limit", 10),
        )
    if name == "get_budget_status":
        return tool_get_budget_status(conn, user_id)
    if name == "create_expense":
        return tool_create_expense_draft(
            conn,
            user_id,
            title=args.get("title"),
            amount=args.get("amount"),
            category=args.get("category", "Others"),
            payment_method=args.get("payment_method", "UPI"),
            expense_date=args.get("expense_date"),
            account_name=args.get("account_name"),
            notes=args.get("notes", ""),
        )
    return {"error": f"Unknown tool: {name}"}


def _extract_date_range(text_lower: str, today: date) -> tuple[str | None, str | None, str]:
    """Parses relative date ranges from natural language."""
    if "today" in text_lower:
        d = today.strftime("%Y-%m-%d")
        return d, d, "today"
    if "yesterday" in text_lower:
        d = (today - timedelta(days=1)).strftime("%Y-%m-%d")
        return d, d, "yesterday"
    if "last week" in text_lower or "past week" in text_lower or "7 days" in text_lower:
        return (today - timedelta(days=7)).strftime("%Y-%m-%d"), today.strftime("%Y-%m-%d"), "the last 7 days"
    if "this week" in text_lower:
        start = today - timedelta(days=today.weekday())
        return start.strftime("%Y-%m-%d"), today.strftime("%Y-%m-%d"), "this week"
    if "last month" in text_lower:
        first_this = today.replace(day=1)
        last_prev = first_this - timedelta(days=1)
        first_prev = last_prev.replace(day=1)
        return first_prev.strftime("%Y-%m-%d"), last_prev.strftime("%Y-%m-%d"), "last month"
    if "this month" in text_lower:
        return today.replace(day=1).strftime("%Y-%m-%d"), today.strftime("%Y-%m-%d"), "this month"
    return today.replace(day=1).strftime("%Y-%m-%d"), today.strftime("%Y-%m-%d"), "this month"


def _match_category_from_text(conn, user_id: int, text_lower: str) -> str | None:
    cat_rows = conn.execute("SELECT name FROM categories WHERE user_id = %s", (user_id,)).fetchall()
    cat_names = [r["name"] for r in cat_rows] or [
        "Food & Dining", "Shopping", "Transport", "Bills & Utilities",
        "Entertainment", "Education", "Health", "Others"
    ]
    alias_map = {
        "food": "Food & Dining", "dining": "Food & Dining", "eat": "Food & Dining", "restaurant": "Food & Dining",
        "shop": "Shopping", "shopping": "Shopping", "grocery": "Shopping", "groceries": "Shopping",
        "transport": "Transport", "travel": "Transport", "cab": "Transport", "fuel": "Transport",
        "bill": "Bills & Utilities", "bills": "Bills & Utilities", "utility": "Bills & Utilities", "utilities": "Bills & Utilities",
        "movie": "Entertainment", "entertainment": "Entertainment",
        "health": "Health", "medical": "Health", "medicine": "Health", "gym": "Health",
        "education": "Education", "study": "Education", "course": "Education",
    }
    for c in cat_names:
        if c.lower() in text_lower:
            return c
    for kw, target in alias_map.items():
        if re.search(rf"\b{re.escape(kw)}\b", text_lower):
            for c in cat_names:
                if target.lower() == c.lower() or kw in c.lower():
                    return c
            return target
    return None


def _run_local_nlp_assistant(conn, user_id: int, user_message: str) -> dict:
    """
    Built-in deterministic NLP + tool router over the 4 predefined backend functions.
    Works seamlessly even when GEMINI_API_KEY is not configured.
    """
    msg = (user_message or "").strip()
    low = msg.lower()
    today = date.today()

    # 1. Natural-Language Expense Logging Intent
    log_verb = re.search(r"\b(spent|paid|bought|log|add|record|ordered)\b", low)
    amt_match = re.search(r"(?:₹|rs\.?|inr)?\s*(\d+(?:\.\d{1,2})?)", low)
    is_question = "?" in msg or low.startswith(("how ", "what ", "which ", "am i", "show ", "list ", "when "))
    if log_verb and amt_match and not is_question:
        amount = float(amt_match.group(1))
        exp_date = today.strftime("%Y-%m-%d")
        if "yesterday" in low:
            exp_date = (today - timedelta(days=1)).strftime("%Y-%m-%d")

        pm = "UPI"
        if "cash" in low:
            pm = "Cash"
        elif "credit" in low:
            pm = "Credit Card"
        elif "debit" in low:
            pm = "Debit Card"
        elif "bank" in low or "transfer" in low:
            pm = "Bank Transfer"

        # Extract title after 'on' or 'for', stripping payment/date phrases
        title_m = re.search(r"(?:on|for)\s+([a-z0-9\s&'\-]+?)(?:\s+(?:via|using|by|with|on|today|yesterday)\b|$)", msg, re.IGNORECASE)
        title = title_m.group(1).strip().title() if title_m else "Expense"
        if not title or len(title) < 2:
            title = "Expense"

        cat_pred = SmartCategorizer().predict(f"{title} {msg}")
        draft_res = tool_create_expense_draft(
            conn,
            user_id,
            title=title,
            amount=amount,
            category=cat_pred["category"],
            payment_method=pm,
            expense_date=exp_date,
        )
        if draft_res.get("requires_confirmation"):
            d = draft_res["expense_draft"]
            return {
                "reply": (
                    f"I've prepared an expense draft for **{d['title']}** (₹{d['amount']:,.2f}, {d['category']}, {d['payment_method']}, {d['expense_date']}). "
                    "Please review and click **Confirm & Save** below."
                ),
                "pending_draft": d,
                "fallback": False,
            }

    # 2. Budget Status Intent
    if any(k in low for k in ["budget", "on track", "remaining", "limit", "overrun", "pace"]):
        b = tool_get_budget_status(conn, user_id)
        if b["monthly_budget"] <= 0:
            return {
                "reply": f"You've spent **₹{b['total_spent']:,.0f}** this month ({b['month']}). You haven't set a monthly budget limit yet — you can set one on the Budget page.",
                "pending_draft": None,
                "fallback": False,
            }
        status_txt = "on track" if b["on_track"] else "over pace"
        return {
            "reply": (
                f"You are **{status_txt}** for {b['month']}.\n"
                f"• Spent: **₹{b['total_spent']:,.0f}** ({b['percent_used']}% of ₹{b['monthly_budget']:,.0f})\n"
                f"• Remaining: **₹{b['remaining_budget']:,.0f}** ({b['days_remaining']} days left)\n"
                f"• Projected month-end: **₹{b['projected_month_end']:,.0f}**"
            ),
            "pending_draft": None,
            "fallback": False,
        }

    # 3. Biggest / Highest / Recent Expenses Intent
    start_d, end_d, period_label = _extract_date_range(low, today)
    matched_cat = _match_category_from_text(conn, user_id, low)

    if any(k in low for k in ["biggest", "largest", "highest", "most expensive", "top expense", "max"]):
        res = tool_list_expenses(conn, user_id, start_date=start_d, end_date=end_d, category=matched_cat, sort_by="amount_desc", limit=3)
        exps = res.get("expenses") or []
        if not exps:
            return {
                "reply": f"No expenses found for {period_label}" + (f" in {matched_cat}" if matched_cat else "") + ".",
                "pending_draft": None,
                "fallback": False,
            }
        top = exps[0]
        reply = f"Your biggest expense {period_label} is **{top['title']}** for **₹{top['amount']:,.0f}** ({top['category']}, {top['date']})."
        if len(exps) > 1:
            others = ", ".join(f"{e['title']} (₹{e['amount']:,.0f})" for e in exps[1:])
            reply += f"\nNext highest: {others}."
        return {"reply": reply, "pending_draft": None, "fallback": False}

    if any(k in low for k in ["list", "recent", "last few", "transactions", "show me"]):
        res = tool_list_expenses(conn, user_id, start_date=start_d, end_date=end_d, category=matched_cat, sort_by="date_desc", limit=5)
        exps = res.get("expenses") or []
        if not exps:
            return {"reply": f"No expenses recorded for {period_label}.", "pending_draft": None, "fallback": False}
        lines = [f"• {e['title']}: **₹{e['amount']:,.0f}** ({e['category']}, {e['date']})" for e in exps]
        return {"reply": f"Here are your latest expenses ({period_label}):\n" + "\n".join(lines), "pending_draft": None, "fallback": False}

    # 4. Spending Summary Intent (default for "how much did I spend...")
    summary = tool_get_spending_summary(conn, user_id, start_date=start_d, end_date=end_d, category=matched_cat)
    cat_label = f" on **{matched_cat}**" if matched_cat else ""
    if summary["transaction_count"] == 0:
        return {
            "reply": f"You have **₹0** recorded{cat_label} for {period_label}.",
            "pending_draft": None,
            "fallback": False,
        }
    reply = f"You spent **₹{summary['total_spent']:,.0f}**{cat_label} across **{summary['transaction_count']}** transaction(s) in {period_label}."
    if not matched_cat and summary["by_category"]:
        top_cats = ", ".join(f"{c['category']} (₹{c['total']:,.0f})" for c in summary["by_category"][:3])
        reply += f"\nTop categories: {top_cats}."
    return {"reply": reply, "pending_draft": None, "fallback": False}


def run_assistant_turn(conn, user_id, user_message, history_rows):
    """
    Runs one AI assistant turn using Gemini function calling when GEMINI_API_KEY is set,
    and seamlessly uses the built-in local NLP tool router when the key is missing or unavailable.
    """
    api_key = (os.getenv("GEMINI_API_KEY") or "").strip()
    if not api_key or api_key == "your-gemini-api-key-here":
        return _run_local_nlp_assistant(conn, user_id, user_message)

    model = (os.getenv("GEMINI_MODEL") or "gemini-2.5-flash").strip()
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}"

    today = date.today()
    yesterday = today - timedelta(days=1)

    # Fetch minimal user metadata (category/account names only)
    cat_rows = conn.execute("SELECT name FROM categories WHERE user_id = %s", (user_id,)).fetchall()
    cat_names = [r["name"] for r in cat_rows] or ["Food & Dining", "Shopping", "Transport", "Bills & Utilities", "Entertainment", "Education", "Health", "Others"]

    pm_rows = conn.execute("SELECT name FROM payment_methods WHERE user_id = %s", (user_id,)).fetchall()
    pm_names = [r["name"] for r in pm_rows] or ["UPI", "Cash", "Debit Card", "Credit Card", "Bank Transfer", "Others"]

    acc_rows = conn.execute("SELECT name FROM accounts WHERE user_id = %s", (user_id,)).fetchall()
    acc_names = [r["name"] for r in acc_rows] or ["Primary Bank Account"]

    system_instruction = (
        f"You are SpendWise AI, a concise personal finance assistant. Currency is INR (₹). "
        f"Today is {today.strftime('%Y-%m-%d')} ({today.strftime('%A')}); yesterday was {yesterday.strftime('%Y-%m-%d')}. "
        f"User's categories: {', '.join(cat_names)}. "
        f"User's payment methods: {', '.join(pm_names)}. "
        f"User's accounts: {', '.join(acc_names)}. "
        "Always use the provided tools to answer questions about the user's spending, expenses, or budget — never guess numbers. "
        "When the user wants to log an expense (e.g. 'spent 250 on pizza via UPI yesterday'), call `create_expense` to create a confirmation draft, "
        "then briefly tell the user to review and confirm it in the preview card below. "
        "Keep answers clear, accurate, and concise."
    )

    # Build minimal conversation history (last 8 messages, text only)
    contents = []
    for h in history_rows[-8:]:
        role = "model" if h["role"] == "assistant" else "user"
        contents.append({"role": role, "parts": [{"text": h["content"]}]})
    contents.append({"role": "user", "parts": [{"text": user_message}]})

    pending_draft = None

    try:
        for _ in range(4):
            payload = {
                "system_instruction": {"parts": [{"text": system_instruction}]},
                "contents": contents,
                "tools": GEMINI_TOOLS,
                "generationConfig": {
                    "temperature": 0.2,
                    "maxOutputTokens": 600,
                },
            }
            resp = requests.post(url, json=payload, timeout=20)
            if resp.status_code != 200:
                return _run_local_nlp_assistant(conn, user_id, user_message)

            data = resp.json()
            candidates = data.get("candidates") or []
            if not candidates:
                break

            content_obj = candidates[0].get("content") or {}
            parts = content_obj.get("parts") or []
            if not parts:
                break

            # Append model turn to contents
            contents.append({"role": "model", "parts": parts})

            function_calls = [p["functionCall"] for p in parts if "functionCall" in p]
            if not function_calls:
                text_parts = [p.get("text", "") for p in parts if "text" in p]
                final_text = "\n".join(t for t in text_parts if t).strip()
                return {
                    "reply": final_text or "Done!",
                    "pending_draft": pending_draft,
                    "fallback": False,
                }

            # Execute requested tool calls on backend
            response_parts = []
            for fc in function_calls:
                fn_name = fc.get("name", "")
                fn_args = fc.get("args", {})
                result = _execute_tool(conn, user_id, fn_name, fn_args)
                if isinstance(result, dict) and result.get("requires_confirmation") and result.get("expense_draft"):
                    pending_draft = result["expense_draft"]
                response_parts.append({
                    "functionResponse": {
                        "name": fn_name,
                        "response": {"result": result},
                    }
                })

            contents.append({"role": "user", "parts": response_parts})

        return {
            "reply": "I gathered your data, but couldn't finalize a response. Please try phrasing your question slightly differently.",
            "pending_draft": pending_draft,
            "fallback": True,
        }
    except requests.Timeout:
        return _run_local_nlp_assistant(conn, user_id, user_message)
    except Exception:
        return _run_local_nlp_assistant(conn, user_id, user_message)
