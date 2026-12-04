"""
SpendWise Financial Analytics Engine (Module 4)
1. Day-of-week spending forecast with confidence range & budget exceedance day warning
   (falls back to simple daily average when < 30 days of data).
2. Anomaly detection (category z-score spikes, duplicate charges, large new merchants).
3. Financial Health Score (0-100) with 4-factor breakdown and 3 specific tips.
"""
import calendar
import math
from collections import defaultdict
from datetime import date, datetime, timedelta


from period_summary import parse_expense_local_date, get_user_timezone, DEFAULT_TIMEZONE


def _parse_date(val):
    return parse_expense_local_date(val, DEFAULT_TIMEZONE)


def _parse_datetime(val) -> tuple[datetime | None, bool]:
    """Returns (local_datetime_naive, has_explicit_time)."""
    if isinstance(val, datetime):
        if val.tzinfo is not None:
            dt = val.astimezone(get_user_timezone(DEFAULT_TIMEZONE)).replace(tzinfo=None)
        else:
            dt = val
        return dt, True
    if isinstance(val, date):
        return datetime(val.year, val.month, val.day), False
    s = str(val or "").strip()
    if not s:
        return None, False
    if len(s) == 10 and s[4] == "-" and s[7] == "-":
        try:
            d = datetime.strptime(s, "%Y-%m-%d")
            return d, False
        except ValueError:
            return None, False
    norm = s.replace(" ", "T")
    if norm.endswith("Z"):
        norm = norm[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(norm)
        if dt.tzinfo is not None:
            dt = dt.astimezone(get_user_timezone(DEFAULT_TIMEZONE)).replace(tzinfo=None)
        return dt, True
    except ValueError:
        d = _parse_date(s)
        return (datetime(d.year, d.month, d.day), False) if d else (None, False)


def _median(sorted_vals: list[float]) -> float:
    n = len(sorted_vals)
    if n == 0:
        return 0.0
    mid = n // 2
    if n % 2 == 1:
        return sorted_vals[mid]
    return (sorted_vals[mid - 1] + sorted_vals[mid]) / 2.0


def compute_month_end_forecast(
    expenses_history,
    current_month_total,
    monthly_budget,
    today_date=None,
    upcoming_subscriptions=None,
    prev_month_total=None,
    prev_month_days=None,
):
    """
    Forecasts month-end total spending:
      - daily_average = current_month_total / days_elapsed (current day of month)
      - projected = spent_so_far + daily_average * days_remaining + upcoming unlogged subscriptions due before month end
      - If < 7 days elapsed in the month: blends with last month's daily average if available,
        otherwise marks insufficient_data=True ('Not enough data yet') instead of extrapolating 1 day * 31.
      - Uses day-of-week patterns & actual daily variance when >= 30 days of history exist,
        and sample daily variance otherwise.
    """
    today = today_date or date.today()
    days_in_month = calendar.monthrange(today.year, today.month)[1]
    month_end = date(today.year, today.month, days_in_month)
    day_of_month = today.day
    days_remaining = max(0, days_in_month - day_of_month)
    current_total = float(current_month_total or 0.0)
    budget = float(monthly_budget or 0.0)

    daily_totals = defaultdict(float)
    parsed_dates = []
    first_of_curr = date(today.year, today.month, 1)
    curr_month_txns = []
    for item in (expenses_history or []):
        if isinstance(item, dict):
            d_raw = item.get("expense_date")
            amt_raw = item.get("amount")
        else:
            d_raw, amt_raw = item
        d_obj = _parse_date(d_raw)
        if not d_obj or d_obj > today:
            continue
        amt = float(amt_raw or 0.0)
        if amt <= 0:
            continue
        daily_totals[d_obj] += amt
        parsed_dates.append(d_obj)
        if first_of_curr <= d_obj <= today:
            curr_month_txns.append(amt)

    span_days = (today - min(parsed_dates)).days + 1 if parsed_dates else 0

    # Upcoming unlogged subscriptions due between today and month_end
    sub_due_by_date = defaultdict(float)
    upcoming_subs_total = 0.0
    for sub in (upcoming_subscriptions or []):
        if (sub.get("status") or "active").lower() != "active":
            continue
        due_d = _parse_date(sub.get("next_due_date"))
        if not due_d:
            continue
        if today <= due_d <= month_end:
            amt = float(sub.get("amount") or 0.0)
            if amt > 0:
                sub_due_by_date[due_d] += amt
                upcoming_subs_total += amt

    # Current month daily average: spent_so_far_this_month / days_elapsed
    raw_daily_avg = current_total / max(1, day_of_month)

    # Previous month daily average (from explicit args or history)
    prev_end = first_of_curr - timedelta(days=1)
    prev_start = date(prev_end.year, prev_end.month, 1)
    days_in_prev = calendar.monthrange(prev_end.year, prev_end.month)[1]

    if prev_month_total is not None and prev_month_days:
        last_month_daily_avg = float(prev_month_total) / max(1, int(prev_month_days))
    else:
        prev_sum = sum(amt for d, amt in daily_totals.items() if prev_start <= d <= prev_end)
        last_month_daily_avg = (prev_sum / days_in_prev) if prev_sum > 0 else 0.0

    # Only mark insufficient_data on zero data or a single Day-1 entry with no prior history
    curr_month_days_count = sum(1 for d in daily_totals if first_of_curr <= d <= today)
    insufficient_data = False
    if current_total <= 0 and last_month_daily_avg <= 0:
        insufficient_data = True
    elif day_of_month == 1 and len(curr_month_txns) <= 1 and curr_month_days_count <= 1 and last_month_daily_avg <= 0:
        insufficient_data = True

    if insufficient_data:
        daily_velocity = raw_daily_avg
        method = "insufficient_data"
        projected_total = None
        forecast_low = None
        forecast_high = None
        exceed_day = day_of_month if (budget > 0 and current_total > budget) else None
    elif span_days >= 30 and len(daily_totals) >= 7:
        # Day-of-week pattern forecast with real variance
        method = "day_of_week"
        daily_velocity = raw_daily_avg
        window_start = min(parsed_dates)
        weekday_buckets = defaultdict(list)

        cur = window_start
        while cur <= today:
            weekday_buckets[cur.weekday()].append(daily_totals.get(cur, 0.0))
            cur += timedelta(days=1)

        weekday_mean = {}
        weekday_std = {}
        for wd in range(7):
            vals = weekday_buckets.get(wd, [])
            if vals:
                mean_v = sum(vals) / len(vals)
                var_v = sum((v - mean_v) ** 2 for v in vals) / max(1, len(vals))
                weekday_mean[wd] = mean_v
                weekday_std[wd] = math.sqrt(var_v)
            else:
                weekday_mean[wd] = raw_daily_avg
                weekday_std[wd] = 0.0

        projected_remaining = 0.0
        variance_sum = 0.0
        exceed_day = day_of_month if (budget > 0 and current_total > budget) else None
        cum = current_total + sub_due_by_date.get(today, 0.0)
        if budget > 0 and exceed_day is None and cum > budget:
            exceed_day = day_of_month

        for offset in range(1, days_remaining + 1):
            future_date = today + timedelta(days=offset)
            wd = future_date.weekday()
            exp_day_spend = weekday_mean[wd]
            projected_remaining += exp_day_spend
            variance_sum += (weekday_std[wd] ** 2) * 0.35
            cum += exp_day_spend + sub_due_by_date.get(future_date, 0.0)
            if budget > 0 and exceed_day is None and cum > budget:
                exceed_day = day_of_month + offset

        projected_total = current_total + projected_remaining + upcoming_subs_total
        std_err = math.sqrt(variance_sum)
        forecast_low = max(current_total + upcoming_subs_total, projected_total - std_err)
        forecast_high = projected_total + std_err
    else:
        # Simple daily-average or blended (< 7 days with prior month history)
        if day_of_month < 7 and last_month_daily_avg > 0:
            method = "blended_average"
            w = day_of_month / 7.0
            daily_velocity = (w * raw_daily_avg) + ((1.0 - w) * last_month_daily_avg)
        elif day_of_month < 7 and len(curr_month_txns) >= 2:
            # Early month without prior history: exclude one-off lump-sum bills from recurring daily pace
            method = "early_month_average"
            med_txn = _median(sorted(curr_month_txns))
            recurring_sum = sum(a for a in curr_month_txns if not (a >= 0.4 * current_total and a > 3.0 * med_txn))
            daily_velocity = recurring_sum / max(1, day_of_month)
        elif day_of_month < 7:
            method = "early_month_average"
            daily_velocity = raw_daily_avg * (day_of_month / 7.0)
        else:
            method = "simple_average"
            daily_velocity = raw_daily_avg

        projected_remaining = daily_velocity * days_remaining
        projected_total = current_total + projected_remaining + upcoming_subs_total

        # Realistic range from actual daily variance in the observed window
        obs_vals = [daily_totals.get(first_of_curr + timedelta(days=i), 0.0) for i in range(day_of_month)]
        if len(obs_vals) >= 2:
            mean_obs = sum(obs_vals) / len(obs_vals)
            var_obs = sum((v - mean_obs) ** 2 for v in obs_vals) / len(obs_vals)
            daily_std = math.sqrt(var_obs)
            std_err = daily_std * math.sqrt(days_remaining) * 0.5
        else:
            std_err = 0.0

        forecast_low = max(current_total + upcoming_subs_total, projected_total - std_err)
        forecast_high = projected_total + std_err

        # Day-by-day exceedance check using the SAME daily_velocity + upcoming subs
        exceed_day = None
        if budget > 0 and current_total > budget:
            exceed_day = day_of_month
        elif budget > 0 and (daily_velocity > 0 or upcoming_subs_total > 0):
            cum = current_total + sub_due_by_date.get(today, 0.0)
            if cum > budget:
                exceed_day = day_of_month
            else:
                for offset in range(1, days_remaining + 1):
                    future_date = today + timedelta(days=offset)
                    cum += daily_velocity + sub_due_by_date.get(future_date, 0.0)
                    if cum > budget:
                        exceed_day = day_of_month + offset
                        break

    if projected_total is not None and budget > 0:
        projected_surplus = budget - projected_total
        overrun_risk = projected_total > budget
    else:
        projected_surplus = 0.0
        overrun_risk = False

    if insufficient_data and not (budget > 0 and current_total > budget):
        status_label = "Not enough data yet"
    elif overrun_risk or (budget > 0 and current_total > budget):
        status_label = "Budget Overrun Risk"
    else:
        status_label = "On track"

    exceed_warning = None
    if budget > 0 and exceed_day is not None and (overrun_risk or current_total > budget):
        if current_total > budget:
            exceed_warning = f"Budget of ₹{budget:,.0f} already exceeded"
        else:
            exceed_warning = f"Will exceed budget around day {exceed_day}"

    return {
        "method": method,
        "insufficient_data": insufficient_data,
        "status_label": status_label,
        "overrun_risk": overrun_risk,
        "span_days": span_days,
        "days_remaining": days_remaining,
        "daily_velocity": round(daily_velocity, 2),
        "upcoming_subs_total": round(upcoming_subs_total, 2),
        "projected_month_end": round(projected_total, 2) if projected_total is not None else None,
        "forecast_low": round(forecast_low, 2) if forecast_low is not None else None,
        "forecast_high": round(forecast_high, 2) if forecast_high is not None else None,
        "projected_surplus": round(projected_surplus, 2),
        "exceed_day": exceed_day,
        "exceed_warning": exceed_warning,
    }


def detect_spending_anomalies(expenses_rows, today_date=None):
    """
    Detects spending anomalies from user's expenses:
    1. Unusual spend: requires >= 8 transactions in the category, uses median & MAD
       (modified z-score >= 3.5), plain-language message.
    2. Duplicate charges: same description + same amount + same account within ~10 minutes
       (or same day when time is unavailable); skips regular merchants (>= 3 purchases in 30d).
    3. New merchant with large amount (>= 2.5x median and >= 1000).
    """
    today = today_date or date.today()
    recent_cutoff = today - timedelta(days=30)

    normalized = []
    for r in (expenses_rows or []):
        raw_ts = r["expense_date"] if isinstance(r, dict) or hasattr(r, "__getitem__") else None
        dt_obj, has_time = _parse_datetime(raw_ts)
        if not dt_obj:
            continue
        d_obj = dt_obj.date()
        amt = float(r["amount"] or 0.0)
        if amt <= 0:
            continue
        title = str(r["title"] or "").strip()
        cat = str(r["category"] or "Others").strip()
        if isinstance(r, dict):
            acc_key = r.get("account_id") if r.get("account_id") is not None else (r.get("payment_method") or "")
        else:
            keys = r.keys() if hasattr(r, "keys") else ()
            acc_key = r["account_id"] if ("account_id" in keys and r["account_id"] is not None) else (r["payment_method"] if "payment_method" in keys else "")
        normalized.append({
            "title": title,
            "title_norm": title.lower(),
            "amount": amt,
            "category": cat,
            "account_key": str(acc_key or ""),
            "date": d_obj,
            "dt": dt_obj,
            "has_time": has_time,
        })

    if not normalized:
        return []

    anomalies = []
    seen_keys = set()

    # 1. Unusual Spend (Median + MAD, minimum 8 transactions in category)
    by_cat = defaultdict(list)
    for item in normalized:
        by_cat[item["category"]].append(item)

    for cat, items in by_cat.items():
        if len(items) < 8:
            continue
        amounts = sorted(x["amount"] for x in items)
        med_amt = _median(amounts)
        if med_amt <= 0:
            continue
        abs_devs = sorted(abs(a - med_amt) for a in amounts)
        mad = _median(abs_devs)

        for x in items:
            if x["date"] < recent_cutoff:
                continue
            is_unusual = False
            if mad > 0:
                mod_z = 0.6745 * (x["amount"] - med_amt) / mad
                if mod_z >= 3.5 and x["amount"] >= med_amt * 1.75:
                    is_unusual = True
            elif x["amount"] >= med_amt * 2.5:
                is_unusual = True

            if is_unusual:
                key = ("spike", x["title_norm"], x["amount"], str(x["date"]))
                if key not in seen_keys:
                    seen_keys.add(key)
                    anomalies.append({
                        "type": "category_spike",
                        "severity": "danger",
                        "title": f"Unusual Spend in {cat}",
                        "message": f"₹{x['amount']:,.0f} is much higher than your usual ₹{med_amt:,.0f} for {cat}",
                        "amount": x["amount"],
                        "date": str(x["date"]),
                    })

    # 2. Duplicate Charges: same description + same amount + same account within ~10 min / same day
    #    Skip merchants with regular patterns (>= 3 similar purchases in past 30 days)
    recent_merchant_counts = defaultdict(int)
    for item in normalized:
        if item["date"] >= recent_cutoff:
            recent_merchant_counts[item["title_norm"]] += 1

    by_sig = defaultdict(list)
    for item in normalized:
        if item["date"] >= recent_cutoff:
            if recent_merchant_counts[item["title_norm"]] >= 3:
                continue
            by_sig[(item["title_norm"], round(item["amount"], 2), item["account_key"])].append(item)

    for (t_norm, amt, _acc), items in by_sig.items():
        if len(items) < 2:
            continue
        items_sorted = sorted(items, key=lambda x: x["dt"])
        for i in range(1, len(items_sorted)):
            prev_it = items_sorted[i - 1]
            curr_it = items_sorted[i]
            same_day = prev_it["date"] == curr_it["date"]
            if not same_day:
                continue
            if prev_it["has_time"] and curr_it["has_time"]:
                diff_secs = abs((curr_it["dt"] - prev_it["dt"]).total_seconds())
                if diff_secs > 600:
                    continue
                window_desc = f"within {max(1, int(round(diff_secs / 60)))} min"
            else:
                window_desc = f"on {curr_it['date']}"

            key = ("dup", t_norm, amt, _acc, str(curr_it["date"]))
            if key not in seen_keys:
                seen_keys.add(key)
                anomalies.append({
                    "type": "duplicate_charge",
                    "severity": "warning",
                    "title": "Possible Duplicate Charge",
                    "message": (
                        f"'{curr_it['title']}' for ₹{amt:,.0f} was charged twice "
                        f"{window_desc}."
                    ),
                    "amount": amt,
                    "date": str(curr_it["date"]),
                })

    # 3. New Merchant with Large Amount
    all_amounts = sorted(x["amount"] for x in normalized)
    median_amt = all_amounts[len(all_amounts) // 2]
    prior_merchants = {x["title_norm"] for x in normalized if x["date"] < recent_cutoff}

    if prior_merchants:
        for item in normalized:
            if item["date"] >= recent_cutoff and item["title_norm"] not in prior_merchants:
                if item["amount"] >= max(1000.0, median_amt * 2.5):
                    key = ("new_large", item["title_norm"], item["amount"], str(item["date"]))
                    if key not in seen_keys:
                        seen_keys.add(key)
                        anomalies.append({
                            "type": "new_large_merchant",
                            "severity": "warning",
                            "title": "Large New Merchant Charge",
                            "message": (
                                f"First-time charge from '{item['title']}' for ₹{item['amount']:,.0f} "
                                f"on {item['date']} (well above your typical ₹{median_amt:,.0f} transaction)."
                            ),
                            "amount": item["amount"],
                            "date": str(item["date"]),
                        })

    return anomalies[:10]


def compute_financial_health_score(monthly_budget, total_expenses, total_income, mrc_total, recent_daily_totals):
    """
    Computes a 0-100 Financial Health Score across 4 components (25 pts each):
    1. Budget Adherence (requires monthly_budget > 0)
    2. Savings Rate (requires total_income > 0)
    3. Subscription Load (requires total_income > 0 or monthly_budget > 0)
    4. Spending Stability (requires >= 7 days of spending data)
    Missing-data components are marked 'Not enough data', excluded, and the score is
    re-normalized over available components. Returns 'Not enough data yet' when < 2
    components are available.
    """
    budget = float(monthly_budget or 0.0)
    spent = float(total_expenses or 0.0)
    income = float(total_income or 0.0)
    subs = float(mrc_total or 0.0)

    # 1. Budget Adherence (0-25)
    if budget > 0:
        budget_avail = True
        ratio = spent / budget
        if ratio <= 0.75:
            budget_pts = 25
        elif ratio <= 1.0:
            budget_pts = round(25 - ((ratio - 0.75) / 0.25) * 10)
        else:
            over = min(1.0, ratio - 1.0)
            budget_pts = max(0, round(15 - over * 15))
        budget_detail = f"{round(ratio * 100)}% of ₹{budget:,.0f} budget used"
    else:
        budget_avail = False
        budget_pts = None
        budget_detail = "Not enough data"

    # 2. Savings Rate (0-25)
    if income > 0:
        savings_avail = True
        sav_rate = (income - spent) / income
        if sav_rate >= 0.25:
            savings_pts = 25
        elif sav_rate >= 0:
            savings_pts = round((sav_rate / 0.25) * 25)
        else:
            savings_pts = 0
        savings_detail = f"{round(sav_rate * 100, 1)}% net savings rate"
    else:
        savings_avail = False
        savings_pts = None
        savings_detail = "Not enough data"

    # 3. Subscription Load (0-25)
    denom_ref = income if income > 0 else (budget if budget > 0 else 0.0)
    if denom_ref > 0:
        sub_avail = True
        sub_ratio = subs / denom_ref
        if sub_ratio <= 0.10:
            sub_pts = 25
        elif sub_ratio <= 0.30:
            sub_pts = round(25 - ((sub_ratio - 0.10) / 0.20) * 15)
        else:
            sub_pts = max(0, round(10 - min(1.0, (sub_ratio - 0.30) / 0.30) * 10))
        sub_detail = f"₹{subs:,.0f}/mo ({round(sub_ratio * 100, 1)}% of capacity)"
    else:
        sub_avail = False
        sub_pts = None
        sub_detail = "Not enough data"

    # 4. Spending Stability (0-25) — requires >= 7 days of data
    vals = [float(v) for v in (recent_daily_totals or []) if float(v) > 0]
    if len(vals) >= 7:
        stab_avail = True
        mean_v = sum(vals) / len(vals)
        std_v = math.sqrt(sum((v - mean_v) ** 2 for v in vals) / len(vals))
        cv = (std_v / mean_v) if mean_v > 0 else 0.0
        if cv <= 0.5:
            stab_pts = 25
        elif cv <= 1.5:
            stab_pts = round(25 - ((cv - 0.5) / 1.0) * 15)
        else:
            stab_pts = max(4, round(10 - min(1.0, (cv - 1.5) / 1.5) * 6))
        stab_detail = "Consistent daily pacing" if cv <= 0.7 else "High day-to-day variance"
    else:
        stab_avail = False
        stab_pts = None
        stab_detail = "Not enough data"

    breakdown = [
        {"key": "budget", "label": "Budget Adherence", "score": budget_pts, "max": 25, "available": budget_avail, "detail": budget_detail},
        {"key": "savings", "label": "Savings Rate", "score": savings_pts, "max": 25, "available": savings_avail, "detail": savings_detail},
        {"key": "subscriptions", "label": "Subscription Load", "score": sub_pts, "max": 25, "available": sub_avail, "detail": sub_detail},
        {"key": "stability", "label": "Spending Stability", "score": stab_pts, "max": 25, "available": stab_avail, "detail": stab_detail},
    ]

    available_components = [c for c in breakdown if c["available"]]
    if len(available_components) < 2:
        total_score = None
        status, status_class = "Not enough data yet", "neutral"
        insufficient_data = True
    else:
        insufficient_data = False
        earned = sum(c["score"] for c in available_components)
        max_possible = sum(c["max"] for c in available_components)
        total_score = max(0, min(100, round((earned / max_possible) * 100)))

        if total_score >= 80:
            status, status_class = "Excellent", "positive"
        elif total_score >= 60:
            status, status_class = "Good", "positive"
        elif total_score >= 40:
            status, status_class = "Needs attention", "warning"
        else:
            status, status_class = "At risk", "negative"

    tip_map = {
        "budget": (
            f"Tighten discretionary spending: you've used {budget_detail}."
            if budget > 0 else "Set a monthly budget target in Budget Management to unlock pacing alerts."
        ),
        "savings": (
            "Aim to save at least 20% of monthly income by automating a transfer on payday."
            if income > 0 else "Record your monthly income on the Income page to score your savings rate."
        ),
        "subscriptions": (
            f"Audit recurring bills (₹{subs:,.0f}/mo) and pause any underused subscriptions."
            if subs > 0 else "Keep recurring fixed subscriptions under 15% of monthly income."
        ),
        "stability": (
            "Spread large purchases across the month or use sinking funds to smooth daily spending spikes."
            if stab_avail else "Log at least 7 days of expenses to unlock spending stability scoring."
        ),
    }
    sorted_components = sorted(
        breakdown,
        key=lambda b: (0 if not b["available"] else 1, b["score"] if b["score"] is not None else 0),
    )
    tips = [tip_map[c["key"]] for c in sorted_components[:3]]

    return {
        "score": total_score,
        "status": status,
        "status_class": status_class,
        "insufficient_data": insufficient_data,
        "available_count": len(available_components),
        "breakdown": breakdown,
        "tips": tips,
    }
