"""
SpendWise Smart Categorizer (Module 3)
Pure-Python hybrid categorizer combining:
1. Weighted keyword / merchant rules engine
2. Lightweight TF-IDF + Multinomial Naive Bayes classifier trained on seed data + user corrections
Zero heavy external ML dependencies for fast serverless execution.
"""
import math
import re
from collections import Counter, defaultdict

DEFAULT_CATEGORIES = [
    "Food & Dining",
    "Shopping",
    "Transport",
    "Bills & Utilities",
    "Entertainment",
    "Education",
    "Health",
    "Others",
]

# Weighted keyword rules: (keyword_or_phrase, weight)
CATEGORY_RULES = {
    "Food & Dining": [
        ("swiggy", 3.0), ("zomato", 3.0), ("starbucks", 2.8), ("mcdonald", 2.8),
        ("domino", 2.8), ("pizza", 2.5), ("burger", 2.3), ("kfc", 2.5),
        ("subway", 2.2), ("cafe", 2.2), ("coffee", 2.2), ("restaurant", 2.5),
        ("bakery", 2.2), ("biryani", 2.5), ("dining", 2.3), ("lunch", 2.0),
        ("dinner", 2.0), ("breakfast", 2.0), ("food", 1.8), ("chai", 2.0),
        ("bistro", 2.2), ("kitchen", 1.8), ("eats", 2.0), ("haldiram", 2.5),
    ],
    "Shopping": [
        ("amazon", 2.8), ("flipkart", 3.0), ("myntra", 3.0), ("ajio", 2.8),
        ("blinkit", 2.8), ("zepto", 2.8), ("instamart", 2.8), ("bigbasket", 2.8),
        ("dmart", 2.8), ("zara", 2.8), ("nike", 2.6), ("adidas", 2.6),
        ("nykaa", 2.8), ("meesho", 2.8), ("decathlon", 2.6), ("ikea", 2.6),
        ("grocery", 2.3), ("groceries", 2.3), ("supermarket", 2.4), ("mart", 1.8),
        ("mall", 1.8), ("retail", 1.8), ("store", 1.5), ("shopping", 2.2),
        ("apparel", 2.2), ("electronics", 2.2),
    ],
    "Transport": [
        ("uber", 3.0), ("ola", 3.0), ("rapido", 3.0), ("irctc", 3.0),
        ("indigo", 2.8), ("airindia", 2.8), ("vistara", 2.8), ("spicejet", 2.8),
        ("makemytrip", 2.6), ("redbus", 2.8), ("fastag", 3.0), ("metro", 2.5),
        ("petrol", 2.8), ("diesel", 2.8), ("fuel", 2.6), ("hpcl", 2.8),
        ("bpcl", 2.8), ("iocl", 2.8), ("shell", 2.4), ("cab", 2.3),
        ("taxi", 2.3), ("auto", 1.8), ("flight", 2.5), ("train", 2.3),
        ("airline", 2.5), ("toll", 2.4), ("parking", 2.2), ("bus", 1.8),
    ],
    "Bills & Utilities": [
        ("electricity", 3.0), ("bescom", 3.0), ("tata power", 3.0), ("adani electricity", 3.0),
        ("tneb", 3.0), ("mahavitaran", 3.0), ("airtel", 2.8), ("jio", 2.6),
        ("vodafone", 2.6), ("bsnl", 2.6), ("broadband", 2.8), ("wifi", 2.5),
        ("fiber", 2.3), ("recharge", 2.5), ("postpaid", 2.6), ("prepaid", 2.5),
        ("water bill", 2.8), ("gas bill", 2.8), ("indane", 2.8), ("bharatgas", 2.8),
        ("lpg", 2.6), ("rent", 2.4), ("maintenance", 2.0), ("insurance", 2.3),
        ("utility", 2.3), ("utilities", 2.3), ("bill", 1.6), ("aws", 2.4),
    ],
    "Entertainment": [
        ("netflix", 3.0), ("spotify", 3.0), ("hotstar", 3.0), ("disney", 2.8),
        ("prime video", 2.8), ("youtube", 2.5), ("bookmyshow", 3.0), ("pvr", 3.0),
        ("inox", 3.0), ("cinema", 2.8), ("movie", 2.6), ("theatre", 2.5),
        ("steam", 2.6), ("playstation", 2.8), ("xbox", 2.8), ("gaming", 2.5),
        ("concert", 2.6), ("ticket", 1.8), ("amusement", 2.4), ("pub", 2.2),
    ],
    "Health": [
        ("apollo", 2.8), ("pharmeasy", 3.0), ("1mg", 3.0), ("netmeds", 3.0),
        ("medplus", 3.0), ("pharmacy", 2.8), ("medical", 2.5), ("medicine", 2.6),
        ("hospital", 2.8), ("clinic", 2.6), ("doctor", 2.6), ("dentist", 2.8),
        ("diagnostic", 2.6), ("pathology", 2.6), ("lab", 1.8), ("cult.fit", 3.0),
        ("cultfit", 3.0), ("gym", 2.6), ("fitness", 2.5), ("health", 2.2),
        ("optical", 2.5), ("lenskart", 2.6),
    ],
    "Education": [
        ("udemy", 3.0), ("coursera", 3.0), ("edx", 2.8), ("upgrad", 2.8),
        ("byju", 2.8), ("unacademy", 2.8), ("tuition", 2.8), ("college", 2.6),
        ("school", 2.5), ("university", 2.6), ("exam", 2.5), ("course", 2.4),
        ("bookstore", 2.6), ("books", 2.2), ("kindle", 2.2), ("certification", 2.5),
        ("workshop", 2.2), ("seminar", 2.2), ("stationery", 2.2),
    ],
}

