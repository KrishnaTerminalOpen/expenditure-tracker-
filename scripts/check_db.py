"""
Quick database connectivity check script.
Connects via database.get_db() and runs SELECT 1 without exposing secrets.
"""
import sys
from dotenv import load_dotenv
import database


def main():
    load_dotenv()
    conn = None
    try:
        conn = database.get_db()
        row = conn.execute("SELECT 1 AS ok").fetchone()
        val = row["ok"] if row else None
        print(f"Database check passed: SELECT 1 -> {val}")
    except Exception as exc:
        print(f"Database check failed: {type(exc).__name__}", file=sys.stderr)
        sys.exit(1)
    finally:
        if conn is not None:
            if hasattr(conn, "force_close"):
                conn.force_close()
            else:
                conn.close()


if __name__ == "__main__":
    main()
