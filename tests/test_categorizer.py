import sqlite3
import unittest
from categorizer import SmartCategorizer, find_inconsistent_categories, apply_category_to_similar
from database import SqliteCompatConnection


SAMPLE_DESCRIPTIONS = [
    ("SWIGGY*ORDER 48291", "Food & Dining"),
    ("ZOMATO ONLINE ORDER", "Food & Dining"),
    ("STARBUCKS COFFEE BLR", "Food & Dining"),
    ("DOMINOS PIZZA IN", "Food & Dining"),
    ("MCDONALDS INDIA BURGER", "Food & Dining"),
    ("AMAZON PAY INDIA RETAIL", "Shopping"),
    ("FLIPKART INTERNET PVT", "Shopping"),
    ("BLINKIT GROCERY DELIVERY", "Shopping"),
    ("ZEPTO INSTANT MART", "Shopping"),
    ("MYNTRA DESIGNS APPAREL", "Shopping"),
    ("UBER *TRIP HELP.UBER.COM", "Transport"),
    ("OLA CABS RIDE", "Transport"),
    ("HPCL PETROL PUMP FUEL", "Transport"),
    ("IRCTC RAIL BOOKING", "Transport"),
    ("INDIGO AIRLINES TICKET", "Transport"),
    ("AIRTEL BROADBAND BILL", "Bills & Utilities"),
    ("BESCOM ELECTRICITY POWER", "Bills & Utilities"),
    ("JIO POSTPAID RECHARGE", "Bills & Utilities"),
    ("NETFLIX.COM SUBSCRIPTION", "Entertainment"),
    ("SPOTIFY PREMIUM", "Entertainment"),
    ("BOOKMYSHOW PVR CINEMA", "Entertainment"),
    ("APOLLO PHARMACY MEDICINE", "Health"),
    ("CULT.FIT GYM FITNESS", "Health"),
    ("UDEMY ONLINE COURSE", "Education"),
    ("COURSERA CERTIFICATION", "Education"),
]


class TestSmartCategorizer(unittest.TestCase):
    def test_accuracy_on_25_sample_descriptions(self):
        categorizer = SmartCategorizer()
        correct = 0
        for desc, expected in SAMPLE_DESCRIPTIONS:
            pred = categorizer.predict(desc)
            self.assertGreaterEqual(pred["confidence"], 0.0)
            self.assertLessEqual(pred["confidence"], 1.0)
            self.assertGreaterEqual(pred["confidence_pct"], 0)
            self.assertLessEqual(pred["confidence_pct"], 100)
            if pred["category"] == expected:
                correct += 1

        accuracy = (correct / len(SAMPLE_DESCRIPTIONS)) * 100.0
        print(f"\n[SmartCategorizer] Accuracy on {len(SAMPLE_DESCRIPTIONS)} samples: {correct}/{len(SAMPLE_DESCRIPTIONS)} ({accuracy:.1f}%)")
        self.assertGreaterEqual(accuracy, 85.0)

    def test_user_correction_retraining(self):
        # Teach the model a custom personal merchant mapping
        corrections = [
            ("ACME COWORKING DESK", "Bills & Utilities"),
            ("ACME WORKSPACE RENT", "Bills & Utilities"),
        ]
        categorizer = SmartCategorizer(user_corrections=corrections)
        pred_exact = categorizer.predict("ACME COWORKING DESK")
        self.assertEqual(pred_exact["category"], "Bills & Utilities")
        self.assertGreaterEqual(pred_exact["confidence_pct"], 90)
        pred_similar = categorizer.predict("ACME COWORKING PASS")
        self.assertEqual(pred_similar["category"], "Bills & Utilities")

    def test_inconsistent_category_detection_and_bulk_cleanup(self):
        raw_conn = sqlite3.connect(":memory:")
        raw_conn.row_factory = sqlite3.Row
        conn = SqliteCompatConnection(raw_conn)
        conn.execute("CREATE TABLE expenses (id INTEGER PRIMARY KEY, user_id INTEGER, title TEXT, category TEXT, expense_date TEXT)")
        conn.execute("CREATE TABLE category_training_data (id INTEGER PRIMARY KEY, user_id INTEGER, description TEXT, predicted_category TEXT, corrected_category TEXT)")
        conn.execute("INSERT INTO expenses (user_id, title, category, expense_date) VALUES (1, 'Milk', 'Food & Dining', '2026-11-10')")
        conn.execute("INSERT INTO expenses (user_id, title, category, expense_date) VALUES (1, 'Milk', 'Food & Dining', '2026-11-11')")
        conn.execute("INSERT INTO expenses (user_id, title, category, expense_date) VALUES (1, 'Milk', 'Shopping', '2026-11-12')")

        suggestions = find_inconsistent_categories(conn, 1)
        self.assertEqual(len(suggestions), 1)
        self.assertEqual(suggestions[0]["title"], "Milk")
        self.assertEqual(suggestions[0]["suggested_category"], "Food & Dining")
        self.assertEqual(suggestions[0]["fix_count"], 1)

        updated = apply_category_to_similar(conn, 1, "Milk", "Food & Dining")
        self.assertEqual(updated, 1)
        self.assertEqual(find_inconsistent_categories(conn, 1), [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