# Seed training samples for the TF-IDF + Naive Bayes model
SEED_SAMPLES = [
    ("SWIGGY*ORDER 48291 BANGALORE", "Food & Dining"),
    ("ZOMATO ONLINE FOOD DELIVERY", "Food & Dining"),
    ("STARBUCKS COFFEE INDIA", "Food & Dining"),
    ("DOMINOS PIZZA OUTLET", "Food & Dining"),
    ("MCDONALDS BURGER MEAL", "Food & Dining"),
    ("CAFE COFFEE DAY ESPRESSO", "Food & Dining"),
    ("AMAZON PAY INDIA RETAIL", "Shopping"),
    ("FLIPKART INTERNET PVT LTD", "Shopping"),
    ("MYNTRA DESIGNS APPAREL", "Shopping"),
    ("BLINKIT GROCERY INSTANT", "Shopping"),
    ("ZEPTO MARKETPLACE GROCERIES", "Shopping"),
    ("DMART SUPERMARKET STORE", "Shopping"),
    ("UBER INDIA SYSTEMS TRIP", "Transport"),
    ("OLA CABS RIDE MUMBAI", "Transport"),
    ("HPCL PETROL PUMP FUEL", "Transport"),
    ("IRCTC RAIL TICKET BOOKING", "Transport"),
    ("INDIGO AIRLINES FLIGHT", "Transport"),
    ("FASTAG TOLL RECHARGE", "Transport"),
    ("AIRTEL BROADBAND FIBER BILL", "Bills & Utilities"),
    ("BESCOM ELECTRICITY POWER BILL", "Bills & Utilities"),
    ("JIO POSTPAID MOBILE RECHARGE", "Bills & Utilities"),
    ("INDANE LPG GAS CYLINDER", "Bills & Utilities"),
    ("TATA POWER UTILITY PAYMENT", "Bills & Utilities"),
    ("NETFLIX COM SUBSCRIPTION", "Entertainment"),
    ("SPOTIFY PREMIUM INDIA", "Entertainment"),
    ("BOOKMYSHOW PVR CINEMA MOVIE", "Entertainment"),
    ("STEAM GAMES PURCHASE", "Entertainment"),
    ("DISNEY HOTSTAR VIP", "Entertainment"),
    ("APOLLO PHARMACY MEDICINES", "Health"),
    ("1MG DIAGNOSTICS HEALTH LAB", "Health"),
    ("CULT FIT GYM MEMBERSHIP", "Health"),
    ("CITY HOSPITAL CLINIC CONSULTATION", "Health"),
    ("UDEMY ONLINE COURSE", "Education"),
    ("COURSERA CERTIFICATION FEE", "Education"),
    ("UNIVERSITY TUITION EXAM FEE", "Education"),
    ("CROSSWORD BOOKSTORE BOOKS", "Education"),
]


