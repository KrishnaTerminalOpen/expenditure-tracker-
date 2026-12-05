"""
SpendWise Web Application
Full Python Flask Backend powering the 8 modules shown in the design:
1. Authentication & Profile
2. Dashboard
3. Expense Management (CRUD + Filter + Search + Add Modal)
4. Category & Payment Management
5. Budget Management
6. Analytics & Reports
7. Notifications & Spending Insights
8. Expense History, Search & Export (CSV & PDF)
"""
import os
import io
import re
import csv
import json
import time
import base64
import secrets
from datetime import datetime, date, timedelta
from functools import wraps
from flask import (
    Flask, render_template, request, redirect, url_for,
    session, flash, jsonify, Response, make_response
)
from dotenv import load_dotenv
from database import get_db, close_db, init_db, hash_pw, check_pw, sync_account_balance, execute_transfer, transaction, upsert_notification
from pdf_generator import generate_expense_pdf
from avatars import get_avatar_for_user, get_initials
from assistant_service import check_and_record_rate_limit, run_assistant_turn
from categorizer import (
    SmartCategorizer,
    get_categorizer_for_user,
    record_category_correction,
    find_inconsistent_categories,
    apply_category_to_similar,
)
from financial_analytics import (
    compute_month_end_forecast,
    detect_spending_anomalies,
    compute_financial_health_score,
)
from split_service import (
    compute_shares,
    compute_member_balances,
    simplify_debts_min_transactions,
)
from receipt_service import validate_receipt_file, extract_receipt_fields
from security_service import (
    generate_totp_secret,
    verify_totp_code,
    build_otpauth_uri,
    generate_backup_codes,
    consume_backup_code,
    encrypt_totp_secret,
    decrypt_totp_secret,
    cleanup_expired_security_records,
    check_login_lockout,
    record_login_failure,
    clear_login_failures,
    parse_device_label,
    create_user_session,
    log_audit_event,
)
from subscription_service import (
    advance_one_cycle,
    process_user_subscriptions,
    compute_next_due_date,
)
from period_summary import (
    DEFAULT_TIMEZONE,
    get_user_today,
    get_user_now,
    get_month_bounds,
    get_previous_month_bounds,
    get_period_summary,
    compute_summary_from_rows,
    build_daily_series_to_today,
    parse_expense_local_date,
    to_utc_timestamp_str,
)
advance_subscription_due_date = advance_one_cycle

# Load environment variables from .env file
load_dotenv()

app = Flask(__name__)
app.teardown_appcontext(close_db)
app.secret_key = os.getenv("FLASK_SECRET_KEY", "spendwise-super-secret-production-key-2026")
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.config["SESSION_COOKIE_SECURE"] = (os.getenv("VERCEL") == "1" or os.getenv("HTTPS_ONLY") == "1")
GOOGLE_CLIENT_ID = os.getenv(
    "GOOGLE_CLIENT_ID", 
    "783317210882-p01hrecg6m83ihgj9i5lo97f2fhpirri.apps.googleusercontent.com"
).strip() or "783317210882-p01hrecg6m83ihgj9i5lo97f2fhpirri.apps.googleusercontent.com"

@app.template_filter('cat_class')
def cat_class(cat_name):
    mapping = {
        'Food & Dining': 'cat-dot-food',
        'Shopping': 'cat-dot-shopping',
        'Transport': 'cat-dot-transport',
        'Bills & Utilities': 'cat-dot-bills',
        'Entertainment': 'cat-dot-entertainment',
        'Education': 'cat-dot-education',
        'Health': 'cat-dot-health'
    }
    return mapping.get(cat_name, 'cat-dot-others')

@app.template_filter('fa_icon')
def fa_icon_filter(icon_name):
    """Normalizes legacy Lucide and custom icon names to FontAwesome 6 Free names."""
    mapping = {
        'smartphone': 'mobile-screen',
        'banknote': 'money-bill-wave',
        'wallet-cards': 'credit-card',
        'circle-ellipsis': 'ellipsis',
        'grid': 'layer-group'
    }
    return mapping.get(icon_name, icon_name or 'circle-dot')

