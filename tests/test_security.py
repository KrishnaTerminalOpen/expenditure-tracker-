import json
import time
import unittest
from security_service import (
    generate_totp_secret,
    _totp_at,
    verify_totp_code,
    build_otpauth_uri,
    generate_backup_codes,
    consume_backup_code,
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


if __name__ == "__main__":
    unittest.main(verbosity=2)