def tokenize(text: str) -> list[str]:
    """Extracts lowercase alphanumeric tokens + character/word bigrams for merchant codes."""
    if not text:
        return []
    cleaned = re.sub(r"[^a-z0-9\s]", " ", text.lower())
    words = [w for w in cleaned.split() if len(w) >= 2 and not w.isdigit()]
    tokens = list(words)
    for i in range(len(words) - 1):
        tokens.append(f"{words[i]}_{words[i + 1]}")
    return tokens


class TfidfNaiveBayesClassifier:
    """Lightweight pure-Python TF-IDF + Multinomial Naive Bayes classifier."""

    def __init__(self, alpha: float = 0.5):
        self.alpha = alpha
        self.classes = []
        self.idf = {}
        self.class_priors = {}
        self.cond_probs = {}
        self.vocab = set()
        self.trained = False

    def fit(self, samples: list[tuple[str, str, float]]):
        """
        Trains on weighted samples: list of (text, label, sample_weight).
        User corrections can pass higher weight (e.g. 3.0) than seed samples (1.0).
        """
        if not samples:
            self.trained = False
            return

        doc_tokens = []
        df = Counter()
        for text, label, weight in samples:
            toks = tokenize(text)
            if not toks:
                continue
            doc_tokens.append((toks, label, float(weight)))
            for t in set(toks):
                df[t] += 1

        n_docs = len(doc_tokens)
        if n_docs == 0:
            self.trained = False
            return

        self.vocab = set(df.keys())
        self.idf = {t: math.log((1.0 + n_docs) / (1.0 + c)) + 1.0 for t, c in df.items()}

        class_weights = defaultdict(float)
        token_tfidf_sum = defaultdict(lambda: defaultdict(float))
        class_total_tfidf = defaultdict(float)

        for toks, label, weight in doc_tokens:
            class_weights[label] += weight
            tf = Counter(toks)
            max_tf = max(tf.values())
            for t, count in tf.items():
                tfidf = (0.5 + 0.5 * (count / max_tf)) * self.idf[t] * weight
                token_tfidf_sum[label][t] += tfidf
                class_total_tfidf[label] += tfidf

        total_weight = sum(class_weights.values())
        self.classes = sorted(class_weights.keys())
        vocab_size = max(1, len(self.vocab))

        self.class_priors = {
            c: math.log(class_weights[c] / total_weight) for c in self.classes
        }
        self.cond_probs = {}
        for c in self.classes:
            denom = class_total_tfidf[c] + self.alpha * vocab_size
            default_prob = math.log(self.alpha / denom)
            probs = {"__default__": default_prob}
            for t in self.vocab:
                probs[t] = math.log((token_tfidf_sum[c].get(t, 0.0) + self.alpha) / denom)
            self.cond_probs[c] = probs

        self.trained = True

    def predict_proba(self, text: str) -> dict[str, float]:
        if not self.trained or not self.classes:
            return {"Others": 1.0}
        toks = tokenize(text)
        if not toks:
            return {"Others": 1.0}

        log_scores = {}
        for c in self.classes:
            score = self.class_priors[c]
            c_probs = self.cond_probs[c]
            default_p = c_probs["__default__"]
            for t in toks:
                if t in self.vocab:
                    score += c_probs.get(t, default_p)
            log_scores[c] = score

        max_log = max(log_scores.values())
        exp_scores = {c: math.exp(s - max_log) for c, s in log_scores.items()}
        total_exp = sum(exp_scores.values()) or 1.0
        return {c: exp_scores[c] / total_exp for c in self.classes}


