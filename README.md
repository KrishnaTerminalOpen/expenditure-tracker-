# SpendWise — Intelligent Personal Finance Operating System

[![Live Demo](https://img.shields.io/badge/Live%20Demo-myspendwise--app.vercel.app-f97316?style=for-the-badge&logo=vercel)](https://myspendwise-app.vercel.app)
[![Python](https://img.shields.io/badge/Python-3.12-3b82f6?style=for-the-badge&logo=python)](https://python.org)
[![Flask](https://img.shields.io/badge/Flask-3.x-10b981?style=for-the-badge&logo=flask)](https://flask.palletsprojects.com)
[![OpenAPI](https://img.shields.io/badge/API%20Docs-Swagger%20OpenAPI%203.0-85ea2d?style=for-the-badge&logo=swagger)](https://myspendwise-app.vercel.app/api/docs)

SpendWise is a full-stack, offline-capable personal finance and expense intelligence web application built with **Python (Flask)**, **Turso LibSQL / SQLite**, and a dark-mode FinTech UI. It combines multi-account net worth tracking, AI natural-language assistance, hybrid ML smart categorization, day-of-week forecasting, anomaly detection, Splitwise-style group bill splitting, receipt scanning, TOTP 2FA security, and a public REST API.

---

## 🌐 Live Links
- **Production App**: [https://myspendwise-app.vercel.app](https://myspendwise-app.vercel.app)
- **Interactive API Docs (Swagger UI)**: [https://myspendwise-app.vercel.app/api/docs](https://myspendwise-app.vercel.app/api/docs)
- **OpenAPI Spec**: [`/api/openapi.json`](https://myspendwise-app.vercel.app/api/openapi.json)
- **Repository**: [https://github.com/KrishnaTerminalOpen/expenditure-tracker-](https://github.com/KrishnaTerminalOpen/expenditure-tracker-)

---

## 📸 Screenshots
> Add screenshots from your deployment to `docs/screenshots/` or capture them directly from the live app:
- **Executive Dashboard**: Net Worth, Monthly Income, Cash Flow, Savings Rate %, Dual Income-vs-Expense Chart, Day-of-Week Forecast, and Financial Health Score (`0–100`) with 3 actionable tips.
- **AI Financial Assistant**: Dedicated `/assistant` workspace + global floating chat drawer with natural-language Q&A and confirmation cards for expense logging.
- **Accounts & Transfers**: Bank, Cash, Digital Wallet, and Credit Card accounts with real-time automatic balance updates and inter-account transfers.
- **Split Expenses**: Group balances, minimum-transactions Settle Up plan, and `upi://pay?...` deep links.
- **Savings Goals & What-If Simulator**: SVG progress rings, projected completion dates, and interactive category reduction sliders.

---

## ✨ Core Features

1. **Income, Accounts & Net Worth**: Track `bank`, `cash`, `wallet`, and `credit_card` accounts, record `salary`/`freelance`/`gift`/`other` income, execute inter-account transfers, and view real-time Net Worth, Cash Flow, and Savings Rate %.
2. **AI Financial Assistant**: Natural-language Q&A over your own data (`get_spending_summary`, `list_expenses`, `get_budget_status`) and confirmation-gated expense logging (`create_expense`) powered by Gemini function calling with per-user rate limiting and graceful fallback.
3. **Smart Categorization**: Pure-Python hybrid engine combining weighted merchant rules + **TF-IDF Multinomial Naive Bayes** retrained from your own corrections, live suggestions on Add Expense, and an interactive Statement Import Preview (PDF, CSV, XLSX) with confidence scores.
4. **Forecasting, Anomaly Detection & Health Score**: Day-of-week pattern forecasting (with `<30d` daily-average fallback), confidence range, `"Will exceed budget around day X"` alerts, z-score/duplicate/large-new-merchant anomaly detection in Insights & notification bell, and a 4-factor Financial Health Score (`0–100`).
5. **Savings Goals & What-If Simulator**: Goal cards with SVG progress rings, monthly contribution needed, projected completion date, `"Add money"` ledger, and real-baseline category cutback sliders.
6. **Split Expenses (Splitwise-style)**: Create trip/roommate groups, split bills equally, by percentage, or custom amounts, view per-member balances, and settle up using a minimum-transactions algorithm with `upi://pay?...` deep links.
7. **Receipt Scanning**: Upload bill photos (JPG/PNG/WEBP) or PDFs (up to 5 MB), extract merchant/amount/date via Vision LLM (or PDF fallback), edit before saving, and view attached receipts inline.
8. **Security Hardening**: Optional TOTP 2FA (QR code setup + one-time backup codes), active sessions/devices list with revoke, login rate limiting & temporary lockout, security audit log, CSRF protection, hardened response headers & cookie flags, JSON data export, and password-confirmed account deletion.
9. **PWA & Offline-First**: Installable manifest + service worker (`/sw.js`), offline expense queue in `localStorage` with duplicate conflict handling (`/api/expenses/sync`), and real-time **Live Sync** status with pending count.
10. **Public REST API & CI/CD**: Per-user API keys in Profile, OpenAPI 3.0 spec + Swagger UI at `/api/docs`, GitHub Actions lint & test workflow, and Docker support.

---

## 🏗️ Architecture

```mermaid
flowchart LR
    U[Browser / Installed PWA] -->|HTTPS + CSRF / Session| F[Flask App]
    API[External Client / Scripts] -->|Bearer API Key| V1[REST API v1 & Swagger]
    V1 --> F
    U -->|Offline Queue| SW[Service Worker & localStorage]
    SW -->|Back Online: /api/expenses/sync| F
    F --> S[Domain Services: Categorizer, Analytics, Splits, Security]
    S --> DB[(Turso LibSQL / SQLite)]
    F -->|Function Calling / Vision OCR| G[Google Gemini API]
```

---

## 🛠️ Tech Stack

| Layer | Technologies |
|---|---|
| **Backend** | Python 3.12, Flask 3.x, Jinja2 |
| **Database** | Turso LibSQL Cloud & SQLite3 (parameterized queries, multi-tenant isolation) |
| **ML & Analytics** | Pure-Python TF-IDF + Naive Bayes, Z-score Anomaly Detector, Day-of-Week Forecaster |
| **AI & Vision** | Google Gemini REST API (Function Calling & Receipt Vision OCR) |
| **Auth & Security** | Bcrypt, Google Identity Services, RFC 6238 TOTP 2FA, CSRF & Security Headers |
| **Frontend & PWA** | Vanilla JS, Chart.js, FontAwesome 6, Service Worker, Web App Manifest |
| **Docs & DevOps** | OpenAPI 3.0 / Swagger UI, GitHub Actions CI, Docker, Vercel |

---

## 🚀 Setup Steps

### 1. Local Development
```bash
git clone https://github.com/KrishnaTerminalOpen/expenditure-tracker-.git
cd expenditure-tracker-
python -m venv .venv
source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env        # Fill in your environment variables
python app.py
```
Open `http://127.0.0.1:5000`.

### 2. Docker
```bash
docker build -t spendwise .
docker run -p 5000:5000 --env-file .env spendwise
```

### 3. Run Unit & Integration Tests
```bash
PYTHONPATH=. python -m unittest discover -s tests -v
```

---

## 🔐 Environment Variables

| Variable | Required | Description |
|---|---|---|
| `FLASK_SECRET_KEY` | Yes | Secret key used for Flask session signing |
| `TURSO_DATABASE_URL` | Prod | Turso LibSQL database URL (`libsql://...`) |
| `TURSO_AUTH_TOKEN` | Prod | Turso JWT auth token |
| `GOOGLE_CLIENT_ID` | Optional | Google OAuth 2.0 Web Client ID for Sign-In |
| `GEMINI_API_KEY` | Optional | Google Gemini API key for AI Assistant & Receipt Vision OCR |
| `GEMINI_MODEL` | Optional | Gemini model name (default: `gemini-2.5-flash`) |

---

## 📖 API Documentation
- Interactive Swagger UI: `/api/docs`
- OpenAPI 3.0 JSON Spec: `/api/openapi.json`
- Generate and revoke personal API keys under **Profile -> Personal API Keys**.

---

## 🔮 Future Improvements
- Recurring income & bill auto-posting scheduler
- Multi-currency conversion with live FX rates
- Shared group invites via email notifications
