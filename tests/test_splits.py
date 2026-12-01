import unittest
from split_service import (
    compute_shares,
    compute_member_balances,
    simplify_debts_min_transactions,
    build_upi_deep_link,
)


class TestSplitService(unittest.TestCase):
    def test_equal_percentage_custom_splits(self):
        eq = compute_shares(100.0, "equal", [1, 2, 3])
        self.assertAlmostEqual(sum(v[0] for v in eq.values()), 100.0, places=2)

        pct = compute_shares(1000.0, "percentage", [1, 2], {1: 70, 2: 30})
        self.assertEqual(pct[1][0], 700.0)
        self.assertEqual(pct[2][0], 300.0)

        cust = compute_shares(500.0, "custom", [1, 2], {1: 350, 2: 150})
        self.assertEqual(cust[1][0], 350.0)
        self.assertEqual(cust[2][0], 150.0)

    def test_minimum_transactions_settle_up_clears_all_debts(self):
        # 4 members: Alice(1), Bob(2), Charlie(3), Dave(4)
        # Expense 1: Alice pays 1200 split equally (300 each)
        # Expense 2: Bob pays 400 split equally (100 each)
        # Net balances: Alice = +800, Bob = 0, Charlie = -400, Dave = -400
        expenses = [
            {
                "paid_by_member_id": 1,
                "amount": 1200.0,
                "shares": [{"member_id": m, "share_amount": 300.0} for m in [1, 2, 3, 4]],
            },
            {
                "paid_by_member_id": 2,
                "amount": 400.0,
                "shares": [{"member_id": m, "share_amount": 100.0} for m in [1, 2, 3, 4]],
            },
        ]
        balances = compute_member_balances([1, 2, 3, 4], expenses, [])
        self.assertEqual(balances[1], 800.0)
        self.assertEqual(balances[2], 0.0)
        self.assertEqual(balances[3], -400.0)
        self.assertEqual(balances[4], -400.0)

        member_info = {
            1: {"name": "Alice", "upi_id": "alice@okicici"},
            2: {"name": "Bob", "upi_id": "bob@upi"},
            3: {"name": "Charlie", "upi_id": ""},
            4: {"name": "Dave", "upi_id": ""},
        }
        plan = simplify_debts_min_transactions(balances, member_info=member_info, group_name="Goa Trip")
        # Minimum transactions should be exactly 2 (Charlie->Alice 400, Dave->Alice 400)
        self.assertEqual(len(plan), 2)
        for p in plan:
            self.assertEqual(p["to_member_id"], 1)
            self.assertEqual(p["amount"], 400.0)
            self.assertTrue(p["upi_link"].startswith("upi://pay?"))
            self.assertIn("alice%40okicici", p["upi_link"])

        # Applying settlements brings all balances to 0
        settled_balances = compute_member_balances([1, 2, 3, 4], expenses, plan)
        for b in settled_balances.values():
            self.assertAlmostEqual(b, 0.0, places=2)

    def test_upi_deep_link_format(self):
        link = build_upi_deep_link("Rohan Sharma", "rohan@ybl", 250.5, note="Dinner")
        self.assertTrue(link.startswith("upi://pay?"))
        self.assertIn("am=250.50", link)
        self.assertIn("cu=INR", link)


if __name__ == "__main__":
    unittest.main(verbosity=2)
