"""
SpendWise AI Assistant Service (Module 2)
Provides LLM function-calling over strictly scoped, parameterized backend queries.
Never allows raw SQL from the model. Expense creation always returns a confirmation draft.
"""
import os
import json
import time
import calendar
from datetime import datetime, date, timedelta
import requests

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


def check_and_record_rate_limit(conn, user_id):
    """
    Enforces per-user sliding-window rate limits in the database.
    Returns (allowed: bool, error_message: str | None).
    """
    now = int(time.time())
    one_min_ago = now - 60
    one_day_ago = now - 86400

    # Clean up entries older than 24h to keep table small
    try:
        conn.execute("DELETE FROM ai_rate_limits WHERE created_at < ?", (one_day_ago,))
    except Exception:
        pass

    min_count = conn.execute(
        "SELECT COUNT(*) FROM ai_rate_limits WHERE user_id = ? AND created_at >= ?",
        (user_id, one_min_ago),
    ).fetchone()[0]

    if min_count >= RATE_LIMIT_PER_MINUTE:
        return False, f"Rate limit reached ({RATE_LIMIT_PER_MINUTE} messages/minute). Please wait a moment and try again."

    day_count = conn.execute(
        "SELECT COUNT(*) FROM ai_rate_limits WHERE user_id = ? AND created_at >= ?",
        (user_id, one_day_ago),
    ).fetchone()[0]

    if day_count >= RATE_LIMIT_PER_DAY:
        return False, f"Daily AI limit reached ({RATE_LIMIT_PER_DAY} messages/day). Please try again tomorrow."

    conn.execute(
        "INSERT INTO ai_rate_limits (user_id, created_at) VALUES (?, ?)",
        (user_id, now),
    )
    conn.commit()
    return True, None


# ==========================================
# PREDEFINED BACKEND TOOL FUNCTIONS
# ==========================================

