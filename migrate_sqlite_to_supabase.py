"""
SpendWise: Migrate local SQLite (spendwise.db) data into Supabase PostgreSQL.

Usage:
    set DATABASE_URL=postgresql://postgres.<ref>:<password>@aws-0-<region>.pooler.supabase.com:6543/postgres?sslmode=require
    python migrate_sqlite_to_supabase.py

Reads DATABASE_URL from the environment (or .env via python-dotenv), copies all rows
in parent-first order preserving IDs, resets identity sequences, and prints row counts.
Never deletes the local SQLite file.
"""
import os
import sqlite3
import sys

from dotenv import load_dotenv
from database import get_database_url, get_db_path

# Strict parent-first dependency order
TABLES_IN_ORDER = [
    "users",
    "categories",
    "payment_methods",
    "accounts",
    "receipts",
    "expenses",
    "income",
    "transfers",
    "notifications",
    "subscriptions",
    "savings_goals",
    "savings_contributions",
    "ai_chat_messages",
    "ai_rate_limits",
    "category_training_data",
    "split_groups",
    "split_members",
    "split_expenses",
    "split_shares",
    "split_settlements",
    "user_sessions",
    "login_attempts",
    "audit_logs",
    "api_keys",
]


def main():
    load_dotenv()
    db_url = get_database_url()
    if not db_url:
        print("ERROR: DATABASE_URL environment variable is not set.", file=sys.stderr)
        sys.exit(1)

    sqlite_path = os.environ.get("SQLITE_PATH") or get_db_path()
    if not os.path.exists(sqlite_path):
        print(f"ERROR: Local SQLite file not found at {sqlite_path}", file=sys.stderr)
        sys.exit(1)

    import psycopg2

    src = sqlite3.connect(sqlite_path)
    src.row_factory = sqlite3.Row
    dst = psycopg2.connect(db_url, sslmode="require")
    dst_cur = dst.cursor()

    print(f"Source SQLite: {sqlite_path}")
    print("Connected to Supabase PostgreSQL. Migrating tables...\n")

    try:
        for table in TABLES_IN_ORDER:
            # Check table exists in SQLite
            exists = src.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name=?",
                (table,),
            ).fetchone()
            if not exists:
                print(f"  {table:<24} | sqlite:   0 | pg: (skipped, missing in sqlite)")
                continue

            rows = src.execute(f"SELECT * FROM {table}").fetchall()
            src_count = len(rows)

            if src_count > 0:
                # Intersect columns with target PostgreSQL table columns
                dst_cur.execute(
                    """
                    SELECT column_name
                    FROM information_schema.columns
                    WHERE table_schema = 'public' AND table_name = %s
                    """,
                    (table,),
                )
                pg_cols = {r[0] for r in dst_cur.fetchall()}
                src_cols = [c for c in rows[0].keys() if c in pg_cols]

                cols_sql = ", ".join(src_cols)
                placeholders = ", ".join(["%s"] * len(src_cols))
                conflict_clause = "ON CONFLICT (id) DO NOTHING" if "id" in src_cols else "ON CONFLICT DO NOTHING"
                insert_sql = f"INSERT INTO {table} ({cols_sql}) VALUES ({placeholders}) {conflict_clause}"

                batch = [tuple(r[c] for c in src_cols) for r in rows]
                dst_cur.executemany(insert_sql, batch)

            # Reset identity/serial sequence for tables with an 'id' column
            dst_cur.execute(
                """
                SELECT pg_get_serial_sequence(%s, 'id')
                """,
                (table,),
            )
            seq_row = dst_cur.fetchone()
            if seq_row and seq_row[0]:
                dst_cur.execute(
                    f"""
                    SELECT setval(
                        pg_get_serial_sequence(%s, 'id'),
                        COALESCE((SELECT MAX(id) FROM {table}), 1),
                        (SELECT COUNT(*) > 0 FROM {table})
                    )
                    """,
                    (table,),
                )

            dst_cur.execute(f"SELECT COUNT(*) FROM {table}")
            pg_count = dst_cur.fetchone()[0]
            dst.commit()
            print(f"  {table:<24} | sqlite: {src_count:>5} | pg: {pg_count:>5}")

        print("\nMigration completed successfully. Local SQLite file was left untouched.")
    finally:
        src.close()
        dst_cur.close()
        dst.close()


if __name__ == "__main__":
    main()
