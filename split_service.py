"""
SpendWise Split Expenses Service (Module 6)
Computes per-member net balances, minimum-transactions debt simplification,
UPI deep links (upi://pay?...), and group activity feeds.
"""
from urllib.parse import quote


def compute_shares(total_amount: float, split_type: str, member_ids: list[int], raw_values: dict[int, float] | None = None) -> dict[int, tuple[float, float | None]]:
    """
    Computes per-member (share_amount, share_pct) for equal, percentage, or custom splits.
    Raises ValueError if inputs are invalid or totals do not match.
    """
    total = round(float(total_amount), 2)
    if total <= 0:
        raise ValueError("Total amount must be greater than 0.")
    if not member_ids:
        raise ValueError("At least one member must be included in the split.")

    raw_values = raw_values or {}
    n = len(member_ids)
    result = {}

    if split_type == "equal":
        base = round(total / n, 2)
        remainder = round(total - (base * n), 2)
        pct = round(100.0 / n, 2)
        for idx, mid in enumerate(member_ids):
            amt = round(base + (remainder if idx == 0 else 0.0), 2)
            result[mid] = (amt, pct)
        return result

    if split_type == "percentage":
        pct_sum = sum(float(raw_values.get(mid, 0.0)) for mid in member_ids)
        if abs(pct_sum - 100.0) > 0.5:
            raise ValueError(f"Percentages must add up to 100% (currently {pct_sum:.1f}%).")
        running_amt = 0.0
        for idx, mid in enumerate(member_ids):
            pct = round(float(raw_values.get(mid, 0.0)), 2)
            if pct < 0:
                raise ValueError("Percentages cannot be negative.")
            if idx == n - 1:
                amt = round(total - running_amt, 2)
            else:
                amt = round((total * pct) / 100.0, 2)
                running_amt += amt
            if amt < 0:
                raise ValueError("Computed share amount cannot be negative.")
            result[mid] = (amt, pct)
        return result

    if split_type == "custom":
        amt_sum = round(sum(float(raw_values.get(mid, 0.0)) for mid in member_ids), 2)
        if abs(amt_sum - total) > 0.01:
            raise ValueError(f"Custom amounts must add up to ₹{total:,.2f} (currently ₹{amt_sum:,.2f}).")
        for mid in member_ids:
            amt = round(float(raw_values.get(mid, 0.0)), 2)
            if amt < 0:
                raise ValueError("Custom split amounts cannot be negative.")
            pct = round((amt / total) * 100.0, 2) if total > 0 else 0.0
            result[mid] = (amt, pct)
        return result

    raise ValueError(f"Unsupported split type: {split_type}")


def compute_member_balances(member_ids: list[int], expenses: list[dict], settlements: list[dict]) -> dict[int, float]:
    """
    Computes net balance per member:
    - Positive balance => member is owed money
    - Negative balance => member owes money
    """
    balances = {mid: 0.0 for mid in member_ids}

    for exp in expenses:
        payer_id = exp["paid_by_member_id"]
        amt = float(exp["amount"] or 0.0)
        if payer_id in balances:
            balances[payer_id] += amt
        for sh in exp.get("shares", []):
            mid = sh["member_id"]
            if mid in balances:
                balances[mid] -= float(sh["share_amount"] or 0.0)

    for st in settlements:
        f_id = st["from_member_id"]
        t_id = st["to_member_id"]
        amt = float(st["amount"] or 0.0)
        if f_id in balances:
            balances[f_id] += amt
        if t_id in balances:
            balances[t_id] -= amt

    return {mid: round(val, 2) for mid, val in balances.items()}


def build_upi_deep_link(payee_name: str, payee_upi: str | None, amount: float, note: str = "SpendWise Split Settle Up") -> str:
    """Builds a standard UPI deep link (upi://pay?...) for instant mobile payment."""
    pa = (payee_upi or "").strip() or f"{payee_name.lower().replace(' ', '')}@upi"
    pn = quote(payee_name.strip() or "Member")
    tn = quote(note.strip()[:60])
    am = f"{round(float(amount), 2):.2f}"
    return f"upi://pay?pa={quote(pa)}&pn={pn}&am={am}&cu=INR&tn={tn}"


def simplify_debts_min_transactions(balances: dict[int, float], member_info: dict[int, dict] | None = None, group_name: str = "SpendWise") -> list[dict]:
    """
    Minimum-transactions settle-up algorithm (greedy matching of largest debtor & largest creditor).
    Clears all debts in at most N-1 transactions (often fewer when debts cancel out).
    """
    member_info = member_info or {}
    debtors = []   # [member_id, positive_amount_owed]
    creditors = [] # [member_id, positive_amount_to_receive]

    for mid, bal in balances.items():
        b = round(float(bal), 2)
        if b < -0.01:
            debtors.append([mid, round(-b, 2)])
        elif b > 0.01:
            creditors.append([mid, b])

    debtors.sort(key=lambda x: x[1], reverse=True)
    creditors.sort(key=lambda x: x[1], reverse=True)

    transfers = []
    i, j = 0, 0
    while i < len(debtors) and j < len(creditors):
        d_id, d_amt = debtors[i]
        c_id, c_amt = creditors[j]
        pay_amt = round(min(d_amt, c_amt), 2)

        if pay_amt > 0.01:
            from_meta = member_info.get(d_id, {"name": f"Member {d_id}", "upi_id": ""})
            to_meta = member_info.get(c_id, {"name": f"Member {c_id}", "upi_id": ""})
            transfers.append({
                "from_member_id": d_id,
                "from_name": from_meta.get("name", f"Member {d_id}"),
                "to_member_id": c_id,
                "to_name": to_meta.get("name", f"Member {c_id}"),
                "to_upi_id": to_meta.get("upi_id") or "",
                "amount": pay_amt,
                "upi_link": build_upi_deep_link(
                    to_meta.get("name", "Member"),
                    to_meta.get("upi_id"),
                    pay_amt,
                    note=f"Settle up: {group_name}",
                ),
            })

        debtors[i][1] = round(d_amt - pay_amt, 2)
        creditors[j][1] = round(c_amt - pay_amt, 2)
        if debtors[i][1] <= 0.01:
            i += 1
        if creditors[j][1] <= 0.01:
            j += 1

    return transfers