def rule_based_predict(text: str) -> tuple[str, float]:
    """Scores description against keyword rules and returns (category, confidence 0..1)."""
    t = (text or "").lower()
    if not t.strip():
        return "Others", 0.35

    scores = {}
    for cat, rules in CATEGORY_RULES.items():
        cat_score = 0.0
        for kw, weight in rules:
            if kw in t:
                # Word-boundary match gets slight boost over substring match
                if re.search(rf"\b{re.escape(kw)}\b", t):
                    cat_score += weight * 1.15
                else:
                    cat_score += weight
        if cat_score > 0:
            scores[cat] = cat_score

    if not scores:
        return "Others", 0.35

    best_cat = max(scores, key=scores.get)
    best_score = scores[best_cat]
    total_score = sum(scores.values())
    dominance = best_score / total_score if total_score > 0 else 1.0

    # Map rule score to intuitive 0.65 .. 0.98 confidence
    raw_conf = 0.58 + min(0.36, best_score * 0.09) * (0.6 + 0.4 * dominance)
    return best_cat, round(min(0.98, max(0.55, raw_conf)), 2)


def detect_payment_method(text: str) -> str:
    t = (text or "").lower()
    if any(k in t for k in ["upi", "gpay", "phonepe", "paytm", "bhim"]):
        return "UPI"
    if any(k in t for k in ["atm", "cash", "wdl"]):
        return "Cash"
    if any(k in t for k in ["credit card", "cc", "visa", "mastercard", "amex"]):
        return "Credit Card"
    if any(k in t for k in ["debit card", "dc", "pos"]):
        return "Debit Card"
    if any(k in t for k in ["neft", "rtgs", "imps", "transfer", "ach"]):
        return "Bank Transfer"
    return "UPI"


class SmartCategorizer:
    """Combines keyword rules with TF-IDF Naive Bayes trained on seed + user corrections."""

    def __init__(self, user_corrections: list[tuple[str, str]] | None = None):
        self.user_corrections = user_corrections or []
        self.classifier = TfidfNaiveBayesClassifier(alpha=0.5)
        samples = [(text, cat, 1.0) for text, cat in SEED_SAMPLES]
        for desc, corrected_cat in self.user_corrections:
            if desc and corrected_cat:
                # Weight user corrections strongly so personal habits override defaults
                samples.append((desc, corrected_cat, 4.0))
        self.classifier.fit(samples)

    def predict(self, description: str) -> dict:
        rule_cat, rule_conf = rule_based_predict(description)
        nb_probs = self.classifier.predict_proba(description)
        nb_cat = max(nb_probs, key=nb_probs.get)
        nb_conf = round(float(nb_probs[nb_cat]), 2)

        # Check exact/near match in user's own corrections first
        desc_norm = (description or "").strip().lower()
        for corr_desc, corr_cat in reversed(self.user_corrections):
            if corr_desc.strip().lower() == desc_norm:
                return {
                    "category": corr_cat,
                    "confidence": 0.99,
                    "confidence_pct": 99,
                    "payment_method": detect_payment_method(description),
                    "source": "user_correction",
                }

        # Combine rules + Naive Bayes
        if self.user_corrections and nb_conf >= 0.62:
            final_cat = nb_cat
            final_conf = round(min(0.97, max(nb_conf, rule_conf if nb_cat == rule_cat else nb_conf)), 2)
            source = "user_model"
        elif rule_cat != "Others":
            final_cat = rule_cat
            if nb_cat == rule_cat:
                final_conf = round(min(0.98, (rule_conf * 0.65) + (nb_conf * 0.35) + 0.08), 2)
                source = "hybrid"
            else:
                final_conf = rule_conf
                source = "rules"
        elif nb_conf >= 0.45:
            final_cat = nb_cat
            final_conf = nb_conf
            source = "ml_classifier"
        else:
            final_cat = "Others"
            final_conf = 0.35
            source = "default"

        return {
            "category": final_cat,
            "confidence": final_conf,
            "confidence_pct": int(round(final_conf * 100)),
            "payment_method": detect_payment_method(description),
            "source": source,
        }


