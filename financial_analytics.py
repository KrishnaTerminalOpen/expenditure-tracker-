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


def _parse_date(val):
    if isinstance(val, datetime):
        return val.date()
    if isinstance(val, date):
        return val
    s = str(val or "").strip()[:10]
    try:
        return datetime.strptime(s, "%Y-%m-%d").date()
    except ValueError:
        return None


def compute_month_end_forecast(expenses_history, current_month_total, monthly_budget, today_date=None):
    """
    Forecasts month-end total spending using day-of-week patterns when >= 30 days of history exist,
    falling back to simple daily-average velocity otherwise.
    expenses_history: iterable of (expense_date_str, amount)
    """
    today = today_date or date.today()
    days_in_month = calendar.monthrange(today.year, today.month)[1]
    day_of_month = today.day
    days_remaining = max(0, days_in_month - day_of_month)
    current_total = float(current_month_total or 0.0)
    budget = float(monthly_budget or 0.0)

    daily_totals = defaultdict(float)
    parsed_dates = []
    for d_raw, amt_raw in (expenses_history or []):
        d_obj = _parse_date(d_raw)
        if not d_obj or d_obj > today:
            continue
        amt = float(amt_raw or 0.0)
        if amt <= 0:
            continue
        daily_totals[d_obj] += amt
        parsed_dates.append(d_obj)

    span_days = 0
    if parsed_dates:
        span_days = (today - min(parsed_dates)).days + 1

    # Simple daily velocity for reference / fallback
    daily_velocity = current_total / max(1, day_of_month)

    if span_days < 30 or len(daily_totals) < 7:
        # Fallback: simple daily-average forecast
        method = "simple_average"
        projected_remaining = daily_velocity * days_remaining
        projected_total = current_total + projected_remaining
        # +/- 15% confidence band on remaining spend
        margin = max(projected_remaining * 0.15, 0.0)
        forecast_low = current_total + max(0.0, projected_remaining - margin)
        forecast_high = current_total + projected_remaining + margin

        # Day-by-day exceedance check
        exceed_day = None
        if budget > 0 and current_total <= budget and daily_velocity > 0:
            cum = current_total
            for offset in range(1, days_remaining + 1):
                cum += daily_velocity
                if cum > budget:
                    exceed_day = day_of_month + offset
                    break
        elif budget > 0 and current_total > budget:
            exceed_day = day_of_month
    else:
        # Day-of-week pattern forecast
        method = "day_of_week"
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
                weekday_mean[wd] = daily_velocity
                weekday_std[wd] = daily_velocity * 0.25

        projected_remaining = 0.0
        variance_sum = 0.0
        exceed_day = day_of_month if (budget > 0 and current_total > budget) else None
        cum = current_total

        for offset in range(1, days_remaining + 1):
            future_date = today + timedelta(days=offset)
            wd = future_date.weekday()
            exp_day_spend = weekday_mean[wd]
            projected_remaining += exp_day_spend
            # Standard error scaled for sum of independent daily estimates
            variance_sum += (weekday_std[wd] ** 2) * 0.35
            cum += exp_day_spend
            if budget > 0 and exceed_day is None and cum > budget:
                exceed_day = day_of_month + offset

        projected_total = current_total + projected_remaining
        std_err = math.sqrt(variance_sum)
        forecast_low = max(current_total, projected_total - std_err)
        forecast_high = projected_total + std_err

    projected_surplus = (budget - projected_total) if budget > 0 else 0.0
    exceed_warning = None
    if budget > 0 and exceed_day is not None:
        if current_total > budget:
            exceed_warning = f"Budget of ₹{budget:,.0f} already exceeded"
        else:
            exceed_warning = f"Will exceed budget around day {exceed_day}"

    return {
        "method": method,
        "span_days": span_days,
        "days_remaining": days_remaining,
        "daily_velocity": round(daily_velocity, 2),
        "projected_month_end": round(projected_total, 2),
        "forecast_low": round(forecast_low, 2),
        "forecast_high": round(forecast_high, 2),
        "projected_surplus": round(projected_surplus, 2),
        "exceed_day": exceed_day,
        "exceed_warning": exceed_warning,
    }


