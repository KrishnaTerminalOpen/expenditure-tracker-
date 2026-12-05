import calendar
from datetime import date, datetime, time as dt_time, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

DEFAULT_TIMEZONE = "Asia/Kolkata"


def get_user_timezone(tz_name: str = DEFAULT_TIMEZONE):
    try:
        return ZoneInfo(tz_name or DEFAULT_TIMEZONE)
    except ZoneInfoNotFoundError:
        return timezone(timedelta(hours=5, minutes=30))


def get_user_today(tz_name: str = DEFAULT_TIMEZONE, now_utc: datetime | None = None) -> date:
    tz = get_user_timezone(tz_name)
    base_utc = now_utc or datetime.now(timezone.utc)
    if base_utc.tzinfo is None:
        base_utc = base_utc.replace(tzinfo=timezone.utc)
    return base_utc.astimezone(tz).date()


def get_user_now(tz_name: str = DEFAULT_TIMEZONE, now_utc: datetime | None = None) -> datetime:
    tz = get_user_timezone(tz_name)
    base_utc = now_utc or datetime.now(timezone.utc)
    if base_utc.tzinfo is None:
        base_utc = base_utc.replace(tzinfo=timezone.utc)
    return base_utc.astimezone(tz)


def get_month_bounds(ref_date: date) -> tuple[date, date]:
    last_day = calendar.monthrange(ref_date.year, ref_date.month)[1]
    return date(ref_date.year, ref_date.month, 1), date(ref_date.year, ref_date.month, last_day)


def get_previous_month_bounds(ref_date: date) -> tuple[date, date]:
    first_curr = date(ref_date.year, ref_date.month, 1)
    prev_end = first_curr - timedelta(days=1)
    prev_start = date(prev_end.year, prev_end.month, 1)
    return prev_start, prev_end


