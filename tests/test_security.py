import json
import os
import sqlite3
import time
import unittest
from security_service import (
    generate_totp_secret,
    _totp_at,
    verify_totp_code,
    build_otpauth_uri,
    generate_backup_codes,
    consume_backup_code,
    encrypt_totp_secret,
    decrypt_totp_secret,
    cleanup_expired_security_records,
)


class TestSecurityService(unittest.TestCase):
    def test_totp_generation_and_verification(self):
        secret = generate_totp_secret()
        now = 1764500000
        code = _totp_at(secret, now // 30)
        self.assertEqual(len(code), 6)
        self.assertTrue(verify_totp_code(secret, code, for_time=now))
        self.assertFalse(verify_totp_code(secret, "000000", for_time=now) and code != "000000")

        uri = build_otpauth_uri("user@example.com", secret)
        self.assertTrue(uri.startswith("otpauth://totp/"))
        self.assertIn(secret, uri)

    def test_backup_codes_one_time_use(self):
        plain, hashed = generate_backup_codes(8)
        self.assertEqual(len(plain), 8)
        hashed_json = json.dumps(hashed)

        ok, updated = consume_backup_code(hashed_json, plain[0])
        self.assertTrue(ok)
        self.assertEqual(len(json.loads(updated)), 7)

        # Reusing same backup code must fail
        ok_again, _ = consume_backup_code(updated, plain[0])
        self.assertFalse(ok_again)

        # Also works when Postgres JSONB returns a Python list directly
        ok_list, updated_list = consume_backup_code(json.loads(updated), plain[1])
        self.assertTrue(ok_list)
        self.assertEqual(len(json.loads(updated_list)), 6)

    def test_totp_secret_encryption_and_tamper_detection(self):
        prev_key = os.environ.get("TOTP_ENCRYPTION_KEY")
        os.environ["TOTP_ENCRYPTION_KEY"] = "unit-test-totp-key-2026"
        try:
            secret = generate_totp_secret()
            enc = encrypt_totp_secret(secret)
            self.assertTrue(enc.startswith("enc:v1:"))
            self.assertNotIn(secret, enc)
            self.assertEqual(decrypt_totp_secret(enc), secret)

            # Tampered ciphertext/tag must fail closed
            tampered = enc[:-4] + ("AAAA" if not enc.endswith("AAAA") else "BBBB")
            self.assertEqual(decrypt_totp_secret(tampered), "")

            # Legacy plaintext secret passes through
            self.assertEqual(decrypt_totp_secret(secret), secret)
        finally:
            if prev_key is None:
                os.environ.pop("TOTP_ENCRYPTION_KEY", None)
            else:
                os.environ["TOTP_ENCRYPTION_KEY"] = prev_key

    def test_security_cleanup_and_user_cascade_delete(self):
        from database import SqliteCompatConnection

        raw = sqlite3.connect(":memory:")
        raw.row_factory = sqlite3.Row
        raw.execute("PRAGMA foreign_keys = ON")
        conn = SqliteCompatConnection(raw)

        conn.execute("CREATE TABLE users (id INTEGER PRIMARY KEY AUTOINCREMENT, email TEXT NOT NULL)")
        conn.execute("CREATE TABLE user_sessions (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE, session_token TEXT NOT NULL, last_seen TEXT NOT NULL, is_revoked INTEGER NOT NULL DEFAULT 0)")
        conn.execute("CREATE TABLE login_attempts (id INTEGER PRIMARY KEY AUTOINCREMENT, identifier TEXT NOT NULL UNIQUE, failed_count INTEGER NOT NULL DEFAULT 0, locked_until INTEGER NOT NULL DEFAULT 0, updated_at INTEGER NOT NULL)")
        conn.execute("CREATE TABLE audit_logs (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE, action TEXT NOT NULL)")
        conn.execute("CREATE TABLE api_keys (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE, key_hash TEXT NOT NULL)")
        conn.execute("CREATE TABLE ai_chat_messages (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE, role TEXT NOT NULL, content TEXT NOT NULL)")
        conn.execute("CREATE TABLE ai_rate_limits (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE, created_at INTEGER NOT NULL)")
        conn.execute("CREATE TABLE category_training_data (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE, description TEXT NOT NULL)")
        conn.execute("CREATE TABLE receipts (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE, filename TEXT NOT NULL)")

        conn.execute("INSERT INTO users (id, email) VALUES (1, 'a@example.com')")
        now = int(time.time())
        conn.execute("INSERT INTO user_sessions (user_id, session_token, last_seen, is_revoked) VALUES (1, 'old_revoked', '2026-12-01 00:00:00', 1)")
        conn.execute("INSERT INTO user_sessions (user_id, session_token, last_seen, is_revoked) VALUES (1, 'old_stale', '2020-01-01 00:00:00', 0)")
        conn.execute("INSERT INTO user_sessions (user_id, session_token, last_seen, is_revoked) VALUES (1, 'active', '2099-01-01 00:00:00', 0)")
        conn.execute("INSERT INTO login_attempts (identifier, failed_count, locked_until, updated_at) VALUES ('old|1.1.1.1', 2, 0, %s)", (now - 90000,))
        conn.execute("INSERT INTO login_attempts (identifier, failed_count, locked_until, updated_at) VALUES ('fresh|1.1.1.1', 3, 0, %s)", (now - 10,))

        cleanup_expired_security_records(conn, session_max_age_days=30, attempt_max_age_seconds=86400)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM user_sessions").fetchone()[0], 1)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM login_attempts").fetchone()[0], 1)

        # Insert remaining security/assistant rows and verify ON DELETE CASCADE
        conn.execute("INSERT INTO audit_logs (user_id, action) VALUES (1, 'LOGIN')")
        conn.execute("INSERT INTO api_keys (user_id, key_hash) VALUES (1, 'hash123')")
        conn.execute("INSERT INTO ai_chat_messages (user_id, role, content) VALUES (1, 'user', 'hi')")
        conn.execute("INSERT INTO ai_rate_limits (user_id, created_at) VALUES (1, %s)", (now,))
        conn.execute("INSERT INTO category_training_data (user_id, description) VALUES (1, 'swiggy')")
        conn.execute("INSERT INTO receipts (user_id, filename) VALUES (1, 'bill.png')")
        conn.commit()

        conn.execute("DELETE FROM users WHERE id = 1")
        conn.commit()
        for tbl in ("user_sessions", "audit_logs", "api_keys", "ai_chat_messages", "ai_rate_limits", "category_training_data", "receipts"):
            self.assertEqual(conn.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()[0], 0, msg=f"{tbl} was not cascade-deleted")


if __name__ == "__main__":
    unittest.main(verbosity=2)