def tool_get_spending_summary(conn, user_id, start_date=None, end_date=None, category=None):
    """Aggregates total spending, count, and category breakdown for a date range."""
    today = date.today()
    default_start = today.replace(day=1).strftime("%Y-%m-%d")
    default_end = today.strftime("%Y-%m-%d")

    s_date = _sanitize_date_str(start_date, default_start)
    e_date = _sanitize_date_str(end_date, default_end)

    sql_base = """
        FROM expenses
        WHERE user_id = ?
          AND SUBSTR(expense_date, 1, 10) >= ?
          AND SUBSTR(expense_date, 1, 10) <= ?
    """
    params = [user_id, s_date, e_date]

    if category and isinstance(category, str) and category.strip():
        sql_base += " AND LOWER(category) = LOWER(?)"
        params.append(category.strip())

    totals = conn.execute(
        f"SELECT COALESCE(SUM(amount), 0) AS total, COUNT(*) AS cnt {sql_base}",
        params,
    ).fetchone()

    by_cat_rows = conn.execute(
        f"""
        SELECT category, COALESCE(SUM(amount), 0) AS total, COUNT(*) AS cnt
        {sql_base}
        GROUP BY category
        ORDER BY total DESC
        LIMIT 8
        """,
        params,
    ).fetchall()

    total_amt = round(float(totals["total"] or 0.0), 2)
    cnt = int(totals["cnt"] or 0)

    return {
        "start_date": s_date,
        "end_date": e_date,
        "category_filter": category or "All",
        "total_spent": total_amt,
        "transaction_count": cnt,
        "average_transaction": round(total_amt / cnt, 2) if cnt > 0 else 0.0,
        "by_category": [
            {
                "category": r["category"],
                "total": round(float(r["total"] or 0.0), 2),
                "count": int(r["cnt"] or 0),
            }
            for r in by_cat_rows
        ],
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
               SUBSTR(e.expense_date, 1, 10) AS expense_date,
               a.name AS account_name
        FROM expenses e
        LEFT JOIN accounts a ON e.account_id = a.id
        WHERE e.user_id = ?
    """
    params = [user_id]

    if start_date:
        s_date = _sanitize_date_str(start_date, "")
        if s_date:
            sql += " AND SUBSTR(e.expense_date, 1, 10) >= ?"
            params.append(s_date)

    if end_date:
        e_date = _sanitize_date_str(end_date, "")
        if e_date:
            sql += " AND SUBSTR(e.expense_date, 1, 10) <= ?"
            params.append(e_date)

    if category and isinstance(category, str) and category.strip():
        sql += " AND LOWER(e.category) = LOWER(?)"
        params.append(category.strip())

    if payment_method and isinstance(payment_method, str) and payment_method.strip():
        sql += " AND LOWER(e.payment_method) = LOWER(?)"
        params.append(payment_method.strip())

    if search and isinstance(search, str) and search.strip():
        wild = f"%{search.strip()}%"
        sql += " AND (e.title LIKE ? OR e.notes LIKE ?)"
        params.extend([wild, wild])

    order_map = {
        "date_desc": "e.expense_date DESC, e.id DESC",
        "date_asc": "e.expense_date ASC, e.id ASC",
        "amount_desc": "e.amount DESC, e.expense_date DESC",
        "amount_asc": "e.amount ASC, e.expense_date DESC",
    }
    order_clause = order_map.get(sort_by, "e.expense_date DESC, e.id DESC")
    sql += f" ORDER BY {order_clause} LIMIT ?"
    params.append(safe_limit)

    rows = conn.execute(sql, params).fetchall()
    return {
        "count": len(rows),
        "expenses": [
            {
                "id": r["id"],
                "title": r["title"],
                "amount": round(float(r["amount"] or 0.0), 2),
                "category": r["category"],
                "payment_method": r["payment_method"],
                "date": r["expense_date"],
                "account": r["account_name"] or "Primary Bank Account",
            }
            for r in rows
        ],
    }


def tool_get_budget_status(conn, user_id):
    """Returns overall monthly budget status, pace projection, and per-category limits."""
    today = date.today()
    curr_month = today.strftime("%Y-%m")
    days_in_month = calendar.monthrange(today.year, today.month)[1]
    days_elapsed = max(1, today.day)
    days_remaining = max(0, days_in_month - today.day)

    user_row = conn.execute(
        "SELECT monthly_budget FROM users WHERE id = ?", (user_id,)
    ).fetchone()
    monthly_budget = round(float(user_row["monthly_budget"] or 0.0), 2) if user_row else 0.0

    spent_row = conn.execute(
        """
        SELECT COALESCE(SUM(amount), 0) AS total
        FROM expenses
        WHERE user_id = ? AND SUBSTR(expense_date, 1, 7) = ?
        """,
        (user_id, curr_month),
    ).fetchone()
    total_spent = round(float(spent_row["total"] or 0.0), 2)

    daily_velocity = total_spent / days_elapsed
    projected_month_end = round(daily_velocity * days_in_month, 2)
    remaining_budget = round(monthly_budget - total_spent, 2) if monthly_budget > 0 else 0.0
    percent_used = round((total_spent / monthly_budget) * 100, 1) if monthly_budget > 0 else 0.0

    cat_rows = conn.execute(
        """
        SELECT c.name, c.budget_limit, COALESCE(SUM(e.amount), 0) AS spent
        FROM categories c
        LEFT JOIN expenses e
          ON e.user_id = c.user_id
         AND e.category = c.name
         AND SUBSTR(e.expense_date, 1, 7) = ?
        WHERE c.user_id = ?
        GROUP BY c.id, c.name, c.budget_limit
        HAVING c.budget_limit > 0 OR spent > 0
        ORDER BY spent DESC
        """,
        (curr_month, user_id),
    ).fetchall()

    categories_status = []
    for r in cat_rows:
        limit_val = round(float(r["budget_limit"] or 0.0), 2)
        spent_val = round(float(r["spent"] or 0.0), 2)
        categories_status.append({
            "category": r["name"],
            "spent": spent_val,
            "budget_limit": limit_val,
            "percent_used": round((spent_val / limit_val) * 100, 1) if limit_val > 0 else None,
        })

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
    cat_rows = conn.execute("SELECT name FROM categories WHERE user_id = ?", (user_id,)).fetchall()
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
    pm_rows = conn.execute("SELECT name FROM payment_methods WHERE user_id = ?", (user_id,)).fetchall()
    valid_pms = [r["name"] for r in pm_rows] or ["UPI", "Cash", "Debit Card", "Credit Card", "Bank Transfer", "Others"]
    matched_pm = "UPI" if "UPI" in valid_pms else valid_pms[0]
    req_pm = str(payment_method or "").strip().lower()
    for vp in valid_pms:
        if vp.lower() == req_pm or (req_pm and req_pm in vp.lower()):
            matched_pm = vp
            break

    # Match account (default to primary account)
    acc_rows = conn.execute(
        "SELECT id, name, is_default FROM accounts WHERE user_id = ? ORDER BY is_default DESC, id ASC",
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


def run_assistant_turn(conn, user_id, user_message, history_rows):
    """
    Runs one AI assistant turn using Gemini function calling.
    Returns dict: {
        "reply": str,
        "pending_draft": dict | None,
        "fallback": bool
    }
    """
    api_key = (os.getenv("GEMINI_API_KEY") or "").strip()
    if not api_key or api_key == "your-gemini-api-key-here":
        return {
            "reply": (
                "AI Assistant is currently offline because `GEMINI_API_KEY` is not configured. "
                "Add your Gemini API key to the `.env` file (or Vercel Environment Variables) to enable natural-language Q&A and smart expense logging."
            ),
            "pending_draft": None,
            "fallback": True,
        }

    model = (os.getenv("GEMINI_MODEL") or "gemini-2.5-flash").strip()
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}"

    today = date.today()
    yesterday = today - timedelta(days=1)

    # Fetch minimal user metadata (category/account names only)
    cat_rows = conn.execute("SELECT name FROM categories WHERE user_id = ?", (user_id,)).fetchall()
    cat_names = [r["name"] for r in cat_rows] or ["Food & Dining", "Shopping", "Transport", "Bills & Utilities", "Entertainment", "Education", "Health", "Others"]

    pm_rows = conn.execute("SELECT name FROM payment_methods WHERE user_id = ?", (user_id,)).fetchall()
    pm_names = [r["name"] for r in pm_rows] or ["UPI", "Cash", "Debit Card", "Credit Card", "Bank Transfer", "Others"]

    acc_rows = conn.execute("SELECT name FROM accounts WHERE user_id = ?", (user_id,)).fetchall()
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
                return {
                    "reply": (
                        "I couldn't reach the AI service right now (status "
                        f"{resp.status_code}). Please try again in a moment, or log expenses directly from the Expenses page."
                    ),
                    "pending_draft": None,
                    "fallback": True,
                }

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
        return {
            "reply": "The AI service timed out while processing your request. Please try again in a moment.",
            "pending_draft": None,
            "fallback": True,
        }
    except Exception:
        return {
            "reply": "The AI Assistant is temporarily unavailable. Please try again shortly or use the standard Expenses & Dashboard pages.",
            "pending_draft": None,
            "fallback": True,
        }