def get_categorizer_for_user(conn, user_id: int) -> SmartCategorizer:
    """Loads user's saved category corrections from DB and returns a trained SmartCategorizer."""
    try:
        rows = conn.execute(
            """
            SELECT description, corrected_category
            FROM category_training_data
            WHERE user_id = %s
            ORDER BY id ASC
            LIMIT 500
            """,
            (user_id,),
        ).fetchall()
        corrections = [(r["description"], r["corrected_category"]) for r in rows]
    except Exception:
        corrections = []
    return SmartCategorizer(user_corrections=corrections)


def record_category_correction(conn, user_id: int, description: str, predicted_category: str, corrected_category: str):
    """Stores a user's category correction as training data if valid and distinct."""
    desc = (description or "").strip()[:150]
    corr = (corrected_category or "").strip()
    pred = (predicted_category or "").strip()
    if not desc or not corr:
        return
    if pred == corr:
        return
    try:
        conn.execute(
            """
            INSERT INTO category_training_data (user_id, description, predicted_category, corrected_category)
            VALUES (%s, %s, %s, %s)
            """,
            (user_id, desc, pred, corr),
        )
    except Exception:
        pass


def find_inconsistent_categories(conn, user_id: int) -> list[dict]:
    """
    Finds expense descriptions that have been assigned multiple different categories
    and suggests a single unified category (preferring user's learned correction,
    otherwise the most frequent / most recent category).
    """
    rows = conn.execute(
        """
        SELECT id, title, category, expense_date
        FROM expenses
        WHERE user_id = %s
        ORDER BY expense_date DESC, id DESC
        """,
        (user_id,),
    ).fetchall()

    corr_rows = conn.execute(
        """
        SELECT description, corrected_category
        FROM category_training_data
        WHERE user_id = %s
        ORDER BY id DESC
        """,
        (user_id,),
    ).fetchall()
    learned = {}
    for cr in corr_rows:
        dn = (cr["description"] or "").strip().lower()
        if dn and dn not in learned:
            learned[dn] = cr["corrected_category"]

    groups: dict[str, list] = {}
    for r in rows:
        t_norm = (r["title"] or "").strip().lower()
        if not t_norm:
            continue
        groups.setdefault(t_norm, []).append(r)

    suggestions = []
    for t_norm, items in groups.items():
        cat_counts: dict[str, int] = {}
        for it in items:
            c = it["category"] or "Others"
            cat_counts[c] = cat_counts.get(c, 0) + 1
        if len(cat_counts) <= 1:
            continue

        if t_norm in learned:
            suggested = learned[t_norm]
        else:
            # Most frequent, tie-broken by most recent (items[0])
            suggested = max(cat_counts.keys(), key=lambda c: (cat_counts[c], c == items[0]["category"]))

        fix_count = sum(cnt for c, cnt in cat_counts.items() if c != suggested)
        if fix_count > 0:
            suggestions.append({
                "title": items[0]["title"].strip(),
                "title_norm": t_norm,
                "suggested_category": suggested,
                "current_categories": cat_counts,
                "fix_count": fix_count,
                "total_count": len(items),
            })

    suggestions.sort(key=lambda s: (-s["fix_count"], s["title_norm"]))
    return suggestions


def apply_category_to_similar(conn, user_id: int, title: str, target_category: str, predicted_category: str = "") -> int:
    """Updates all matching-description expenses to `target_category` and records the correction."""
    t_clean = (title or "").strip()
    cat_clean = (target_category or "").strip()
    if not t_clean or not cat_clean:
        return 0
    cur = conn.execute(
        """
        UPDATE expenses
        SET category = %s
        WHERE user_id = %s AND LOWER(TRIM(title)) = LOWER(TRIM(%s)) AND category != %s
        """,
        (cat_clean, user_id, t_clean, cat_clean),
    )
    record_category_correction(conn, user_id, t_clean, predicted_category or "Inconsistent", cat_clean)
    return cur.rowcount or 0