@app.template_filter('notif_time')
def format_notif_time(val):
    if not val:
        return ""
    val_str = str(val).strip()

    dt = None
    for fmt in ('%Y-%m-%d %H:%M:%S', '%Y-%m-%dT%H:%M:%S', '%Y-%m-%dT%H:%M', '%Y-%m-%d %H:%M', '%Y-%m-%d'):
        try:
            dt = datetime.strptime(val_str, fmt)
            break
        except ValueError:
            continue

    if not dt:
        return val_str

    now = datetime.now()
    diff = now - dt
    total_seconds = diff.total_seconds()

    # If within 2 minutes: "Just now"
    if 0 <= total_seconds < 120:
        return "Just now"

    # If today
    if dt.date() == now.date():
        if 0 <= total_seconds < 3600:
            minutes = max(1, int(total_seconds // 60))
            return f"{minutes}m ago"
        return dt.strftime("Today, %I:%M %p")

    # If yesterday
    yesterday = (now - timedelta(days=1)).date()
    if dt.date() == yesterday:
        return dt.strftime("Yesterday, %I:%M %p")

    # If this year: e.g. "Nov 23, 11:57 PM"
    if dt.year == now.year:
        return dt.strftime("%b %d, %Y, %I:%M %p")

    return dt.strftime("%b %d, %Y, %I:%M %p")

# Ensure DB is ready
init_db()

def login_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if 'user_id' not in session and 'user_email' not in session:
            return redirect(url_for('login'))
        user = get_current_user()
        if not user:
            session.clear()
            flash("Please sign in to access your account.", "info")
            return redirect(url_for('login'))
        return f(*args, **kwargs)
    return decorated_function

_USER_CACHE = {}
_CAT_CACHE = {}
_PM_CACHE = {}
_DASHBOARD_CACHE = {}

def invalidate_dashboard_cache(uid=None):
    if uid:
        _DASHBOARD_CACHE.pop(uid, None)
        _ACCOUNTS_CACHE.pop(uid, None)
    else:
        _DASHBOARD_CACHE.clear()
        _ACCOUNTS_CACHE.clear()

def invalidate_user_cache(uid=None):
    if uid:
        _USER_CACHE.pop(uid, None)
    else:
        _USER_CACHE.clear()

def invalidate_user_categories(uid=None):
    if uid:
        _CAT_CACHE.pop(uid, None)
    else:
        _CAT_CACHE.clear()

def invalidate_user_payment_methods(uid=None):
    if uid:
        _PM_CACHE.pop(uid, None)
    else:
        _PM_CACHE.clear()

def get_user_categories(uid, conn=None):
    now = time.time()
    if uid in _CAT_CACHE and now < _CAT_CACHE[uid][1]:
        return _CAT_CACHE[uid][0]
    if conn is None:
        conn = get_db()
    cats = conn.execute("SELECT * FROM categories WHERE user_id = %s", (uid,)).fetchall()
    _CAT_CACHE[uid] = (cats, now + 120)
    return cats

def get_user_payment_methods(uid, conn=None):
    now = time.time()
    if uid in _PM_CACHE and now < _PM_CACHE[uid][1]:
        return _PM_CACHE[uid][0]
    if conn is None:
        conn = get_db()
    pms = conn.execute("SELECT * FROM payment_methods WHERE user_id = %s", (uid,)).fetchall()
    _PM_CACHE[uid] = (pms, now + 120)
    return pms

def get_current_user():
    if 'user_id' not in session and 'user_email' not in session:
        return None

    try:
        from flask import g, has_app_context
        if has_app_context() and hasattr(g, 'current_user') and g.current_user is not None:
            return g.current_user
    except Exception:
        pass

    uid = session.get('user_id')
    now = time.time()
    if uid and uid in _USER_CACHE:
        cached_user, expire_at = _USER_CACHE[uid]
        if now < expire_at:
            try:
                from flask import g, has_app_context
                if has_app_context():
                    g.current_user = cached_user
            except Exception:
                pass
            return cached_user

    conn = get_db()
    user = None
    try:
        # 1. Lookup by user_id
        if 'user_id' in session:
            user = conn.execute("SELECT * FROM users WHERE id = %s", (session['user_id'],)).fetchone()

        # 2. In serverless environments (e.g. Vercel), if instance changed or id not found, look up by email
        if not user and session.get('user_email'):
            user = conn.execute("SELECT * FROM users WHERE LOWER(email) = %s", (session['user_email'].lower(),)).fetchone()
            if user:
                session['user_id'] = user['id']

        # 3. If user was created in an earlier ephemeral container, auto-sync/recreate in this container
        if not user and session.get('user_email'):
            email = session.get('user_email').strip().lower()
            name = session.get('user_name') or email.split('@')[0]
            google_id = session.get('google_id')
            avatar = session.get('user_avatar') or get_avatar_for_user(name, email)
            monthly_budget = float(session.get('monthly_budget', 0.0) or 0.0)

            cursor = conn.cursor()
            cursor.execute("""
                INSERT INTO users (name, email, password_hash, google_id, monthly_budget, avatar)
                VALUES (%s, %s, NULL, %s, %s, %s)
                RETURNING id
            """, (name, email, google_id, monthly_budget, avatar))
            new_id = cursor.fetchone()['id']

            # Seed default categories for this user in this container
            cats = [
                ("Food & Dining", "utensils", "#f97316", 5000.0),
                ("Shopping", "shopping-bag", "#ec4899", 4000.0),
                ("Transport", "car", "#3b82f6", 2500.0),
                ("Bills & Utilities", "receipt", "#10b981", 2000.0),
                ("Entertainment", "film", "#8b5cf6", 2000.0),
                ("Education", "graduation-cap", "#6366f1", 1500.0),
                ("Health", "heart-pulse", "#ef4444", 2000.0),
                ("Others", "layer-group", "#64748b", 3000.0)
            ]
            for cname, icon, color, limit in cats:
                cursor.execute(
                    "INSERT INTO categories (user_id, name, icon, color, budget_limit) VALUES (%s, %s, %s, %s, %s)",
                    (new_id, cname, icon, color, limit)
                )

            # Seed default payment methods
            pmethods = [
                ("UPI", "mobile-screen", 1),
                ("Cash", "money-bill-wave", 0),
                ("Debit Card", "credit-card", 0),
                ("Credit Card", "credit-card", 0),
                ("Bank Transfer", "landmark", 0),
                ("Others", "ellipsis", 0)
            ]
            for pname, picon, is_def in pmethods:
                cursor.execute(
                    "INSERT INTO payment_methods (user_id, name, icon, is_default) VALUES (%s, %s, %s, %s)",
                    (new_id, pname, picon, is_def)
                )
            conn.commit()
            session['user_id'] = new_id
            user = conn.execute("SELECT * FROM users WHERE id = %s", (new_id,)).fetchone()

        # 4. Restore monthly_budget from session or cookie if present and user has no budget set
        if user and (user['monthly_budget'] is None or float(user['monthly_budget']) <= 0):
            restored_b = 0.0
            sess_b = float(session.get('monthly_budget', 0.0) or 0.0)
            if sess_b > 0:
                restored_b = sess_b
            else:
                try:
                    cookie_b = float(request.cookies.get('spendwise_saved_budget', 0.0) or 0.0)
                    cookie_email = (request.cookies.get('spendwise_budget_email') or '').lower()
                    if cookie_b > 0 and (not cookie_email or cookie_email == (user['email'] or '').lower()):
                        restored_b = cookie_b
                except Exception:
                    pass

            if restored_b > 0:
                conn.execute("UPDATE users SET monthly_budget = %s WHERE id = %s", (restored_b, user['id']))
                conn.commit()
                session['monthly_budget'] = restored_b
                user = conn.execute("SELECT * FROM users WHERE id = %s", (user['id'],)).fetchone()
            else:
                session['monthly_budget'] = 0.0

        if user and (not user['avatar'] or 'photo-1534528741775' in (user['avatar'] or '')):
            try:
                auto_avatar = get_avatar_for_user(user['name'], user['email'])
                conn.execute("UPDATE users SET avatar = %s WHERE id = %s", (auto_avatar, user['id']))
                conn.commit()
                user = conn.execute("SELECT * FROM users WHERE id = %s", (user['id'],)).fetchone()
            except Exception:
                pass

        # 5. Sync active theme from session or cookie
        if user:
            cookie_theme = request.cookies.get('spendwise_theme')
            sess_theme = session.get('theme')
            active_theme = sess_theme or cookie_theme
            if active_theme in ['light', 'dark'] and user['theme'] != active_theme:
                try:
                    conn.execute("UPDATE users SET theme = %s WHERE id = %s", (active_theme, user['id']))
                    conn.commit()
                    user = conn.execute("SELECT * FROM users WHERE id = %s", (user['id'],)).fetchone()
                except Exception:
                    pass
    except Exception as e:
        print(f"Error in get_current_user: {e}")
    finally:
        conn.close()

    if user:
        _USER_CACHE[user['id']] = (user, time.time() + 60)
        try:
            from flask import g, has_app_context
            if has_app_context():
                g.current_user = user
        except Exception:
            pass

    return user

_ACCOUNTS_CACHE = {}          # uid -> (accounts_list, expiry_ts)
_SESSION_REVOKED_CACHE = {}   # session_token -> (is_revoked_bool, expiry_ts)


def invalidate_accounts_cache(uid=None):
    if uid is not None:
        _ACCOUNTS_CACHE.pop(uid, None)
    else:
        _ACCOUNTS_CACHE.clear()


@app.context_processor
def inject_user_context():
    if request.path.startswith('/static') or request.path.startswith('/api/'):
        return {
            'current_user': None,
            'budget_is_set': True,
            'google_client_id': GOOGLE_CLIENT_ID,
            'unread_notifs_count': 0,
            'user_accounts': [],
            'csrf_token': session.get('csrf_token', '')
        }

    user = get_current_user()
    budget_set = True if user else False
    unread_count = 0
    user_accounts = []
    if user:
        if 'unread_notifs_count' in session:
            unread_count = session['unread_notifs_count']
        else:
            try:
                conn = get_db()
                row = conn.execute("SELECT COUNT(*) as c FROM notifications WHERE user_id = %s AND is_read = 0", (user['id'],)).fetchone()
                unread_count = row['c'] if row else 0
                session['unread_notifs_count'] = unread_count
                conn.close()
            except Exception:
                unread_count = 0

        uid = user['id']
        now_ts = time.time()
        cached_acc = _ACCOUNTS_CACHE.get(uid)
        if cached_acc and cached_acc[1] > now_ts:
            user_accounts = cached_acc[0]
        else:
            try:
                conn = get_db()
                user_accounts = [dict(r) for r in conn.execute("SELECT id, name, type, opening_balance, current_balance, color, icon, is_default FROM accounts WHERE user_id = %s ORDER BY is_default DESC, name ASC", (uid,)).fetchall()]
                conn.close()
                _ACCOUNTS_CACHE[uid] = (user_accounts, now_ts + 60)
            except Exception:
                user_accounts = []

    if "csrf_token" not in session:
        session["csrf_token"] = secrets.token_urlsafe(32)

    return {
        'current_user': user,
        'budget_is_set': budget_set,
        'google_client_id': GOOGLE_CLIENT_ID,
        'unread_notifs_count': unread_count,
        'user_accounts': user_accounts,
        'csrf_token': session["csrf_token"]
    }

@app.after_request
def apply_security_headers(response):
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
    response.headers.setdefault("X-XSS-Protection", "1; mode=block")
    if request.is_secure or os.getenv("VERCEL") == "1":
        response.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
    if request.path in ('/login', '/register', '/login/2fa', '/reset-password'):
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    return response

@app.before_request
def enforce_compulsory_budget():
    # Allow static assets without check
    if request.path.startswith('/static'):
        return None

    # CSRF protection for authenticated state-changing requests (skipped for auth endpoints, API v1 & test mode)
    if request.method in ('POST', 'PUT', 'DELETE') and not app.config.get('TESTING'):
        if request.path not in ('/auth/google', '/login', '/register', '/login/2fa', '/reset-password') and not request.path.startswith('/api/v1/'):
            sent_token = (
                request.headers.get('X-CSRF-Token')
                or request.form.get('csrf_token')
                or (request.get_json(silent=True) or {}).get('csrf_token')
            )
            expected = session.get('csrf_token')
            if expected and sent_token != expected:
                if request.is_json or request.path.startswith('/api/'):
                    return jsonify({"error": "Invalid or missing CSRF token."}), 403
                flash("Security check failed (CSRF). Please refresh and try again.", "danger")
                return redirect(request.referrer or url_for('login'))

    # Verify session has not been revoked (cached 45s to avoid extra DB hit on every navigation)
    if 'user_id' in session and session.get('session_token'):
        stoken = session['session_token']
        now_ts = time.time()
        cached_rev = _SESSION_REVOKED_CACHE.get(stoken)
        is_revoked = False
        if cached_rev and cached_rev[1] > now_ts:
            is_revoked = cached_rev[0]
        else:
            try:
                conn = get_db()
                srow = conn.execute(
                    "SELECT is_revoked FROM user_sessions WHERE session_token = %s AND user_id = %s",
                    (stoken, session['user_id'])
                ).fetchone()
                conn.close()
                is_revoked = bool(srow and srow['is_revoked'])
                _SESSION_REVOKED_CACHE[stoken] = (is_revoked, now_ts + 45)
            except Exception:
                is_revoked = False

        if is_revoked:
            session.clear()
            flash("Your session was revoked from another device. Please sign in again.", "warning")
            return redirect(url_for('login'))

    # Endpoints always permitted even when monthly budget is not configured
    exempt_endpoints = {
        'static',
        'index',
        'login',
        'register',
        'reset_password',
        'google_auth',
        'logout',
        'expenses',
        'set_initial_budget',
        'toggle_theme',
        'toggle_audio',
        'first_transaction',
        'onboarding'
    }

    if 'user_id' in session or 'user_email' in session:
        user = get_current_user()
        if not user:
            session.clear()
            return redirect(url_for('login'))

# ==========================================
# MODULE 1: AUTHENTICATION & PROFILE
# ==========================================

@app.route('/auth/google', methods=['POST'])
def google_auth():
    """
    Real-time Google Identity Services token verification and login/signup endpoint.
    Receives JSON with Google ID token credential, validates it via google-auth,
    authenticates or registers the user, and returns destination redirect URL.
    """
    if not request.is_json:
        return jsonify({"success": False, "message": "Invalid request format. JSON expected."}), 400

    data = request.get_json() or {}
    token = data.get('credential', '').strip()
    access_token = data.get('access_token', '').strip()

    if not token and not access_token:
        return jsonify({"success": False, "message": "Missing Google authentication credential."}), 400

    client_id = os.getenv("GOOGLE_CLIENT_ID", "").strip() or GOOGLE_CLIENT_ID
    if not client_id:
        return jsonify({
            "success": False, 
            "message": "Google Client ID is not configured on the server. Please set GOOGLE_CLIENT_ID in .env."
        }), 500

    try:
        sub = ""
        email = ""
        name = ""
        picture = ""

        if token:
            from google.oauth2 import id_token as google_id_token
            from google.auth.transport import requests as google_requests

            # Verify Google ID token cryptographically with official google-auth library
            idinfo = google_id_token.verify_oauth2_token(
                token,
                google_requests.Request(),
                client_id
            )

            # Confirm issuer is genuine Google Identity Service
            if idinfo.get('iss') not in ['accounts.google.com', 'https://accounts.google.com']:
                return jsonify({"success": False, "message": "Invalid Google token issuer."}), 400

            # Enforce that email is verified by Google
            if not idinfo.get('email_verified', False):
                return jsonify({"success": False, "message": "Your Google email address is unverified."}), 400

            sub = str(idinfo.get('sub', '')).strip()
            email = idinfo.get('email', '').strip().lower()
            name = idinfo.get('name', '').strip() or email.split('@')[0]
            picture = idinfo.get('picture', '').strip()
        elif access_token:
            import urllib.request
            import json as json_lib
            req = urllib.request.Request(
                "https://www.googleapis.com/oauth2/v3/userinfo",
                headers={"Authorization": f"Bearer {access_token}"}
            )
            with urllib.request.urlopen(req, timeout=10) as resp:
                uinfo = json_lib.loads(resp.read().decode('utf-8'))

            if not uinfo.get('email_verified', False):
                return jsonify({"success": False, "message": "Your Google email address is unverified."}), 400

            sub = str(uinfo.get('sub', '')).strip()
            email = uinfo.get('email', '').strip().lower()
            name = uinfo.get('name', '').strip() or email.split('@')[0]
            picture = uinfo.get('picture', '').strip()

        if not email or not sub:
            return jsonify({"success": False, "message": "Incomplete Google profile returned."}), 400

        conn = get_db()
        cursor = conn.cursor()

        # Step 1: Check if user exists by google_id
        user = cursor.execute("SELECT * FROM users WHERE google_id = %s", (sub,)).fetchone()

        # Step 2: If not found by google_id, check by email to link existing traditional account
        if not user:
            user = cursor.execute("SELECT * FROM users WHERE LOWER(email) = %s", (email,)).fetchone()
            if user:
                # Link Google ID and update avatar with picture if provided
                new_avatar = picture if picture else user['avatar']
                cursor.execute("""
                    UPDATE users 
                    SET google_id = %s, avatar = COALESCE(NULLIF(%s, ''), avatar)
                    WHERE id = %s
                """, (sub, new_avatar, user['id']))
                conn.commit()
                user = cursor.execute("SELECT * FROM users WHERE id = %s", (user['id'],)).fetchone()

        # Step 3: If still no user, create a new user automatically with no extra form
        if not user:
            avatar_url = picture if picture else get_avatar_for_user(name, email)
            cursor.execute("""
                INSERT INTO users (name, email, password_hash, google_id, monthly_budget, avatar)
                VALUES (%s, %s, NULL, %s, 0.0, %s)
                RETURNING id
            """, (name, email, sub, avatar_url))
            new_user_id = cursor.fetchone()['id']

            # Seed default categories for new user
            cats = [
                ("Food & Dining", "utensils", "#f97316", 0.0),
                ("Shopping", "shopping-bag", "#ec4899", 0.0),
                ("Transport", "car", "#3b82f6", 0.0),
                ("Bills & Utilities", "receipt", "#10b981", 0.0),
                ("Entertainment", "film", "#8b5cf6", 0.0),
                ("Education", "graduation-cap", "#6366f1", 0.0),
                ("Health", "heart-pulse", "#ef4444", 0.0),
                ("Others", "layer-group", "#64748b", 0.0)
            ]
            for cname, icon, color, limit in cats:
                cursor.execute(
                    "INSERT INTO categories (user_id, name, icon, color, budget_limit) VALUES (%s, %s, %s, %s, %s)",
                    (new_user_id, cname, icon, color, limit)
                )

            # Seed default payment methods
            pmethods = [
                ("UPI", "mobile-screen", 1),
                ("Cash", "money-bill-wave", 0),
                ("Debit Card", "credit-card", 0),
                ("Credit Card", "credit-card", 0),
                ("Bank Transfer", "landmark", 0),
                ("Others", "ellipsis", 0)
            ]
            for pname, picon, is_def in pmethods:
                cursor.execute(
                    "INSERT INTO payment_methods (user_id, name, icon, is_default) VALUES (%s, %s, %s, %s)",
                    (new_user_id, pname, picon, is_def)
                )

            # Welcome notification
            cursor.execute("""
                INSERT INTO notifications (user_id, title, message, type, is_read, created_at)
                VALUES (%s, 'Welcome to SpendWise!', 'Logged in with Google. Configure your monthly budget to unlock all features.', 'success', 0, %s)
            """, (new_user_id, datetime.now().strftime('%Y-%m-%d %H:%M:%S')))
            conn.commit()

            user = cursor.execute("SELECT * FROM users WHERE id = %s", (new_user_id,)).fetchone()
        else:
            # Existing user: update picture if provided and avatar is missing or generic
            if picture and (not user['avatar'] or 'unsplash' in user['avatar']):
                cursor.execute("UPDATE users SET avatar = %s WHERE id = %s", (picture, user['id']))
                conn.commit()
                user = cursor.execute("SELECT * FROM users WHERE id = %s", (user['id'],)).fetchone()

        # Check client budget passed from frontend localStorage or cookie
        client_budget_raw = data.get('client_budget', '')
        client_budget_set = bool(data.get('client_budget_set'))
        try:
            client_budget = float(client_budget_raw)
        except (ValueError, TypeError):
            client_budget = 0.0

        user_budget = float(user['monthly_budget'] or 0.0)
        cookie_budget_raw = request.cookies.get('spendwise_saved_budget')
        cookie_email = (request.cookies.get('spendwise_budget_email') or '').lower()
        if user_budget <= 0 and cookie_budget_raw and (not cookie_email or cookie_email == user['email'].lower()):
            try:
                cookie_budget = float(cookie_budget_raw)
                if cookie_budget > 0:
                    client_budget = cookie_budget
            except ValueError:
                pass

        if user_budget <= 0 and client_budget > 0:
            user_budget = client_budget
            cursor.execute("UPDATE users SET monthly_budget = %s WHERE id = %s", (user_budget, user['id']))
            conn.commit()
            user = cursor.execute("SELECT * FROM users WHERE id = %s", (user['id'],)).fetchone()

        ip_addr = request.headers.get('X-Forwarded-For', request.remote_addr or '').split(',')[0].strip()
        sess_token = create_user_session(conn, user['id'], request.headers.get('User-Agent', ''), ip_addr)
        log_audit_event(conn, user['id'], 'LOGIN_GOOGLE', 'Google Sign-In succeeded', ip_addr)
        conn.close()

        # Start clean user session (same auth system used across the entire app)
        session.clear()
        session['user_id'] = user['id']
        session['user_name'] = user['name']
        session['user_email'] = user['email']
        session['google_id'] = user['google_id']
        session['user_avatar'] = user['avatar']
        session['monthly_budget'] = float(user['monthly_budget'] or 0.0)
        session['session_token'] = sess_token

        # All users signing in with Google always land directly on the Dashboard!
        redirect_url = url_for('dashboard')

        resp = jsonify({
            "success": True,
            "message": "Signed in successfully with Google.",
            "redirect_url": redirect_url
        })
        if float(user['monthly_budget'] or 0.0) > 0:
            resp.set_cookie('spendwise_saved_budget', str(user['monthly_budget']), max_age=31536000, httponly=False, samesite='Lax')
            resp.set_cookie('spendwise_budget_email', user['email'].lower(), max_age=31536000, httponly=False, samesite='Lax')
            resp.set_cookie('spendwise_budget_set', 'true', max_age=31536000, httponly=False, samesite='Lax')
        return resp

    except ValueError as e:
        return jsonify({"success": False, "message": f"Google authentication failed: {str(e)}"}), 401
    except Exception as e:
        return jsonify({"success": False, "message": f"Server authentication error: {str(e)}"}), 500

@app.route('/login', methods=['GET', 'POST'])
def login():
    if request.method == 'POST':
        email = request.form.get('email', '').strip()
        password = request.form.get('password', '').strip()
        client_budget_raw = request.form.get('client_budget', '').strip()
        client_budget_set = request.form.get('client_budget_set', '').strip().lower() in ('true', '1')

        try:
            client_budget = float(client_budget_raw)
        except (ValueError, TypeError):
            client_budget = 0.0

        conn = get_db()
        ip_addr = request.headers.get('X-Forwarded-For', request.remote_addr or '').split(',')[0].strip()

        is_locked, rem_secs = check_login_lockout(conn, email, ip_addr)
        if is_locked:
            conn.close()
            rem_mins = max(1, (rem_secs + 59) // 60)
            flash(f"Too many failed login attempts. Account temporarily locked for {rem_mins} minute(s).", "danger")
            return render_template('auth.html', active_tab='login', email=email), 429

        user = conn.execute("SELECT * FROM users WHERE LOWER(email) = LOWER(%s)", (email,)).fetchone()

        if user and check_pw(password, user['password_hash']):
            clear_login_failures(conn, email, ip_addr)
            user_id = user['id']
            user_name = user['name']
            user_email = user['email']
            user_google_id = user['google_id']
            user_avatar = user['avatar']
            user_budget = float(user['monthly_budget'] or 0.0)
            two_fa_enabled = bool(user.get('totp_enabled') or user.get('two_factor_enabled'))

            # Check if cookie has a saved budget for this user
            cookie_budget_raw = request.cookies.get('spendwise_saved_budget')
            cookie_email = (request.cookies.get('spendwise_budget_email') or '').lower()
            if user_budget <= 0 and cookie_budget_raw and (not cookie_email or cookie_email == user_email.lower()):
                try:
                    cookie_budget = float(cookie_budget_raw)
                    if cookie_budget > 0:
                        client_budget = cookie_budget
                except ValueError:
                    pass

            # If user had set a budget on this browser/account or previously, restore it into the database!
            if user_budget <= 0 and client_budget > 0:
                conn.execute("UPDATE users SET monthly_budget = %s WHERE id = %s", (client_budget, user_id))
                conn.commit()
                user_budget = client_budget

            if two_fa_enabled:
                conn.close()
                session.clear()
                session['pending_2fa_user_id'] = user_id
                session['pending_2fa_budget'] = user_budget
                return redirect(url_for('login_2fa'))

            sess_token = create_user_session(conn, user_id, request.headers.get('User-Agent', ''), ip_addr)
            log_audit_event(conn, user_id, 'LOGIN', 'Password login succeeded', ip_addr)
            conn.close()

            session.clear()  # Clear any stale session data before logging in
            session['user_id'] = user_id
            session['user_name'] = user_name
            session['user_email'] = user_email
            session['google_id'] = user_google_id
            session['user_avatar'] = user_avatar
            session['monthly_budget'] = user_budget
            session['session_token'] = sess_token

            # Any user who logs in ALWAYS lands directly inside on the Dashboard!
            resp = make_response(redirect(url_for('dashboard')))
            if user_budget > 0:
                resp.set_cookie('spendwise_saved_budget', str(user_budget), max_age=31536000, httponly=False, samesite='Lax')
                resp.set_cookie('spendwise_budget_email', user_email.lower(), max_age=31536000, httponly=False, samesite='Lax')
                resp.set_cookie('spendwise_budget_set', 'true', max_age=31536000, httponly=False, samesite='Lax')
            return resp
        else:
            fail_cnt, locked_until = record_login_failure(conn, email, ip_addr)
            if user:
                log_audit_event(conn, user['id'], 'LOGIN_FAILED', f'Failed password attempt ({fail_cnt}/5)', ip_addr)
            conn.close()
            incorrect_pw = bool(user)
            if locked_until:
                flash("Too many failed login attempts. Your login is locked for 15 minutes.", "danger")
                return render_template('auth.html', active_tab='login', email=email, incorrect_pw=incorrect_pw), 429
            if incorrect_pw:
                flash(f"Incorrect password entered for this account (attempt {fail_cnt}/5).", "danger")
            else:
                flash("Invalid email or password. Please try again.", "danger")
            return render_template('auth.html', active_tab='login', email=email, incorrect_pw=incorrect_pw)

    # GET request:
    # Always render the login page when visiting /login
    email = request.args.get('email', '').strip()
    return render_template('auth.html', active_tab='login', email=email)

@app.route('/login/2fa', methods=['GET', 'POST'])
def login_2fa():
    pending_uid = session.get('pending_2fa_user_id')
    if not pending_uid:
        return redirect(url_for('login'))

    if request.method == 'POST':
        code = request.form.get('code', '').strip()
        conn = get_db()
        user = conn.execute("SELECT * FROM users WHERE id = %s", (pending_uid,)).fetchone()
        if not user:
            conn.close()
            session.clear()
            return redirect(url_for('login'))

        ip_addr = request.headers.get('X-Forwarded-For', request.remote_addr or '').split(',')[0].strip()
        raw_secret = decrypt_totp_secret(user.get('totp_secret') or user.get('two_factor_secret'))
        valid_totp = verify_totp_code(raw_secret, code)
        valid_backup = False
        if not valid_totp:
            stored_codes = user.get('totp_backup_codes') or user.get('two_factor_backup_codes')
            valid_backup, updated_codes = consume_backup_code(stored_codes, code)
            if valid_backup:
                conn.execute("UPDATE users SET totp_backup_codes = %s WHERE id = %s", (updated_codes, user['id']))
                conn.commit()

        if valid_totp or valid_backup:
            sess_token = create_user_session(conn, user['id'], request.headers.get('User-Agent', ''), ip_addr)
            log_audit_event(conn, user['id'], 'LOGIN_2FA', '2FA verification succeeded' + (' (backup code)' if valid_backup else ''), ip_addr)
            conn.close()

            pending_budget = float(session.get('pending_2fa_budget') or user['monthly_budget'] or 0.0)
            session.clear()
            session['user_id'] = user['id']
            session['user_name'] = user['name']
            session['user_email'] = user['email']
            session['google_id'] = user['google_id']
            session['user_avatar'] = user['avatar']
            session['monthly_budget'] = pending_budget
            session['session_token'] = sess_token

            return redirect(url_for('dashboard'))

        log_audit_event(conn, user['id'], 'LOGIN_2FA_FAILED', 'Invalid 2FA code entered', ip_addr)
        conn.close()
        flash("Invalid 2FA or backup code. Please try again.", "danger")

    return render_template('verify_2fa.html')


@app.route('/reset-password', methods=['GET', 'POST'])
def reset_password():
    if request.method == 'GET':
        email = request.args.get('email', '').strip()
        return render_template('reset_password.html', email=email)

    email = request.form.get('email', '').strip()
    new_password = request.form.get('new_password', '').strip()
    confirm_password = request.form.get('confirm_password', '').strip()

    if not email or not new_password or not confirm_password:
        flash("All fields are required to reset your password.", "danger")
        return render_template('reset_password.html', email=email)

    if len(new_password) < 6:
        flash("Password must be at least 6 characters long.", "danger")
        return render_template('reset_password.html', email=email)

    if new_password != confirm_password:
        flash("Passwords do not match. Please try again.", "danger")
        return render_template('reset_password.html', email=email)

    conn = get_db()
    user = conn.execute("SELECT * FROM users WHERE email = %s", (email,)).fetchone()

    if not user:
        conn.close()
        flash("No account registered with that email address. Please check your email or create an account.", "danger")
        return render_template('reset_password.html', email=email)

    if user['password_hash'] and check_pw(new_password, user['password_hash']):
        conn.close()
        flash("New password cannot be the same as your old password. Please choose a different password.", "warning")
        return render_template('reset_password.html', email=email)

    pw_hash = hash_pw(new_password)
    conn.execute("UPDATE users SET password_hash = %s WHERE id = %s", (pw_hash, user['id']))
    ip_addr = request.headers.get('X-Forwarded-For', request.remote_addr or '').split(',')[0].strip()
    log_audit_event(conn, user['id'], 'PASSWORD_CHANGE', 'Password updated via reset flow', ip_addr)
    conn.commit()
    conn.close()
    invalidate_user_cache(user['id'])

    # Automatically sign in the user with updated credentials
    session['user_id'] = user['id']
    session['user_name'] = user['name']
    session['user_email'] = user['email']
    session['google_id'] = user['google_id']
    session['user_avatar'] = user['avatar']
    session['monthly_budget'] = float(user['monthly_budget'] or 0.0)

    flash(f"🎉 Password has been reset successfully! Welcome back, {user['name']}.", "success")
    return redirect(url_for('dashboard'))

@app.route('/register', methods=['GET', 'POST'])
def register():
    if request.method == 'POST':
        name = request.form.get('name', '').strip()
        email = request.form.get('email', '').strip()
        password = request.form.get('password', '').strip()
        confirm_password = request.form.get('confirm_password', '').strip()

        if not name or not email or not password:
            flash("All fields are required.", "danger")
            return render_template('auth.html', active_tab='register', name=name, email=email)

        if password != confirm_password:
            flash("Passwords do not match.", "danger")
            return render_template('auth.html', active_tab='register', name=name, email=email)

        conn = get_db()
        existing = conn.execute("SELECT id FROM users WHERE email = %s", (email,)).fetchone()
        if existing:
            conn.close()
            flash("An account with this email already exists.", "danger")
            return render_template('auth.html', active_tab='register', name=name)

        hashed = hash_pw(password)
        user_avatar = get_avatar_for_user(name, email)
        cursor = conn.cursor()
        cursor.execute("""
            INSERT INTO users (name, email, password_hash, monthly_budget, avatar)
            VALUES (%s, %s, %s, 0.0, %s)
            RETURNING id
        """, (name, email, hashed, user_avatar))
        new_user_id = cursor.fetchone()['id']

        # Seed initial categories for new user (0.0 limit until user configures it)
        cats = [
            ("Food & Dining", "utensils", "#f97316", 0.0),
            ("Shopping", "shopping-bag", "#ec4899", 0.0),
            ("Transport", "car", "#3b82f6", 0.0),
            ("Bills & Utilities", "receipt", "#10b981", 0.0),
            ("Entertainment", "film", "#8b5cf6", 0.0),
            ("Education", "graduation-cap", "#6366f1", 0.0),
            ("Health", "heart-pulse", "#ef4444", 0.0),
            ("Others", "layer-group", "#64748b", 0.0)
        ]
        for cname, icon, color, limit in cats:
            cursor.execute("INSERT INTO categories (user_id, name, icon, color, budget_limit) VALUES (%s, %s, %s, %s, %s)",
                           (new_user_id, cname, icon, color, limit))

        # Seed payment methods
        pmethods = [
            ("UPI", "mobile-screen", 1),
            ("Cash", "money-bill-wave", 0),
            ("Debit Card", "credit-card", 0),
            ("Credit Card", "credit-card", 0),
            ("Bank Transfer", "landmark", 0),
            ("Others", "ellipsis", 0)
        ]
        for pname, picon, is_def in pmethods:
            cursor.execute("INSERT INTO payment_methods (user_id, name, icon, is_default) VALUES (%s, %s, %s, %s)",
                           (new_user_id, pname, picon, is_def))

        # Welcome notification
        cursor.execute("""
            INSERT INTO notifications (user_id, title, message, type, is_read, created_at)
            VALUES (%s, 'Welcome to SpendWise!', 'Track your expenses, set budgets, and gain smart insights effortlessly.', 'success', 0, %s)
        """, (new_user_id, datetime.now().strftime('%Y-%m-%d %H:%M:%S')))

        conn.commit()
        conn.close()
        invalidate_dashboard_cache(new_user_id)

        # Clear any session so the user signs in fresh from the login page
        session.clear()
        flash(f"🎉 Account created successfully! Please sign in with your email and password.", "success")
        return redirect(url_for('login', email=email))

    return render_template('auth.html', active_tab='register')

@app.route('/first-transaction', methods=['GET', 'POST'])
@app.route('/onboarding', methods=['GET', 'POST'])
@login_required
def first_transaction():
    user = get_current_user()
    conn = get_db()
    uid = user['id']

    if request.method == 'POST':
        title = request.form.get('title', '').strip()
        amount_raw = request.form.get('amount', '0').strip()
        try:
            amount = float(amount_raw)
        except ValueError:
            amount = 0.0

        category = request.form.get('category', 'Others')
        payment_method = request.form.get('payment_method', 'UPI')
        expense_date = request.form.get('expense_date', '').strip()
        notes = request.form.get('notes', '').strip()
        monthly_budget = request.form.get('monthly_budget', '').strip()

        if not expense_date:
            expense_date = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        else:
            expense_date = expense_date.replace('T', ' ')
            if len(expense_date) == 16:
                expense_date += ":00"

        mb_val = 0.0
        if monthly_budget:
            try:
                mb_val = float(monthly_budget)
                if mb_val > 0:
                    conn.execute("UPDATE users SET monthly_budget = %s WHERE id = %s", (mb_val, uid))
                    session['monthly_budget'] = mb_val
            except ValueError:
                pass

        if amount > 0 and title:
            cursor = conn.cursor()
            cursor.execute("""
                INSERT INTO expenses (user_id, title, amount, category, payment_method, expense_date, notes)
                VALUES (%s, %s, %s, %s, %s, %s, %s)
            """, (uid, title, amount, category, payment_method, expense_date, notes))

            # Celebratory milestone notification
            cursor.execute("""
                INSERT INTO notifications (user_id, title, message, type, is_read, created_at)
                VALUES (%s, '🎉 First Expense Recorded!', 'Congratulations! You have officially initiated your SpendWise tracking journey.', 'success', 0, %s)
            """, (uid, datetime.now().strftime('%Y-%m-%d %H:%M:%S')))
            conn.commit()

        conn.close()
        session['skip_onboarding'] = True
        flash("🎉 Fantastic! Your first transaction has been logged. Welcome to your financial dashboard!", "success")
        resp = make_response(redirect(url_for('dashboard', first_txn=1)))
        if mb_val > 0:
            resp.set_cookie('spendwise_saved_budget', str(mb_val), max_age=31536000, httponly=False, samesite='Lax')
            resp.set_cookie('spendwise_budget_email', (user['email'] or '').lower(), max_age=31536000, httponly=False, samesite='Lax')
            resp.set_cookie('spendwise_budget_set', 'true', max_age=31536000, httponly=False, samesite='Lax')
        return resp

    # GET request
    categories = conn.execute("SELECT * FROM categories WHERE user_id = %s ORDER BY id ASC", (uid,)).fetchall()
    payment_methods = conn.execute("SELECT * FROM payment_methods WHERE user_id = %s ORDER BY is_default DESC, id ASC", (uid,)).fetchall()
    conn.close()

    return render_template('onboarding.html', user=user, categories=categories, payment_methods=payment_methods)

@app.route('/logout')
def logout():
    uid = session.get('user_id')
    tok = session.get('session_token')
    ip_addr = request.headers.get('X-Forwarded-For', request.remote_addr or '').split(',')[0].strip()
    if uid:
        try:
            conn = get_db()
            if tok:
                conn.execute("UPDATE user_sessions SET is_revoked = TRUE WHERE session_token = %s AND user_id = %s", (tok, uid))
            log_audit_event(conn, uid, 'LOGOUT', 'User signed out', ip_addr)
            conn.close()
        except Exception:
            pass
    session.clear()
    flash("You have been signed out.", "info")
    return redirect(url_for('login'))

@app.route('/profile', methods=['GET', 'POST'])
@login_required
def profile():
    user = get_current_user()
    conn = get_db()
    if request.method == 'POST':
        name = request.form.get('name', '').strip()
        mb_raw = request.form.get('monthly_budget', '').strip()
        try:
            monthly_budget = float(mb_raw) if mb_raw else float(user['monthly_budget'] or 0.0)
        except ValueError:
            monthly_budget = float(user['monthly_budget'] or 0.0)
        currency = request.form.get('currency', '₹')
        theme = request.form.get('theme', 'dark')
        avatar = request.form.get('avatar', '').strip()

        if not avatar:
            avatar = get_avatar_for_user(name, user['email'])

        conn.execute("""
            UPDATE users SET name = %s, monthly_budget = %s, currency = %s, theme = %s, avatar = %s
            WHERE id = %s
        """, (name, monthly_budget, currency, theme, avatar, user['id']))
        conn.commit()
        session['user_name'] = name
        session['user_avatar'] = avatar
        session['monthly_budget'] = monthly_budget
        session['theme'] = theme
        flash("Profile updated successfully!", "success")
        resp = make_response(redirect(url_for('profile')))
        resp.set_cookie('spendwise_theme', theme, max_age=31536000, httponly=False, samesite='Lax')
        if monthly_budget > 0:
            resp.set_cookie('spendwise_saved_budget', str(monthly_budget), max_age=31536000, httponly=False, samesite='Lax')
            resp.set_cookie('spendwise_budget_email', (user['email'] or '').lower(), max_age=31536000, httponly=False, samesite='Lax')
            resp.set_cookie('spendwise_budget_set', 'true', max_age=31536000, httponly=False, samesite='Lax')
        return resp

    # Stats for profile card
    total_spent = conn.execute("SELECT COALESCE(SUM(amount), 0) FROM expenses WHERE user_id = %s", (user['id'],)).fetchone()[0]
    total_txns = conn.execute("SELECT COUNT(*) FROM expenses WHERE user_id = %s", (user['id'],)).fetchone()[0]

    # Active sessions & audit log
    sess_rows = conn.execute(
        "SELECT id, session_token, user_agent, ip_addr, created_at, last_seen FROM user_sessions WHERE user_id = %s AND is_revoked = FALSE ORDER BY id DESC LIMIT 15",
        (user['id'],)
    ).fetchall()
    curr_tok = session.get('session_token')
    active_sessions = [
        {
            "id": r['id'],
            "device": parse_device_label(r['user_agent']),
            "ip_addr": r['ip_addr'] or 'Unknown',
            "created_at": r['created_at'],
            "is_current": bool(curr_tok and r['session_token'] == curr_tok),
        }
        for r in sess_rows
    ]

    audit_logs = conn.execute(
        "SELECT action, details, ip_addr, created_at FROM audit_logs WHERE user_id = %s ORDER BY id DESC LIMIT 25",
        (user['id'],)
    ).fetchall()

    has_password = bool(user['password_hash'] and not str(user['password_hash']).startswith('google_oauth_'))
    two_factor_enabled = bool(user.get('totp_enabled') or user.get('two_factor_enabled'))
    api_keys = conn.execute(
        "SELECT id, name, key_prefix, created_at, last_used_at FROM api_keys WHERE user_id = %s AND is_revoked = FALSE ORDER BY id DESC",
        (user['id'],)
    ).fetchall()
    conn.close()
    return render_template(
        'profile.html',
        user=user,
        current_page='profile',
        total_spent=total_spent,
        total_txns=total_txns,
        active_sessions=active_sessions,
        audit_logs=audit_logs,
        has_password=has_password,
        two_factor_enabled=two_factor_enabled,
        new_backup_codes=session.pop('new_backup_codes', None),
        api_keys=api_keys,
        new_api_key=session.pop('new_api_key', None)
    )


@app.route('/profile/api-keys/create', methods=['POST'])
@login_required
def create_api_key():
    user = get_current_user()
    if not user:
        return redirect(url_for('login'))
    name = request.form.get('key_name', '').strip()[:60] or 'Personal API Key'
    raw_key = f"sw_live_{secrets.token_urlsafe(24)}"
    key_prefix = raw_key[:14]
    import hashlib
    key_hash = hashlib.sha256(raw_key.encode('utf-8')).hexdigest()
    ip_addr = request.headers.get('X-Forwarded-For', request.remote_addr or '').split(',')[0].strip()

    conn = get_db()
    conn.execute(
        "INSERT INTO api_keys (user_id, name, key_prefix, key_hash) VALUES (%s, %s, %s, %s)",
        (user['id'], name, key_prefix, key_hash)
    )
    log_audit_event(conn, user['id'], 'API_KEY_CREATED', f'Created API key "{name}" ({key_prefix}...)', ip_addr)
    conn.commit()
    conn.close()
    session['new_api_key'] = {"name": name, "raw_key": raw_key}
    flash(f"API key '{name}' created! Copy it now — it will not be shown again.", "success")
    return redirect(url_for('profile'))


@app.route('/profile/api-keys/revoke/<int:key_id>', methods=['POST'])
@login_required
def revoke_api_key(key_id):
    user = get_current_user()
    if not user:
        return redirect(url_for('login'))
    ip_addr = request.headers.get('X-Forwarded-For', request.remote_addr or '').split(',')[0].strip()
    conn = get_db()
    conn.execute("UPDATE api_keys SET is_revoked = TRUE WHERE id = %s AND user_id = %s", (key_id, user['id']))
    log_audit_event(conn, user['id'], 'API_KEY_REVOKED', f'Revoked API key #{key_id}', ip_addr)
    conn.commit()
    conn.close()
    flash("API key revoked.", "info")
    return redirect(url_for('profile'))


@app.route('/profile/2fa/setup', methods=['POST'])
@login_required
def setup_2fa():
    user = get_current_user()
    if not user:
        return jsonify({"error": "Authentication required"}), 401
    secret = generate_totp_secret()
    session['pending_setup_2fa_secret'] = secret
    uri = build_otpauth_uri(user['email'], secret, issuer="SpendWise")
    return jsonify({"secret": secret, "otpauth_uri": uri})


@app.route('/profile/2fa/enable', methods=['POST'])
@login_required
def enable_2fa():
    user = get_current_user()
    if not user:
        return redirect(url_for('login'))
    secret = session.get('pending_setup_2fa_secret')
    code = request.form.get('code', '').strip()
    if not secret or not verify_totp_code(secret, code):
        flash("Invalid 6-digit verification code. Please try setting up 2FA again.", "danger")
        return redirect(url_for('profile'))

    plain_codes, hashed_codes = generate_backup_codes(8)
    encrypted_secret = encrypt_totp_secret(secret)
    ip_addr = request.headers.get('X-Forwarded-For', request.remote_addr or '').split(',')[0].strip()
    conn = get_db()
    conn.execute(
        "UPDATE users SET totp_enabled = TRUE, totp_secret = %s, totp_backup_codes = %s WHERE id = %s",
        (encrypted_secret, json.dumps(hashed_codes), user['id'])
    )
    log_audit_event(conn, user['id'], '2FA_ENABLED', 'Two-factor authentication enabled', ip_addr)
    conn.commit()
    conn.close()
    session.pop('pending_setup_2fa_secret', None)
    session['new_backup_codes'] = plain_codes
    flash("Two-Factor Authentication (2FA) is now enabled! Save your backup codes below.", "success")
    return redirect(url_for('profile'))


@app.route('/profile/2fa/disable', methods=['POST'])
@login_required
def disable_2fa():
    user = get_current_user()
    if not user:
        return redirect(url_for('login'))
    password = request.form.get('password', '').strip()
    has_pw = bool(user['password_hash'] and not str(user['password_hash']).startswith('google_oauth_'))
    if has_pw and not check_pw(password, user['password_hash']):
        flash("Incorrect password. 2FA was not disabled.", "danger")
        return redirect(url_for('profile'))

    ip_addr = request.headers.get('X-Forwarded-For', request.remote_addr or '').split(',')[0].strip()
    conn = get_db()
    conn.execute(
        "UPDATE users SET totp_enabled = FALSE, totp_secret = NULL, totp_backup_codes = %s WHERE id = %s",
        ('[]', user['id'])
    )
    log_audit_event(conn, user['id'], '2FA_DISABLED', 'Two-factor authentication disabled', ip_addr)
    conn.commit()
    conn.close()
    flash("Two-Factor Authentication has been disabled.", "info")
    return redirect(url_for('profile'))


@app.route('/profile/sessions/revoke/<int:sess_id>', methods=['POST'])
@login_required
def revoke_session(sess_id):
    user = get_current_user()
    if not user:
        return redirect(url_for('login'))
    ip_addr = request.headers.get('X-Forwarded-For', request.remote_addr or '').split(',')[0].strip()
    conn = get_db()
    conn.execute("UPDATE user_sessions SET is_revoked = TRUE WHERE id = %s AND user_id = %s", (sess_id, user['id']))
    _SESSION_REVOKED_CACHE.clear()
    log_audit_event(conn, user['id'], 'SESSION_REVOKED', f'Revoked session #{sess_id}', ip_addr)
    conn.commit()
    conn.close()
    flash("Session revoked.", "info")
    return redirect(url_for('profile'))


@app.route('/profile/sessions/revoke-others', methods=['POST'])
@login_required
def revoke_other_sessions():
    user = get_current_user()
    if not user:
        return redirect(url_for('login'))
    curr_tok = session.get('session_token') or ''
    ip_addr = request.headers.get('X-Forwarded-For', request.remote_addr or '').split(',')[0].strip()
    conn = get_db()
    conn.execute(
        "UPDATE user_sessions SET is_revoked = TRUE WHERE user_id = %s AND session_token != %s",
        (user['id'], curr_tok)
    )
    _SESSION_REVOKED_CACHE.clear()
    log_audit_event(conn, user['id'], 'SESSION_REVOKED', 'Revoked all other active sessions', ip_addr)
    conn.commit()
    conn.close()
    flash("All other sessions have been signed out.", "success")
    return redirect(url_for('profile'))


@app.route('/profile/export-json')
@login_required
def export_all_data_json():
    user = get_current_user()
    if not user:
        return redirect(url_for('login'))
    uid = user['id']
    ip_addr = request.headers.get('X-Forwarded-For', request.remote_addr or '').split(',')[0].strip()
    conn = get_db()

    def fetch_dicts(query, params=(uid,)):
        return [dict(r) for r in conn.execute(query, params).fetchall()]

    export_payload = {
        "exported_at": datetime.now().isoformat(),
        "user": {
            "id": user['id'],
            "name": user['name'],
            "email": user['email'],
            "currency": user['currency'],
            "monthly_budget": user['monthly_budget'],
            "theme": user['theme'],
            "two_factor_enabled": bool(user.get('totp_enabled') or user.get('two_factor_enabled')),
            "created_at": str(user['created_at'] or ''),
        },
        "accounts": fetch_dicts("SELECT * FROM accounts WHERE user_id = %s"),
        "expenses": fetch_dicts("SELECT * FROM expenses WHERE user_id = %s"),
        "income": fetch_dicts("SELECT * FROM income WHERE user_id = %s"),
        "transfers": fetch_dicts("SELECT * FROM transfers WHERE user_id = %s"),
        "categories": fetch_dicts("SELECT * FROM categories WHERE user_id = %s"),
        "payment_methods": fetch_dicts("SELECT * FROM payment_methods WHERE user_id = %s"),
        "subscriptions": fetch_dicts("SELECT * FROM subscriptions WHERE user_id = %s"),
        "savings_goals": fetch_dicts("SELECT * FROM savings_goals WHERE user_id = %s"),
        "savings_contributions": fetch_dicts("SELECT * FROM savings_contributions WHERE user_id = %s"),
        "notifications": fetch_dicts("SELECT * FROM notifications WHERE user_id = %s ORDER BY id DESC"),
        "split_groups": fetch_dicts("SELECT * FROM split_groups WHERE user_id = %s"),
        "split_members": fetch_dicts("SELECT m.* FROM split_members m JOIN split_groups g ON m.group_id = g.id WHERE g.user_id = %s"),
        "split_expenses": fetch_dicts("SELECT * FROM split_expenses WHERE user_id = %s"),
        "split_shares": fetch_dicts("SELECT s.* FROM split_shares s JOIN split_expenses e ON s.split_expense_id = e.id WHERE e.user_id = %s"),
        "split_settlements": fetch_dicts("SELECT * FROM split_settlements WHERE user_id = %s"),
        "receipts": fetch_dicts("SELECT id, filename, mime_type, file_size, created_at FROM receipts WHERE user_id = %s ORDER BY id DESC"),
        "category_training_data": fetch_dicts("SELECT * FROM category_training_data WHERE user_id = %s ORDER BY id DESC"),
        "ai_chat_messages": fetch_dicts("SELECT id, role, content, pending_action, action_status, created_at FROM ai_chat_messages WHERE user_id = %s ORDER BY id ASC"),
        "user_sessions": fetch_dicts("SELECT id, user_agent, ip_addr, created_at, last_seen, is_revoked FROM user_sessions WHERE user_id = %s ORDER BY id DESC"),
        "api_keys": fetch_dicts("SELECT id, name, key_prefix, created_at, last_used_at, is_revoked FROM api_keys WHERE user_id = %s ORDER BY id DESC"),
        "audit_logs": fetch_dicts("SELECT action, details, ip_addr, created_at FROM audit_logs WHERE user_id = %s ORDER BY id DESC"),
    }
    log_audit_event(conn, uid, 'EXPORT_JSON', 'Downloaded full account data as JSON', ip_addr)
    conn.close()

    return Response(
        json.dumps(export_payload, indent=2, default=str),
        mimetype="application/json",
        headers={"Content-Disposition": "attachment; filename=spendwise_data_export.json"}
    )

@app.route('/account/delete', methods=['POST'])
@login_required
def delete_account():
    user = get_current_user()
    if not user:
        session.clear()
        return redirect(url_for('login'))

    uid = user['id']
    user_name = user['name']

    # Safe Delete Account: require password confirmation (for password accounts) + name confirmation
    confirm_name = request.form.get('confirm_name', '').strip()
    confirm_password = request.form.get('confirm_password', '').strip()
    has_pw = bool(user['password_hash'] and not str(user['password_hash']).startswith('google_oauth_'))

    if has_pw:
        if not confirm_password or not check_pw(confirm_password, user['password_hash']):
            flash("Incorrect password. Account deletion aborted.", "danger")
            return redirect(url_for('profile'))
    elif not confirm_name or confirm_name.lower() != (user_name or '').strip().lower():
        flash(f"Confirmation failed. Please type your account name '{user_name}' to confirm deletion.", "danger")
        return redirect(url_for('profile'))

    conn = get_db()
    cursor = conn.cursor()

    try:
        # Cascade delete all user records across all modules
        cursor.execute("DELETE FROM split_shares WHERE split_expense_id IN (SELECT id FROM split_expenses WHERE user_id = %s)", (uid,))
        cursor.execute("DELETE FROM split_expenses WHERE user_id = %s", (uid,))
        cursor.execute("DELETE FROM split_settlements WHERE user_id = %s", (uid,))
        cursor.execute("DELETE FROM split_members WHERE group_id IN (SELECT id FROM split_groups WHERE user_id = %s)", (uid,))
        cursor.execute("DELETE FROM split_groups WHERE user_id = %s", (uid,))
        cursor.execute("DELETE FROM receipts WHERE user_id = %s", (uid,))
        cursor.execute("DELETE FROM category_training_data WHERE user_id = %s", (uid,))
        cursor.execute("DELETE FROM ai_chat_messages WHERE user_id = %s", (uid,))
        cursor.execute("DELETE FROM ai_rate_limits WHERE user_id = %s", (uid,))
        cursor.execute("DELETE FROM transfers WHERE user_id = %s", (uid,))
        cursor.execute("DELETE FROM income WHERE user_id = %s", (uid,))
        cursor.execute("DELETE FROM expenses WHERE user_id = %s", (uid,))
        cursor.execute("DELETE FROM accounts WHERE user_id = %s", (uid,))
        cursor.execute("DELETE FROM savings_contributions WHERE user_id = %s", (uid,))
        cursor.execute("DELETE FROM savings_goals WHERE user_id = %s", (uid,))
        cursor.execute("DELETE FROM subscriptions WHERE user_id = %s", (uid,))
        cursor.execute("DELETE FROM notifications WHERE user_id = %s", (uid,))
        cursor.execute("DELETE FROM categories WHERE user_id = %s", (uid,))
        cursor.execute("DELETE FROM payment_methods WHERE user_id = %s", (uid,))
        cursor.execute("DELETE FROM user_sessions WHERE user_id = %s", (uid,))
        cursor.execute("DELETE FROM audit_logs WHERE user_id = %s", (uid,))
        cursor.execute("DELETE FROM api_keys WHERE user_id = %s", (uid,))
        cursor.execute("DELETE FROM users WHERE id = %s", (uid,))
        conn.commit()
    except Exception as e:
        conn.rollback()
        conn.close()
        flash(f"Error deleting account: {str(e)}", "danger")
        return redirect(url_for('profile'))
    finally:
        conn.close()

    # Clear user session
    session.clear()
    flash(f"Your account ({user_name}) and all associated financial records have been permanently deleted.", "info")
    return redirect(url_for('login'))

# ==========================================
# MODULE 2: DASHBOARD
# ==========================================

@app.route('/')
def index():
    """
    Website root entry point.
    Opening the website always redirects directly to the Login page.
    """
    return redirect(url_for('login'))

@app.route('/dashboard')
@login_required
def dashboard():
    user = get_current_user()
    if not user:
        session.clear()
        return redirect(url_for('login'))
    uid = user['id']

    now = time.time()
    if uid in _DASHBOARD_CACHE and now < _DASHBOARD_CACHE[uid][1]:
        return render_template(
            'dashboard.html',
            user=user,
            current_page='dashboard',
            **_DASHBOARD_CACHE[uid][0]
        )

    conn = get_db()
    dash_context = _build_dashboard_context(conn, user)
    conn.close()
    _DASHBOARD_CACHE[uid] = (dash_context, now + 30)

    return render_template(
        'dashboard.html',
        user=user,
        current_page='dashboard',
        **dash_context
    )


@app.route('/api/health', methods=['GET'])
def api_health():
    try:
        conn = get_db()
        conn.execute("SELECT 1").fetchone()
        return jsonify({"status": "ok"}), 200
    except Exception:
        return jsonify({"status": "unavailable"}), 503


@app.route('/api/dashboard/summary')
@login_required
def api_dashboard_summary():
    user = get_current_user()
    if not user:
        return jsonify({"error": "Unauthorized"}), 401
    uid = user['id']
    conn = get_db()
    today = get_user_today(DEFAULT_TIMEZONE)
    month_start, month_end = get_month_bounds(today)
    summary = get_period_summary(conn, uid, month_start, month_end, tz_name=DEFAULT_TIMEZONE, today_date=today)
    conn.close()

    monthly_budget = float(user['monthly_budget'] or 0.0)
    total_expenses = summary['total_spent']
    remaining_budget = max(0.0, monthly_budget - total_expenses) if monthly_budget > 0 else 0.0
    budget_used_pct = round((total_expenses / monthly_budget) * 100) if monthly_budget > 0 else 0

    trend_labels, trend_values = build_daily_series_to_today(summary['daily_map'], month_start, today)

    return jsonify({
        "total_expenses": total_expenses,
        "todays_expenses": summary['spent_today'],
        "monthly_budget": monthly_budget,
        "remaining_budget": remaining_budget,
        "budget_used_pct": budget_used_pct,
        "txn_count": summary['count'],
        "highest_category": summary['highest_category'],
        "highest_category_amount": summary['highest_category_amount'],
        "highest_category_pct": summary['highest_category_pct'],
        "categories": summary['categories'],
        "cat_labels": summary['cat_labels'],
        "cat_values": summary['cat_values'],
        "cat_percentages": summary['cat_percentages'],
        "trend_labels": trend_labels,
        "trend_values": trend_values,
        "today_str": summary['today_str'],
    })


def _build_dashboard_context(conn, user):
    uid = user['id']
    today = get_user_today(DEFAULT_TIMEZONE)
    month_start, month_end = get_month_bounds(today)
    summary = get_period_summary(conn, uid, month_start, month_end, tz_name=DEFAULT_TIMEZONE, today_date=today)

    txn_count = summary['count']
    total_expenses = summary['total_spent']
    todays_expenses = summary['spent_today']

    # Monthly budget and remaining (same current calendar month range)
    monthly_budget = float(user['monthly_budget'] or 0.0)
    remaining_budget = max(0.0, monthly_budget - total_expenses) if monthly_budget > 0 else 0.0

    cat_breakdown = summary['categories']
    highest_category = summary['highest_category']
    highest_category_amount = summary['highest_category_amount']
    highest_category_pct = summary['highest_category_pct']

    cat_labels = summary['cat_labels']
    cat_values = summary['cat_values']
    cat_percentages = summary['cat_percentages']

    trend_labels, trend_values = build_daily_series_to_today(summary['daily_map'], month_start, today)

    recent_txns = summary['recent_txns'][:5]

    # Budget Progress items (categories with explicit user limits, using current month spent from summary)
    cat_rows = conn.execute("""
        SELECT id, name, budget_limit, color
        FROM categories
        WHERE user_id = %s AND budget_limit > 0
        ORDER BY budget_limit DESC
        LIMIT 4
    """, (uid,)).fetchall()
    cat_budgets = []
    for c in cat_rows:
        limit_val = float(c['budget_limit'] or 0.0)
        spent_val = float(summary['cat_map'].get(c['name'], 0.0))
        pct_val = round((spent_val / limit_val) * 100) if limit_val > 0 else 0
        cat_budgets.append({
            'name': c['name'],
            'budget_limit': limit_val,
            'limit': limit_val,
            'spent': spent_val,
            'pct': pct_val,
            'color': c['color'],
        })

    # Spending Insights
    unread_insights = conn.execute("""
        SELECT * FROM notifications
        WHERE user_id = %s
        ORDER BY id DESC
        LIMIT 3
    """, (uid,)).fetchall()

    # Dynamic Financial Health Score (0 - 100)
    if monthly_budget > 0:
        if total_expenses > monthly_budget:
            over_pct = min(100, ((total_expenses - monthly_budget) / monthly_budget) * 100)
            health_score = max(20, round(55 - over_pct * 0.35))
            health_status = "Attention Required"
            health_status_class = "negative"
            health_tip = f"You are ₹{total_expenses - monthly_budget:,.0f} over your target limit. Review your {highest_category} category."
        elif total_expenses > 0:
            used_pct = (total_expenses / monthly_budget) * 100
            health_score = min(98, max(50, round(100 - (used_pct * 0.35))))
            if health_score >= 80:
                health_status = "Optimal Health"
                health_status_class = "positive"
                health_tip = f"Excellent pacing! You have used {used_pct:.0f}% of your monthly allocation with ₹{remaining_budget:,.0f} safe buffer."
            else:
                health_status = "Moderate"
                health_status_class = "warning"
                health_tip = f"You have reached {used_pct:.0f}% of your budget limit. Keep an eye on {highest_category}."
        else:
            health_score = 100
            health_status = "Ready to Track"
            health_status_class = "positive"
            health_tip = "No expenses recorded this cycle. Log purchases as they occur for maximum financial visibility."
    else:
        health_score = 95 if total_expenses > 0 else 100
        health_status = "Budget Unset"
        health_status_class = "positive"
        health_tip = "Define your custom monthly budget in Budget Management to enable real-time tracking & threshold alerts."

    # Fetch last 90 days of expenses ONCE and reuse for subscriptions, forecast, health score & anomalies
    ninety_days_ago = (today - timedelta(days=90)).strftime('%Y-%m-%d')
    forty_five_days_ago = (today - timedelta(days=45)).strftime('%Y-%m-%d')
    hist_exp_rows = conn.execute(
        "SELECT title, amount, category, expense_date, notes, account_id, payment_method FROM expenses WHERE user_id = %s AND SUBSTR(expense_date, 1, 10) >= %s ORDER BY expense_date DESC",
        (uid, ninety_days_ago)
    ).fetchall()
    recent_sub_exps = [r for r in hist_exp_rows if str(r['expense_date'] or '')[:10] >= forty_five_days_ago]

    # Subscriptions Summary (Shared evaluation logic with Subscriptions view)
    subs_rows = conn.execute("SELECT * FROM subscriptions WHERE user_id = %s ORDER BY next_due_date ASC, id DESC", (uid,)).fetchall()
    eval_subs, mrc_total, _, active_subs_count, next_due_sub = process_user_subscriptions(subs_rows, user_expenses=recent_sub_exps, today_date=today)

    # Predictive Financial Runway & Velocity (Day-of-Week / Blended Forecast with upcoming subscriptions)
    forecast_res = compute_month_end_forecast(
        [(r['expense_date'], r['amount']) for r in hist_exp_rows],
        total_expenses,
        monthly_budget,
        today_date=today,
        upcoming_subscriptions=eval_subs,
    )
    days_remaining = forecast_res['days_remaining']
    daily_velocity = forecast_res['daily_velocity']
    projected_month_end = forecast_res['projected_month_end']
    projected_surplus = forecast_res['projected_surplus']
    forecast_method = forecast_res['method']
    forecast_low = forecast_res['forecast_low']
    forecast_high = forecast_res['forecast_high']
    forecast_status_label = forecast_res['status_label']
    forecast_insufficient = forecast_res['insufficient_data']
    exceed_warning = forecast_res['exceed_warning']
    exceed_day = forecast_res['exceed_day']

    # Savings Goals Summary
    goals_rows = conn.execute("SELECT * FROM savings_goals WHERE user_id = %s ORDER BY id DESC", (uid,)).fetchall()
    total_goals_saved = sum(g['current_amount'] for g in goals_rows)
    total_goals_target = sum(g['target_amount'] for g in goals_rows)
    goals_progress_pct = round((total_goals_saved / total_goals_target) * 100) if total_goals_target > 0 else 0

    # Accounts, Net Worth & Cash Flow Metrics (Module 1)
    acc_rows = conn.execute("SELECT id, name, type, current_balance, icon, color FROM accounts WHERE user_id = %s ORDER BY is_default DESC, current_balance DESC", (uid,)).fetchall()
    net_worth, total_assets, total_liabilities = compute_net_worth_summary(acc_rows)

    curr_month_str = today.strftime('%Y-%m')
    total_income = conn.execute("SELECT COALESCE(SUM(amount), 0.0) FROM income WHERE user_id = %s AND SUBSTR(income_date, 1, 7) = %s", (uid, curr_month_str)).fetchone()[0] or 0.0
    cash_flow = total_income - total_expenses
    savings_rate = round(((total_income - total_expenses) / total_income) * 100, 1) if total_income > 0 else 0.0

    # Module 4: Financial Health Score (0-100) computed from already-fetched 90-day expenses
    daily_spend_map = {}
    for hr in hist_exp_rows:
        d_key = str(hr['expense_date'] or '')[:10]
        if d_key:
            daily_spend_map[d_key] = daily_spend_map.get(d_key, 0.0) + float(hr['amount'] or 0.0)
    fhs = compute_financial_health_score(
        monthly_budget,
        total_expenses,
        total_income,
        mrc_total,
        list(daily_spend_map.values())
    )
    health_score = fhs['score']
    health_status = fhs['status']
    health_status_class = fhs['status_class']
    health_breakdown = fhs['breakdown']
    health_tips = fhs['tips']
    if health_tips:
        health_tip = health_tips[0]

    chart_months = []
    chart_income_data = []
    chart_expense_data = []

    # Weekly buckets for Dashboard "Spending this month" Daily/Weekly toggle
    weekly_labels = ["Week 1", "Week 2", "Week 3", "Week 4+"]
    weekly_values = [0.0, 0.0, 0.0, 0.0]
    for d_item in summary['daily_totals']:
        try:
            d_num = int(d_item['day_num'])
            idx = 0 if d_num <= 7 else (1 if d_num <= 14 else (2 if d_num <= 21 else 3))
            weekly_values[idx] += float(d_item['total'] or 0.0)
        except (ValueError, TypeError):
            pass
    weekly_values = [round(v, 2) for v in weekly_values]

    # Budget used %
    budget_used_pct = round((total_expenses / monthly_budget) * 100) if monthly_budget > 0 else 0

    # Prioritized "Heads up" items (max 2):
    # 1. overdue subscription > 2. budget overrun risk > 3. unusual or duplicate charge > 4. category near its limit
    heads_up_items = []
    if next_due_sub and next_due_sub.get('due_status') == 'overdue':
        heads_up_items.append({
            "icon": "fa-solid fa-triangle-exclamation",
            "color": "#ef4444",
            "text": f"{next_due_sub['name']} subscription is overdue by {abs(next_due_sub['days_until'])} day(s) (₹{next_due_sub['amount']:,.0f}).",
            "link_text": "Subscriptions",
            "url": url_for('subscriptions')
        })

    if len(heads_up_items) < 2 and exceed_warning:
        heads_up_items.append({
            "icon": "fa-solid fa-gauge-high",
            "color": "#f97316",
            "text": f"{exceed_warning} based on your current spending pace.",
            "link_text": "Analytics",
            "url": url_for('analytics')
        })

    if len(heads_up_items) < 2:
        anomalies = detect_spending_anomalies(hist_exp_rows, today_date=today)
        if anomalies:
            heads_up_items.append({
                "icon": "fa-solid fa-bolt",
                "color": "#f59e0b",
                "text": anomalies[0]['message'],
                "link_text": "Insights",
                "url": url_for('insights')
            })

    if len(heads_up_items) < 2:
        near_cat = next((cb for cb in cat_budgets if cb.get('limit', 0) > 0 and cb.get('pct', 0) >= 80), None)
        if near_cat:
            heads_up_items.append({
                "icon": "fa-solid fa-chart-pie",
                "color": "#fb923c",
                "text": f"{near_cat['name']} has reached {near_cat['pct']}% of its ₹{near_cat['limit']:,.0f} limit.",
                "link_text": "Budget",
                "url": url_for('budget')
            })

    return {
        'total_expenses': total_expenses,
        'todays_expenses': todays_expenses,
        'monthly_budget': monthly_budget,
        'remaining_budget': remaining_budget,
        'budget_used_pct': budget_used_pct,
        'highest_category': highest_category,
        'highest_category_amount': highest_category_amount,
        'highest_category_pct': highest_category_pct,
        'trend_labels': trend_labels,
        'trend_values': trend_values,
        'cat_labels': cat_labels,
        'cat_values': cat_values,
        'cat_breakdown': cat_breakdown,
        'cat_percentages': cat_percentages,
        'weekly_labels': weekly_labels,
        'weekly_values': weekly_values,
        'heads_up_items': heads_up_items[:2],
        'recent_txns': recent_txns[:5],
        'txn_count': txn_count,
        'health_score': health_score,
        'health_status': health_status,
        'health_status_class': health_status_class,
        'health_tip': health_tip,
        'health_breakdown': health_breakdown,
        'health_tips': health_tips,
        'days_remaining': days_remaining,
        'daily_velocity': daily_velocity,
        'projected_month_end': projected_month_end,
        'projected_surplus': projected_surplus,
        'forecast_method': forecast_method,
        'forecast_low': forecast_low,
        'forecast_high': forecast_high,
        'forecast_status_label': forecast_status_label,
        'forecast_insufficient': forecast_insufficient,
        'exceed_warning': exceed_warning,
        'exceed_day': exceed_day,
        'mrc_total': mrc_total,
        'active_subs_count': active_subs_count,
        'next_due_sub': next_due_sub,
        'total_goals_saved': total_goals_saved,
        'total_goals_target': total_goals_target,
        'goals_progress_pct': goals_progress_pct,
        'goals_rows': goals_rows[:3],
        'net_worth': net_worth,
        'total_assets': total_assets,
        'total_liabilities': total_liabilities,
        'total_income': total_income,
        'cash_flow': cash_flow,
        'savings_rate': savings_rate,
        'accounts_list': acc_rows,
        'chart_months': chart_months,
        'chart_income_data': chart_income_data,
        'chart_expense_data': chart_expense_data
    }

# ==========================================
# MODULE 3: EXPENSE MANAGEMENT
# ==========================================

@app.route('/set-initial-budget', methods=['POST'])
@login_required
def set_initial_budget():
    user = get_current_user()
    if not user:
        session.clear()
        return redirect(url_for('login'))
    uid = user['id']
    budget_raw = request.form.get('monthly_budget', '').strip()
    next_action = request.form.get('next_action', 'stay_expenses').strip()

    try:
        budget_val = float(budget_raw)
    except (ValueError, TypeError):
        budget_val = 0.0

    if budget_val <= 0:
        flash("⚠️ Please enter a valid monthly budget greater than ₹0 to continue.", "danger")
        return redirect(url_for('expenses'))

    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("UPDATE users SET monthly_budget = %s WHERE id = %s", (budget_val, uid))
    session['monthly_budget'] = budget_val

    # Category budget limits remain empty (0.0 / Not Set) until explicitly configured by the user

    # Congratulatory notification
    cursor.execute("""
        INSERT INTO notifications (user_id, title, message, type, is_read, created_at)
        VALUES (%s, '🎯 Monthly Budget Established!', %s, 'success', 0, %s)
    """, (uid, f"Monthly spending target established at ₹{budget_val:,.0f}. All dashboard pacing gauges, runway projections, and features are now unlocked!", datetime.now().strftime('%Y-%m-%d %H:%M:%S')))

    conn.commit()
    conn.close()
    invalidate_user_cache(user['id'])

    flash(f"🎉 Monthly budget of ₹{budget_val:,.0f} has been established! All sections are now unlocked.", "success")
    resp = make_response(redirect(url_for('dashboard')))
    resp.set_cookie('spendwise_saved_budget', str(budget_val), max_age=31536000, httponly=False, samesite='Lax')
    resp.set_cookie('spendwise_budget_email', (user['email'] or '').lower(), max_age=31536000, httponly=False, samesite='Lax')
    resp.set_cookie('spendwise_budget_set', 'true', max_age=31536000, httponly=False, samesite='Lax')
    return resp

@app.route('/expenses', methods=['GET'])
@login_required
def expenses():
    user = get_current_user()
    if not user:
        session.clear()
        return redirect(url_for('login'))
    conn = get_db()
    uid = user['id']

    search_query = request.args.get('search', '').strip()
    category_filter = request.args.get('category', '').strip()
    account_filter = request.args.get('account', '').strip()
    period_filter = request.args.get('period', 'This Month').strip()
    page = int(request.args.get('page', 1))
    per_page = 10

    sql = """
        SELECT e.*,
               a.name AS account_name, a.icon AS account_icon, a.color AS account_color,
               r.mime_type AS receipt_mime, r.filename AS receipt_filename
        FROM expenses e
        LEFT JOIN accounts a ON e.account_id = a.id
        LEFT JOIN receipts r ON e.receipt_id = r.id
        WHERE e.user_id = %s
    """
    params = [uid]

    if search_query:
        sql += " AND (e.title ILIKE %s OR e.category ILIKE %s OR e.notes ILIKE %s)"
        wild = f"%{search_query}%"
        params.extend([wild, wild, wild])

    if category_filter and category_filter != 'All':
        sql += " AND e.category = %s"
        params.append(category_filter)

    if account_filter and account_filter != 'All':
        try:
            sql += " AND e.account_id = %s"
            params.append(int(account_filter))
        except ValueError:
            pass

    # Order
    sql += " ORDER BY e.expense_date DESC, e.id DESC"

    all_rows = conn.execute(sql, params).fetchall()
    if period_filter and period_filter not in ('All', 'All Time'):
        today_ist = get_user_today(DEFAULT_TIMEZONE)
        if period_filter == 'Today':
            p_start, p_end = today_ist, today_ist
        elif period_filter == 'Last Month':
            p_start, p_end = get_previous_month_bounds(today_ist)
        else:  # 'This Month'
            p_start, p_end = get_month_bounds(today_ist)
        all_rows = [
            r for r in all_rows
            if (ld := parse_expense_local_date(r['expense_date'], DEFAULT_TIMEZONE)) is not None
            and p_start <= ld <= p_end
        ]
    total_count = len(all_rows)
    total_pages = max(1, (total_count + per_page - 1) // per_page)
    offset = (page - 1) * per_page
    paged_expenses = all_rows[offset:offset + per_page]

    # Categories, Payment methods and Accounts for modals & filter (in-memory cached)
    categories = get_user_categories(uid, conn)
    payment_methods = get_user_payment_methods(uid, conn)
    accounts = conn.execute("SELECT id, name, type, current_balance, icon, color, is_default FROM accounts WHERE user_id = %s ORDER BY is_default DESC, name ASC", (uid,)).fetchall()

    inconsistent_suggestions = find_inconsistent_categories(conn, uid)
    conn.close()

    apply_similar_title = request.args.get('apply_similar_title', '').strip()
    apply_similar_cat = request.args.get('apply_similar_cat', '').strip()
    try:
        apply_similar_count = int(request.args.get('apply_similar_count', 0) or 0)
    except (ValueError, TypeError):
        apply_similar_count = 0

    return render_template(
        'expenses.html',
        user=user,
        current_page='expenses',
        expenses=paged_expenses,
        categories=categories,
        payment_methods=payment_methods,
        accounts=accounts,
        account_filter=account_filter if 'account_filter' in locals() else '',
        total_count=total_count,
        page=page,
        total_pages=total_pages,
        search_query=search_query,
        category_filter=category_filter,
        period_filter=period_filter,
        inconsistent_suggestions=inconsistent_suggestions,
        apply_similar_title=apply_similar_title,
        apply_similar_cat=apply_similar_cat,
        apply_similar_count=apply_similar_count,
    )

@app.route('/expenses/add', methods=['POST'])
@login_required
def add_expense():
    user = get_current_user()
    title = request.form.get('title', '').strip()
    try:
        amount = float(request.form.get('amount', 0))
    except (ValueError, TypeError):
        amount = 0.0
    category = request.form.get('category', 'Others').strip()
    payment_method = request.form.get('payment_method', 'UPI').strip()
    date_val = to_utc_timestamp_str(request.form.get('expense_date', '').strip(), tz_name=DEFAULT_TIMEZONE)
    notes = request.form.get('notes', '').strip()

    conn = get_db()

    # Determine linked account
    acc_id_raw = request.form.get('account_id')
    account_id = None
    if acc_id_raw:
        try:
            account_id = int(acc_id_raw)
        except (ValueError, TypeError):
            account_id = None

    if not account_id:
        def_acc = conn.execute("SELECT id FROM accounts WHERE user_id = %s AND is_default = 1 LIMIT 1", (user['id'],)).fetchone()
        if not def_acc:
            def_acc = conn.execute("SELECT id FROM accounts WHERE user_id = %s LIMIT 1", (user['id'],)).fetchone()
        account_id = def_acc['id'] if def_acc else None

    receipt_id = None
    rec_raw = request.form.get('receipt_id', '').strip()
    if rec_raw:
        try:
            rec_row = conn.execute("SELECT id FROM receipts WHERE id = %s AND user_id = %s", (int(rec_raw), user['id'])).fetchone()
            if rec_row:
                receipt_id = rec_row['id']
        except (ValueError, TypeError):
            receipt_id = None

    cur = conn.execute("""
        INSERT INTO expenses (user_id, title, amount, category, payment_method, expense_date, notes, account_id, receipt_id)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
        RETURNING id
    """, (user['id'], title, amount, category, payment_method, date_val, notes, account_id, receipt_id))
    new_id_row = cur.fetchone()
    new_id = new_id_row['id'] if new_id_row else None

    predicted_category = request.form.get('predicted_category', '').strip()
    if predicted_category and predicted_category != category:
        record_category_correction(conn, user['id'], title, predicted_category, category)
    conn.commit()

    if account_id:
        sync_account_balance(account_id, conn)

    # Check category budget alert (current calendar month in user's timezone)
    try:
        row = conn.execute("""
            SELECT budget_limit FROM categories WHERE user_id = %s AND name = %s
        """, (user['id'], category)).fetchone()
        if row and row['budget_limit'] and float(row['budget_limit']) > 0:
            limit = float(row['budget_limit'])
            today_ist = get_user_today(DEFAULT_TIMEZONE)
            m_start, m_end = get_month_bounds(today_ist)
            m_summary = get_period_summary(conn, user['id'], m_start, m_end, tz_name=DEFAULT_TIMEZONE, today_date=today_ist)
            spent = float(m_summary['cat_map'].get(category, 0.0))
            if spent >= 0.8 * limit:
                conn.execute("""
                    INSERT INTO notifications (user_id, title, message, type, is_read, created_at)
                    VALUES (%s, %s, %s, 'warning', 0, %s)
                """, (user['id'], f"Budget Alert: {category}", f"You have reached {int((spent/limit)*100)}% of your {category} budget. Remaining: ₹{max(0, limit-spent):.0f}.", get_user_now(DEFAULT_TIMEZONE).strftime('%Y-%m-%d %H:%M:%S')))
                conn.commit()
    except Exception as e:
        print(f"Alert check note: {e}")

    # Invalidate dashboard cache so updated totals are reflected
    invalidate_dashboard_cache(user['id'])

    # Check if this request is AJAX / Fetch
    is_ajax = request.headers.get('X-Requested-With') == 'XMLHttpRequest' or \
              'application/json' in request.headers.get('Accept', '') or \
              request.is_json

    if is_ajax:
        return jsonify({
            "success": True,
            "message": "Expense added successfully!",
            "expense": {
                "id": new_id,
                "title": title,
                "amount": amount,
                "category": category,
                "payment_method": payment_method,
                "account_id": account_id,
                "expense_date": date_val,
                "notes": notes
            }
        })

    flash("Expense added successfully!", "success")
    return redirect(request.referrer or url_for('expenses'))

@app.route('/expenses/edit/<int:exp_id>', methods=['POST'])
@login_required
def edit_expense(exp_id):
    user = get_current_user()
    title = request.form.get('title', '').strip()
    amount = float(request.form.get('amount', 0))
    category = request.form.get('category', 'Others').strip()
    payment_method = request.form.get('payment_method', 'UPI').strip()
    notes = request.form.get('notes', '').strip()

    conn = get_db()
    old_exp = conn.execute("SELECT title, category, account_id FROM expenses WHERE id = %s AND user_id = %s", (exp_id, user['id'])).fetchone()
    old_acc_id = old_exp['account_id'] if old_exp else None
    old_cat = old_exp['category'] if old_exp else None

    acc_id_raw = request.form.get('account_id')
    account_id = None
    if acc_id_raw:
        try:
            account_id = int(acc_id_raw)
        except (ValueError, TypeError):
            account_id = None

    if not account_id:
        account_id = old_acc_id

    conn.execute("""
        UPDATE expenses
        SET title = %s, amount = %s, category = %s, payment_method = %s, notes = %s, account_id = %s
        WHERE id = %s AND user_id = %s
    """, (title, amount, category, payment_method, notes, account_id, exp_id, user['id']))

    similar_count = 0
    if old_cat and old_cat != category:
        record_category_correction(conn, user['id'], title, old_cat, category)
        similar_count = conn.execute(
            "SELECT COUNT(*) FROM expenses WHERE user_id = %s AND id != %s AND LOWER(TRIM(title)) = LOWER(TRIM(%s)) AND category != %s",
            (user['id'], exp_id, title, category),
        ).fetchone()[0] or 0

    conn.commit()

    if account_id:
        sync_account_balance(account_id, conn)
    if old_acc_id and old_acc_id != account_id:
        sync_account_balance(old_acc_id, conn)

    conn.close()
    invalidate_dashboard_cache(user['id'])
    invalidate_user_cache(user['id'])

    flash("Expense updated successfully!", "success")
    if similar_count > 0:
        return redirect(url_for(
            'expenses',
            apply_similar_title=title,
            apply_similar_cat=category,
            apply_similar_count=similar_count,
        ))
    return redirect(request.referrer or url_for('expenses'))


@app.route('/expenses/apply-category-similar', methods=['POST'])
@login_required
def expenses_apply_category_similar():
    user = get_current_user()
    title = request.form.get('title', '').strip()
    target_category = request.form.get('category', '').strip()
    conn = get_db()
    updated = apply_category_to_similar(conn, user['id'], title, target_category)
    conn.commit()
    conn.close()
    invalidate_dashboard_cache(user['id'])
    invalidate_user_cache(user['id'])
    flash(f"Applied '{target_category}' to {updated} similar '{title}' transaction(s)!", "success")
    return redirect(url_for('expenses'))


@app.route('/expenses/cleanup-categories', methods=['POST'])
@login_required
def expenses_cleanup_categories():
    user = get_current_user()
    conn = get_db()
    suggestions = find_inconsistent_categories(conn, user['id'])
    total_fixed = 0
    for s in suggestions:
        total_fixed += apply_category_to_similar(conn, user['id'], s['title'], s['suggested_category'])
    conn.commit()
    conn.close()
    invalidate_dashboard_cache(user['id'])
    invalidate_user_cache(user['id'])
    flash(f"Cleaned up {total_fixed} inconsistent transaction(s)!", "success")
    return redirect(url_for('expenses'))

@app.route('/expenses/delete/<int:exp_id>', methods=['GET', 'POST'])
@login_required
def delete_expense(exp_id):
    user = get_current_user()
    conn = get_db()
    try:
        old_exp = conn.execute("SELECT account_id FROM expenses WHERE id = %s AND user_id = %s", (exp_id, user['id'])).fetchone()
        old_acc_id = old_exp['account_id'] if old_exp else None

        conn.execute("DELETE FROM expenses WHERE id = %s AND user_id = %s", (exp_id, user['id']))
        conn.commit()

        if old_acc_id:
            sync_account_balance(old_acc_id, conn)

        invalidate_dashboard_cache(user['id'])
        flash("Expense removed.", "info")
    except Exception as e:
        conn.rollback()
        flash(f"Error removing expense: {str(e)}", "danger")
    finally:
        conn.close()
    return redirect(request.referrer or url_for('expenses'))

# ==========================================
# MODULE 4: CATEGORY & PAYMENT MANAGEMENT
# ==========================================

@app.route('/categories-payments', methods=['GET'])
@login_required
def categories_payments():
    user = get_current_user()
    conn = get_db()
    uid = user['id']

    # Get categories with expense counts
    cats = conn.execute("""
        SELECT c.*, COUNT(e.id) as expense_count, COALESCE(SUM(e.amount), 0) as total_spent
        FROM categories c
        LEFT JOIN expenses e ON e.category = c.name AND e.user_id = c.user_id
        WHERE c.user_id = %s
        GROUP BY c.id
        ORDER BY c.id ASC
    """, (uid,)).fetchall()

    # Get payment methods with usage counts
    methods = conn.execute("""
        SELECT p.*, COUNT(e.id) as usage_count
        FROM payment_methods p
        LEFT JOIN expenses e ON e.payment_method = p.name AND e.user_id = p.user_id
        WHERE p.user_id = %s
        GROUP BY p.id
        ORDER BY p.is_default DESC, p.id ASC
    """, (uid,)).fetchall()

    conn.close()

    return render_template(
        'categories_payments.html',
        user=user,
        current_page='categories',
        categories=cats,
        payment_methods=methods
    )

@app.route('/categories/add', methods=['POST'])
@login_required
def add_category():
    user = get_current_user()
    name = request.form.get('name', '').strip()
    icon = request.form.get('icon', 'tag').strip()
    color = request.form.get('color', '#3b82f6').strip()
    budget_limit = float(request.form.get('budget_limit', 0.0) or 0.0)

    if name:
        conn = get_db()
        conn.execute("""
            INSERT INTO categories (user_id, name, icon, color, budget_limit)
            VALUES (%s, %s, %s, %s, %s)
        """, (user['id'], name, icon, color, budget_limit))
        conn.commit()
        conn.close()
        invalidate_dashboard_cache(user['id'])
        invalidate_user_categories(user['id'])
        flash("Category created successfully!", "success")

    return redirect(url_for('categories_payments'))

@app.route('/categories/delete/<int:cat_id>', methods=['GET', 'POST'])
@login_required
def delete_category(cat_id):
    user = get_current_user()
    conn = get_db()
    try:
        conn.execute("DELETE FROM categories WHERE id = %s AND user_id = %s", (cat_id, user['id']))
        conn.commit()
        invalidate_user_categories(user['id'])
        flash("Category deleted.", "info")
    except Exception as e:
        conn.rollback()
        flash(f"Error deleting category: {str(e)}", "danger")
    finally:
        conn.close()
    return redirect(url_for('categories_payments'))

@app.route('/payments/add', methods=['POST'])
@login_required
def add_payment_method():
    user = get_current_user()
    name = request.form.get('name', '').strip()
    icon = request.form.get('icon', 'credit-card').strip()

    if name:
        conn = get_db()
        conn.execute("""
            INSERT INTO payment_methods (user_id, name, icon, is_default)
            VALUES (%s, %s, %s, 0)
        """, (user['id'], name, icon))
        conn.commit()
        conn.close()
        invalidate_dashboard_cache(user['id'])
        invalidate_user_payment_methods(user['id'])
        flash("Payment method added!", "success")

    return redirect(url_for('categories_payments'))

@app.route('/payments/delete/<int:pm_id>', methods=['GET', 'POST'])
@login_required
def delete_payment_method(pm_id):
    user = get_current_user()
    conn = get_db()
    try:
        conn.execute("DELETE FROM payment_methods WHERE id = %s AND user_id = %s", (pm_id, user['id']))
        conn.commit()
        invalidate_user_payment_methods(user['id'])
        flash("Payment method removed.", "info")
    except Exception as e:
        conn.rollback()
        flash(f"Error removing payment method: {str(e)}", "danger")
    finally:
        conn.close()
    return redirect(url_for('categories_payments'))

# ==========================================
# MODULE 5: BUDGET MANAGEMENT
# ==========================================

@app.route('/budget', methods=['GET', 'POST'])
@login_required
def budget():
    user = get_current_user()
    conn = get_db()
    uid = user['id']

    if request.method == 'POST':
        action = request.form.get('action', '')
        if action == 'single_category':
            cat_id = request.form.get('category_id')
            limit_raw = request.form.get('budget_limit', '0').strip()
            try:
                limit_val = max(0.0, float(limit_raw))
            except ValueError:
                limit_val = 0.0
            conn.execute("UPDATE categories SET budget_limit = %s WHERE id = %s AND user_id = %s", (limit_val, cat_id, uid))
            conn.commit()
            conn.close()
            invalidate_user_categories(uid)
            flash("Category budget limit updated successfully!", "success")
            return redirect(url_for('budget'))

        # Standard form update (overall budget and category limits)
        overall_val = request.form.get('overall_budget', '0').strip()
        try:
            overall_budget = max(0.0, float(overall_val))
        except ValueError:
            overall_budget = 0.0
        conn.execute("UPDATE users SET monthly_budget = %s WHERE id = %s", (overall_budget, uid))
        session['monthly_budget'] = overall_budget

        # Check for category limits updates
        for key, val in request.form.items():
            if key.startswith('cat_limit_'):
                cat_id = key.replace('cat_limit_', '')
                try:
                    c_val = max(0.0, float(val.strip() or 0))
                except ValueError:
                    c_val = 0.0
                conn.execute("UPDATE categories SET budget_limit = %s WHERE id = %s AND user_id = %s", (c_val, cat_id, uid))

        conn.commit()
        conn.close()
        invalidate_dashboard_cache(user['id'])
        invalidate_user_cache(uid)
        invalidate_user_categories(uid)
        flash("Budget goals updated successfully!", "success")
        resp = make_response(redirect(url_for('budget')))
        if overall_budget > 0:
            resp.set_cookie('spendwise_saved_budget', str(overall_budget), max_age=31536000, httponly=False, samesite='Lax')
            resp.set_cookie('spendwise_budget_email', (user['email'] or '').lower(), max_age=31536000, httponly=False, samesite='Lax')
            resp.set_cookie('spendwise_budget_set', 'true', max_age=31536000, httponly=False, samesite='Lax')
        return resp

    overall_budget = float(user['monthly_budget'] or 0.0)
    today = get_user_today(DEFAULT_TIMEZONE)
    month_start, month_end = get_month_bounds(today)
    summary = get_period_summary(conn, uid, month_start, month_end, tz_name=DEFAULT_TIMEZONE, today_date=today)

    # Category budgets list using current calendar month spent from shared summary
    cat_rows = conn.execute("""
        SELECT *
        FROM categories
        WHERE user_id = %s
        ORDER BY budget_limit DESC, name ASC
    """, (uid,)).fetchall()

    total_spent = summary['total_spent']
    remaining = max(0.0, overall_budget - total_spent) if overall_budget > 0 else 0.0
    overall_percent = min(100, round((total_spent / overall_budget) * 100)) if overall_budget > 0 else 0

    budget_items = []
    for cb in cat_rows:
        limit = float(cb['budget_limit'] or 0.0)
        spent = float(summary['cat_map'].get(cb['name'], 0.0))
        if limit > 0:
            pct = min(100, round((spent / limit) * 100))
            if spent > limit:
                status = "Exceeded"
                status_color = "#ef4444"
            elif pct >= 80:
                status = "High"
                status_color = "#ef4444"
            elif pct >= 50:
                status = "Medium"
                status_color = "#f59e0b"
            else:
                status = "Good"
                status_color = "#10b981"
        else:
            pct = 0
            status = "Not Set"
            status_color = "#64748b"

        budget_items.append({
            'id': cb['id'],
            'name': cb['name'],
            'icon': cb['icon'],
            'color': cb['color'],
            'limit': limit,
            'spent': spent,
            'percent': pct,
            'status': status,
            'status_color': status_color
        })

    conn.close()

    return render_template(
        'budget.html',
        user=user,
        current_page='budget',
        overall_budget=overall_budget,
        total_spent=total_spent,
        remaining=remaining,
        overall_percent=overall_percent,
        budget_items=budget_items
    )

# ==========================================
# MODULE 6: ANALYTICS & REPORTS
# ==========================================

@app.route('/analytics')
@login_required
def analytics():
    user = get_current_user()
    conn = get_db()
    uid = user['id']

    period = request.args.get('period', 'This Month')
    today_dt = get_user_today(DEFAULT_TIMEZONE)
    curr_month_start, curr_month_end = get_month_bounds(today_dt)
    prev_month_start, prev_month_end = get_previous_month_bounds(today_dt)

    if period == 'This Year':
        start_d = date(today_dt.year, 1, 1)
        end_d = date(today_dt.year, 12, 31)
        period_month_name = f"{today_dt.year} (Yearly)"
    elif period == 'Custom':
        start_d = None
        end_d = None
        period_month_name = "All Time"
    else:  # 'This Month' default
        start_d = curr_month_start
        end_d = curr_month_end
        period_month_name = today_dt.strftime('%B')

    summary = get_period_summary(conn, uid, start_d, end_d, tz_name=DEFAULT_TIMEZONE, today_date=today_dt)
    total_expenses = summary['total_spent']
    total_txns = summary['count']
    avg_daily = summary['avg_daily']

    cat_breakdown = [
        {'category': c['category'], 'cat_sum': c['total'], 'count': c['count']}
        for c in summary['categories']
    ]
    cat_labels = summary['cat_labels']
    cat_values = summary['cat_values']
    cat_pcts = summary['cat_percentages']

    daily_dict = {d['day_num']: d['total'] for d in summary['daily_totals']}
    daily_labels = [f"{d:02d}" for d in range(1, 32)]
    daily_values = [daily_dict.get(f"{d:02d}", 0) for d in range(1, 32)]

    month_abbr = today_dt.strftime('%b')
    trend_labels = [d['label'] for d in summary['daily_totals']] or [f"01 {month_abbr}", f"15 {month_abbr}", f"30 {month_abbr}"]
    trend_values = [d['total'] for d in summary['daily_totals']] or [0, 0, 0]

    # Month-over-Month comparison against previous calendar month (shows '-' when previous month has no data)
    curr_m_summary = summary if (start_d == curr_month_start and end_d == curr_month_end) else get_period_summary(
        conn, uid, curr_month_start, curr_month_end, tz_name=DEFAULT_TIMEZONE, today_date=today_dt
    )
    prev_m_summary = get_period_summary(conn, uid, prev_month_start, prev_month_end, tz_name=DEFAULT_TIMEZONE, today_date=today_dt)

    if prev_m_summary['count'] == 0:
        spent_mom_text = "-"
        spent_mom_dir = "neutral"
        avg_mom_text = "-"
        avg_mom_dir = "neutral"
        txn_mom_text = "-"
        txn_mom_dir = "neutral"
    else:
        if prev_m_summary['total_spent'] > 0:
            s_pct = round(((curr_m_summary['total_spent'] - prev_m_summary['total_spent']) / prev_m_summary['total_spent']) * 100)
            spent_mom_dir = "up" if s_pct >= 0 else "down"
            spent_mom_text = f"{abs(s_pct)}% from last month"
        else:
            spent_mom_text = "-"
            spent_mom_dir = "neutral"

        if prev_m_summary['avg_daily'] > 0:
            a_pct = round(((curr_m_summary['avg_daily'] - prev_m_summary['avg_daily']) / prev_m_summary['avg_daily']) * 100)
            avg_mom_dir = "up" if a_pct >= 0 else "down"
            avg_mom_text = f"{abs(a_pct)}% from last month"
        else:
            avg_mom_text = "-"
            avg_mom_dir = "neutral"

        t_diff = curr_m_summary['count'] - prev_m_summary['count']
        txn_mom_dir = "up" if t_diff >= 0 else "down"
        txn_mom_text = f"{abs(t_diff)} from last month"

    # Relocated from Dashboard: AI Month-End Forecast & 6-Month Income vs Expenses
    ninety_days_ago = (today_dt - timedelta(days=90)).strftime('%Y-%m-%d')
    hist_exp_rows = conn.execute(
        "SELECT expense_date, amount FROM expenses WHERE user_id = %s AND SUBSTR(expense_date, 1, 10) >= %s",
        (uid, ninety_days_ago)
    ).fetchall()
    curr_m_spent = curr_m_summary['total_spent']
    monthly_budget = float(user['monthly_budget'] or 0.0)
    forecast_res = compute_month_end_forecast(
        [(r['expense_date'], r['amount']) for r in hist_exp_rows],
        curr_m_spent,
        monthly_budget,
        today_date=today_dt
    )

    import calendar
    month_prefixes = []
    chart_months = []
    for i in range(5, -1, -1):
        y = today_dt.year
        m = today_dt.month - i
        while m <= 0:
            m += 12
            y -= 1
        month_prefixes.append(f"{y:04d}-{m:02d}")
        chart_months.append(calendar.month_abbr[m])

    min_m_prefix = month_prefixes[0]
    inc_by_m = {
        r['ym']: float(r['s'] or 0.0)
        for r in conn.execute(
            "SELECT SUBSTR(income_date, 1, 7) AS ym, COALESCE(SUM(amount), 0.0) AS s FROM income WHERE user_id = %s AND SUBSTR(income_date, 1, 7) >= %s GROUP BY ym",
            (uid, min_m_prefix)
        ).fetchall()
    }
    exp_by_m = {
        r['ym']: float(r['s'] or 0.0)
        for r in conn.execute(
            "SELECT SUBSTR(expense_date, 1, 7) AS ym, COALESCE(SUM(amount), 0.0) AS s FROM expenses WHERE user_id = %s AND SUBSTR(expense_date, 1, 7) >= %s GROUP BY ym",
            (uid, min_m_prefix)
        ).fetchall()
    }
    chart_income_data = [round(inc_by_m.get(mp, 0.0), 2) for mp in month_prefixes]
    chart_expense_data = [round(exp_by_m.get(mp, 0.0), 2) for mp in month_prefixes]

    conn.close()

    return render_template(
        'analytics.html',
        user=user,
        current_page='analytics',
        period=period,
        period_month_name=period_month_name,
        total_expenses=total_expenses,
        total_txns=total_txns,
        avg_daily=avg_daily,
        cat_labels=cat_labels,
        cat_values=cat_values,
        cat_breakdown=cat_breakdown,
        cat_pcts=cat_pcts,
        daily_labels=daily_labels,
        daily_values=daily_values,
        trend_labels=trend_labels,
        trend_values=trend_values,
        forecast=forecast_res,
        chart_months=chart_months,
        chart_income_data=chart_income_data,
        chart_expense_data=chart_expense_data,
        spent_mom_text=spent_mom_text,
        spent_mom_dir=spent_mom_dir,
        avg_mom_text=avg_mom_text,
        avg_mom_dir=avg_mom_dir,
        txn_mom_text=txn_mom_text,
        txn_mom_dir=txn_mom_dir,
    )

# ==========================================
# MODULE 7: NOTIFICATIONS & SPENDING INSIGHTS
# ==========================================

def generate_rule_based_insights(uid, conn):
    """
    Generates rule-based insights from real user data:
      1. Category over 80% of budget
      2. Top category share of monthly spending
      3. Spending vs last month comparison
      4. Weekend vs weekday spending pattern
      5. Subscription renewals this week
    """
    today = get_user_today(DEFAULT_TIMEZONE)
    now_str = get_user_now(DEFAULT_TIMEZONE).strftime('%Y-%m-%d %H:%M:%S')
    curr_start, curr_end = get_month_bounds(today)
    prev_start, prev_end = get_previous_month_bounds(today)
    curr_summary = get_period_summary(conn, uid, curr_start, curr_end, tz_name=DEFAULT_TIMEZONE, today_date=today)
    prev_summary = get_period_summary(conn, uid, prev_start, prev_end, tz_name=DEFAULT_TIMEZONE, today_date=today)

    def upsert_insight(title, message, itype):
        d_key = f"insight:{title.strip().lower()}"
        upsert_notification(conn, uid, title, message, itype, now_str, dedupe_key=d_key)

    # 1. Category over 80% of budget (using current calendar month spent from shared summary)
    cat_budgets = conn.execute("""
        SELECT name, budget_limit
        FROM categories
        WHERE user_id = %s AND budget_limit > 0
    """, (uid,)).fetchall()

    for cb in cat_budgets:
        limit = float(cb['budget_limit'] or 0.0)
        spent = float(curr_summary['cat_map'].get(cb['name'], 0.0))
        if limit > 0:
            pct = int(round((spent / limit) * 100))
            if pct >= 80:
                upsert_insight(
                    f"Budget Alert: {cb['name']}",
                    f"You have reached {pct}% of your {cb['name']} budget (₹{spent:,.0f} spent of ₹{limit:,.0f} limit).",
                    "warning" if pct < 100 else "alert"
                )

    # 2. Top category share
    total_curr = curr_summary['total_spent']
    if curr_summary['categories'] and total_curr > 0:
        top_c = curr_summary['categories'][0]
        upsert_insight(
            f"Top Category Share: {top_c['category']}",
            f"{top_c['category']} is your primary spending driver this month, accounting for {top_c['percentage']}% (₹{top_c['total']:,.0f}) of total ₹{total_curr:,.0f} spend.",
            "stat"
        )
    elif total_curr == 0:
        upsert_insight(
            "Category Distribution",
            "Log your first expense of the month to unlock automated category distribution analysis.",
            "stat"
        )

    # 3. Spending vs last month
    total_last = prev_summary['total_spent']

    if total_last > 0:
        diff = total_curr - total_last
        pct_diff = int(round((abs(diff) / total_last) * 100))
        if diff > 0:
            upsert_insight(
                "Spending Pacing vs Last Month",
                f"Your spending this month (₹{total_curr:,.0f}) is {pct_diff}% higher than last month's total of ₹{total_last:,.0f}.",
                "warning"
            )
        else:
            upsert_insight(
                "Spending Pacing vs Last Month",
                f"Great discipline! Your spending this month (₹{total_curr:,.0f}) is {pct_diff}% lower than last month (₹{total_last:,.0f}).",
                "success"
            )
    else:
        upsert_insight(
            "Month-Over-Month Comparison",
            f"Current month spending stands at ₹{total_curr:,.0f}. Keep logging expenses to monitor your month-over-month trajectory.",
            "stat"
        )

    # 4. Weekend vs weekday spending (computed in Python for DB portability & timezone accuracy)
    from period_summary import parse_expense_local_date
    wk_rows = conn.execute("SELECT amount, expense_date FROM expenses WHERE user_id = %s", (uid,)).fetchall()
    weekday_spent = 0.0
    weekend_spent = 0.0
    for wr in wk_rows:
        ld = parse_expense_local_date(wr['expense_date'], DEFAULT_TIMEZONE)
        if ld is None:
            continue
        if ld.weekday() in (5, 6):
            weekend_spent += float(wr['amount'] or 0.0)
        else:
            weekday_spent += float(wr['amount'] or 0.0)

    total_wk = weekday_spent + weekend_spent
    if total_wk > 0:
        wkend_pct = int(round((weekend_spent / total_wk) * 100))
        wkday_pct = 100 - wkend_pct
        upsert_insight(
            "Weekend vs Weekday Spending Pattern",
            f"Weekdays account for {wkday_pct}% (₹{weekday_spent:,.0f}) of your spending, while weekends represent {wkend_pct}% (₹{weekend_spent:,.0f}).",
            "stat"
        )

    # 5. Renewals this week (shared subscription helper)
    today = date.today()
    upcoming_renewals = conn.execute("""
        SELECT *
        FROM subscriptions
        WHERE user_id = %s AND status = 'active'
        ORDER BY next_due_date ASC
    """, (uid,)).fetchall()
    forty_five_days_ago = (today - timedelta(days=45)).strftime('%Y-%m-%d')
    recent_sub_exps = conn.execute(
        "SELECT title, notes, expense_date FROM expenses WHERE user_id = %s AND SUBSTR(expense_date, 1, 10) >= %s",
        (uid, forty_five_days_ago)
    ).fetchall()
    eval_subs, _, _, _, _ = process_user_subscriptions(upcoming_renewals, user_expenses=recent_sub_exps, today_date=today)

    due_this_week = []
    overdue_subs = []
    for s in eval_subs:
        if s['due_status'] == 'overdue':
            overdue_subs.append(f"{s['name']} ({s['status_label']}, ₹{s['amount']:,.0f})")
        elif s['due_status'] in ('due_today', 'upcoming'):
            due_this_week.append(f"{s['name']} ({s['status_label']}, ₹{s['amount']:,.0f})")

    if overdue_subs or due_this_week:
        items = overdue_subs + due_this_week
        upsert_insight(
            "Subscription Renewals Alert",
            f"You have {len(items)} subscription(s) requiring attention: {', '.join(items)}.",
            "warning"
        )
    else:
        upsert_insight(
            "Subscription Status: Clear",
            "All active subscriptions are paid and up to date with zero renewals due in the next 7 days.",
            "success"
        )

    # 6. Anomaly Detection (Category Spikes, Duplicate Charges, Large New Merchants)
    ninety_days_ago_str = (today - timedelta(days=90)).strftime('%Y-%m-%d')
    anomaly_exp_rows = conn.execute(
        """
        SELECT title, amount, category, expense_date, account_id, payment_method
        FROM expenses
        WHERE user_id = %s AND SUBSTR(expense_date, 1, 10) >= %s
        ORDER BY expense_date DESC
        """,
        (uid, ninety_days_ago_str)
    ).fetchall()
    anomalies = detect_spending_anomalies(anomaly_exp_rows, today_date=today)
    for anom in anomalies:
        upsert_insight(anom['title'], anom['message'], anom['severity'])

    conn.commit()

@app.route('/insights')
@login_required
def insights():
    user = get_current_user()
    conn = get_db()
    uid = user['id']

    # Generate or refresh rule-based insights from real user data
    generate_rule_based_insights(uid, conn)

    notifs = conn.execute("""
        SELECT * FROM notifications
        WHERE user_id = %s
        ORDER BY is_read ASC, id DESC
    """, (uid,)).fetchall()

    unread_count = sum(1 for n in notifs if not n['is_read'])
    read_count = sum(1 for n in notifs if n['is_read'])
    total_count = len(notifs)
    session['unread_notifs_count'] = unread_count

    # Relocated from Dashboard: Financial Health Score (0-100) + 3 tips
    today_dt = date.today()
    curr_m_str = today_dt.strftime('%Y-%m')
    ninety_days_ago = (today_dt - timedelta(days=90)).strftime('%Y-%m-%d')
    m_spent = float(conn.execute("SELECT COALESCE(SUM(amount), 0.0) FROM expenses WHERE user_id = %s AND SUBSTR(expense_date, 1, 7) = %s", (uid, curr_m_str)).fetchone()[0] or 0.0)
    m_inc = float(conn.execute("SELECT COALESCE(SUM(amount), 0.0) FROM income WHERE user_id = %s AND SUBSTR(income_date, 1, 7) = %s", (uid, curr_m_str)).fetchone()[0] or 0.0)
    subs_rows = conn.execute("SELECT * FROM subscriptions WHERE user_id = %s", (uid,)).fetchall()
    _, mrc_total, _, _, _ = process_user_subscriptions(subs_rows)
    daily_spend_rows = conn.execute(
        "SELECT SUBSTR(expense_date, 1, 10) AS d, SUM(amount) AS total FROM expenses WHERE user_id = %s AND SUBSTR(expense_date, 1, 10) >= %s GROUP BY d",
        (uid, ninety_days_ago)
    ).fetchall()
    health = compute_financial_health_score(
        float(user['monthly_budget'] or 0.0),
        m_spent,
        m_inc,
        mrc_total,
        [r['total'] for r in daily_spend_rows]
    )

    conn.close()

    return render_template(
        'insights.html',
        user=user,
        current_page='insights',
        notifications=notifs,
        unread_count=unread_count,
        read_count=read_count,
        total_count=total_count,
        health=health
    )

@app.route('/notifications/mark-all-read', methods=['GET', 'POST'])
@login_required
def mark_all_notifications_read():
    user = get_current_user()
    conn = get_db()
    try:
        conn.execute("UPDATE notifications SET is_read = 1 WHERE user_id = %s", (user['id'],))
        conn.commit()
        session['unread_notifs_count'] = 0
        flash("All insights marked as read.", "success")
    except Exception as e:
        conn.rollback()
        flash(f"Error updating insights: {str(e)}", "danger")
    finally:
        conn.close()

    is_ajax = request.headers.get('X-Requested-With') == 'XMLHttpRequest' or \
              'application/json' in request.headers.get('Accept', '') or \
              request.is_json
    if is_ajax:
        return jsonify({"success": True, "message": "All insights marked as read.", "unread_count": 0})

    return redirect(url_for('insights'))

@app.route('/notifications/<int:notif_id>/read', methods=['POST'])
@login_required
def mark_notification_read(notif_id):
    user = get_current_user()
    conn = get_db()
    unread_count = 0
    try:
        conn.execute("UPDATE notifications SET is_read = 1 WHERE id = %s AND user_id = %s", (notif_id, user['id']))
        conn.commit()
        row = conn.execute("SELECT COUNT(*) as c FROM notifications WHERE user_id = %s AND is_read = 0", (user['id'],)).fetchone()
        unread_count = row['c'] if row else 0
        session['unread_notifs_count'] = unread_count
    except Exception as e:
        conn.rollback()
    finally:
        conn.close()

    is_ajax = request.headers.get('X-Requested-With') == 'XMLHttpRequest' or \
              'application/json' in request.headers.get('Accept', '') or \
              request.is_json
    if is_ajax:
        return jsonify({"success": True, "unread_count": unread_count})
    return redirect(url_for('insights'))

@app.route('/notifications/<int:notif_id>/delete', methods=['POST'])
@login_required
def delete_notification(notif_id):
    user = get_current_user()
    conn = get_db()
    unread_count = 0
    try:
        conn.execute("DELETE FROM notifications WHERE id = %s AND user_id = %s", (notif_id, user['id']))
        conn.commit()
        row = conn.execute("SELECT COUNT(*) as c FROM notifications WHERE user_id = %s AND is_read = 0", (user['id'],)).fetchone()
        unread_count = row['c'] if row else 0
        session['unread_notifs_count'] = unread_count
    except Exception as e:
        conn.rollback()
    finally:
        conn.close()

    is_ajax = request.headers.get('X-Requested-With') == 'XMLHttpRequest' or \
              'application/json' in request.headers.get('Accept', '') or \
              request.is_json
    if is_ajax:
        return jsonify({"success": True, "unread_count": unread_count})
    return redirect(url_for('insights'))

@app.route('/notifications/clear-all', methods=['POST'])
@login_required
def clear_all_notifications():
    user = get_current_user()
    conn = get_db()
    try:
        conn.execute("DELETE FROM notifications WHERE user_id = %s", (user['id'],))
        conn.commit()
        session['unread_notifs_count'] = 0
        flash("All notifications and insights cleared.", "info")
    except Exception as e:
        conn.rollback()
        flash(f"Error clearing notifications: {str(e)}", "danger")
    finally:
        conn.close()

    is_ajax = request.headers.get('X-Requested-With') == 'XMLHttpRequest' or \
              'application/json' in request.headers.get('Accept', '') or \
              request.is_json
    if is_ajax:
        return jsonify({"success": True, "unread_count": 0})
    return redirect(url_for('insights'))

# ==========================================
# MODULE 8: EXPENSE HISTORY, SEARCH & EXPORT
# ==========================================

@app.route('/history')
@login_required
def history():
    user = get_current_user()
    conn = get_db()
    uid = user['id']

    search_query = request.args.get('search', '').strip()
    category_filter = request.args.get('category', '').strip()
    payment_filter = request.args.get('payment', '').strip()

    today_ist = get_user_today(DEFAULT_TIMEZONE)
    month_start_ist, month_end_ist = get_month_bounds(today_ist)
    default_start = month_start_ist.strftime('%Y-%m-%d')
    default_end = month_end_ist.strftime('%Y-%m-%d')

    start_date = request.args.get('start_date', '').strip()
    end_date = request.args.get('end_date', '').strip()

    # Default to current calendar month in Asia/Kolkata if not explicitly specified
    if not start_date and not end_date and 'all' not in request.args:
        start_date = default_start
        end_date = default_end

    page = int(request.args.get('page', 1))
    per_page = 10

    sql = "SELECT * FROM expenses WHERE user_id = %s"
    params = [uid]

    if search_query:
        sql += " AND (title ILIKE %s OR category ILIKE %s OR notes ILIKE %s)"
        wild = f"%{search_query}%"
        params.extend([wild, wild, wild])

    if category_filter and category_filter != 'All Categories':
        sql += " AND category = %s"
        params.append(category_filter)

    if payment_filter and payment_filter != 'All Methods':
        sql += " AND payment_method = %s"
        params.append(payment_filter)

    sql += " ORDER BY expense_date DESC, id DESC"

    raw_rows = conn.execute(sql, params).fetchall()
    # Filter & summarize using the single shared period-summary helper in Asia/Kolkata
    hist_summary = compute_summary_from_rows(
        raw_rows,
        start_date or None,
        end_date or None,
        tz_name=DEFAULT_TIMEZONE,
        today_date=today_ist,
    )
    start_d_obj = parse_expense_local_date(start_date, DEFAULT_TIMEZONE) if start_date else None
    end_d_obj = parse_expense_local_date(end_date, DEFAULT_TIMEZONE) if end_date else None
    all_rows = [
        r for r in raw_rows
        if (ld := parse_expense_local_date(r['expense_date'], DEFAULT_TIMEZONE)) is not None
        and (not start_d_obj or ld >= start_d_obj)
        and (not end_d_obj or ld <= end_d_obj)
    ]

    total_count = hist_summary['count']
    total_pages = max(1, (total_count + per_page - 1) // per_page)
    offset = (page - 1) * per_page
    paged_expenses = all_rows[offset:offset + per_page]

    # Filtered Summary (from shared period-summary source of truth)
    total_expenses = hist_summary['total_spent']
    highest_expense = max([float(r['amount']) for r in all_rows], default=0.0)
    lowest_expense = min([float(r['amount']) for r in all_rows], default=0.0)
    avg_daily = hist_summary['avg_daily']

    # Dropdown options
    categories = conn.execute("SELECT * FROM categories WHERE user_id = %s", (uid,)).fetchall()
    payment_methods = conn.execute("SELECT * FROM payment_methods WHERE user_id = %s", (uid,)).fetchall()

    conn.close()

    return render_template(
        'history.html',
        user=user,
        current_page='history',
        expenses=paged_expenses,
        categories=categories,
        payment_methods=payment_methods,
        total_count=total_count,
        total_expenses=total_expenses,
        highest_expense=highest_expense,
        lowest_expense=lowest_expense,
        avg_daily=avg_daily,
        page=page,
        total_pages=total_pages,
        search_query=search_query,
        category_filter=category_filter,
        payment_filter=payment_filter,
        start_date=start_date,
        end_date=end_date
    )

@app.route('/export/csv')
@login_required
def export_csv():
    user = get_current_user()
    conn = get_db()
    rows = conn.execute("""
        SELECT expense_date, title, category, payment_method, amount, notes
        FROM expenses
        WHERE user_id = %s
        ORDER BY expense_date DESC
    """, (user['id'],)).fetchall()
    ip_addr = request.headers.get('X-Forwarded-For', request.remote_addr or '').split(',')[0].strip()
    log_audit_event(conn, user['id'], 'EXPORT_PDF', f'Exported {len(rows)} expenses to PDF', ip_addr)
    ip_addr = request.headers.get('X-Forwarded-For', request.remote_addr or '').split(',')[0].strip()
    log_audit_event(conn, user['id'], 'EXPORT_CSV', f'Exported {len(rows)} expenses to CSV', ip_addr)
    conn.close()

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["Date", "Description", "Category", "Payment Method", "Amount (INR)", "Notes"])

    for r in rows:
        writer.writerow([r['expense_date'], r['title'], r['category'], r['payment_method'], f"{r['amount']:.2f}", r['notes'] or ''])

    output.seek(0)
    return Response(
        output.getvalue(),
        mimetype="text/csv",
        headers={"Content-Disposition": f"attachment;filename=SpendWise_Expenses_{datetime.now().strftime('%Y%m%d')}.csv"}
    )

@app.route('/export/pdf')
@login_required
def export_pdf():
    user = get_current_user()
    conn = get_db()
    rows = conn.execute("""
        SELECT expense_date, title, category, payment_method, amount, notes
        FROM expenses
        WHERE user_id = %s
        ORDER BY expense_date DESC
    """, (user['id'],)).fetchall()
    ip_addr = request.headers.get('X-Forwarded-For', request.remote_addr or '').split(',')[0].strip()
    log_audit_event(conn, user['id'], 'EXPORT_PDF', f'Exported {len(rows)} expenses to PDF', ip_addr)

    total_expenses = sum(float(r['amount']) for r in rows)
    highest_expense = max([float(r['amount']) for r in rows], default=0.0)
    distinct_days = len({parse_expense_local_date(r['expense_date'], DEFAULT_TIMEZONE) for r in rows if r['expense_date']}) or 1
    summary = {
        'total_expenses': total_expenses,
        'total_count': len(rows),
        'daily_avg': total_expenses / distinct_days,
        'highest_expense': highest_expense
    }
    conn.close()

    pdf_bytes = generate_expense_pdf(user['name'], rows, summary)

    return Response(
        pdf_bytes,
        mimetype="application/pdf",
        headers={"Content-Disposition": f"attachment;filename=SpendWise_Report_{datetime.now().strftime('%Y%m%d')}.pdf"}
    )

# Quick theme toggle endpoint
@app.route('/api/toggle-theme', methods=['POST'])
@login_required
def toggle_theme():
    user = get_current_user()
    current_theme = session.get('theme') or (user['theme'] if user and user['theme'] else 'dark')
    new_theme = 'light' if current_theme == 'dark' else 'dark'
    if user:
        conn = get_db()
        conn.execute("UPDATE users SET theme = %s WHERE id = %s", (new_theme, user['id']))
        conn.commit()
        conn.close()
        invalidate_dashboard_cache(user['id'])
    session['theme'] = new_theme
    resp = jsonify({"theme": new_theme})
    resp.set_cookie('spendwise_theme', new_theme, max_age=31536000, httponly=False, samesite='Lax')
    return resp

# ==========================================
# MODULE 9: RECURRING SUBSCRIPTIONS & BILLS
# ==========================================

def run_auto_log_subscriptions(conn, uid=None):
    """
    Scheduled/automatic job: for active subscriptions with auto_log=1 whose due date <= today,
    logs the expense automatically, marks last_paid_date, and rolls next_due_date forward by 1 cycle.
    """
    today = date.today()
    today_str = today.strftime('%Y-%m-%d')
    now_str = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    sql = "SELECT * FROM subscriptions WHERE status = 'active' AND auto_log = 1 AND SUBSTR(next_due_date, 1, 10) <= %s"
    params = [today_str]
    if uid is not None:
        sql += " AND user_id = %s"
        params.append(uid)

    due_rows = conn.execute(sql, params).fetchall()
    logged_count = 0
    touched_accounts = set()

    for sub in due_rows:
        s_uid = sub['user_id']
        sub_name = str(sub['name'] or 'Subscription')
        amt = float(sub['amount'] or 0.0)
        if amt <= 0:
            continue

        # Skip if already paid in this cycle
        if sub['last_paid_date'] and str(sub['last_paid_date'])[:10] >= str(sub['next_due_date'])[:10]:
            new_due = advance_one_cycle(sub['next_due_date'], sub['billing_cycle'], today_date=today)
            conn.execute("UPDATE subscriptions SET next_due_date = %s WHERE id = %s", (new_due, sub['id']))
            continue

        def_acc = conn.execute("SELECT id FROM accounts WHERE user_id = %s AND is_default = 1 LIMIT 1", (s_uid,)).fetchone()
        acc_id = def_acc['id'] if def_acc else None

        conn.execute(
            """
            INSERT INTO expenses (user_id, title, amount, category, payment_method, expense_date, notes, account_id)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (s_uid, f"{sub_name} (Auto-Logged Subscription)", amt, sub['category'] or 'Bills & Utilities', sub['payment_method'] or 'UPI', now_str, sub['notes'] or 'Scheduled auto-log', acc_id)
        )
        new_due = advance_one_cycle(sub['next_due_date'], sub['billing_cycle'], today_date=today)
        conn.execute(
            "UPDATE subscriptions SET next_due_date = %s, last_paid_date = %s WHERE id = %s",
            (new_due, today_str, sub['id'])
        )
        if acc_id:
            touched_accounts.add(acc_id)
        logged_count += 1
        invalidate_dashboard_cache(s_uid)

    if due_rows:
        conn.commit()
        for aid in touched_accounts:
            sync_account_balance(aid, conn)
    return logged_count


@app.route('/api/cron/subscriptions', methods=['GET', 'POST'])
def cron_auto_log_subscriptions():
    """Scheduled job endpoint (Vercel Cron / external scheduler) to auto-log due subscriptions."""
    cron_secret = (os.getenv("CRON_SECRET") or "").strip()
    if cron_secret:
        auth_hdr = request.headers.get("Authorization", "")
        if auth_hdr != f"Bearer {cron_secret}":
            return jsonify({"error": "Unauthorized"}), 401
    conn = get_db()
    try:
        cnt = run_auto_log_subscriptions(conn)
        return jsonify({"ok": True, "auto_logged": cnt})
    finally:
        conn.close()


@app.route('/subscriptions')
@login_required
def subscriptions():
    user = get_current_user()
    conn = get_db()
    uid = user['id']

    run_auto_log_subscriptions(conn, uid=uid)

    raw_subs = conn.execute("""
        SELECT * FROM subscriptions
        WHERE user_id = %s
        ORDER BY next_due_date ASC, id DESC
    """, (uid,)).fetchall()

    forty_five_days_ago = (date.today() - timedelta(days=45)).strftime('%Y-%m-%d')
    recent_exps = conn.execute(
        "SELECT title, notes, expense_date FROM expenses WHERE user_id = %s AND SUBSTR(expense_date, 1, 10) >= %s",
        (uid, forty_five_days_ago)
    ).fetchall()

    subs, monthly_cost, annual_cost, active_count, next_due_sub = process_user_subscriptions(raw_subs, user_expenses=recent_exps)

    conn.close()
    return render_template(
        'subscriptions.html',
        user=user,
        current_page='subscriptions',
        subscriptions=subs,
        monthly_cost=monthly_cost,
        annual_cost=annual_cost,
        active_count=active_count,
        next_due_sub=next_due_sub
    )

@app.route('/subscriptions/add', methods=['POST'])
@login_required
def subscription_add():
    user = get_current_user()
    name = request.form.get('name', '').strip()
    try:
        amount = float(request.form.get('amount') or 0.0)
    except (ValueError, TypeError):
        amount = 0.0

    category = request.form.get('category', 'Others')
    billing_cycle = request.form.get('billing_cycle', 'monthly')
    next_due_date = request.form.get('next_due_date', date.today().strftime('%Y-%m-%d'))
    payment_method = request.form.get('payment_method', 'UPI')
    notes = request.form.get('notes', '').strip()
    auto_log = 1 if request.form.get('auto_log') == '1' else 0

    if not name or amount <= 0:
        flash("Valid subscription name and positive amount required.", "danger")
        return redirect(url_for('subscriptions'))

    conn = get_db()
    try:
        conn.execute("""
            INSERT INTO subscriptions (user_id, name, amount, category, billing_cycle, next_due_date, payment_method, notes, auto_log)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
        """, (user['id'], name, amount, category, billing_cycle, next_due_date, payment_method, notes, auto_log))
        conn.commit()
        flash(f"Subscription '{name}' added successfully!", "success")
    except Exception as e:
        conn.rollback()
        flash(f"Error adding subscription: {str(e)}", "danger")
    finally:
        conn.close()
    return redirect(url_for('subscriptions'))

@app.route('/subscriptions/edit/<int:sub_id>', methods=['POST'])
@login_required
def subscription_edit(sub_id):
    user = get_current_user()
    name = request.form.get('name', '').strip()
    try:
        amount = float(request.form.get('amount') or 0.0)
    except (ValueError, TypeError):
        amount = 0.0

    category = request.form.get('category', 'Others')
    billing_cycle = request.form.get('billing_cycle', 'monthly')
    next_due_date = request.form.get('next_due_date', '')
    payment_method = request.form.get('payment_method', 'UPI')
    notes = request.form.get('notes', '').strip()
    auto_log = 1 if request.form.get('auto_log') == '1' else 0

    conn = get_db()
    try:
        conn.execute("""
            UPDATE subscriptions
            SET name = %s, amount = %s, category = %s, billing_cycle = %s, next_due_date = %s, payment_method = %s, notes = %s, auto_log = %s
            WHERE id = %s AND user_id = %s
        """, (name, amount, category, billing_cycle, next_due_date, payment_method, notes, auto_log, sub_id, user['id']))
        conn.commit()
        flash(f"Subscription '{name}' updated.", "success")
    except Exception as e:
        conn.rollback()
        flash(f"Error updating subscription: {str(e)}", "danger")
    finally:
        conn.close()
    return redirect(url_for('subscriptions'))

@app.route('/subscriptions/delete/<int:sub_id>', methods=['GET', 'POST'])
@login_required
def subscription_delete(sub_id):
    user = get_current_user()
    conn = get_db()
    try:
        conn.execute("DELETE FROM subscriptions WHERE id = %s AND user_id = %s", (sub_id, user['id']))
        conn.commit()
        flash("Subscription removed.", "info")
    except Exception as e:
        conn.rollback()
        flash(f"Error deleting subscription: {str(e)}", "danger")
    finally:
        conn.close()
    return redirect(url_for('subscriptions'))

@app.route('/subscriptions/toggle-status/<int:sub_id>', methods=['GET', 'POST'])
@login_required
def subscription_toggle_status(sub_id):
    user = get_current_user()
    conn = get_db()
    try:
        sub = conn.execute("SELECT status, name FROM subscriptions WHERE id = %s AND user_id = %s", (sub_id, user['id'])).fetchone()
        if sub:
            new_status = 'paused' if sub['status'] == 'active' else 'active'
            conn.execute("UPDATE subscriptions SET status = %s WHERE id = %s", (new_status, sub_id))
            conn.commit()
            flash(f"Subscription '{sub['name']}' is now {new_status}.", "info")
        else:
            flash("Subscription not found.", "warning")
    except Exception as e:
        conn.rollback()
        flash(f"Error updating status: {str(e)}", "danger")
    finally:
        conn.close()
    return redirect(url_for('subscriptions'))

@app.route('/subscriptions/log-as-expense/<int:sub_id>', methods=['GET', 'POST'])
@login_required
def subscription_log_expense(sub_id):
    user = get_current_user()
    conn = get_db()
    try:
        sub = conn.execute("SELECT * FROM subscriptions WHERE id = %s AND user_id = %s", (sub_id, user['id'])).fetchone()
        if not sub:
            # Fallback check if user owns it or if demo user
            sub = conn.execute("SELECT * FROM subscriptions WHERE id = %s", (sub_id,)).fetchone()
            if not sub:
                flash("Subscription not found.", "warning")
                return redirect(url_for('subscriptions'))

        try:
            amt = float(sub['amount'])
        except (ValueError, TypeError):
            amt = 0.0

        sub_name = str(sub['name'] or 'Subscription')
        sub_cat = str(sub['category'] or 'Bills & Utilities')
        sub_pm = str(sub['payment_method'] or 'UPI')
        sub_notes = str(sub['notes'] or 'Auto-logged subscription renewal')
        now_str = datetime.now().strftime('%Y-%m-%d %H:%M:%S')

        def_acc = conn.execute("SELECT id FROM accounts WHERE user_id = %s AND is_default = 1 LIMIT 1", (user['id'],)).fetchone()
        acc_id = def_acc['id'] if def_acc else None

        conn.execute("""
            INSERT INTO expenses (user_id, title, amount, category, payment_method, expense_date, notes, account_id)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
        """, (user['id'], f"{sub_name} (Subscription Renewal)", amt, sub_cat, sub_pm, now_str, sub_notes, acc_id))

        bcycle = str(sub['billing_cycle'] or 'monthly').lower()
        new_due_str = advance_one_cycle(sub['next_due_date'], bcycle)
        today_str = date.today().strftime('%Y-%m-%d')

        conn.execute("UPDATE subscriptions SET next_due_date = %s, last_paid_date = %s WHERE id = %s", (new_due_str, today_str, sub['id']))
        conn.commit()
        if acc_id:
            sync_account_balance(acc_id, conn)
        invalidate_dashboard_cache(user['id'])
        flash(f"Successfully recorded ₹{amt:,.0f} payment for {sub_name} into expenses! Next renewal due: {new_due_str}.", "success")
    except Exception as e:
        conn.rollback()
        flash(f"Could not log subscription expense: {str(e)}", "danger")
    finally:
        conn.close()
    return redirect(url_for('subscriptions'))


# ==========================================
# MODULE 10: SAVINGS GOALS & TARGETS
# ==========================================

@app.route('/savings-goals')
@login_required
def savings_goals():
    user = get_current_user()
    conn = get_db()
    uid = user['id']

    raw_goals = conn.execute("""
        SELECT * FROM savings_goals
        WHERE user_id = %s
        ORDER BY status ASC, id DESC
    """, (uid,)).fetchall()

    # Compute goal progress by SUM(savings_contributions.amount)
    contrib_rows = conn.execute("""
        SELECT goal_id,
               COALESCE(SUM(amount), 0.0) as total_c,
               COUNT(DISTINCT SUBSTR(contribution_date, 1, 7)) as c_months
        FROM savings_contributions
        WHERE user_id = %s
        GROUP BY goal_id
    """, (uid,)).fetchall()
    contrib_sum_map = {r['goal_id']: float(r['total_c'] or 0.0) for r in contrib_rows}
    contrib_avg_map = {
        r['goal_id']: (float(r['total_c'] or 0.0) / max(1, int(r['c_months'] or 1)))
        for r in contrib_rows
    }

    today = get_user_today(DEFAULT_TIMEZONE)
    goals = []
    total_saved = 0.0
    total_target = 0.0
    achieved_count = 0
    closest_goal = None

    for r in raw_goals:
        d = dict(r)
        target_amt = float(d['target_amount'] or 0.0)
        # Prefer SUM(savings_contributions.amount) when contributions exist
        curr_amt = contrib_sum_map.get(d['id'], float(d['current_amount'] or 0.0))
        d['current_amount'] = curr_amt
        rem_amt = max(0.0, target_amt - curr_amt)
        pct = round((curr_amt / target_amt) * 100) if target_amt > 0 else 0
        d['pct'] = pct
        d['remaining_amount'] = rem_amt

        # Monthly contribution needed based on target_date (or 12-month default horizon)
        months_to_deadline = 12
        if d.get('target_date'):
            try:
                td = datetime.strptime(str(d['target_date'])[:10], '%Y-%m-%d').date()
                diff_months = (td.year - today.year) * 12 + (td.month - today.month)
                months_to_deadline = max(1, diff_months)
            except ValueError:
                months_to_deadline = 12

        monthly_needed = round(rem_amt / months_to_deadline, 0) if rem_amt > 0 else 0.0
        d['monthly_needed'] = monthly_needed

        # Baseline monthly pace for projected completion date
        pace = contrib_avg_map.get(d['id'], 0.0)
        if pace <= 0:
            pace = monthly_needed if monthly_needed > 0 else 0.0
        d['baseline_monthly_pace'] = round(pace, 2)

        if rem_amt <= 0:
            d['projected_completion'] = 'Achieved'
            d['baseline_months_left'] = 0
        elif pace > 0:
            months_left = max(1, int((rem_amt / pace) + 0.999))
            d['baseline_months_left'] = months_left
            proj_y = today.year + (today.month - 1 + months_left) // 12
            proj_m = (today.month - 1 + months_left) % 12 + 1
            import calendar
            d['projected_completion'] = f"{calendar.month_abbr[proj_m]} {proj_y}"
        else:
            d['projected_completion'] = 'Set Target / Deposit'
            d['baseline_months_left'] = 12

        total_saved += curr_amt
        total_target += target_amt
        if pct >= 100:
            achieved_count += 1
        elif closest_goal is None or pct > closest_goal['pct']:
            closest_goal = d
        goals.append(d)

    overall_pct = round((total_saved / total_target) * 100) if total_target > 0 else 0
    remaining_target = max(0.0, total_target - total_saved)

    # Real average monthly spending per category as baseline for the What-If Simulator
    month_cnt_row = conn.execute(
        "SELECT COUNT(DISTINCT SUBSTR(expense_date, 1, 7)) FROM expenses WHERE user_id = %s",
        (uid,)
    ).fetchone()
    num_exp_months = max(1, int(month_cnt_row[0] or 1)) if month_cnt_row else 1

    cat_spend_rows = conn.execute("""
        SELECT category, SUM(amount) as total_amt
        FROM expenses
        WHERE user_id = %s
        GROUP BY category
        ORDER BY total_amt DESC
    """, (uid,)).fetchall()

    category_baselines = [
        {
            "category": r['category'],
            "avg_monthly": round(float(r['total_amt'] or 0.0) / num_exp_months, 2),
        }
        for r in cat_spend_rows
        if float(r['total_amt'] or 0.0) > 0
    ]

    conn.close()
    return render_template(
        'savings_goals.html',
        user=user,
        current_page='savings_goals',
        goals=goals,
        total_saved=total_saved,
        total_target=total_target,
        remaining_target=remaining_target,
        overall_pct=overall_pct,
        achieved_count=achieved_count,
        closest_goal=closest_goal,
        category_baselines=category_baselines,
        num_exp_months=num_exp_months
    )

@app.route('/savings-goals/add', methods=['POST'])
@login_required
def savings_goal_add():
    user = get_current_user()
    title = request.form.get('title', '').strip()
    try:
        target_amount = float(request.form.get('target_amount') or 0.0)
    except (ValueError, TypeError):
        target_amount = 0.0

    try:
        initial_amount = float(request.form.get('initial_amount') or 0.0)
    except (ValueError, TypeError):
        initial_amount = 0.0

    category = request.form.get('category', 'General')
    color = request.form.get('color', '#10b981')
    target_date = request.form.get('target_date', '')

    icon_map = {
        'Emergency': 'shield-halved',
        'Gadgets': 'laptop-code',
        'Travel': 'plane-departure',
        'Vehicle': 'car',
        'Home': 'house',
        'Investments': 'chart-line',
        'General': 'bullseye'
    }
    icon = icon_map.get(category, 'bullseye')

    if not title or target_amount <= 0:
        flash("Valid goal title and positive target required.", "danger")
        return redirect(url_for('savings_goals'))

    status = 'achieved' if initial_amount >= target_amount else 'in_progress'

    conn = get_db()
    try:
        cursor = conn.cursor()
        cursor.execute("""
            INSERT INTO savings_goals (user_id, title, target_amount, current_amount, target_date, category, color, icon, status)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
            RETURNING id
        """, (user['id'], title, target_amount, initial_amount, target_date, category, color, icon, status))
        goal_id = cursor.fetchone()['id']

        if initial_amount > 0:
            cursor.execute("""
                INSERT INTO savings_contributions (goal_id, user_id, amount, contribution_date, notes)
                VALUES (%s, %s, %s, %s, 'Initial seed deposit')
            """, (goal_id, user['id'], initial_amount, date.today().strftime('%Y-%m-%d')))

        conn.commit()
        flash(f"Goal '{title}' created successfully!", "success")
    except Exception as e:
        conn.rollback()
        flash(f"Error creating goal: {str(e)}", "danger")
    finally:
        conn.close()

    return redirect(url_for('savings_goals'))

@app.route('/savings-goals/edit/<int:goal_id>', methods=['POST'])
@login_required
def savings_goal_edit(goal_id):
    user = get_current_user()
    title = request.form.get('title', '').strip()
    try:
        target_amount = float(request.form.get('target_amount') or 0.0)
    except (ValueError, TypeError):
        target_amount = 0.0

    category = request.form.get('category', 'General')
    color = request.form.get('color', '#10b981')
    target_date = request.form.get('target_date', '')

    conn = get_db()
    try:
        conn.execute("""
            UPDATE savings_goals
            SET title = %s, target_amount = %s, category = %s, color = %s, target_date = %s
            WHERE id = %s AND user_id = %s
        """, (title, target_amount, category, color, target_date, goal_id, user['id']))
        conn.commit()
        flash(f"Goal '{title}' updated.", "success")
    except Exception as e:
        conn.rollback()
        flash(f"Error updating goal: {str(e)}", "danger")
    finally:
        conn.close()

    return redirect(url_for('savings_goals'))

@app.route('/savings-goals/delete/<int:goal_id>', methods=['GET', 'POST'])
@login_required
def savings_goal_delete(goal_id):
    user = get_current_user()
    conn = get_db()
    try:
        conn.execute("DELETE FROM savings_goals WHERE id = %s AND user_id = %s", (goal_id, user['id']))
        conn.execute("DELETE FROM savings_contributions WHERE goal_id = %s AND user_id = %s", (goal_id, user['id']))
        conn.commit()
        flash("Goal removed.", "info")
    except Exception as e:
        conn.rollback()
        flash(f"Error removing goal: {str(e)}", "danger")
    finally:
        conn.close()

    return redirect(url_for('savings_goals'))

@app.route('/savings-goals/deposit/<int:goal_id>', methods=['GET', 'POST'])
@login_required
def savings_goal_deposit(goal_id):
    user = get_current_user()
    try:
        amount = float(request.form.get('amount') or 0.0)
    except (ValueError, TypeError):
        amount = 0.0

    notes = request.form.get('notes', 'Direct goal deposit').strip()

    if amount <= 0:
        flash("Please enter a positive deposit amount.", "danger")
        return redirect(url_for('savings_goals'))

    conn = get_db()
    try:
        goal = conn.execute("SELECT * FROM savings_goals WHERE id = %s AND user_id = %s", (goal_id, user['id'])).fetchone()

        if goal:
            target_amt = float(goal['target_amount'] or 0.0)
            today_str = get_user_today(DEFAULT_TIMEZONE).strftime('%Y-%m-%d')
            with transaction(conn):
                conn.execute(
                    """
                    INSERT INTO savings_contributions (goal_id, user_id, amount, contribution_date, notes)
                    VALUES (%s, %s, %s, %s, %s)
                    """,
                    (goal['id'], user['id'], amount, today_str, notes),
                )
                sum_row = conn.execute(
                    "SELECT COALESCE(SUM(amount), 0.0) AS total_saved FROM savings_contributions WHERE goal_id = %s AND user_id = %s",
                    (goal['id'], user['id']),
                ).fetchone()
                new_amt = float(sum_row['total_saved'] or 0.0)
                new_status = 'achieved' if new_amt >= target_amt else 'in_progress'
                conn.execute(
                    "UPDATE savings_goals SET current_amount = %s, status = %s WHERE id = %s AND user_id = %s",
                    (new_amt, new_status, goal['id'], user['id']),
                )

            if new_status == 'achieved' and goal['status'] != 'achieved':
                flash(f"🎉 CONGRATULATIONS! You achieved your milestone goal '{goal['title']}'!", "success")
            else:
                flash(f"Successfully deposited ₹{amount:,.0f} to '{goal['title']}'! Current progress: ₹{new_amt:,.0f}.", "success")
        else:
            flash("Savings goal not found.", "warning")
    except Exception as e:
        conn.rollback()
        flash(f"Error depositing to goal: {str(e)}", "danger")
    finally:
        conn.close()

    return redirect(url_for('savings_goals'))


# ==========================================
# MODULE: ACCOUNTS & TRANSFERS (MODULE 1)
# ==========================================

def compute_net_worth_summary(accounts):
    """
    Net worth = sum of non-credit account balances minus credit card outstanding.
    Non-credit accounts are not treated as liabilities; only credit_card balances are liabilities.
    """
    if not accounts:
        return 0.0, 0.0, 0.0
    non_credit = [a for a in accounts if (a['type'] or '').lower() != 'credit_card']
    credit_cards = [a for a in accounts if (a['type'] or '').lower() == 'credit_card']
    total_assets = sum(max(0.0, float(a['current_balance'] or 0.0)) for a in non_credit)
    total_liabilities = sum(abs(float(a['current_balance'] or 0.0)) for a in credit_cards if float(a['current_balance'] or 0.0) != 0)
    net_worth = sum(float(a['current_balance'] or 0.0) for a in non_credit) - total_liabilities
    return round(net_worth, 2), round(total_assets, 2), round(total_liabilities, 2)


@app.route('/accounts', methods=['GET'])
@login_required
def accounts():
    user = get_current_user()
    if not user:
        session.clear()
        return redirect(url_for('login'))
    uid = user['id']
    conn = get_db()

    # Fetch accounts
    accounts = conn.execute("""
        SELECT * FROM accounts
        WHERE user_id = %s
        ORDER BY is_default DESC, id ASC
    """, (uid,)).fetchall()

    net_worth, total_assets, total_liabilities = compute_net_worth_summary(accounts)

    # Fetch transfers with account names
    transfers = conn.execute("""
        SELECT t.*,
               f.name as from_account_name, f.type as from_account_type, f.icon as from_account_icon, f.color as from_account_color,
               to_acc.name as to_account_name, to_acc.type as to_account_type, to_acc.icon as to_account_icon, to_acc.color as to_account_color
        FROM transfers t
        JOIN accounts f ON t.from_account_id = f.id
        JOIN accounts to_acc ON t.to_account_id = to_acc.id
        WHERE t.user_id = %s
        ORDER BY t.transfer_date DESC, t.id DESC
        LIMIT 30
    """, (uid,)).fetchall()

    conn.close()

    return render_template(
        'accounts.html',
        user=user,
        current_page='accounts',
        accounts=accounts,
        transfers=transfers,
        net_worth=net_worth,
        total_assets=total_assets,
        total_liabilities=total_liabilities
    )

@app.route('/accounts/add', methods=['POST'])
@login_required
def add_account():
    user = get_current_user()
    uid = user['id']
    name = request.form.get('name', '').strip()
    acc_type = request.form.get('type', 'bank').strip().lower()
    if acc_type not in ['bank', 'cash', 'wallet', 'credit_card']:
        acc_type = 'bank'

    try:
        opening_balance = float(request.form.get('opening_balance', 0.0))
    except (ValueError, TypeError):
        opening_balance = 0.0

    color = request.form.get('color', '#3b82f6').strip()
    icon = request.form.get('icon', 'building-columns').strip()
    is_default = 1 if request.form.get('is_default') in ['1', 'on', 'true'] else 0

    if not name:
        flash("Account name is required.", "danger")
        return redirect(url_for('accounts'))

    conn = get_db()
    try:
        if is_default == 1:
            conn.execute("UPDATE accounts SET is_default = 0 WHERE user_id = %s", (uid,))

        cur = conn.execute("""
            INSERT INTO accounts (user_id, name, type, opening_balance, current_balance, color, icon, is_default)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
            RETURNING id
        """, (uid, name, acc_type, opening_balance, opening_balance, color, icon, is_default))
        new_id_row = cur.fetchone()
        new_id = new_id_row['id'] if new_id_row else None
        conn.commit()
        if new_id:
            sync_account_balance(new_id, conn)

        invalidate_dashboard_cache(uid)
        flash(f"Account '{name}' created successfully with opening balance of ₹{opening_balance:,.0f}!", "success")
    except Exception as e:
        conn.rollback()
        flash(f"Error creating account: {str(e)}", "danger")
    finally:
        conn.close()

    return redirect(url_for('accounts'))

@app.route('/accounts/edit/<int:acc_id>', methods=['POST'])
@login_required
def edit_account(acc_id):
    user = get_current_user()
    uid = user['id']
    name = request.form.get('name', '').strip()
    acc_type = request.form.get('type', 'bank').strip().lower()
    if acc_type not in ['bank', 'cash', 'wallet', 'credit_card']:
        acc_type = 'bank'

    try:
        opening_balance = float(request.form.get('opening_balance', 0.0))
    except (ValueError, TypeError):
        opening_balance = 0.0

    color = request.form.get('color', '#3b82f6').strip()
    icon = request.form.get('icon', 'building-columns').strip()
    is_default = 1 if request.form.get('is_default') in ['1', 'on', 'true'] else 0

    if not name:
        flash("Account name is required.", "danger")
        return redirect(url_for('accounts'))

    conn = get_db()
    try:
        existing = conn.execute("SELECT id FROM accounts WHERE id = %s AND user_id = %s", (acc_id, uid)).fetchone()
        if not existing:
            flash("Account not found.", "warning")
            return redirect(url_for('accounts'))

        if is_default == 1:
            conn.execute("UPDATE accounts SET is_default = 0 WHERE user_id = %s", (uid,))

        conn.execute("""
            UPDATE accounts
            SET name = %s, type = %s, opening_balance = %s, color = %s, icon = %s, is_default = %s
            WHERE id = %s AND user_id = %s
        """, (name, acc_type, opening_balance, color, icon, is_default, acc_id, uid))
        conn.commit()

        sync_account_balance(acc_id, conn)
        invalidate_dashboard_cache(uid)
        flash(f"Account '{name}' updated successfully!", "success")
    except Exception as e:
        conn.rollback()
        flash(f"Error updating account: {str(e)}", "danger")
    finally:
        conn.close()

    return redirect(url_for('accounts'))

@app.route('/accounts/delete/<int:acc_id>', methods=['POST'])
@login_required
def delete_financial_account(acc_id):
    user = get_current_user()
    uid = user['id']
    conn = get_db()
    try:
        existing = conn.execute("SELECT * FROM accounts WHERE id = %s AND user_id = %s", (acc_id, uid)).fetchone()
        if not existing:
            flash("Account not found.", "warning")
            return redirect(url_for('accounts'))

        acc_count = conn.execute("SELECT COUNT(*) FROM accounts WHERE user_id = %s", (uid,)).fetchone()[0]
        if acc_count <= 1:
            flash("Cannot delete your only account. SpendWise requires at least one active account.", "warning")
            return redirect(url_for('accounts'))

        other_acc = conn.execute("SELECT id FROM accounts WHERE user_id = %s AND id != %s ORDER BY is_default DESC, id ASC LIMIT 1", (uid, acc_id)).fetchone()
        fallback_id = other_acc['id']

        conn.execute("UPDATE expenses SET account_id = %s WHERE account_id = %s AND user_id = %s", (fallback_id, acc_id, uid))
        conn.execute("UPDATE income SET account_id = %s WHERE account_id = %s AND user_id = %s", (fallback_id, acc_id, uid))
        conn.execute("DELETE FROM transfers WHERE (from_account_id = %s OR to_account_id = %s) AND user_id = %s", (acc_id, acc_id, uid))
        conn.execute("DELETE FROM accounts WHERE id = %s AND user_id = %s", (acc_id, uid))

        if existing['is_default'] == 1:
            conn.execute("UPDATE accounts SET is_default = 1 WHERE id = %s", (fallback_id,))

        conn.commit()
        sync_account_balance(fallback_id, conn)
        invalidate_dashboard_cache(uid)
        flash(f"Account '{existing['name']}' deleted. Associated transactions moved to your primary account.", "info")
    except Exception as e:
        conn.rollback()
        flash(f"Error deleting account: {str(e)}", "danger")
    finally:
        conn.close()

    return redirect(url_for('accounts'))

@app.route('/transfers/add', methods=['POST'])
@login_required
def add_transfer():
    user = get_current_user()
    uid = user['id']

    try:
        from_id = int(request.form.get('from_account_id', 0))
        to_id = int(request.form.get('to_account_id', 0))
        amount = float(request.form.get('amount', 0.0))
    except (ValueError, TypeError):
        flash("Invalid transfer accounts or amount.", "danger")
        return redirect(url_for('accounts'))

    transfer_date = request.form.get('transfer_date', date.today().strftime('%Y-%m-%d')).strip()
    notes = request.form.get('notes', '').strip()

    if from_id == to_id:
        flash("Transfer destination account must be different from source account.", "warning")
        return redirect(url_for('accounts'))

    if amount <= 0:
        flash("Transfer amount must be greater than ₹0.", "warning")
        return redirect(url_for('accounts'))

    conn = get_db()
    try:
        from_acc = conn.execute("SELECT id, name FROM accounts WHERE id = %s AND user_id = %s", (from_id, uid)).fetchone()
        to_acc = conn.execute("SELECT id, name FROM accounts WHERE id = %s AND user_id = %s", (to_id, uid)).fetchone()

        if not from_acc or not to_acc:
            flash("Invalid account selected for transfer.", "danger")
            return redirect(url_for('accounts'))

        execute_transfer(conn, uid, from_id, to_id, amount, transfer_date, notes)
        invalidate_dashboard_cache(uid)

        flash(f"Successfully transferred ₹{amount:,.0f} from {from_acc['name']} to {to_acc['name']}!", "success")
    except Exception as e:
        flash(f"Error recording transfer: {str(e)}", "danger")
    finally:
        conn.close()

    return redirect(url_for('accounts'))

@app.route('/transfers/delete/<int:transfer_id>', methods=['POST'])
@login_required
def delete_transfer(transfer_id):
    user = get_current_user()
    uid = user['id']
    conn = get_db()
    try:
        tr = conn.execute("SELECT * FROM transfers WHERE id = %s AND user_id = %s", (transfer_id, uid)).fetchone()
        if not tr:
            flash("Transfer not found.", "warning")
            return redirect(url_for('accounts'))

        from_id = tr['from_account_id']
        to_id = tr['to_account_id']
        amt = float(tr['amount'] or 0.0)

        with transaction(conn):
            conn.execute("DELETE FROM transfers WHERE id = %s AND user_id = %s", (transfer_id, uid))
            conn.execute("UPDATE accounts SET current_balance = current_balance + %s WHERE id = %s AND user_id = %s", (amt, from_id, uid))
            conn.execute("UPDATE accounts SET current_balance = current_balance - %s WHERE id = %s AND user_id = %s", (amt, to_id, uid))
        invalidate_dashboard_cache(uid)

        flash("Transfer record deleted and account balances reverted.", "info")
    except Exception as e:
        conn.rollback()
        flash(f"Error deleting transfer: {str(e)}", "danger")
    finally:
        conn.close()

    return redirect(url_for('accounts'))


# ==========================================
# MODULE: INCOME MANAGEMENT (MODULE 1)
# ==========================================

@app.route('/income', methods=['GET'])
@login_required
def income():
    user = get_current_user()
    if not user:
        session.clear()
        return redirect(url_for('login'))
    uid = user['id']
    conn = get_db()

    search_query = request.args.get('search', '').strip()
    source_filter = request.args.get('source', '').strip()
    account_filter = request.args.get('account', '').strip()
    page = int(request.args.get('page', 1))
    per_page = 10

    sql = """
        SELECT i.*, a.name as account_name, a.icon as account_icon, a.color as account_color, a.type as account_type
        FROM income i
        LEFT JOIN accounts a ON i.account_id = a.id
        WHERE i.user_id = %s
    """
    params = [uid]

    if search_query:
        sql += " AND (i.title ILIKE %s OR i.notes ILIKE %s OR i.source ILIKE %s)"
        wild = f"%{search_query}%"
        params.extend([wild, wild, wild])

    if source_filter and source_filter != 'All':
        sql += " AND i.source = %s"
        params.append(source_filter)

    if account_filter and account_filter != 'All':
        try:
            sql += " AND i.account_id = %s"
            params.append(int(account_filter))
        except ValueError:
            pass

    sql += " ORDER BY i.income_date DESC, i.id DESC"

    all_rows = conn.execute(sql, params).fetchall()
    total_count = len(all_rows)
    total_pages = max(1, (total_count + per_page - 1) // per_page)
    offset = (page - 1) * per_page
    paged_income = all_rows[offset:offset + per_page]

    # Metrics (Asia/Kolkata current calendar month + shared period summary)
    today_ist = get_user_today(DEFAULT_TIMEZONE)
    month_start_ist, month_end_ist = get_month_bounds(today_ist)
    total_income_all = sum(float(r['amount'] or 0.0) for r in all_rows)
    all_inc_rows = conn.execute("SELECT amount, income_date, is_recurring FROM income WHERE user_id = %s", (uid,)).fetchall()
    month_income_rows = [
        r for r in all_inc_rows
        if (ld := parse_expense_local_date(r['income_date'], DEFAULT_TIMEZONE)) is not None
        and month_start_ist <= ld <= month_end_ist
    ]
    total_income_month = sum(float(r['amount'] or 0.0) for r in month_income_rows)
    recurring_income_month = sum(float(r['amount'] or 0.0) for r in month_income_rows if bool(r['is_recurring']))

    source_stats = conn.execute("""
        SELECT source, SUM(amount) as s_amt
        FROM income
        WHERE user_id = %s
        GROUP BY source
        ORDER BY s_amt DESC
        LIMIT 1
    """, (uid,)).fetchone()
    top_source = source_stats['source'] if source_stats else 'None'
    top_source_amount = float(source_stats['s_amt'] or 0.0) if source_stats else 0.0

    accounts = conn.execute("SELECT id, name, type, current_balance, icon, color, is_default FROM accounts WHERE user_id = %s ORDER BY is_default DESC, name ASC", (uid,)).fetchall()

    # Relocated from Dashboard: Cash Flow & Savings Rate % (from shared period summary)
    month_summary = get_period_summary(conn, uid, month_start_ist, month_end_ist, tz_name=DEFAULT_TIMEZONE, today_date=today_ist)
    month_expenses = month_summary['total_spent']
    cash_flow = round(total_income_month - month_expenses, 2)
    savings_rate = round(((total_income_month - month_expenses) / total_income_month) * 100, 1) if total_income_month > 0 else 0.0

    conn.close()

    return render_template(
        'income.html',
        user=user,
        current_page='income',
        income_list=paged_income,
        accounts=accounts,
        total_income_all=total_income_all,
        total_income_month=total_income_month,
        recurring_income_month=recurring_income_month,
        top_source=top_source,
        top_source_amount=top_source_amount,
        cash_flow=cash_flow,
        savings_rate=savings_rate,
        month_expenses=month_expenses,
        page=page,
        total_pages=total_pages,
        total_count=total_count,
        search_query=search_query,
        source_filter=source_filter,
        account_filter=account_filter
    )

@app.route('/income/add', methods=['POST'])
@login_required
def add_income():
    user = get_current_user()
    uid = user['id']
    title = request.form.get('title', '').strip()
    try:
        amount = float(request.form.get('amount', 0.0))
    except (ValueError, TypeError):
        amount = 0.0

    source = request.form.get('source', 'salary').strip().lower()
    income_date = request.form.get('income_date', date.today().strftime('%Y-%m-%d')).strip()
    is_recurring = 1 if request.form.get('is_recurring') in ['1', 'on', 'true'] else 0
    notes = request.form.get('notes', '').strip()

    if not title or amount <= 0:
        flash("Title and positive income amount are required.", "danger")
        return redirect(url_for('income'))

    conn = get_db()
    acc_id_raw = request.form.get('account_id')
    account_id = None
    if acc_id_raw:
        try:
            account_id = int(acc_id_raw)
        except (ValueError, TypeError):
            account_id = None

    if not account_id:
        def_acc = conn.execute("SELECT id FROM accounts WHERE user_id = %s AND is_default = 1 LIMIT 1", (uid,)).fetchone()
        if not def_acc:
            def_acc = conn.execute("SELECT id FROM accounts WHERE user_id = %s LIMIT 1", (uid,)).fetchone()
        account_id = def_acc['id'] if def_acc else None

    if not account_id:
        flash("No account available to deposit income into. Please create an account first.", "danger")
        return redirect(url_for('income'))

    try:
        conn.execute("""
            INSERT INTO income (user_id, account_id, source, title, amount, income_date, is_recurring, notes)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
        """, (uid, account_id, source, title, amount, income_date, is_recurring, notes))
        conn.commit()
        sync_account_balance(account_id, conn)
        invalidate_dashboard_cache(uid)

        flash(f"🎉 Recorded ₹{amount:,.0f} income from {title}!", "success")
    except Exception as e:
        conn.rollback()
        flash(f"Error adding income: {str(e)}", "danger")
    finally:
        conn.close()

    return redirect(url_for('income'))

@app.route('/income/edit/<int:inc_id>', methods=['POST'])
@login_required
def edit_income(inc_id):
    user = get_current_user()
    uid = user['id']
    title = request.form.get('title', '').strip()
    try:
        amount = float(request.form.get('amount', 0.0))
    except (ValueError, TypeError):
        amount = 0.0

    source = request.form.get('source', 'salary').strip().lower()
    income_date = request.form.get('income_date', date.today().strftime('%Y-%m-%d')).strip()
    is_recurring = 1 if request.form.get('is_recurring') in ['1', 'on', 'true'] else 0
    notes = request.form.get('notes', '').strip()

    if not title or amount <= 0:
        flash("Title and positive income amount are required.", "danger")
        return redirect(url_for('income'))

    conn = get_db()
    try:
        old_inc = conn.execute("SELECT * FROM income WHERE id = %s AND user_id = %s", (inc_id, uid)).fetchone()
        if not old_inc:
            flash("Income entry not found.", "warning")
            return redirect(url_for('income'))

        old_acc_id = old_inc['account_id']
        acc_id_raw = request.form.get('account_id')
        try:
            new_acc_id = int(acc_id_raw) if acc_id_raw else old_acc_id
        except (ValueError, TypeError):
            new_acc_id = old_acc_id

        conn.execute("""
            UPDATE income
            SET account_id = %s, source = %s, title = %s, amount = %s, income_date = %s, is_recurring = %s, notes = %s
            WHERE id = %s AND user_id = %s
        """, (new_acc_id, source, title, amount, income_date, is_recurring, notes, inc_id, uid))
        conn.commit()

        sync_account_balance(new_acc_id, conn)
        if old_acc_id != new_acc_id:
            sync_account_balance(old_acc_id, conn)

        invalidate_dashboard_cache(uid)
        flash("Income updated successfully!", "success")
    except Exception as e:
        conn.rollback()
        flash(f"Error updating income: {str(e)}", "danger")
    finally:
        conn.close()

    return redirect(url_for('income'))

@app.route('/income/delete/<int:inc_id>', methods=['POST'])
@login_required
def delete_income(inc_id):
    user = get_current_user()
    uid = user['id']
    conn = get_db()
    try:
        old_inc = conn.execute("SELECT account_id FROM income WHERE id = %s AND user_id = %s", (inc_id, uid)).fetchone()
        if not old_inc:
            flash("Income entry not found.", "warning")
            return redirect(url_for('income'))

        acc_id = old_inc['account_id']
        conn.execute("DELETE FROM income WHERE id = %s AND user_id = %s", (inc_id, uid))
        conn.commit()

        if acc_id:
            sync_account_balance(acc_id, conn)

        invalidate_dashboard_cache(uid)
        flash("Income entry removed.", "info")
    except Exception as e:
        conn.rollback()
        flash(f"Error removing income: {str(e)}", "danger")
    finally:
        conn.close()

    return redirect(url_for('income'))


# ==========================================
# SMART CSV BANK STATEMENT IMPORT ENGINE
# ==========================================

_DEFAULT_CATEGORIZER = SmartCategorizer()

def auto_detect_category(text: str) -> tuple[str, str]:
    res = _DEFAULT_CATEGORIZER.predict(text)
    return res["category"], res["payment_method"]

@app.route('/api/categorize/suggest', methods=['POST'])
@login_required
def api_categorize_suggest():
    user = get_current_user()
    if not user:
        return jsonify({"error": "Authentication required"}), 401
    data = request.get_json(silent=True) or {}
    desc = str(data.get('description') or '').strip()
    if not desc:
        return jsonify({
            "category": "Others",
            "confidence": 0.35,
            "confidence_pct": 35,
            "payment_method": "UPI",
            "source": "default"
        })
    conn = get_db()
    try:
        cat_engine = get_categorizer_for_user(conn, user['id'])
        result = cat_engine.predict(desc)
        return jsonify(result)
    finally:
        conn.close()

DATE_PATTERNS = [
    (r'\b(\d{4}[-/]\d{1,2}[-/]\d{1,2})\b', ['%Y-%m-%d', '%Y/%m/%d']),
    (r'\b(\d{1,2}[-/]\d{1,2}[-/]\d{4})\b', ['%d/%m/%Y', '%d-%m-%Y', '%m/%d/%Y', '%m-%d-%Y']),
    (r'\b(\d{1,2}[-/]\d{1,2}[-/]\d{2})\b', ['%d/%m/%y', '%d-%m-%y', '%m/%d/%y']),
    (r'\b(\d{1,2}\s+(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\s+\d{2,4})\b', ['%d %b %Y', '%d %b %y', '%d %B %Y', '%d %B %y']),
    (r'\b(\d{1,2}-(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*-\d{2,4})\b', ['%d-%b-%Y', '%d-%b-%y', '%d-%B-%Y', '%d-%B-%y']),
    (r'\b((?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\s+\d{1,2},?\s+\d{2,4})\b', ['%b %d, %Y', '%b %d %Y', '%B %d, %Y', '%B %d %Y'])
]

def parse_flexible_date(raw_val) -> str:
    if not raw_val:
        return datetime.now().strftime('%Y-%m-%d 12:00:00')
    if isinstance(raw_val, datetime):
        return raw_val.strftime('%Y-%m-%d %H:%M:%S' if raw_val.hour or raw_val.minute else '%Y-%m-%d 12:00:00')
    if isinstance(raw_val, date):
        return raw_val.strftime('%Y-%m-%d 12:00:00')

    val_str = str(raw_val).strip()
    for fmt in ('%Y-%m-%d %H:%M:%S', '%Y-%m-%d', '%d/%m/%Y', '%d-%m-%Y', '%m/%d/%Y', '%d/%m/%y', '%d-%m-%y', '%d %b %Y', '%d-%b-%Y', '%b %d, %Y', '%d %B %Y', '%d-%B-%Y'):
        try:
            d = datetime.strptime(val_str, fmt)
            return d.strftime('%Y-%m-%d 12:00:00')
        except ValueError:
            pass

    for pattern, fmts in DATE_PATTERNS:
        m = re.search(pattern, val_str, re.IGNORECASE)
        if m:
            s = m.group(1)
            for fmt in fmts:
                try:
                    d = datetime.strptime(s, fmt)
                    return d.strftime('%Y-%m-%d 12:00:00')
                except ValueError:
                    pass

    return datetime.now().strftime('%Y-%m-%d 12:00:00')

def parse_pdf_statement(file_stream) -> list[dict]:
    import pypdf
    reader = pypdf.PdfReader(file_stream)
    transactions = []

    for page in reader.pages:
        text = page.extract_text() or ""
        lines = text.split("\n")

        for line in lines:
            line = line.strip()
            if not line or len(line) < 8:
                continue

            if any(h in line.lower() for h in ['statement period', 'account number', 'opening balance', 'closing balance', 'page ', 'date description', 'transaction details']):
                continue

            found_date_str = None
            date_span = None
            for pattern, fmts in DATE_PATTERNS:
                m = re.search(pattern, line, re.IGNORECASE)
                if m:
                    s = m.group(1)
                    for fmt in fmts:
                        try:
                            d = datetime.strptime(s, fmt)
                            found_date_str = d.strftime('%Y-%m-%d 12:00:00')
                            date_span = m.span(1)
                            break
                        except ValueError:
                            pass
                    if found_date_str:
                        break

            if not found_date_str or not date_span:
                continue

            remaining = line[:date_span[0]] + ' ' + line[date_span[1]:]

            is_credit_only = bool(re.search(r'\b(salary|deposit|interest credited|refund credited)\b', line, re.IGNORECASE) and not re.search(r'\b(debit|dr|withdrawal|pos|upi)\b', line, re.IGNORECASE))
            if is_credit_only and "salary" in line.lower():
                continue

            amt_matches = list(re.finditer(r'(?<![A-Za-z0-9/])(?:₹|\$|Rs\.?\s*)?([0-9]{1,3}(?:,[0-9]{3})*(?:\.[0-9]{1,2})|[0-9]+(?:\.[0-9]{1,2}))(?:\s*(Dr|Debit|Cr|Credit))?', remaining, re.IGNORECASE))
            if not amt_matches:
                amt_matches = list(re.finditer(r'(?<![A-Za-z0-9/])(?:₹|\$|Rs\.?\s*)?([0-9]{1,3}(?:,[0-9]{3})+|[0-9]{2,6})(?:\s*(Dr|Debit|Cr|Credit))?', remaining, re.IGNORECASE))

            if not amt_matches:
                continue

            chosen_amt = None
            for m in amt_matches:
                val_str = m.group(1).replace(',', '')
                try:
                    v = float(val_str)
                    if v > 0:
                        chosen_amt = v
                        remaining = remaining[:m.start()] + ' ' + remaining[m.end():]
                        break
                except ValueError:
                    continue

            if not chosen_amt:
                continue

            remaining = re.sub(r'\s+[0-9,]+(?:\.[0-9]{1,2})?\s*$', '', remaining)
            desc = re.sub(r'\b(DR|CR|Debit|Credit)\b', '', remaining, flags=re.IGNORECASE)
            desc = re.sub(r'[\t\r\n]+', ' ', desc)
            desc = re.sub(r'\s{2,}', ' ', desc).strip()
            desc = re.sub(r'^[^a-zA-Z0-9]+', '', desc)
            desc = re.sub(r'[^a-zA-Z0-9]+$', '', desc)

            if not desc or len(desc) < 2:
                desc = "Bank Transaction"

            cat, pm = auto_detect_category(desc)

            transactions.append({
                "title": desc[:100],
                "amount": round(abs(chosen_amt), 2),
                "category": cat,
                "payment_method": pm,
                "expense_date": found_date_str,
                "notes": "Imported via PDF Bank Statement"
            })

    return transactions

def parse_excel_statement(file_stream) -> list[dict]:
    import openpyxl
    wb = openpyxl.load_workbook(file_stream, data_only=True)
    sheet = wb.active
    rows = list(sheet.iter_rows(values_only=True))
    if not rows:
        return []

    header_idx = -1
    date_idx, desc_idx, amount_idx, cat_idx, pm_idx = -1, -1, -1, -1, -1

    for r_idx, r in enumerate(rows[:10]):
        row_str = [str(c or '').strip().lower() for c in r]
        for c_idx, col in enumerate(row_str):
            if any(k in col for k in ['date', 'txn date', 'transaction date', 'value date']):
                if date_idx == -1: date_idx = c_idx
            elif any(k in col for k in ['desc', 'narration', 'particulars', 'title', 'merchant', 'payee', 'details']):
                if desc_idx == -1: desc_idx = c_idx
            elif any(k in col for k in ['amount', 'debit', 'spent', 'withdrawal', 'cost']):
                if amount_idx == -1: amount_idx = c_idx
            elif 'category' in col:
                cat_idx = c_idx
            elif any(k in col for k in ['payment', 'method', 'mode']):
                pm_idx = c_idx
        if date_idx != -1 and (desc_idx != -1 or amount_idx != -1):
            header_idx = r_idx
            break

    if header_idx == -1:
        header_idx = 0
        date_idx = 0
        desc_idx = 1 if len(rows[0]) > 1 else 0
        amount_idx = 2 if len(rows[0]) > 2 else -1

    if amount_idx == -1:
        return []

    transactions = []
    for r in rows[header_idx + 1:]:
        if len(r) <= max(date_idx, desc_idx, amount_idx):
            continue

        raw_desc = str(r[desc_idx] or '').strip()
        raw_amt = r[amount_idx]
        if not raw_desc or raw_amt is None:
            continue

        try:
            if isinstance(raw_amt, (int, float)):
                amt = abs(float(raw_amt))
            else:
                amt_str = str(raw_amt).replace('₹', '').replace('$', '').replace(',', '').strip()
                amt = abs(float(amt_str))
            if amt <= 0:
                continue
        except (ValueError, TypeError):
            continue

        raw_date = r[date_idx]
        parsed_date = parse_flexible_date(raw_date)

        auto_cat, auto_pm = auto_detect_category(raw_desc)
        cat = str(r[cat_idx]).strip() if (cat_idx != -1 and cat_idx < len(r) and r[cat_idx]) else auto_cat
        pm = str(r[pm_idx]).strip() if (pm_idx != -1 and pm_idx < len(r) and r[pm_idx]) else auto_pm

        transactions.append({
            "title": raw_desc[:100],
            "amount": round(amt, 2),
            "category": cat or auto_cat,
            "payment_method": pm or auto_pm,
            "expense_date": parsed_date,
            "notes": "Imported via Excel Bank Statement"
        })

    return transactions

def parse_csv_statement(file_stream) -> list[dict]:
    content_bytes = file_stream.read()
    try:
        content = content_bytes.decode('utf-8-sig')
    except UnicodeDecodeError:
        content = content_bytes.decode('latin-1', errors='replace')

    first_line = content.split('\n')[0] if content else ''
    delimiter = ';' if ';' in first_line and first_line.count(';') > first_line.count(',') else (
        '\t' if '\t' in first_line and first_line.count('\t') > first_line.count(',') else ','
    )

    stream = io.StringIO(content)
    reader = csv.reader(stream, delimiter=delimiter)
    rows = list(reader)
    if not rows:
        return []

    header = [col.strip().lower() for col in rows[0]]
    date_idx, desc_idx, amount_idx, cat_idx, pm_idx = -1, -1, -1, -1, -1

    for idx, col in enumerate(header):
        if any(k in col for k in ['date', 'txn date', 'transaction date', 'value date']):
            if date_idx == -1: date_idx = idx
        elif any(k in col for k in ['desc', 'narration', 'particulars', 'title', 'merchant', 'payee', 'details']):
            if desc_idx == -1: desc_idx = idx
        elif any(k in col for k in ['amount', 'debit', 'spent', 'withdrawal', 'cost']):
            if amount_idx == -1: amount_idx = idx
        elif 'category' in col:
            cat_idx = idx
        elif any(k in col for k in ['payment', 'method', 'mode', 'channel']):
            pm_idx = idx

    if date_idx == -1: date_idx = 0
    if desc_idx == -1: desc_idx = 1 if len(header) > 1 else 0
    if amount_idx == -1: amount_idx = 2 if len(header) > 2 else -1

    if amount_idx == -1:
        return []

    transactions = []
    for r in rows[1:]:
        if len(r) <= max(date_idx, desc_idx, amount_idx):
            continue

        raw_title = r[desc_idx].strip() if desc_idx < len(r) else 'Imported Expense'
        raw_amt_str = r[amount_idx].replace('₹', '').replace('$', '').replace(',', '').strip()
        if not raw_title or not raw_amt_str:
            continue

        try:
            amt = abs(float(raw_amt_str))
            if amt <= 0:
                continue
        except ValueError:
            continue

        raw_date = r[date_idx].strip()
        formatted_date = parse_flexible_date(raw_date)

        auto_cat, auto_pm = auto_detect_category(raw_title)
        cat = r[cat_idx].strip() if (cat_idx != -1 and cat_idx < len(r) and r[cat_idx].strip()) else auto_cat
        pm = r[pm_idx].strip() if (pm_idx != -1 and pm_idx < len(r) and r[pm_idx].strip()) else auto_pm

        transactions.append({
            "title": raw_title[:100],
            "amount": round(amt, 2),
            "category": cat or auto_cat,
            "payment_method": pm or auto_pm,
            "expense_date": formatted_date,
            "notes": "Imported via CSV Bank Statement"
        })

    return transactions

@app.route('/import/statement', methods=['POST'])
@app.route('/import/csv', methods=['POST'])
@login_required
def import_statement():
    user = get_current_user()
    file = request.files.get('statement_file') or request.files.get('file') or request.files.get('csv_file')
    if not file or file.filename == '':
        flash("No statement file selected for import.", "danger")
        return redirect(url_for('expenses'))

    fname = file.filename.lower()
    transactions = []

    try:
        if fname.endswith('.pdf'):
            transactions = parse_pdf_statement(file.stream)
        elif fname.endswith(('.xlsx', '.xls')):
            transactions = parse_excel_statement(file.stream)
        else:
            transactions = parse_csv_statement(file.stream)

        if not transactions:
            flash(f"Could not extract any valid expense transactions from '{file.filename}'. Please verify the statement format.", "warning")
            return redirect(url_for('expenses'))

        conn = get_db()
        cat_engine = get_categorizer_for_user(conn, user['id'])
        categories = conn.execute("SELECT name FROM categories WHERE user_id = %s ORDER BY id ASC", (user['id'],)).fetchall()
        payment_methods = conn.execute("SELECT name FROM payment_methods WHERE user_id = %s ORDER BY id ASC", (user['id'],)).fetchall()
        accounts = conn.execute("SELECT id, name, is_default FROM accounts WHERE user_id = %s ORDER BY is_default DESC, name ASC", (user['id'],)).fetchall()
        conn.close()

        preview_rows = []
        for idx, t in enumerate(transactions):
            pred = cat_engine.predict(t['title'])
            chosen_cat = t.get('category') or pred['category']
            # If CSV had no explicit category or auto_detect was used, attach model prediction & confidence
            preview_rows.append({
                "index": idx,
                "title": t['title'],
                "amount": t['amount'],
                "category": chosen_cat,
                "predicted_category": pred['category'],
                "confidence_pct": pred['confidence_pct'],
                "source": pred['source'],
                "payment_method": t.get('payment_method') or pred['payment_method'],
                "expense_date": t['expense_date'],
                "notes": t.get('notes', 'Imported Statement')
            })

        return render_template(
            'import_preview.html',
            user=user,
            current_page='expenses',
            filename=file.filename,
            rows=preview_rows,
            categories=[c['name'] for c in categories],
            payment_methods=[p['name'] for p in payment_methods],
            accounts=accounts
        )

    except Exception as e:
        flash(f"Error parsing '{file.filename}': {str(e)}", "danger")
        return redirect(url_for('expenses'))


@app.route('/import/confirm', methods=['POST'])
@login_required
def confirm_import_statement():
    user = get_current_user()
    if not user:
        session.clear()
        return redirect(url_for('login'))
    uid = user['id']

    raw_rows = request.form.get('rows_json', '[]')
    try:
        rows = json.loads(raw_rows)
        if not isinstance(rows, list):
            rows = []
    except Exception:
        rows = []

    if not rows:
        flash("No transactions selected for import.", "warning")
        return redirect(url_for('expenses'))

    conn = get_db()
    try:
        def_acc = conn.execute("SELECT id FROM accounts WHERE user_id = %s AND is_default = 1 LIMIT 1", (uid,)).fetchone()
        if not def_acc:
            def_acc = conn.execute("SELECT id FROM accounts WHERE user_id = %s LIMIT 1", (uid,)).fetchone()
        fallback_acc_id = def_acc['id'] if def_acc else None

        touched_accounts = set()
        imported_count = 0
        corrections_count = 0
        dates = []

        for r in rows:
            if not r.get('include', True):
                continue
            title = str(r.get('title') or '').strip()[:120]
            if not title:
                continue
            try:
                amt = round(float(r.get('amount', 0)), 2)
            except (ValueError, TypeError):
                continue
            if amt <= 0:
                continue

            category = str(r.get('category') or 'Others').strip()
            predicted_category = str(r.get('predicted_category') or '').strip()
            payment_method = str(r.get('payment_method') or 'UPI').strip()
            expense_date = str(r.get('expense_date') or datetime.now().strftime('%Y-%m-%d 12:00:00')).strip()
            notes = str(r.get('notes') or 'Imported Statement').strip()[:200]

            acc_id = fallback_acc_id
            if r.get('account_id'):
                try:
                    req_acc = conn.execute("SELECT id FROM accounts WHERE id = %s AND user_id = %s", (int(r['account_id']), uid)).fetchone()
                    if req_acc:
                        acc_id = req_acc['id']
                except (ValueError, TypeError):
                    pass

            conn.execute("""
                INSERT INTO expenses (user_id, title, amount, category, payment_method, expense_date, notes, account_id)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
            """, (uid, title, amt, category, payment_method, expense_date, notes, acc_id))
            imported_count += 1
            dates.append(expense_date[:10])
            if acc_id:
                touched_accounts.add(acc_id)

            if predicted_category and predicted_category != category:
                record_category_correction(conn, uid, title, predicted_category, category)
                corrections_count += 1

        conn.commit()
        for aid in touched_accounts:
            sync_account_balance(aid, conn)
        invalidate_dashboard_cache(uid)

        if imported_count > 0:
            min_date, max_date = min(dates), max(dates)
            date_range_str = f" (dates: {min_date} to {max_date})" if min_date != max_date else f" (date: {min_date})"
            learn_note = f" Learned from {corrections_count} category correction(s)." if corrections_count else ""
            flash(f"⚡ Successfully imported {imported_count} transactions{date_range_str}!{learn_note}", "success")
        else:
            flash("No valid transactions were selected to import.", "warning")
    except Exception as e:
        conn.rollback()
        flash(f"Error saving imported transactions: {str(e)}", "danger")
    finally:
        conn.close()

    return redirect(url_for('expenses'))

def import_csv():
    return import_statement()

@app.route('/import/template')
@login_required
def import_template():
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["Date", "Description", "Amount", "Category", "Payment Method"])
    writer.writerow(["2026-11-01", "Starbucks Coffee & Croissant", "380.00", "Food & Dining", "UPI"])
    writer.writerow(["2026-11-02", "Uber Ride to Tech Park", "240.00", "Transport", "UPI"])
    writer.writerow(["2026-11-02", "Amazon Pantry Essentials", "1450.00", "Shopping", "Credit Card"])
    writer.writerow(["2026-11-03", "Airtel Broadband Fiber", "999.00", "Bills & Utilities", "UPI"])
    writer.writerow(["2026-11-03", "Cult.fit Monthly Gym Pass", "1800.00", "Health", "Debit Card"])
    output.seek(0)

    return Response(
        output.getvalue(),
        mimetype="text/csv",
        headers={"Content-Disposition": "attachment;filename=spendwise_sample_statement.csv"}
    )

# ==========================================
# MODULE 2 (EXPANSION): AI FINANCIAL ASSISTANT
# ==========================================

@app.route('/assistant')
@login_required
def assistant():
    user = get_current_user()
    if not user:
        session.clear()
        return redirect(url_for('login'))
    uid = user['id']
    conn = get_db()

    categories = conn.execute("SELECT name FROM categories WHERE user_id = %s ORDER BY id ASC", (uid,)).fetchall()
    payment_methods = conn.execute("SELECT name FROM payment_methods WHERE user_id = %s ORDER BY id ASC", (uid,)).fetchall()
    accounts = conn.execute("SELECT id, name, current_balance, is_default FROM accounts WHERE user_id = %s ORDER BY is_default DESC, name ASC", (uid,)).fetchall()
    history = conn.execute("""
        SELECT id, role, content, pending_action, action_status, created_at
        FROM ai_chat_messages
        WHERE user_id = %s
        ORDER BY id ASC
        LIMIT 60
    """, (uid,)).fetchall()
    conn.close()

    parsed_history = []
    for h in history:
        pending_obj = None
        if h['pending_action']:
            if isinstance(h['pending_action'], (dict, list)):
                pending_obj = h['pending_action']
            else:
                try:
                    pending_obj = json.loads(h['pending_action'])
                except Exception:
                    pending_obj = None
        parsed_history.append({
            'id': h['id'],
            'role': h['role'],
            'content': h['content'],
            'pending_action': pending_obj,
            'action_status': h['action_status'],
            'created_at': h['created_at']
        })

    ai_configured = True

    return render_template(
        'assistant.html',
        user=user,
        current_page='assistant',
        categories=categories,
        payment_methods=payment_methods,
        accounts=accounts,
        chat_history=parsed_history,
        ai_configured=ai_configured
    )


@app.route('/api/assistant/history', methods=['GET'])
@login_required
def api_assistant_history():
    user = get_current_user()
    if not user:
        return jsonify({"error": "Authentication required"}), 401
    uid = user['id']
    conn = get_db()
    rows = conn.execute("""
        SELECT id, role, content, pending_action, action_status, created_at
        FROM ai_chat_messages
        WHERE user_id = %s
        ORDER BY id ASC
        LIMIT 60
    """, (uid,)).fetchall()
    conn.close()

    messages = []
    for r in rows:
        pending_obj = None
        if r['pending_action']:
            if isinstance(r['pending_action'], (dict, list)):
                pending_obj = r['pending_action']
            else:
                try:
                    pending_obj = json.loads(r['pending_action'])
                except Exception:
                    pending_obj = None
        messages.append({
            "id": r['id'],
            "role": r['role'],
            "content": r['content'],
            "pending_action": pending_obj,
            "action_status": r['action_status'],
            "created_at": str(r['created_at'] or '')
        })
    return jsonify({"messages": messages})


@app.route('/api/assistant/chat', methods=['POST'])
@login_required
def api_assistant_chat():
    user = get_current_user()
    if not user:
        return jsonify({"error": "Authentication required"}), 401
    uid = user['id']

    data = request.get_json(silent=True) or {}
    message = str(data.get('message') or '').strip()
    if not message:
        return jsonify({"error": "Please enter a message."}), 400
    if len(message) > 1000:
        return jsonify({"error": "Message is too long (max 1000 characters)."}), 400

    conn = get_db()
    try:
        allowed, rate_err = check_and_record_rate_limit(conn, uid)
        if not allowed:
            return jsonify({"error": rate_err, "rate_limited": True}), 429

        history_rows = conn.execute("""
            SELECT role, content
            FROM ai_chat_messages
            WHERE user_id = %s
            ORDER BY id DESC
            LIMIT 10
        """, (uid,)).fetchall()
        history_ordered = list(reversed([dict(r) for r in history_rows]))

        cur_user = conn.execute(
            "INSERT INTO ai_chat_messages (user_id, role, content) VALUES (%s, 'user', %s) RETURNING id",
            (uid, message)
        )
        user_msg_id = cur_user.fetchone()['id']
        conn.commit()

        result = run_assistant_turn(conn, uid, message, history_ordered)
        reply_text = result.get("reply") or "Done."
        pending_draft = result.get("pending_draft")
        pending_json = json.dumps(pending_draft) if pending_draft else None
        action_status = 'pending' if pending_draft else None

        cur_asst = conn.execute(
            """
            INSERT INTO ai_chat_messages (user_id, role, content, pending_action, action_status)
            VALUES (%s, 'assistant', %s, %s, %s)
            RETURNING id
            """,
            (uid, reply_text, pending_json, action_status)
        )
        asst_msg_id = cur_asst.fetchone()['id']
        conn.commit()

        return jsonify({
            "user_message": {
                "id": user_msg_id,
                "role": "user",
                "content": message
            },
            "assistant_message": {
                "id": asst_msg_id,
                "role": "assistant",
                "content": reply_text,
                "pending_action": pending_draft,
                "action_status": action_status
            },
            "fallback": bool(result.get("fallback", False))
        })
    except Exception as e:
        conn.rollback()
        return jsonify({"error": "Unable to process assistant request right now."}), 500
    finally:
        conn.close()


@app.route('/api/assistant/confirm-expense', methods=['POST'])
@login_required
def api_assistant_confirm_expense():
    user = get_current_user()
    if not user:
        return jsonify({"error": "Authentication required"}), 401
    uid = user['id']

    data = request.get_json(silent=True) or {}
    msg_id = data.get('message_id')
    if not msg_id:
        return jsonify({"error": "Missing message_id."}), 400

    conn = get_db()
    try:
        msg_row = conn.execute(
            "SELECT * FROM ai_chat_messages WHERE id = %s AND user_id = %s",
            (int(msg_id), uid)
        ).fetchone()
        if not msg_row:
            return jsonify({"error": "Draft message not found."}), 404
        if msg_row['action_status'] != 'pending':
            return jsonify({"error": f"This draft was already {msg_row['action_status']}."}), 400

        draft = {}
        if msg_row['pending_action']:
            if isinstance(msg_row['pending_action'], dict):
                draft = msg_row['pending_action']
            else:
                try:
                    draft = json.loads(msg_row['pending_action'])
                except Exception:
                    draft = {}

        title = str(data.get('title') if data.get('title') is not None else draft.get('title', '')).strip()[:120]
        if not title:
            return jsonify({"error": "Expense title is required."}), 400

        try:
            amount = round(float(data.get('amount') if data.get('amount') is not None else draft.get('amount', 0)), 2)
        except (ValueError, TypeError):
            return jsonify({"error": "Invalid amount."}), 400
        if amount <= 0:
            return jsonify({"error": "Amount must be greater than 0."}), 400

        category = str(data.get('category') or draft.get('category') or 'Others').strip()
        payment_method = str(data.get('payment_method') or draft.get('payment_method') or 'UPI').strip()
        notes = str(data.get('notes') if data.get('notes') is not None else draft.get('notes', '')).strip()[:200]

        today_ist_str = get_user_today(DEFAULT_TIMEZONE).strftime('%Y-%m-%d')
        raw_date = str(data.get('expense_date') or draft.get('expense_date') or today_ist_str).strip()[:10]
        try:
            datetime.strptime(raw_date, '%Y-%m-%d')
        except ValueError:
            raw_date = today_ist_str
        expense_date = f"{raw_date} {get_user_now(DEFAULT_TIMEZONE).strftime('%H:%M')}"

        req_acc_id = data.get('account_id') or draft.get('account_id')
        acc_row = None
        if req_acc_id:
            try:
                acc_row = conn.execute(
                    "SELECT id, name FROM accounts WHERE id = %s AND user_id = %s",
                    (int(req_acc_id), uid)
                ).fetchone()
            except (ValueError, TypeError):
                acc_row = None
        if not acc_row:
            acc_row = conn.execute(
                "SELECT id, name FROM accounts WHERE user_id = %s ORDER BY is_default DESC, id ASC LIMIT 1",
                (uid,)
            ).fetchone()

        account_id = acc_row['id'] if acc_row else None
        account_name = acc_row['name'] if acc_row else 'Primary Bank Account'

        cur = conn.execute(
            """
            INSERT INTO expenses (user_id, title, amount, category, payment_method, expense_date, notes, account_id)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
            RETURNING id
            """,
            (uid, title, amount, category, payment_method, expense_date, notes, account_id)
        )
        expense_id = cur.fetchone()['id']

        updated_draft = {
            "title": title,
            "amount": amount,
            "category": category,
            "payment_method": payment_method,
            "expense_date": raw_date,
            "account_id": account_id,
            "account_name": account_name,
            "notes": notes
        }
        conn.execute(
            "UPDATE ai_chat_messages SET action_status = 'confirmed', pending_action = %s WHERE id = %s AND user_id = %s",
            (json.dumps(updated_draft), int(msg_id), uid)
        )
        conn.commit()

        if account_id:
            sync_account_balance(account_id, conn)
        invalidate_dashboard_cache(uid)

        return jsonify({
            "success": True,
            "expense_id": expense_id,
            "expense": updated_draft
        })
    except Exception as e:
        conn.rollback()
        return jsonify({"error": "Failed to save confirmed expense."}), 500
    finally:
        conn.close()


@app.route('/api/assistant/cancel-expense', methods=['POST'])
@login_required
def api_assistant_cancel_expense():
    user = get_current_user()
    if not user:
        return jsonify({"error": "Authentication required"}), 401
    uid = user['id']

    data = request.get_json(silent=True) or {}
    msg_id = data.get('message_id')
    if not msg_id:
        return jsonify({"error": "Missing message_id."}), 400

    conn = get_db()
    try:
        conn.execute(
            "UPDATE ai_chat_messages SET action_status = 'cancelled' WHERE id = %s AND user_id = %s AND action_status = 'pending'",
            (int(msg_id), uid)
        )
        conn.commit()
        return jsonify({"success": True})
    finally:
        conn.close()


@app.route('/api/assistant/clear', methods=['POST'])
@login_required
def api_assistant_clear():
    user = get_current_user()
    if not user:
        return jsonify({"error": "Authentication required"}), 401
    uid = user['id']
    conn = get_db()
    try:
        conn.execute("DELETE FROM ai_chat_messages WHERE user_id = %s", (uid,))
        conn.commit()
        return jsonify({"success": True})
    finally:
        conn.close()


# ==========================================
# MODULE 6: SPLIT EXPENSES (SPLITWISE-STYLE)
# ==========================================

def _get_authorized_split_group(conn, group_id, uid, user_email=None):
    """Return the split_groups row only if uid owns it or is a member of it by email."""
    email = (user_email or "").strip().lower()
    return conn.execute(
        """
        SELECT g.*
        FROM split_groups g
        WHERE g.id = %s
          AND (
              g.user_id = %s
              OR (%s <> '' AND EXISTS (
                  SELECT 1 FROM split_members m
                  WHERE m.group_id = g.id
                    AND LOWER(COALESCE(m.email, '')) = %s
              ))
          )
        """,
        (group_id, uid, email, email)
    ).fetchone()


def _fmt_split_date(val):
    if hasattr(val, 'strftime'):
        return val.strftime('%Y-%m-%d')
    return str(val or '')[:10]


@app.route('/splits')
@login_required
def splits():
    user = get_current_user()
    if not user:
        session.clear()
        return redirect(url_for('login'))
    uid = user['id']
    user_email = (user['email'] or '').strip().lower()
    conn = get_db()

    groups = conn.execute("""
        SELECT g.*,
               (SELECT COUNT(*) FROM split_members m WHERE m.group_id = g.id) AS member_count,
               (SELECT COALESCE(SUM(e.amount), 0.0) FROM split_expenses e WHERE e.group_id = g.id) AS total_spend
        FROM split_groups g
        WHERE g.user_id = %s
           OR (%s <> '' AND EXISTS (
               SELECT 1 FROM split_members m
               WHERE m.group_id = g.id
                 AND LOWER(COALESCE(m.email, '')) = %s
           ))
        ORDER BY g.id DESC
    """, (uid, user_email, user_email)).fetchall()

    selected_group = None
    req_gid = request.args.get('group_id', '').strip()
    if groups:
        if req_gid:
            for g in groups:
                if str(g['id']) == req_gid:
                    selected_group = g
                    break
        if not selected_group:
            selected_group = groups[0]

    members = []
    member_balances = []
    settlement_plan = []
    activity_feed = []

    if selected_group:
        gid = selected_group['id']
        members = conn.execute(
            "SELECT * FROM split_members WHERE group_id = %s ORDER BY is_self DESC, id ASC",
            (gid,)
        ).fetchall()
        member_ids = [m['id'] for m in members]
        member_info = {
            m['id']: {"name": m['name'], "email": m['email'] or "", "upi_id": m['upi_id'] or "", "is_self": bool(m['is_self'])}
            for m in members
        }

        exp_rows = conn.execute(
            "SELECT * FROM split_expenses WHERE group_id = %s ORDER BY expense_date DESC, id DESC",
            (gid,)
        ).fetchall()
        share_rows = conn.execute(
            """
            SELECT s.* FROM split_shares s
            JOIN split_expenses e ON s.split_expense_id = e.id
            WHERE e.group_id = %s
            """,
            (gid,)
        ).fetchall()

        shares_by_exp = {}
        for sh in share_rows:
            shares_by_exp.setdefault(sh['split_expense_id'], []).append(dict(sh))

        expenses_with_shares = []
        for er in exp_rows:
            ed = dict(er)
            ed['shares'] = shares_by_exp.get(er['id'], [])
            expenses_with_shares.append(ed)

            payer_name = member_info.get(er['paid_by_member_id'], {}).get('name', 'Member')
            activity_feed.append({
                "kind": "expense",
                "title": er['title'],
                "amount": float(er['amount'] or 0.0),
                "date": _fmt_split_date(er['expense_date']),
                "subtitle": f"Paid by {payer_name} • {er['split_type'].title()} split ({len(ed['shares'])} members)",
                "sort_ts": str(er['expense_date'])
            })

        sett_rows = conn.execute(
            "SELECT * FROM split_settlements WHERE group_id = %s ORDER BY settled_date DESC, id DESC",
            (gid,)
        ).fetchall()
        settlements = [dict(s) for s in sett_rows]
        for sr in settlements:
            f_name = member_info.get(sr['from_member_id'], {}).get('name', 'Member')
            t_name = member_info.get(sr['to_member_id'], {}).get('name', 'Member')
            activity_feed.append({
                "kind": "settlement",
                "title": f"{f_name} paid {t_name}",
                "amount": float(sr['amount'] or 0.0),
                "date": _fmt_split_date(sr['settled_date']),
                "subtitle": "Debt settlement recorded",
                "sort_ts": str(sr['settled_date'])
            })

        activity_feed.sort(key=lambda x: x['sort_ts'], reverse=True)

        balances_map = compute_member_balances(member_ids, expenses_with_shares, settlements)
        for m in members:
            bal = balances_map.get(m['id'], 0.0)
            member_balances.append({
                "id": m['id'],
                "name": m['name'],
                "email": m['email'] or "",
                "upi_id": m['upi_id'] or "",
                "is_self": bool(m['is_self']),
                "balance": bal,
            })

        settlement_plan = simplify_debts_min_transactions(
            balances_map,
            member_info=member_info,
            group_name=selected_group['name']
        )

    conn.close()
    return render_template(
        'splits.html',
        user=user,
        current_page='splits',
        groups=groups,
        selected_group=selected_group,
        members=members,
        member_balances=member_balances,
        settlement_plan=settlement_plan,
        activity_feed=activity_feed
    )


@app.route('/splits/groups/add', methods=['POST'])
@login_required
def add_split_group():
    user = get_current_user()
    if not user:
        session.clear()
        return redirect(url_for('login'))
    uid = user['id']
    name = request.form.get('name', '').strip()[:80]
    g_type = request.form.get('type', 'trip').strip()
    initial_members_raw = request.form.get('initial_members', '').strip()

    if not name:
        flash("Group name is required.", "danger")
        return redirect(url_for('splits'))

    conn = get_db()
    try:
        with transaction(conn):
            cur = conn.execute(
                "INSERT INTO split_groups (user_id, name, type) VALUES (%s, %s, %s) RETURNING id",
                (uid, name, g_type)
            )
            gid = cur.fetchone()['id']

            # Automatically add logged-in user as primary member
            self_name = (user['name'] or 'You').strip()
            conn.execute(
                "INSERT INTO split_members (user_id, group_id, name, email, is_self) VALUES (%s, %s, %s, %s, %s)",
                (uid, gid, self_name, user['email'] or '', True)
            )

            # Parse comma-separated names or emails
            if initial_members_raw:
                for item in initial_members_raw.split(','):
                    token = item.strip()
                    if not token:
                        continue
                    if '@' in token:
                        m_name = token.split('@')[0].replace('.', ' ').title()
                        conn.execute(
                            "INSERT INTO split_members (user_id, group_id, name, email, is_self) VALUES (%s, %s, %s, %s, %s)",
                            (uid, gid, m_name, token, False)
                        )
                    else:
                        conn.execute(
                            "INSERT INTO split_members (user_id, group_id, name, email, is_self) VALUES (%s, %s, %s, '', %s)",
                            (uid, gid, token[:60], False)
                        )

        flash(f"Group '{name}' created!", "success")
        return redirect(url_for('splits', group_id=gid))
    except Exception as e:
        flash(f"Error creating group: {str(e)}", "danger")
        return redirect(url_for('splits'))
    finally:
        conn.close()


@app.route('/splits/groups/<int:group_id>/members/add', methods=['POST'])
@login_required
def add_split_member(group_id):
    user = get_current_user()
    if not user:
        session.clear()
        return redirect(url_for('login'))
    uid = user['id']
    name = request.form.get('name', '').strip()[:60]
    email = request.form.get('email', '').strip()[:120]
    upi_id = request.form.get('upi_id', '').strip()[:80]

    if not name and email:
        name = email.split('@')[0].title()
    if not name:
        flash("Member name or email is required.", "danger")
        return redirect(url_for('splits', group_id=group_id))

    conn = get_db()
    try:
        with transaction(conn):
            grp = _get_authorized_split_group(conn, group_id, uid, user['email'])
            if not grp:
                flash("Group not found.", "danger")
                return redirect(url_for('splits'))

            conn.execute(
                "INSERT INTO split_members (user_id, group_id, name, email, upi_id, is_self) VALUES (%s, %s, %s, %s, %s, %s)",
                (uid, group_id, name, email, upi_id, False)
            )
        flash(f"Added {name} to the group.", "success")
    except Exception as e:
        flash(f"Error adding member: {str(e)}", "danger")
    finally:
        conn.close()
    return redirect(url_for('splits', group_id=group_id))


@app.route('/splits/groups/<int:group_id>/expenses/add', methods=['POST'])
@login_required
def add_split_expense(group_id):
    user = get_current_user()
    if not user:
        session.clear()
        return redirect(url_for('login'))
    uid = user['id']

    title = request.form.get('title', '').strip()[:100]
    try:
        amount = round(float(request.form.get('amount', 0)), 2)
    except (ValueError, TypeError):
        amount = 0.0
    split_type = request.form.get('split_type', 'equal').strip()
    expense_date = (request.form.get('expense_date') or get_user_today(DEFAULT_TIMEZONE)).strip()[:10]
    try:
        paid_by = int(request.form.get('paid_by_member_id', 0))
    except (ValueError, TypeError):
        paid_by = 0

    if not title or amount <= 0 or paid_by <= 0:
        flash("Please enter a valid title, positive amount, and payer.", "danger")
        return redirect(url_for('splits', group_id=group_id))

    conn = get_db()
    try:
        with transaction(conn):
            grp = _get_authorized_split_group(conn, group_id, uid, user['email'])
            if not grp:
                flash("Group not found.", "danger")
                return redirect(url_for('splits'))

            members = conn.execute("SELECT id FROM split_members WHERE group_id = %s", (group_id,)).fetchall()
            valid_mids = {m['id'] for m in members}
            if paid_by not in valid_mids:
                flash("Invalid payer selected.", "danger")
                return redirect(url_for('splits', group_id=group_id))

            selected_mids = []
            raw_vals = {}
            for mid in valid_mids:
                if request.form.get(f'include_member_{mid}') == '1':
                    selected_mids.append(mid)
                    if split_type in ('percentage', 'custom'):
                        try:
                            raw_vals[mid] = float(request.form.get(f'split_val_{mid}', 0) or 0)
                        except (ValueError, TypeError):
                            raw_vals[mid] = 0.0

            if not selected_mids:
                selected_mids = list(valid_mids)

            shares_map = compute_shares(amount, split_type, selected_mids, raw_vals)

            cur = conn.execute(
                """
                INSERT INTO split_expenses (group_id, user_id, title, amount, paid_by_member_id, split_type, expense_date)
                VALUES (%s, %s, %s, %s, %s, %s, %s)
                RETURNING id
                """,
                (group_id, uid, title, amount, paid_by, split_type, expense_date)
            )
            split_exp_id = cur.fetchone()['id']

            for mid, (sh_amt, sh_pct) in shares_map.items():
                conn.execute(
                    """
                    INSERT INTO split_shares (user_id, split_expense_id, member_id, share_amount, share_pct)
                    VALUES (%s, %s, %s, %s, %s)
                    """,
                    (uid, split_exp_id, mid, sh_amt, sh_pct)
                )

            sum_row = conn.execute(
                "SELECT COALESCE(SUM(share_amount), 0.0) AS total_shares FROM split_shares WHERE split_expense_id = %s",
                (split_exp_id,)
            ).fetchone()
            if abs(float(sum_row['total_shares'] or 0.0) - amount) > 0.01:
                raise ValueError("Split shares must sum to the expense total.")

        flash(f"Shared expense '{title}' (₹{amount:,.2f}) added!", "success")
    except ValueError as ve:
        flash(str(ve), "danger")
    except Exception as e:
        flash(f"Error adding shared expense: {str(e)}", "danger")
    finally:
        conn.close()
    return redirect(url_for('splits', group_id=group_id))


@app.route('/splits/groups/<int:group_id>/settle', methods=['POST'])
@login_required
def settle_split_debt(group_id):
    user = get_current_user()
    if not user:
        session.clear()
        return redirect(url_for('login'))
    uid = user['id']

    try:
        from_id = int(request.form.get('from_member_id', 0))
        to_id = int(request.form.get('to_member_id', 0))
        amount = round(float(request.form.get('amount', 0)), 2)
    except (ValueError, TypeError):
        from_id, to_id, amount = 0, 0, 0.0

    if from_id <= 0 or to_id <= 0 or from_id == to_id or amount <= 0:
        flash("Invalid settlement details.", "danger")
        return redirect(url_for('splits', group_id=group_id))

    conn = get_db()
    try:
        with transaction(conn):
            grp = _get_authorized_split_group(conn, group_id, uid, user['email'])
            if not grp:
                flash("Group not found.", "danger")
                return redirect(url_for('splits'))

            members = conn.execute("SELECT id FROM split_members WHERE group_id = %s", (group_id,)).fetchall()
            valid_mids = {m['id'] for m in members}
            if from_id not in valid_mids or to_id not in valid_mids:
                flash("Settlement members must belong to this group.", "danger")
                return redirect(url_for('splits', group_id=group_id))

            conn.execute(
                """
                INSERT INTO split_settlements (group_id, user_id, from_member_id, to_member_id, amount, settled_date)
                VALUES (%s, %s, %s, %s, %s, %s)
                """,
                (group_id, uid, from_id, to_id, amount, get_user_today(DEFAULT_TIMEZONE))
            )
        flash(f"Settlement of ₹{amount:,.2f} recorded!", "success")
    except Exception as e:
        flash(f"Error recording settlement: {str(e)}", "danger")
    finally:
        conn.close()
    return redirect(url_for('splits', group_id=group_id))


@app.route('/splits/groups/<int:group_id>/delete', methods=['POST'])
@login_required
def delete_split_group(group_id):
    user = get_current_user()
    if not user:
        session.clear()
        return redirect(url_for('login'))
    uid = user['id']
    conn = get_db()
    try:
        with transaction(conn):
            grp = conn.execute("SELECT id, name FROM split_groups WHERE id = %s AND user_id = %s", (group_id, uid)).fetchone()
            if grp:
                conn.execute(
                    "DELETE FROM split_shares WHERE split_expense_id IN (SELECT id FROM split_expenses WHERE group_id = %s)",
                    (group_id,)
                )
                conn.execute("DELETE FROM split_expenses WHERE group_id = %s", (group_id,))
                conn.execute("DELETE FROM split_settlements WHERE group_id = %s", (group_id,))
                conn.execute("DELETE FROM split_members WHERE group_id = %s", (group_id,))
                conn.execute("DELETE FROM split_groups WHERE id = %s AND user_id = %s", (group_id, uid))
                flash(f"Group '{grp['name']}' deleted.", "info")
    finally:
        conn.close()
    return redirect(url_for('splits'))


# ==========================================
# MODULE 7: RECEIPT SCANNING & VIEWER
# ==========================================

@app.route('/api/receipts/scan', methods=['POST'])
@login_required
def api_scan_receipt():
    user = get_current_user()
    if not user:
        return jsonify({"error": "Authentication required"}), 401
    uid = user['id']

    file = request.files.get('receipt_file')
    if not file or not file.filename:
        return jsonify({"error": "No receipt file uploaded."}), 400

    raw_bytes = file.read()
    valid, mime_type, err_msg = validate_receipt_file(file.filename, raw_bytes)
    if not valid:
        return jsonify({"error": err_msg}), 400

    extracted, warning_note = extract_receipt_fields(raw_bytes, mime_type, file.filename)

    conn = get_db()
    try:
        b64_str = base64.b64encode(raw_bytes).decode('ascii')
        cur = conn.execute(
            """
            INSERT INTO receipts (user_id, filename, mime_type, file_size, file_b64)
            VALUES (%s, %s, %s, %s, %s)
            RETURNING id
            """,
            (uid, file.filename[:120], mime_type, len(raw_bytes), b64_str)
        )
        receipt_id = cur.fetchone()['id']
        conn.commit()

        cat_engine = get_categorizer_for_user(conn, uid)
        cat_pred = cat_engine.predict(extracted.get('merchant') or file.filename)
    finally:
        conn.close()

    return jsonify({
        "receipt_id": receipt_id,
        "filename": file.filename,
        "mime_type": mime_type,
        "merchant": extracted.get("merchant") or "",
        "amount": extracted.get("amount") or 0.0,
        "date": extracted.get("date") or date.today().strftime("%Y-%m-%d"),
        "payment_method": extracted.get("payment_method") or cat_pred.get("payment_method") or "UPI",
        "category": cat_pred.get("category") or "Others",
        "confidence_pct": cat_pred.get("confidence_pct") or 50,
        "warning": warning_note
    })


@app.route('/receipts/<int:receipt_id>')
@login_required
def view_receipt(receipt_id):
    user = get_current_user()
    if not user:
        session.clear()
        return redirect(url_for('login'))
    uid = user['id']

    conn = get_db()
    row = conn.execute(
        "SELECT filename, mime_type, file_b64 FROM receipts WHERE id = %s AND user_id = %s",
        (receipt_id, uid)
    ).fetchone()
    conn.close()

    if not row:
        return "Receipt not found", 404

    raw_bytes = base64.b64decode(row['file_b64'])
    return Response(
        raw_bytes,
        mimetype=row['mime_type'],
        headers={"Content-Disposition": f'inline; filename="{row["filename"]}"'}
    )


# ==========================================
# MODULE 10: PWA & OFFLINE-FIRST SYNC
# ==========================================

@app.route('/sw.js')
def service_worker():
    return app.send_static_file('sw.js'), 200, {
        'Content-Type': 'application/javascript',
        'Service-Worker-Allowed': '/'
    }


@app.route('/manifest.json')
def pwa_manifest():
    return app.send_static_file('manifest.json'), 200, {
        'Content-Type': 'application/manifest+json'
    }


@app.route('/api/expenses/sync', methods=['POST'])
@login_required
def api_sync_offline_expenses():
    user = get_current_user()
    if not user:
        return jsonify({"error": "Authentication required"}), 401
    uid = user['id']

    data = request.get_json(silent=True) or {}
    items = data.get('items') or []
    if not isinstance(items, list):
        return jsonify({"error": "Invalid payload."}), 400

    conn = get_db()
    synced = []
    duplicates = []
    errors = []
    touched_accounts = set()

    try:
        def_acc = conn.execute(
            "SELECT id FROM accounts WHERE user_id = %s AND is_default = 1 LIMIT 1", (uid,)
        ).fetchone()
        if not def_acc:
            def_acc = conn.execute("SELECT id FROM accounts WHERE user_id = %s LIMIT 1", (uid,)).fetchone()
        fallback_acc_id = def_acc['id'] if def_acc else None

        for item in items[:50]:
            client_tx_id = str(item.get('client_tx_id') or '').strip()[:80]
            title = str(item.get('title') or '').strip()[:120]
            if not title:
                errors.append({"client_tx_id": client_tx_id, "error": "Missing title"})
                continue
            try:
                amount = round(float(item.get('amount') or 0), 2)
            except (ValueError, TypeError):
                amount = 0.0
            if amount <= 0:
                errors.append({"client_tx_id": client_tx_id, "error": "Invalid amount"})
                continue

            category = str(item.get('category') or 'Others').strip()
            payment_method = str(item.get('payment_method') or 'UPI').strip()
            notes = str(item.get('notes') or '').strip()[:200]
            raw_date = str(item.get('expense_date') or date.today().strftime('%Y-%m-%d')).strip()
            if len(raw_date) == 10:
                raw_date += " " + datetime.now().strftime('%H:%M:%S')
            date_prefix = raw_date[:10]

            # Conflict handling 1: exact client_tx_id match
            if client_tx_id:
                existing_tx = conn.execute(
                    "SELECT id FROM expenses WHERE user_id = %s AND client_tx_id = %s LIMIT 1",
                    (uid, client_tx_id)
                ).fetchone()
                if existing_tx:
                    duplicates.append({"client_tx_id": client_tx_id, "existing_id": existing_tx['id'], "reason": "client_tx_id"})
                    continue

            # Conflict handling 2: same title, amount, and calendar day
            existing_dup = conn.execute(
                """
                SELECT id FROM expenses
                WHERE user_id = %s AND LOWER(title) = LOWER(%s) AND ABS(amount - %s) < 0.01 AND SUBSTR(expense_date, 1, 10) = %s
                LIMIT 1
                """,
                (uid, title, amount, date_prefix)
            ).fetchone()
            if existing_dup:
                duplicates.append({"client_tx_id": client_tx_id, "existing_id": existing_dup['id'], "reason": "matching_transaction"})
                continue

            acc_id = fallback_acc_id
            if item.get('account_id'):
                try:
                    arow = conn.execute("SELECT id FROM accounts WHERE id = %s AND user_id = %s", (int(item['account_id']), uid)).fetchone()
                    if arow:
                        acc_id = arow['id']
                except (ValueError, TypeError):
                    pass

            cur = conn.execute(
                """
                INSERT INTO expenses (user_id, title, amount, category, payment_method, expense_date, notes, account_id, client_tx_id)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                RETURNING id
                """,
                (uid, title, amount, category, payment_method, raw_date, notes, acc_id, client_tx_id or None)
            )
            synced.append({"client_tx_id": client_tx_id, "id": cur.fetchone()['id']})
            if acc_id:
                touched_accounts.add(acc_id)

        conn.commit()
        for aid in touched_accounts:
            sync_account_balance(aid, conn)
        if synced:
            invalidate_dashboard_cache(uid)
    except Exception as e:
        conn.rollback()
        return jsonify({"error": "Sync failed", "details": str(e)}), 500
    finally:
        conn.close()

    return jsonify({
        "synced_count": len(synced),
        "duplicate_count": len(duplicates),
        "synced": synced,
        "duplicates": duplicates,
        "errors": errors
    })


# ==========================================
# MODULE 11: PUBLIC REST API v1 & OPENAPI DOCS
# ==========================================

def _authenticate_api_v1():
    """Authenticates via Bearer / X-API-Key header or logged-in session."""
    import hashlib
    auth_hdr = request.headers.get('Authorization', '').strip()
    raw_key = ''
    if auth_hdr.lower().startswith('bearer '):
        raw_key = auth_hdr[7:].strip()
    elif request.headers.get('X-API-Key'):
        raw_key = request.headers.get('X-API-Key', '').strip()

    if raw_key:
        key_hash = hashlib.sha256(raw_key.encode('utf-8')).hexdigest()
        conn = get_db()
        krow = conn.execute(
            "SELECT k.id AS key_id, u.* FROM api_keys k JOIN users u ON k.user_id = u.id WHERE k.key_hash = %s AND k.is_revoked = FALSE",
            (key_hash,)
        ).fetchone()
        if krow:
            conn.execute("UPDATE api_keys SET last_used_at = CURRENT_TIMESTAMP WHERE id = %s", (krow['key_id'],))
            conn.commit()
        conn.close()
        return krow

    # Fallback to active browser session (convenient for Swagger UI "Try it out")
    return get_current_user()


def api_v1_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        user = _authenticate_api_v1()
        if not user:
            return jsonify({"error": "Unauthorized. Provide a valid API key via 'Authorization: Bearer <key>' or 'X-API-Key'."}), 401
        return fn(user, *args, **kwargs)
    return wrapper


@app.route('/api/v1/summary', methods=['GET'])
@api_v1_required
def api_v1_summary(user):
    uid = user['id']
    curr_month = date.today().strftime('%Y-%m')
    conn = get_db()
    spent = float(conn.execute("SELECT COALESCE(SUM(amount), 0) FROM expenses WHERE user_id = %s AND SUBSTR(expense_date, 1, 7) = %s", (uid, curr_month)).fetchone()[0] or 0.0)
    inc = float(conn.execute("SELECT COALESCE(SUM(amount), 0) FROM income WHERE user_id = %s AND SUBSTR(income_date, 1, 7) = %s", (uid, curr_month)).fetchone()[0] or 0.0)
    nw = float(conn.execute("SELECT COALESCE(SUM(current_balance), 0) FROM accounts WHERE user_id = %s", (uid,)).fetchone()[0] or 0.0)
    conn.close()
    budget = float(user['monthly_budget'] or 0.0)
    return jsonify({
        "month": curr_month,
        "monthly_budget": round(budget, 2),
        "total_expenses": round(spent, 2),
        "remaining_budget": round(budget - spent, 2) if budget > 0 else 0.0,
        "total_income": round(inc, 2),
        "cash_flow": round(inc - spent, 2),
        "net_worth": round(nw, 2)
    })


@app.route('/api/v1/expenses', methods=['GET', 'POST'])
@api_v1_required
def api_v1_expenses(user):
    uid = user['id']
    conn = get_db()
    if request.method == 'GET':
        try:
            limit = max(1, min(int(request.args.get('limit', 25)), 100))
        except (ValueError, TypeError):
            limit = 25
        cat = request.args.get('category', '').strip()
        sql = "SELECT id, title, amount, category, payment_method, expense_date, notes, account_id FROM expenses WHERE user_id = %s"
        params = [uid]
        if cat:
            sql += " AND LOWER(category) = LOWER(%s)"
            params.append(cat)
        sql += " ORDER BY expense_date DESC, id DESC LIMIT %s"
        params.append(limit)
        rows = [dict(r) for r in conn.execute(sql, params).fetchall()]
        conn.close()
        return jsonify({"count": len(rows), "expenses": rows})

    data = request.get_json(silent=True) or {}
    title = str(data.get('title') or '').strip()[:120]
    try:
        amount = round(float(data.get('amount') or 0), 2)
    except (ValueError, TypeError):
        amount = 0.0
    if not title or amount <= 0:
        conn.close()
        return jsonify({"error": "Valid 'title' and positive 'amount' are required."}), 400

    category = str(data.get('category') or '').strip()
    if not category:
        category = get_categorizer_for_user(conn, uid).predict(title)['category']
    payment_method = str(data.get('payment_method') or 'UPI').strip()
    notes = str(data.get('notes') or '').strip()[:200]
    exp_date = str(data.get('expense_date') or datetime.now().strftime('%Y-%m-%d %H:%M:%S')).strip()
    if len(exp_date) == 10:
        exp_date += " " + datetime.now().strftime('%H:%M:%S')

    acc_id = data.get('account_id')
    if acc_id:
        arow = conn.execute("SELECT id FROM accounts WHERE id = %s AND user_id = %s", (int(acc_id), uid)).fetchone()
        acc_id = arow['id'] if arow else None
    if not acc_id:
        arow = conn.execute("SELECT id FROM accounts WHERE user_id = %s ORDER BY is_default DESC, id ASC LIMIT 1", (uid,)).fetchone()
        acc_id = arow['id'] if arow else None

    cur = conn.execute(
        "INSERT INTO expenses (user_id, title, amount, category, payment_method, expense_date, notes, account_id) VALUES (%s, %s, %s, %s, %s, %s, %s, %s) RETURNING id",
        (uid, title, amount, category, payment_method, exp_date, notes, acc_id)
    )
    new_id = cur.fetchone()['id']
    conn.commit()
    if acc_id:
        sync_account_balance(acc_id, conn)
    conn.close()
    invalidate_dashboard_cache(uid)
    return jsonify({
        "id": new_id,
        "title": title,
        "amount": amount,
        "category": category,
        "payment_method": payment_method,
        "expense_date": exp_date,
        "account_id": acc_id
    }), 201


@app.route('/api/v1/expenses/<int:exp_id>', methods=['DELETE'])
@api_v1_required
def api_v1_delete_expense(user, exp_id):
    uid = user['id']
    conn = get_db()
    row = conn.execute("SELECT id, account_id FROM expenses WHERE id = %s AND user_id = %s", (exp_id, uid)).fetchone()
    if not row:
        conn.close()
        return jsonify({"error": "Expense not found."}), 404
    acc_id = row['account_id']
    conn.execute("DELETE FROM expenses WHERE id = %s AND user_id = %s", (exp_id, uid))
    conn.commit()
    if acc_id:
        sync_account_balance(acc_id, conn)
    conn.close()
    invalidate_dashboard_cache(uid)
    return jsonify({"deleted": True, "id": exp_id})


@app.route('/api/v1/accounts', methods=['GET'])
@api_v1_required
def api_v1_accounts(user):
    conn = get_db()
    rows = [dict(r) for r in conn.execute("SELECT id, name, type, opening_balance, current_balance, currency, is_default FROM accounts WHERE user_id = %s ORDER BY is_default DESC, id ASC", (user['id'],)).fetchall()]
    conn.close()
    return jsonify({"accounts": rows})


@app.route('/api/v1/budget', methods=['GET'])
@api_v1_required
def api_v1_budget(user):
    conn = get_db()
    cats = [dict(r) for r in conn.execute("SELECT id, name, budget_limit FROM categories WHERE user_id = %s", (user['id'],)).fetchall()]
    conn.close()
    return jsonify({"monthly_budget": float(user['monthly_budget'] or 0.0), "categories": cats})


@app.route('/api/openapi.json', methods=['GET'])
def api_openapi_spec():
    spec = {
        "openapi": "3.0.3",
        "info": {
            "title": "SpendWise Public REST API",
            "version": "1.0.0",
            "description": "Authenticated personal finance API powered by per-user API keys created in Profile."
        },
        "components": {
            "securitySchemes": {
                "BearerAuth": {"type": "http", "scheme": "bearer"},
                "ApiKeyAuth": {"type": "apiKey", "in": "header", "name": "X-API-Key"}
            }
        },
        "security": [{"BearerAuth": []}, {"ApiKeyAuth": []}],
        "paths": {
            "/api/v1/summary": {
                "get": {"summary": "Current month financial summary", "responses": {"200": {"description": "Summary metrics"}}}
            },
            "/api/v1/expenses": {
                "get": {
                    "summary": "List user expenses",
                    "parameters": [
                        {"name": "limit", "in": "query", "schema": {"type": "integer", "default": 25}},
                        {"name": "category", "in": "query", "schema": {"type": "string"}}
                    ],
                    "responses": {"200": {"description": "List of expenses"}}
                },
                "post": {
                    "summary": "Create a new expense",
                    "requestBody": {
                        "required": True,
                        "content": {
                            "application/json": {
                                "schema": {
                                    "type": "object",
                                    "required": ["title", "amount"],
                                    "properties": {
                                        "title": {"type": "string", "example": "Coffee at Starbucks"},
                                        "amount": {"type": "number", "example": 320},
                                        "category": {"type": "string", "example": "Food & Dining"},
                                        "payment_method": {"type": "string", "example": "UPI"},
                                        "expense_date": {"type": "string", "example": "2026-12-01"}
                                    }
                                }
                            }
                        }
                    },
                    "responses": {"201": {"description": "Created"}}
                }
            },
            "/api/v1/expenses/{exp_id}": {
                "delete": {
                    "summary": "Delete an expense by ID",
                    "parameters": [{"name": "exp_id", "in": "path", "required": True, "schema": {"type": "integer"}}],
                    "responses": {"200": {"description": "Deleted"}}
                }
            },
            "/api/v1/accounts": {
                "get": {"summary": "List user accounts and balances", "responses": {"200": {"description": "Accounts list"}}}
            },
            "/api/v1/budget": {
                "get": {"summary": "Get monthly and per-category budgets", "responses": {"200": {"description": "Budget limits"}}}
            }
        }
    }
    return jsonify(spec)


@app.route('/api/docs', methods=['GET'])
def api_swagger_docs():
    return """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <title>SpendWise API Docs (Swagger)</title>
  <link rel="stylesheet" href="https://unpkg.com/swagger-ui-dist@5/swagger-ui.css">
</head>
<body style="margin:0; background:#fafafa;">
  <div id="swagger-ui"></div>
  <script src="https://unpkg.com/swagger-ui-dist@5/swagger-ui-bundle.js"></script>
  <script>
    SwaggerUIBundle({ url: '/api/openapi.json', dom_id: '#swagger-ui' });
  </script>
</body>
</html>"""


@app.errorhandler(500)
def handle_500_error(e):
    import traceback
    traceback.print_exc()
    uid = session.get('user_id')
    if uid:
        invalidate_dashboard_cache(uid)
        invalidate_user_cache(uid)
        return f"<h3>Internal Server Error</h3><p>{type(e).__name__}: {e}</p><p><a href='/dashboard'>Retry Dashboard</a> | <a href='/login'>Back to Login</a></p>", 500
    session.clear()
    flash("Session synchronized. Please sign in to continue.", "info")
    return redirect(url_for('login'))

@app.errorhandler(404)
def handle_404_error(e):
    return redirect(url_for('dashboard'))

if __name__ == '__main__':
    print("SpendWise server running at http://127.0.0.1:5000")
    app.run(debug=True, host='127.0.0.1', port=5000)
