import unittest
from categorizer import SmartCategorizer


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


if __name__ == "__main__":
    unittest.main(verbosity=2)