def detect_spending_anomalies(expenses_rows, today_date=None):
    """
    Detects spending anomalies from user's expenses:
    1. Category spike (z-score >= 2.0 above category normal with >= 4 txns)
    2. Duplicate charges (same normalized title & amount within <= 2 days)
    3. New merchant with large amount (>= 2x median and >= 1000)
    expenses_rows: iterable of dicts/rows with title, amount, category, expense_date
    """
    today = today_date or date.today()
    recent_cutoff = today - timedelta(days=30)

    normalized = []
    for r in (expenses_rows or []):
        d_obj = _parse_date(r["expense_date"] if isinstance(r, dict) or hasattr(r, "__getitem__") else None)
        if not d_obj:
            continue
        amt = float(r["amount"] or 0.0)
        if amt <= 0:
            continue
        title = str(r["title"] or "").strip()
        cat = str(r["category"] or "Others").strip()
        normalized.append({
            "title": title,
            "title_norm": title.lower(),
            "amount": amt,
            "category": cat,
            "date": d_obj,
        })

    if not normalized:
        return []

    anomalies = []
    seen_keys = set()

    # 1. Category Spike (Z-score >= 2.0)
    by_cat = defaultdict(list)
    for item in normalized:
        by_cat[item["category"]].append(item)

    for cat, items in by_cat.items():
        if len(items) < 4:
            continue
        amounts = [x["amount"] for x in items]
        mean_amt = sum(amounts) / len(amounts)
        var_amt = sum((a - mean_amt) ** 2 for a in amounts) / len(amounts)
        std_amt = math.sqrt(var_amt)
        if std_amt <= 0:
            continue
        for x in items:
            if x["date"] >= recent_cutoff:
                z = (x["amount"] - mean_amt) / std_amt
                if z >= 2.0 and x["amount"] >= mean_amt * 1.5:
                    key = ("spike", x["title_norm"], x["amount"], str(x["date"]))
                    if key not in seen_keys:
                        seen_keys.add(key)
                        anomalies.append({
                            "type": "category_spike",
                            "severity": "danger",
                            "title": f"Unusual Spend in {cat}",
                            "message": (
                                f"'{x['title']}' (₹{x['amount']:,.0f} on {x['date']}) is "
                                f"{z:.1f}x std above your {cat} average of ₹{mean_amt:,.0f}."
                            ),
                            "amount": x["amount"],
                            "date": str(x["date"]),
                        })

    # 2. Duplicate Charges (same title & amount within <= 2 days in recent window)
    by_sig = defaultdict(list)
    for item in normalized:
        if item["date"] >= recent_cutoff:
            by_sig[(item["title_norm"], round(item["amount"], 2))].append(item)

    for (t_norm, amt), items in by_sig.items():
        if len(items) < 2:
            continue
        items_sorted = sorted(items, key=lambda x: x["date"])
        for i in range(1, len(items_sorted)):
            diff = (items_sorted[i]["date"] - items_sorted[i - 1]["date"]).days
            if diff <= 2:
                key = ("dup", t_norm, amt, str(items_sorted[i]["date"]))
                if key not in seen_keys:
                    seen_keys.add(key)
                    anomalies.append({
                        "type": "duplicate_charge",
                        "severity": "warning",
                        "title": "Possible Duplicate Charge",
                        "message": (
                            f"'{items_sorted[i]['title']}' for ₹{amt:,.0f} was charged twice "
                            f"within {diff} day(s) ({items_sorted[i-1]['date']} and {items_sorted[i]['date']})."
                        ),
                        "amount": amt,
                        "date": str(items_sorted[i]["date"]),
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
    1. Budget Adherence
    2. Savings Rate
    3. Subscription Load
    4. Spending Stability
    Returns score, status, breakdown list, and 3 specific tips.
    """
    budget = float(monthly_budget or 0.0)
    spent = float(total_expenses or 0.0)
    income = float(total_income or 0.0)
    subs = float(mrc_total or 0.0)

    # 1. Budget Adherence (0-25)
    if budget > 0:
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
        budget_pts = 15
        budget_detail = "Monthly budget not set"

    # 2. Savings Rate (0-25)
    if income > 0:
        sav_rate = (income - spent) / income
        if sav_rate >= 0.25:
            savings_pts = 25
        elif sav_rate >= 0:
            savings_pts = round((sav_rate / 0.25) * 25)
        else:
            savings_pts = 0
        savings_detail = f"{round(sav_rate * 100, 1)}% net savings rate"
    else:
        savings_pts = 12
        savings_detail = "Log monthly income to score savings rate"

    # 3. Subscription Load (0-25)
    denom_ref = income if income > 0 else (budget if budget > 0 else 0.0)
    if denom_ref > 0:
        sub_ratio = subs / denom_ref
        if sub_ratio <= 0.10:
            sub_pts = 25
        elif sub_ratio <= 0.30:
            sub_pts = round(25 - ((sub_ratio - 0.10) / 0.20) * 15)
        else:
            sub_pts = max(0, round(10 - min(1.0, (sub_ratio - 0.30) / 0.30) * 10))
        sub_detail = f"₹{subs:,.0f}/mo ({round(sub_ratio * 100, 1)}% of capacity)"
    else:
        sub_pts = 20 if subs == 0 else 15
        sub_detail = f"₹{subs:,.0f}/mo recurring"

    # 4. Spending Stability (0-25)
    vals = [float(v) for v in (recent_daily_totals or []) if float(v) > 0]
    if len(vals) >= 4:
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
        stab_pts = 20
        stab_detail = "Building spending baseline"

    total_score = max(0, min(100, budget_pts + savings_pts + sub_pts + stab_pts))

    if total_score >= 80:
        status, status_class = "Optimal", "positive"
    elif total_score >= 60:
        status, status_class = "Healthy", "positive"
    elif total_score >= 40:
        status, status_class = "Caution", "warning"
    else:
        status, status_class = "Critical", "negative"

    breakdown = [
        {"key": "budget", "label": "Budget Adherence", "score": budget_pts, "max": 25, "detail": budget_detail},
        {"key": "savings", "label": "Savings Rate", "score": savings_pts, "max": 25, "detail": savings_detail},
        {"key": "subscriptions", "label": "Subscription Load", "score": sub_pts, "max": 25, "detail": sub_detail},
        {"key": "stability", "label": "Spending Stability", "score": stab_pts, "max": 25, "detail": stab_detail},
    ]

    # Generate 3 specific, prioritized tips based on lowest scoring components
    tip_map = {
        "budget": (
            f"Tighten discretionary spending: you've used {budget_detail}."
            if budget > 0 else "Set a monthly budget target in Budget Management to unlock pacing alerts."
        ),
        "savings": (
            "Aim to save at least 20% of monthly income by automating a transfer on payday."
            if income > 0 else "Record your monthly income on the Income page to track your true savings rate."
        ),
        "subscriptions": (
            f"Audit recurring bills (₹{subs:,.0f}/mo) and pause any underused subscriptions."
            if subs > 0 else "Keep recurring fixed subscriptions under 15% of monthly income."
        ),
        "stability": "Spread large purchases across the month or use sinking funds to smooth daily spending spikes.",
    }
    sorted_components = sorted(breakdown, key=lambda b: b["score"])
    tips = [tip_map[c["key"]] for c in sorted_components[:3]]

    return {
        "score": total_score,
        "status": status,
        "status_class": status_class,
        "breakdown": breakdown,
        "tips": tips,
    }