def parse_expense_local_date(raw_ts: str | date | datetime | None, tz_name: str = DEFAULT_TIMEZONE) -> date | None:
    """
    Parses an expense_date string/object and returns the calendar date in the user's timezone.
    - Aware ISO timestamps (e.g. '...Z', '...+00:00', '...+05:30') are converted to `tz_name`.
    - Naive timestamps ('YYYY-MM-DD HH:MM:SS' or 'YYYY-MM-DD') are interpreted as already in `tz_name`.
    """
    if raw_ts is None:
        return None
    if isinstance(raw_ts, datetime):
        if raw_ts.tzinfo is not None:
            return raw_ts.astimezone(get_user_timezone(tz_name)).date()
        return raw_ts.date()
    if isinstance(raw_ts, date):
        return raw_ts

    s = str(raw_ts).strip()
    if not s:
        return None

    # Date-only string YYYY-MM-DD
    if len(s) == 10 and s[4] == "-" and s[7] == "-":
        try:
            return datetime.strptime(s, "%Y-%m-%d").date()
        except ValueError:
            return None

    # Handle ISO strings with trailing Z or timezone offset
    normalized = s.replace(" ", "T")
    if normalized.endswith("Z"):
        normalized = normalized[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(normalized)
        if dt.tzinfo is not None:
            return dt.astimezone(get_user_timezone(tz_name)).date()
        return dt.date()
    except ValueError:
        pass

    # Fallback prefix YYYY-MM-DD
    try:
        return datetime.strptime(s[:10], "%Y-%m-%d").date()
    except ValueError:
        return None


def to_utc_timestamp_str(raw_date: str | None = None, tz_name: str = DEFAULT_TIMEZONE, now_utc: datetime | None = None) -> str:
    """
    Normalizes an input date/timestamp into a UTC ISO-8601 string ('YYYY-MM-DDTHH:MM:SSZ')
    while preserving the intended calendar date in the user's timezone (`tz_name`).
    """
    tz = get_user_timezone(tz_name)
    base_utc = now_utc or datetime.now(timezone.utc)
    if base_utc.tzinfo is None:
        base_utc = base_utc.replace(tzinfo=timezone.utc)

    s = (raw_date or "").strip()
    if not s:
        return base_utc.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    # Already has explicit timezone ('Z' or +HH:MM / -HH:MM)
    normalized = s.replace(" ", "T")
    if normalized.endswith("Z"):
        normalized = normalized[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(normalized)
        if dt.tzinfo is not None:
            return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        # Naive datetime -> treat as user's local timezone
        local_dt = dt.replace(tzinfo=tz)
        return local_dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        pass

    # Date-only 'YYYY-MM-DD': combine with current local time in tz_name, then convert to UTC
    try:
        d = datetime.strptime(s[:10], "%Y-%m-%d").date()
        local_now_t = base_utc.astimezone(tz).time().replace(microsecond=0)
        local_dt = datetime.combine(d, local_now_t, tzinfo=tz)
        return local_dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        return base_utc.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def get_period_summary(
    conn,
    user_id: int,
    start_date: date | str | None,
    end_date: date | str | None,
    tz_name: str = DEFAULT_TIMEZONE,
    today_date: date | None = None,
) -> dict:
    """
    Single shared selector for Dashboard, Budget, Analytics, Insights, and History.
    Groups expenses using the user's timezone (`tz_name`, default Asia/Kolkata) so
    UTC/TIMESTAMPTZ timestamps near midnight are attributed to the exact local calendar day/month.
    """
    rows = conn.execute(
        """
        SELECT id, title, amount, category, payment_method, expense_date, notes, account_id
        FROM expenses
        WHERE user_id = %s
        ORDER BY expense_date DESC, id DESC
        """,
        (user_id,),
    ).fetchall()
    return compute_summary_from_rows(rows, start_date, end_date, tz_name=tz_name, today_date=today_date)


def compute_summary_from_rows(
    rows,
    start_date: date | str | None,
    end_date: date | str | None,
    tz_name: str = DEFAULT_TIMEZONE,
    today_date: date | None = None,
) -> dict:
    """Computes period summary metrics from already-fetched/filtered expense rows."""
    today = today_date or get_user_today(tz_name)
    start_d = parse_expense_local_date(start_date, tz_name) if start_date else None
    end_d = parse_expense_local_date(end_date, tz_name) if end_date else None

    total_spent = 0.0
    count = 0
    spent_today = 0.0
    cat_totals: dict[str, float] = {}
    cat_counts: dict[str, int] = {}
    daily_map: dict[str, float] = {}
    matched_rows = []

    for r in rows:
        local_d = parse_expense_local_date(r["expense_date"], tz_name)
        if local_d is None:
            continue
        if start_d and local_d < start_d:
            continue
        if end_d and local_d > end_d:
            continue

        amt = float(r["amount"] or 0.0)
        cat = r["category"] or "Other"
        d_str = local_d.strftime("%Y-%m-%d")

        total_spent += amt
        count += 1
        if local_d == today:
            spent_today += amt

        cat_totals[cat] = cat_totals.get(cat, 0.0) + amt
        cat_counts[cat] = cat_counts.get(cat, 0) + 1
        daily_map[d_str] = daily_map.get(d_str, 0.0) + amt
        matched_rows.append(r)

    total_spent = round(total_spent, 2)
    spent_today = round(spent_today, 2)

    sorted_cats = sorted(cat_totals.items(), key=lambda kv: (-kv[1], kv[0]))
    categories = []
    for cat, amt in sorted_cats:
        pct = round((amt / total_spent) * 100) if total_spent > 0 else 0
        categories.append(
            {
                "category": cat,
                "total": round(amt, 2),
                "count": cat_counts.get(cat, 0),
                "percentage": int(pct),
            }
        )

    cat_labels = [c["category"] for c in categories]
    cat_values = [c["total"] for c in categories]
    cat_percentages = [c["percentage"] for c in categories]

    if categories:
        highest_category = categories[0]["category"]
        highest_category_amount = categories[0]["total"]
        highest_category_pct = categories[0]["percentage"]
    else:
        highest_category = "No Expenses Yet"
        highest_category_amount = 0.0
        highest_category_pct = 0

    daily_totals = [
        {
            "date": d_str,
            "label": d_str[-5:],
            "day_num": d_str[-2:],
            "total": round(amt, 2),
        }
        for d_str, amt in sorted(daily_map.items(), key=lambda kv: kv[0])
    ]

    distinct_days = len(daily_map)
    avg_daily = round(total_spent / distinct_days, 2) if distinct_days > 0 else 0.0

    return {
        "total_spent": total_spent,
        "count": count,
        "spent_today": spent_today,
        "categories": categories,
        "cat_labels": cat_labels,
        "cat_values": cat_values,
        "cat_percentages": cat_percentages,
        "cat_map": {c["category"]: c["total"] for c in categories},
        "highest_category": highest_category,
        "highest_category_amount": highest_category_amount,
        "highest_category_pct": highest_category_pct,
        "daily_totals": daily_totals,
        "daily_map": {k: round(v, 2) for k, v in daily_map.items()},
        "distinct_days": distinct_days,
        "avg_daily": avg_daily,
        "recent_txns": matched_rows[:5],
        "start_date": start_d.strftime("%Y-%m-%d") if start_d else None,
        "end_date": end_d.strftime("%Y-%m-%d") if end_d else None,
        "today_str": today.strftime("%Y-%m-%d"),
    }


def build_daily_series_to_today(daily_map: dict, month_start: date, today_date: date) -> tuple[list[str], list[float]]:
    """
    Builds a gap-free daily series from the 1st of the month (`month_start`) through `today_date`,
    filling days with no spending with 0.0 and formatting labels as e.g. '01 Dec'.
    """
    labels = []
    values = []
    cur = month_start
    while cur <= today_date:
        d_str = cur.strftime("%Y-%m-%d")
        labels.append(cur.strftime("%d %b"))
        values.append(round(float(daily_map.get(d_str, 0.0)), 2))
        cur += timedelta(days=1)
    return labels, values
