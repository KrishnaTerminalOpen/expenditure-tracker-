"""
SpendWise Security Service (Module 9)
Provides pure-Python RFC 6238 TOTP 2FA, backup codes, login rate-limiting/lockout,
active session management, and security audit logging.
"""
import base64
import hashlib
import hmac
import json
import secrets
import struct
import time
from urllib.parse import quote

MAX_FAILED_LOGINS = 5
LOCKOUT_SECONDS = 15 * 60  # 15 minutes


# ==========================================
# PURE-PYTHON RFC 6238 TOTP & BACKUP CODES
# ==========================================

def generate_totp_secret() -> str:
    """Generates a 160-bit Base32 secret suitable for Google Authenticator / Authy."""
    raw = secrets.token_bytes(20)
    return base64.b32encode(raw).decode("ascii").rstrip("=")


def _totp_at(secret: str, counter: int) -> str:
    padded = secret.upper() + "=" * ((8 - len(secret) % 8) % 8)
    key = base64.b32decode(padded, casefold=True)
    msg = struct.pack(">Q", counter)
    digest = hmac.new(key, msg, hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    code_int = struct.unpack(">I", digest[offset:offset + 4])[0] & 0x7FFFFFFF
    return f"{code_int % 1000000:06d}"


def verify_totp_code(secret: str, code: str, window: int = 1, for_time: int | None = None) -> bool:
    if not secret or not code:
        return False
    clean_code = code.strip().replace(" ", "")
    if not clean_code.isdigit() or len(clean_code) != 6:
        return False
    now_counter = int((for_time if for_time is not None else time.time()) // 30)
    for offset in range(-window, window + 1):
        expected = _totp_at(secret, now_counter + offset)
        if hmac.compare_digest(clean_code, expected):
            return True
    return False


def build_otpauth_uri(email: str, secret: str, issuer: str = "SpendWise") -> str:
    label = quote(f"{issuer}:{email}")
    return f"otpauth://totp/{label}?secret={secret}&issuer={quote(issuer)}&digits=6&period=30"


def generate_backup_codes(count: int = 8) -> tuple[list[str], list[str]]:
    """Returns (plaintext_codes, sha256_hashed_codes)."""
    plain = []
    hashed = []
    for _ in range(count):
        part1 = secrets.token_hex(2).upper()
        part2 = secrets.token_hex(2).upper()
        code = f"{part1}-{part2}"
        plain.append(code)
        hashed.append(hashlib.sha256(code.encode("utf-8")).hexdigest())
    return plain, hashed


def consume_backup_code(hashed_json: str | None, candidate_code: str) -> tuple[bool, str]:
    """Verifies a backup code and removes it if valid. Returns (valid, updated_json)."""
    if not hashed_json or not candidate_code:
        return False, hashed_json or "[]"
    try:
        hashes = json.loads(hashed_json)
    except Exception:
        return False, "[]"

    cand_hash = hashlib.sha256(candidate_code.strip().upper().encode("utf-8")).hexdigest()
    for idx, h in enumerate(hashes):
        if hmac.compare_digest(h, cand_hash):
            hashes.pop(idx)
            return True, json.dumps(hashes)
    return False, hashed_json


# ==========================================
# LOGIN RATE LIMITING & LOCKOUT
# ==========================================

def _attempt_key(email: str, ip_addr: str) -> str:
    return f"{(email or '').strip().lower()}|{(ip_addr or 'unknown').strip()}"


def check_login_lockout(conn, email: str, ip_addr: str) -> tuple[bool, int]:
    """Returns (is_locked, remaining_seconds)."""
    key = _attempt_key(email, ip_addr)
    now = int(time.time())
    row = conn.execute(
        "SELECT failed_count, locked_until FROM login_attempts WHERE identifier = %s",
        (key,),
    ).fetchone()
    if row and row["locked_until"] and int(row["locked_until"]) > now:
        return True, int(row["locked_until"]) - now
    return False, 0


def record_login_failure(conn, email: str, ip_addr: str) -> tuple[int, int]:
    """Increments failure count; locks after MAX_FAILED_LOGINS. Returns (failed_count, locked_until)."""
    key = _attempt_key(email, ip_addr)
    now = int(time.time())
    row = conn.execute(
        "SELECT failed_count, locked_until, updated_at FROM login_attempts WHERE identifier = %s",
        (key,),
    ).fetchone()

    count = 1
    if row:
        # Reset counter if last failure was > 15 mins ago
        if now - int(row["updated_at"] or 0) <= LOCKOUT_SECONDS:
            count = int(row["failed_count"] or 0) + 1

    locked_until = (now + LOCKOUT_SECONDS) if count >= MAX_FAILED_LOGINS else 0
    conn.execute(
        """
        INSERT INTO login_attempts (identifier, failed_count, locked_until, updated_at)
        VALUES (%s, %s, %s, %s)
        ON CONFLICT(identifier) DO UPDATE SET
            failed_count = excluded.failed_count,
            locked_until = excluded.locked_until,
            updated_at = excluded.updated_at
        """,
        (key, count, locked_until, now),
    )
    conn.commit()
    return count, locked_until


def clear_login_failures(conn, email: str, ip_addr: str):
    key = _attempt_key(email, ip_addr)
    conn.execute("DELETE FROM login_attempts WHERE identifier = %s", (key,))
    conn.commit()


# ==========================================
# SESSION TRACKING & AUDIT LOGGING
# ==========================================

def parse_device_label(ua: str) -> str:
    s = (ua or "").lower()
    browser = "Browser"
    if "edg" in s:
        browser = "Edge"
    elif "chrome" in s:
        browser = "Chrome"
    elif "firefox" in s:
        browser = "Firefox"
    elif "safari" in s:
        browser = "Safari"

    os_name = "Unknown OS"
    if "windows" in s:
        os_name = "Windows"
    elif "mac os" in s or "macintosh" in s:
        os_name = "macOS"
    elif "android" in s:
        os_name = "Android"
    elif "iphone" in s or "ipad" in s:
        os_name = "iOS"
    elif "linux" in s:
        os_name = "Linux"
    return f"{browser} on {os_name}"


def create_user_session(conn, user_id: int, user_agent: str, ip_addr: str) -> str:
    token = secrets.token_urlsafe(32)
    conn.execute(
        """
        INSERT INTO user_sessions (user_id, session_token, user_agent, ip_addr)
        VALUES (%s, %s, %s, %s)
        """,
        (user_id, token, (user_agent or "")[:240], (ip_addr or "")[:64]),
    )
    conn.commit()
    return token


def log_audit_event(conn, user_id: int, action: str, details: str = "", ip_addr: str = ""):
    try:
        conn.execute(
            """
            INSERT INTO audit_logs (user_id, action, details, ip_addr)
            VALUES (%s, %s, %s, %s)
            """,
            (user_id, action[:64], (details or "")[:240], (ip_addr or "")[:64]),
        )
        conn.commit()
    except Exception:
        pass
