"""
SpendWise Database Module
Handles SQLite schema, seed data, and connection helpers.
"""
import sqlite3
import os
import shutil
import tempfile
import bcrypt
from avatars import get_avatar_for_user

def get_db_path() -> str:
    """
    Returns the appropriate SQLite database file path.
    On Vercel and serverless platforms where /var/task is read-only,
    copies spendwise.db to the writable /tmp directory if needed.
    """
    base_dir = os.path.dirname(os.path.abspath(__file__))
    source_db = os.path.join(base_dir, "spendwise.db")

    is_vercel = os.environ.get('VERCEL') == '1' or os.environ.get('VERCEL_ENV') is not None
    is_readonly = not os.access(base_dir, os.W_OK)

    if is_vercel or is_readonly:
        tmp_dir = tempfile.gettempdir()
        tmp_db = os.path.join(tmp_dir, "spendwise.db")
        if not os.path.exists(tmp_db) and os.path.exists(source_db):
            try:
                shutil.copy2(source_db, tmp_db)
                os.chmod(tmp_db, 0o666)
            except Exception as e:
                print(f"Error copying DB to tmp: {e}")
        return tmp_db
    return source_db

class DictRow(dict):
    """Row wrapper that supports both dict key access (row['col']) and integer index access (row[0])."""
    def __init__(self, cols, values):
        super().__init__(zip(cols, values))
        self._values = values
    def __getitem__(self, key):
        if isinstance(key, int):
            return self._values[key]
        return super().__getitem__(key)

DEFAULT_TURSO_URL = "libsql://sendwise-krishna-sahu18.aws-ap-south-1.turso.io"
DEFAULT_TURSO_TOKEN = "eyJhbGciOiJFZERTQSIsInR5cCI6IkpXVCJ9.eyJhIjoicnciLCJpYXQiOjE3OTU0MDk2MTQsImlkIjoiMDFhMjA2YmYtNzIwMS03NmZkLTg2OGUtMmE0ODBhYTQ2N2YyIiwia2lkIjoiY3NtM2tLV0lXak51VVdfR2diUlpNQklSVUNJTFhIbUdlNUFTOXhzd0ZGNCIsInJpZCI6IjFhYzM3N2ZlLTFmYzUtNDRiYi1iOWIzLWJlYzUwMzQyYmRhMyJ9.vaScbyH5Q3qKOroL6-41-J8Y9vq5tj7m3ET5Vox9I7gCg8odPsEY6hPSEMkIsawu-ImXHecjI2ZCxFqL-FS2CQ"

_global_turso_raw = None

def get_turso_raw():
    global _global_turso_raw
    if _global_turso_raw is not None:
        return _global_turso_raw
    turso_url = os.environ.get('TURSO_DATABASE_URL') or os.environ.get('LIBSQL_URL') or DEFAULT_TURSO_URL
    turso_token = os.environ.get('TURSO_AUTH_TOKEN') or os.environ.get('LIBSQL_AUTH_TOKEN') or DEFAULT_TURSO_TOKEN
    import libsql
    _global_turso_raw = libsql.connect(database=turso_url, auth_token=turso_token)
    return _global_turso_raw

def reconnect_turso():
    global _global_turso_raw
    turso_url = os.environ.get('TURSO_DATABASE_URL') or os.environ.get('LIBSQL_URL') or DEFAULT_TURSO_URL
    turso_token = os.environ.get('TURSO_AUTH_TOKEN') or os.environ.get('LIBSQL_AUTH_TOKEN') or DEFAULT_TURSO_TOKEN
    try:
        import libsql
        _global_turso_raw = libsql.connect(database=turso_url, auth_token=turso_token)
        return _global_turso_raw
    except Exception as e:
        print(f"Reconnect error: {e}")
        return _global_turso_raw

class LibsqlCursorWrapper:
    def __init__(self, cur, parent_conn=None):
        self._cur = cur
        self._parent = parent_conn
    def execute(self, sql, params=()):
        for attempt in range(3):
            try:
                self._cur.execute(sql, params)
                return self
            except Exception as e:
                err_msg = str(e).lower()
                is_transient = any(k in err_msg for k in ['connection', '10054', 'closed', 'stream', 'socket', 'dns error', 'no such host'])
                if is_transient and self._parent and attempt < 2:
                    import time
                    time.sleep(0.4 * (attempt + 1))
                    new_conn = reconnect_turso()
                    self._parent._conn = new_conn
                    self._cur = new_conn.cursor()
                else:
                    raise
    def executemany(self, sql, params=()):
        try:
            self._cur.executemany(sql, params)
            return self
        except Exception as e:
            err_msg = str(e).lower()
            if ('connection' in err_msg or '10054' in err_msg or 'closed' in err_msg or 'stream' in err_msg or 'socket' in err_msg) and self._parent:
                new_conn = reconnect_turso()
                self._parent._conn = new_conn
                self._cur = new_conn.cursor()
                self._cur.executemany(sql, params)
                return self
            raise
    def fetchone(self):
        r = self._cur.fetchone()
        if r is None:
            return None
        cols = [c[0] for c in self._cur.description]
        return DictRow(cols, r)
    def fetchall(self):
        if not self._cur.description:
            return []
        cols = [c[0] for c in self._cur.description]
        return [DictRow(cols, r) for r in self._cur.fetchall()]
    @property
    def lastrowid(self):
        return getattr(self._cur, 'lastrowid', None)
    @property
    def rowcount(self):
        return getattr(self._cur, 'rowcount', -1)
    @property
    def description(self):
        return self._cur.description
    def close(self):
        try:
            self._cur.close()
        except Exception:
            pass

class LibsqlConnectionWrapper:
    def __init__(self, conn):
        self._conn = conn
    def cursor(self):
        try:
            return LibsqlCursorWrapper(self._conn.cursor(), self)
        except Exception:
            self._conn = reconnect_turso()
            return LibsqlCursorWrapper(self._conn.cursor(), self)
    def execute(self, sql, params=()):
        for attempt in range(3):
            try:
                cur = self.cursor()
                cur.execute(sql, params)
                return cur
            except Exception as e:
                err_msg = str(e).lower()
                is_transient = any(k in err_msg for k in ['connection', '10054', 'closed', 'stream', 'socket', 'dns error', 'no such host'])
                if is_transient and attempt < 2:
                    import time
                    time.sleep(0.4 * (attempt + 1))
                    self._conn = reconnect_turso()
                else:
                    raise
    def commit(self):
        try:
            self._conn.commit()
        except Exception:
            pass
    def rollback(self):
        try:
            self._conn.rollback()
        except Exception:
            pass
    def close(self):
        # Do not close underlying client to keep persistent connection pool warm & fast
        pass

def get_database_url() -> str | None:
    """
    Reads DATABASE_URL from environment only (never hardcoded), normalizes
    'postgres://' -> 'postgresql://', and ensures 'sslmode=require' for Supabase.
    """
    db_url = os.environ.get('DATABASE_URL', '').strip()
    if not db_url:
        return None
    if db_url.startswith('postgres://'):
        db_url = 'postgresql://' + db_url[len('postgres://'):]
    if 'sslmode=' not in db_url:
        sep = '&' if '?' in db_url else '?'
        db_url = f"{db_url}{sep}sslmode=require"
    return db_url


class PgRow(dict):
    """Dict-like row (from RealDictCursor) that also supports integer index access row[0]."""
    def __init__(self, real_dict_row):
        super().__init__(real_dict_row)
        self._values = list(real_dict_row.values())

    def __getitem__(self, key):
        if isinstance(key, int):
            return self._values[key]
        return super().__getitem__(key)


class PgCursorWrapper:
    def __init__(self, cur, parent_conn=None):
        self._cur = cur
        self._parent = parent_conn

    def execute(self, sql, params=()):
        try:
            self._cur.execute(sql, params)
            return self
        except Exception:
            if self._parent is not None:
                try:
                    self._parent.rollback()
                except Exception:
                    pass
            raise

    def executemany(self, sql, params=()):
        try:
            self._cur.executemany(sql, params)
            return self
        except Exception:
            if self._parent is not None:
                try:
                    self._parent.rollback()
                except Exception:
                    pass
            raise

    def fetchone(self):
        r = self._cur.fetchone()
        return PgRow(r) if r is not None else None

    def fetchall(self):
        return [PgRow(r) for r in self._cur.fetchall()]

    @property
    def rowcount(self):
        return self._cur.rowcount

    @property
    def description(self):
        return self._cur.description

    def close(self):
        self._cur.close()


class PgConnectionWrapper:
    """One psycopg (v3) pooled connection per request; returned to pool on teardown/close()."""
    def __init__(self, conn, pool=None):
        self._conn = conn
        self._pool = pool

    def cursor(self):
        from psycopg.rows import dict_row
        return PgCursorWrapper(self._conn.cursor(row_factory=dict_row), self)

    def execute(self, sql, params=()):
        cur = self.cursor()
        cur.execute(sql, params)
        return cur

    def commit(self):
        self._conn.commit()

    def rollback(self):
        self._conn.rollback()

    def close(self):
        # Keep per-request g.db alive until teardown_appcontext (close_db)
        try:
            from flask import g, has_app_context
            if has_app_context() and getattr(g, 'db', None) is self:
                return
        except Exception:
            pass
        self.force_close()

    def force_close(self):
        try:
            if self._conn and not self._conn.closed:
                if self._pool is not None:
                    self._pool.putconn(self._conn)
                else:
                    self._conn.close()
        finally:
            try:
                from flask import g, has_app_context
                if has_app_context() and getattr(g, 'db', None) is self:
                    g.db = None
            except Exception:
                pass


_pg_pool = None


def _get_pg_pool(db_url: str):
    global _pg_pool
    if _pg_pool is not None:
        return _pg_pool
    from psycopg.rows import dict_row
    from psycopg_pool import ConnectionPool
    # Disable prepared statements (prepare_threshold=None) as required by Supabase transaction pooler
    _pg_pool = ConnectionPool(
        conninfo=db_url,
        min_size=1,
        max_size=5,
        kwargs={"prepare_threshold": None, "row_factory": dict_row},
        open=True,
    )
    return _pg_pool


def transaction(conn=None):
    """Context manager for multi-step atomic database writes."""
    from contextlib import contextmanager

    @contextmanager
    def _tx():
        c = conn or get_db()
        try:
            yield c
            c.commit()
        except Exception:
            try:
                c.rollback()
            except Exception:
                pass
            raise

    return _tx()


class SqliteCompatCursor:
    """Translates PostgreSQL-style queries (%s, SERIAL, NOW()) for local SQLite fallback only."""
    def __init__(self, cur):
        self._cur = cur

    @staticmethod
    def _translate_sql(sql: str) -> str:
        s = sql.replace("%s", "?")
        s = s.replace("SERIAL PRIMARY KEY", "INTEGER PRIMARY KEY AUTOINCREMENT")
        s = s.replace("NOW()", "CURRENT_TIMESTAMP")
        s = s.replace("ADD COLUMN IF NOT EXISTS ", "ADD COLUMN ")
        s = s.replace(" ILIKE ", " LIKE ")
        return s

    def execute(self, sql, params=()):
        self._cur.execute(self._translate_sql(sql), params)
        return self

    def executemany(self, sql, params=()):
        self._cur.executemany(self._translate_sql(sql), params)
        return self

    def fetchone(self):
        return self._cur.fetchone()

    def fetchall(self):
        return self._cur.fetchall()

    @property
    def rowcount(self):
        return self._cur.rowcount

    @property
    def description(self):
        return self._cur.description

    def close(self):
        self._cur.close()


class SqliteCompatConnection:
    """Wraps sqlite3.Connection for local fallback while keeping all app SQL PostgreSQL-native."""
    def __init__(self, conn):
        self._conn = conn

    def cursor(self):
        return SqliteCompatCursor(self._conn.cursor())

    def execute(self, sql, params=()):
        cur = self.cursor()
        cur.execute(sql, params)
        return cur

    def commit(self):
        self._conn.commit()

    def rollback(self):
        self._conn.rollback()

    def close(self):
        # Keep per-request g.db alive until teardown_appcontext (close_db)
        try:
            from flask import g, has_app_context
            if has_app_context() and getattr(g, 'db', None) is self:
                return
        except Exception:
            pass
        self.force_close()

    def force_close(self):
        try:
            self._conn.close()
        finally:
            try:
                from flask import g, has_app_context
                if has_app_context() and getattr(g, 'db', None) is self:
                    g.db = None
            except Exception:
                pass


def close_db(e=None):
    """Always closes the per-request database connection (used by teardown_appcontext / finally)."""
    try:
        from flask import g, has_app_context
        if has_app_context():
            db = g.pop('db', None)
            if db is not None:
                if hasattr(db, 'force_close'):
                    db.force_close()
                else:
                    db.close()
    except Exception:
        pass


def get_db():
    try:
        from flask import g, has_app_context
        if has_app_context() and hasattr(g, 'db') and g.db is not None:
            return g.db
    except Exception:
        pass

    db_url = get_database_url()
    if db_url:
        pool = _get_pg_pool(db_url)
        raw_pg = pool.getconn()
        pg_conn = PgConnectionWrapper(raw_pg, pool=pool)
        try:
            from flask import g, has_app_context
            if has_app_context():
                g.db = pg_conn
        except Exception:
            pass
        return pg_conn

    turso_url = os.environ.get('TURSO_DATABASE_URL') or os.environ.get('LIBSQL_URL')
    turso_token = os.environ.get('TURSO_AUTH_TOKEN') or os.environ.get('LIBSQL_AUTH_TOKEN')

    if turso_url and turso_token:
        try:
            raw_conn = get_turso_raw()
            wrapper = LibsqlConnectionWrapper(raw_conn)
            wrapper.execute("SELECT 1")
            try:
                from flask import g, has_app_context
                if has_app_context():
                    g.db = wrapper
            except Exception:
                pass
            return wrapper
        except Exception as e:
            print(f"Warning: Turso cloud connection issue ({e}), reconnecting...")
            try:
                raw_conn = reconnect_turso()
                wrapper = LibsqlConnectionWrapper(raw_conn)
                wrapper.execute("SELECT 1")
                return wrapper
            except Exception as e2:
                print(f"Fallback to local SQLite: {e2}")

    raw_sqlite = sqlite3.connect(get_db_path(), timeout=15)
    raw_sqlite.row_factory = sqlite3.Row
    conn = SqliteCompatConnection(raw_sqlite)
    try:
        from flask import g, has_app_context
        if has_app_context():
            g.db = conn
    except Exception:
        pass
    return conn

_db_initialized = False

def init_db(force=False):
    global _db_initialized
    if _db_initialized and not force:
        return

    conn = get_db()
    cursor = conn.cursor()

    # Fast-path on Vercel/serverless cold starts: if all core & security tables already exist, skip DDL/migration round-trips
    if not force and os.environ.get('SPENDWISE_RUN_MIGRATIONS') != '1':
        try:
            cursor.execute("SELECT 1 FROM users, user_sessions, login_attempts, audit_logs, api_keys LIMIT 1")
            _db_initialized = True
            if hasattr(conn, 'force_close'):
                conn.force_close()
            else:
                conn.close()
            return
        except Exception:
            try:
                conn.rollback()
            except Exception:
                pass

    # Users table
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS users (
        id SERIAL PRIMARY KEY,
        name TEXT NOT NULL,
        email TEXT UNIQUE NOT NULL,
        password_hash TEXT,
        google_id TEXT UNIQUE,
        monthly_budget REAL DEFAULT 0.0,
        currency TEXT DEFAULT '₹',
        theme TEXT DEFAULT 'dark',
        avatar TEXT DEFAULT '',
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )
    """)

    # Ensure monthly_budget is non-null
    try:
        cursor.execute("UPDATE users SET monthly_budget = 0.0 WHERE monthly_budget IS NULL")
        conn.commit()
    except Exception as e:
        print(f"Migration note (monthly_budget): {e}")

    # Ensure google_id column exists on existing installations
    try:
        cursor.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS google_id TEXT")
        cursor.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_users_google_id ON users(google_id)")
        conn.commit()
    except Exception as e:
        conn.rollback()
        print(f"Migration note (google_id): {e}")

    # Categories table
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS categories (
        id SERIAL PRIMARY KEY,
        user_id INTEGER NOT NULL,
        name TEXT NOT NULL,
        icon TEXT NOT NULL,
        color TEXT NOT NULL,
        budget_limit REAL DEFAULT 0.0,
        FOREIGN KEY (user_id) REFERENCES users (id)
    )
    """)

    # Payment Methods table
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS payment_methods (
        id SERIAL PRIMARY KEY,
        user_id INTEGER NOT NULL,
        name TEXT NOT NULL,
        icon TEXT NOT NULL,
        is_default INTEGER DEFAULT 0,
        FOREIGN KEY (user_id) REFERENCES users (id)
    )
    """)

    # Expenses table
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS expenses (
        id SERIAL PRIMARY KEY,
        user_id INTEGER NOT NULL,
        title TEXT NOT NULL,
        amount REAL NOT NULL,
        category TEXT NOT NULL,
        payment_method TEXT NOT NULL,
        expense_date TEXT NOT NULL,
        notes TEXT,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (user_id) REFERENCES users (id)
    )
    """)

    # Notifications & Insights table
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS notifications (
        id SERIAL PRIMARY KEY,
        user_id INTEGER NOT NULL,
        title TEXT NOT NULL,
        message TEXT NOT NULL,
        type TEXT NOT NULL, -- alert, tip, stat, warning, success
        is_read INTEGER DEFAULT 0,
        created_at TEXT NOT NULL,
        FOREIGN KEY (user_id) REFERENCES users (id)
    )
    """)

    # Subscriptions & Recurring Bills table (Module 9)
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS subscriptions (
        id SERIAL PRIMARY KEY,
        user_id INTEGER NOT NULL,
        name TEXT NOT NULL,
        amount REAL NOT NULL,
        category TEXT NOT NULL,
        billing_cycle TEXT NOT NULL DEFAULT 'monthly', -- monthly, yearly, weekly
        next_due_date TEXT NOT NULL,
        payment_method TEXT NOT NULL DEFAULT 'UPI',
        status TEXT NOT NULL DEFAULT 'active', -- active, paused, cancelled
        auto_renew INTEGER DEFAULT 1,
        notes TEXT,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (user_id) REFERENCES users (id)
    )
    """)

    # Financial Savings Goals & Targets table (Module 10)
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS savings_goals (
        id SERIAL PRIMARY KEY,
        user_id INTEGER NOT NULL,
        title TEXT NOT NULL,
        target_amount REAL NOT NULL,
        current_amount REAL NOT NULL DEFAULT 0.0,
        target_date TEXT,
        category TEXT DEFAULT 'General',
        color TEXT DEFAULT '#10b981',
        icon TEXT DEFAULT 'bullseye',
        status TEXT NOT NULL DEFAULT 'in_progress', -- in_progress, achieved
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (user_id) REFERENCES users (id)
    )
    """)

    # Savings Goal Contributions Audit table
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS savings_contributions (
        id SERIAL PRIMARY KEY,
        goal_id INTEGER NOT NULL,
        user_id INTEGER NOT NULL,
        amount REAL NOT NULL,
        contribution_date TEXT NOT NULL,
        notes TEXT,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (goal_id) REFERENCES savings_goals (id) ON DELETE CASCADE,
        FOREIGN KEY (user_id) REFERENCES users (id)
    )
    """)

    # ==========================================
    # MODULE 1: ACCOUNTS, INCOME & TRANSFERS
    # ==========================================
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS accounts (
        id SERIAL PRIMARY KEY,
        user_id INTEGER NOT NULL,
        name TEXT NOT NULL,
        type TEXT NOT NULL DEFAULT 'bank', -- bank, cash, wallet, credit_card
        opening_balance REAL NOT NULL DEFAULT 0.0,
        current_balance REAL NOT NULL DEFAULT 0.0,
        currency TEXT NOT NULL DEFAULT '₹',
        color TEXT DEFAULT '#3b82f6',
        icon TEXT DEFAULT 'building-columns',
        is_default INTEGER DEFAULT 0,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (user_id) REFERENCES users (id)
    )
    """)

    cursor.execute("""
    CREATE TABLE IF NOT EXISTS income (
        id SERIAL PRIMARY KEY,
        user_id INTEGER NOT NULL,
        account_id INTEGER NOT NULL,
        source TEXT NOT NULL, -- salary, freelance, gift, other
        title TEXT NOT NULL,
        amount REAL NOT NULL,
        income_date TEXT NOT NULL,
        is_recurring INTEGER DEFAULT 0,
        notes TEXT,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (user_id) REFERENCES users (id),
        FOREIGN KEY (account_id) REFERENCES accounts (id)
    )
    """)

    cursor.execute("""
    CREATE TABLE IF NOT EXISTS transfers (
        id SERIAL PRIMARY KEY,
        user_id INTEGER NOT NULL,
        from_account_id INTEGER NOT NULL,
        to_account_id INTEGER NOT NULL,
        amount REAL NOT NULL,
        transfer_date TEXT NOT NULL,
        notes TEXT,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (user_id) REFERENCES users (id),
        FOREIGN KEY (from_account_id) REFERENCES accounts (id),
        FOREIGN KEY (to_account_id) REFERENCES accounts (id)
    )
    """)

    # Module 2: AI Assistant Conversation History & Per-User Rate Limiting
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS ai_chat_messages (
        id SERIAL PRIMARY KEY,
        user_id INTEGER NOT NULL,
        role TEXT NOT NULL, -- 'user' or 'assistant'
        content TEXT NOT NULL,
        pending_action TEXT, -- JSON draft for expense confirmation card
        action_status TEXT,  -- 'pending', 'confirmed', 'cancelled', or NULL
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (user_id) REFERENCES users (id)
    )
    """)

    cursor.execute("""
    CREATE TABLE IF NOT EXISTS ai_rate_limits (
        id SERIAL PRIMARY KEY,
        user_id INTEGER NOT NULL,
        created_at INTEGER NOT NULL,
        FOREIGN KEY (user_id) REFERENCES users (id)
    )
    """)

    # Module 3: Smart Categorization User Corrections / Training Data
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS category_training_data (
        id SERIAL PRIMARY KEY,
        user_id INTEGER NOT NULL,
        description TEXT NOT NULL,
        predicted_category TEXT,
        corrected_category TEXT NOT NULL,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (user_id) REFERENCES users (id)
    )
    """)

    # Module 6: Split Expenses (Splitwise-style Groups, Members, Shares & Settlements)
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS split_groups (
        id SERIAL PRIMARY KEY,
        user_id INTEGER NOT NULL,
        name TEXT NOT NULL,
        type TEXT NOT NULL DEFAULT 'trip',
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (user_id) REFERENCES users (id)
    )
    """)

    cursor.execute("""
    CREATE TABLE IF NOT EXISTS split_members (
        id SERIAL PRIMARY KEY,
        user_id INTEGER NOT NULL DEFAULT 0,
        group_id INTEGER NOT NULL,
        name TEXT NOT NULL,
        email TEXT,
        upi_id TEXT,
        is_self INTEGER DEFAULT 0,
        FOREIGN KEY (group_id) REFERENCES split_groups (id) ON DELETE CASCADE
    )
    """)

    cursor.execute("""
    CREATE TABLE IF NOT EXISTS split_expenses (
        id SERIAL PRIMARY KEY,
        group_id INTEGER NOT NULL,
        user_id INTEGER NOT NULL,
        title TEXT NOT NULL,
        amount REAL NOT NULL CHECK (amount > 0),
        paid_by_member_id INTEGER NOT NULL,
        split_type TEXT NOT NULL DEFAULT 'equal',
        expense_date TEXT NOT NULL,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (group_id) REFERENCES split_groups (id) ON DELETE CASCADE,
        FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE CASCADE,
        FOREIGN KEY (paid_by_member_id) REFERENCES split_members (id) ON DELETE CASCADE
    )
    """)

    cursor.execute("""
    CREATE TABLE IF NOT EXISTS split_shares (
        id SERIAL PRIMARY KEY,
        user_id INTEGER NOT NULL DEFAULT 0,
        split_expense_id INTEGER NOT NULL,
        member_id INTEGER NOT NULL,
        share_amount REAL NOT NULL CHECK (share_amount >= 0),
        share_pct REAL,
        FOREIGN KEY (split_expense_id) REFERENCES split_expenses (id) ON DELETE CASCADE,
        FOREIGN KEY (member_id) REFERENCES split_members (id) ON DELETE CASCADE,
        UNIQUE (split_expense_id, member_id)
    )
    """)

    cursor.execute("""
    CREATE TABLE IF NOT EXISTS split_settlements (
        id SERIAL PRIMARY KEY,
        group_id INTEGER NOT NULL,
        user_id INTEGER NOT NULL,
        from_member_id INTEGER NOT NULL,
        to_member_id INTEGER NOT NULL,
        amount REAL NOT NULL CHECK (amount > 0),
        settled_date TEXT NOT NULL,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (group_id) REFERENCES split_groups (id) ON DELETE CASCADE,
        FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE CASCADE,
        FOREIGN KEY (from_member_id) REFERENCES split_members (id) ON DELETE CASCADE,
        FOREIGN KEY (to_member_id) REFERENCES split_members (id) ON DELETE CASCADE,
        CHECK (from_member_id <> to_member_id)
    )
    """)

    # Ensure account_id, receipt_id, and client_tx_id exist on expenses table
    for col_stmt in [
        "ALTER TABLE expenses ADD COLUMN IF NOT EXISTS account_id INTEGER REFERENCES accounts(id)",
        "ALTER TABLE expenses ADD COLUMN IF NOT EXISTS receipt_id INTEGER",
        "ALTER TABLE expenses ADD COLUMN IF NOT EXISTS client_tx_id TEXT",
        "ALTER TABLE split_members ADD COLUMN IF NOT EXISTS user_id INTEGER",
        "ALTER TABLE split_shares ADD COLUMN IF NOT EXISTS user_id INTEGER",
    ]:
        try:
            cursor.execute(col_stmt)
            conn.commit()
        except Exception as e:
            conn.rollback()
            print(f"Migration note (expenses): {e}")

    # Subscriptions: add auto_log and last_paid_date
    for col_stmt in [
        "ALTER TABLE subscriptions ADD COLUMN IF NOT EXISTS auto_log INTEGER DEFAULT 0",
        "ALTER TABLE subscriptions ADD COLUMN IF NOT EXISTS last_paid_date TEXT",
        "ALTER TABLE notifications ADD COLUMN IF NOT EXISTS dedupe_key TEXT",
    ]:
        try:
            cursor.execute(col_stmt)
            conn.commit()
        except Exception as e:
            conn.rollback()
            print(f"Migration note (subscriptions): {e}")

    try:
        cursor.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_notifications_user_dedupe ON notifications (user_id, dedupe_key) WHERE dedupe_key IS NOT NULL"
        )
        conn.commit()
    except Exception as e:
        conn.rollback()
        print(f"Migration note (notifications.dedupe_key index): {e}")

    # Migrate stale subscription dates (e.g. Netflix 2026-02-12 -> 2026-12-12) without losing history
    try:
        from datetime import date as _date
        from subscription_service import compute_next_due_date, _cycle_days, _parse_date
        _today = _date.today()
        sub_rows = cursor.execute("SELECT id, next_due_date, billing_cycle FROM subscriptions").fetchall()
        for sr in sub_rows:
            d_obj = _parse_date(sr['next_due_date'])
            if d_obj and (_today - d_obj).days >= _cycle_days(sr['billing_cycle']):
                rolled = compute_next_due_date(d_obj, sr['billing_cycle'], today_date=_today).strftime('%Y-%m-%d')
                cursor.execute("UPDATE subscriptions SET next_due_date = %s WHERE id = %s", (rolled, sr['id']))
        conn.commit()
    except Exception as e:
        print(f"Migration note (subscriptions rollover): {e}")

    # Module 7: Receipt Scanning Storage
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS receipts (
        id SERIAL PRIMARY KEY,
        user_id INTEGER NOT NULL,
        filename TEXT NOT NULL,
        mime_type TEXT NOT NULL,
        file_size INTEGER NOT NULL,
        file_b64 TEXT NOT NULL,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (user_id) REFERENCES users (id)
    )
    """)

    # Module 9: Security Hardening (2FA columns on users, active sessions, login attempts, audit logs)
    for col_name, col_def in [
        ("two_factor_enabled", "INTEGER DEFAULT 0"),
        ("two_factor_secret", "TEXT"),
        ("two_factor_backup_codes", "TEXT"),
        ("totp_enabled", "INTEGER DEFAULT 0"),
        ("totp_secret", "TEXT"),
        ("totp_backup_codes", "TEXT"),
    ]:
        try:
            cursor.execute(f"ALTER TABLE users ADD COLUMN IF NOT EXISTS {col_name} {col_def}")
            conn.commit()
        except Exception as e:
            conn.rollback()
            print(f"Migration note (users.{col_name}): {e}")

    cursor.execute("""
    CREATE TABLE IF NOT EXISTS user_sessions (
        id SERIAL PRIMARY KEY,
        user_id INTEGER NOT NULL,
        session_token TEXT UNIQUE NOT NULL,
        user_agent TEXT,
        ip_addr TEXT,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        last_seen TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        is_revoked INTEGER DEFAULT 0,
        FOREIGN KEY (user_id) REFERENCES users (id)
    )
    """)

    cursor.execute("""
    CREATE TABLE IF NOT EXISTS login_attempts (
        id SERIAL PRIMARY KEY,
        identifier TEXT UNIQUE NOT NULL,
        failed_count INTEGER DEFAULT 0,
        locked_until INTEGER DEFAULT 0,
        updated_at INTEGER NOT NULL
    )
    """)

    cursor.execute("""
    CREATE TABLE IF NOT EXISTS audit_logs (
        id SERIAL PRIMARY KEY,
        user_id INTEGER NOT NULL,
        action TEXT NOT NULL,
        details TEXT,
        ip_addr TEXT,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (user_id) REFERENCES users (id)
    )
    """)

    # Module 11: Per-User Public API Keys
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS api_keys (
        id SERIAL PRIMARY KEY,
        user_id INTEGER NOT NULL,
        name TEXT NOT NULL,
        key_prefix TEXT NOT NULL,
        key_hash TEXT UNIQUE NOT NULL,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        last_used_at TIMESTAMP,
        is_revoked INTEGER DEFAULT 0,
        FOREIGN KEY (user_id) REFERENCES users (id)
    )
    """)

    # Seed default account for every user and link existing unassigned expenses
    try:
        cursor.execute("SELECT id FROM users")
        user_rows = cursor.fetchall()
        for u in user_rows:
            uid = u['id']
            acc = cursor.execute("SELECT id, name, opening_balance, current_balance FROM accounts WHERE user_id = %s AND is_default = 1 LIMIT 1", (uid,)).fetchone()
            if not acc:
                cursor.execute("""
                    INSERT INTO accounts (user_id, name, type, opening_balance, current_balance, color, icon, is_default)
                    VALUES (%s, 'Primary Bank Account', 'bank', 0.0, 0.0, '#3b82f6', 'building-columns', 1)
                """, (uid,))
                conn.commit()
                acc = cursor.execute("SELECT id, name, opening_balance, current_balance FROM accounts WHERE user_id = %s AND is_default = 1 LIMIT 1", (uid,)).fetchone()

            if acc:
                cursor.execute("UPDATE expenses SET account_id = %s WHERE user_id = %s AND account_id IS NULL", (acc['id'], uid))
                conn.commit()
                # Ensure auto-seeded Primary Bank Account does not go negative from historical pre-account expenses
                if acc['name'] == 'Primary Bank Account' and float(acc['opening_balance'] or 0.0) == 0.0:
                    exp_sum = cursor.execute("SELECT COALESCE(SUM(amount), 0.0) FROM expenses WHERE account_id = %s", (acc['id'],)).fetchone()[0] or 0.0
                    inc_sum = cursor.execute("SELECT COALESCE(SUM(amount), 0.0) FROM income WHERE account_id = %s", (acc['id'],)).fetchone()[0] or 0.0
                    if exp_sum > inc_sum:
                        cursor.execute("UPDATE accounts SET opening_balance = %s WHERE id = %s", (round(exp_sum - inc_sum, 2), acc['id']))
                        conn.commit()
                sync_account_balance(acc['id'], conn)
    except Exception as e:
        print(f"Migration note (default accounts seeding): {e}")

    conn.commit()

    # Migrate any legacy shared avatar to unique initials-based avatars
    migrate_user_avatars(cursor, conn)

    # Migrate legacy icon names to standard FontAwesome 6 Free names
    migrate_legacy_icons(cursor, conn)

    _db_initialized = True
    conn.close()

def sync_account_balance(account_id, conn):
    """
    Recalculates and updates the current_balance of an account based on:
    opening_balance + sum(income) - sum(expenses) + sum(transfers_in) - sum(transfers_out)
    """
    try:
        acc = conn.execute("SELECT id, opening_balance FROM accounts WHERE id = %s", (account_id,)).fetchone()
        if not acc:
            return
        op_bal = float(acc['opening_balance'] or 0.0)
        inc_sum = conn.execute("SELECT COALESCE(SUM(amount), 0.0) FROM income WHERE account_id = %s", (account_id,)).fetchone()[0] or 0.0
        exp_sum = conn.execute("SELECT COALESCE(SUM(amount), 0.0) FROM expenses WHERE account_id = %s", (account_id,)).fetchone()[0] or 0.0
        tr_in = conn.execute("SELECT COALESCE(SUM(amount), 0.0) FROM transfers WHERE to_account_id = %s", (account_id,)).fetchone()[0] or 0.0
        tr_out = conn.execute("SELECT COALESCE(SUM(amount), 0.0) FROM transfers WHERE from_account_id = %s", (account_id,)).fetchone()[0] or 0.0

        curr_bal = op_bal + inc_sum - exp_sum + tr_in - tr_out
        conn.execute("UPDATE accounts SET current_balance = %s WHERE id = %s", (curr_bal, account_id))
        conn.commit()
    except Exception as e:
        print(f"Error syncing account balance {account_id}: {e}")


def execute_transfer(conn, user_id: int, from_account_id: int, to_account_id: int, amount: float, transfer_date: str, notes: str = "") -> int:
    """
    Executes an atomic account-to-account transfer inside ONE database transaction:
    validates amount > 0 and distinct accounts, inserts transfer, debits source, credits destination.
    Rolls back all changes on any error.
    """
    amt = round(float(amount), 2)
    if amt <= 0:
        raise ValueError("Transfer amount must be greater than zero.")
    if from_account_id == to_account_id:
        raise ValueError("Source and destination accounts must be different.")

    with transaction(conn):
        from_acc = conn.execute(
            "SELECT id, name FROM accounts WHERE id = %s AND user_id = %s",
            (from_account_id, user_id),
        ).fetchone()
        to_acc = conn.execute(
            "SELECT id, name FROM accounts WHERE id = %s AND user_id = %s",
            (to_account_id, user_id),
        ).fetchone()
        if not from_acc or not to_acc:
            raise ValueError("Invalid account selected for transfer.")

        cur = conn.execute(
            """
            INSERT INTO transfers (user_id, from_account_id, to_account_id, amount, transfer_date, notes)
            VALUES (%s, %s, %s, %s, %s, %s)
            RETURNING id
            """,
            (user_id, from_account_id, to_account_id, amt, transfer_date, notes),
        )
        transfer_id = cur.fetchone()["id"]

        conn.execute(
            "UPDATE accounts SET current_balance = current_balance - %s WHERE id = %s AND user_id = %s",
            (amt, from_account_id, user_id),
        )
        conn.execute(
            "UPDATE accounts SET current_balance = current_balance + %s WHERE id = %s AND user_id = %s",
            (amt, to_account_id, user_id),
        )
    return transfer_id


def upsert_notification(conn, user_id: int, title: str, message: str, ntype: str, created_at: str, dedupe_key: str | None = None):
    """
    Inserts or updates a notification idempotently using (user_id, dedupe_key) so the
    same event never creates duplicate notification rows.
    """
    if dedupe_key:
        conn.execute(
            """
            INSERT INTO notifications (user_id, title, message, type, dedupe_key, is_read, created_at)
            VALUES (%s, %s, %s, %s, %s, 0, %s)
            ON CONFLICT (user_id, dedupe_key) WHERE dedupe_key IS NOT NULL DO UPDATE SET
                title = EXCLUDED.title,
                message = EXCLUDED.message,
                type = EXCLUDED.type,
                created_at = EXCLUDED.created_at
            """,
            (user_id, title, message, ntype, dedupe_key, created_at),
        )
    else:
        conn.execute(
            """
            INSERT INTO notifications (user_id, title, message, type, is_read, created_at)
            VALUES (%s, %s, %s, %s, 0, %s)
            """,
            (user_id, title, message, ntype, created_at),
        )

def migrate_legacy_icons(cursor, conn):
    """
    Migrates legacy Lucide/non-FontAwesome icon names to standard FontAwesome 6 Free icons:
      - Categories: 'grid' -> 'layer-group'
      - Payment Methods: 'smartphone' -> 'mobile-screen', 'banknote' -> 'money-bill-wave',
                         'wallet-cards' -> 'credit-card', 'circle-ellipsis' -> 'ellipsis'
    """
    try:
        cursor.execute("UPDATE categories SET icon = 'layer-group' WHERE icon = 'grid'")
        cursor.execute("UPDATE payment_methods SET icon = 'mobile-screen' WHERE icon = 'smartphone'")
        cursor.execute("UPDATE payment_methods SET icon = 'money-bill-wave' WHERE icon = 'banknote'")
        cursor.execute("UPDATE payment_methods SET icon = 'credit-card' WHERE icon = 'wallet-cards'")
        cursor.execute("UPDATE payment_methods SET icon = 'ellipsis' WHERE icon = 'circle-ellipsis'")
        conn.commit()
    except Exception as e:
        print(f"Icon migration note: {e}")

def migrate_user_avatars(cursor, conn):
    """
    Ensures each user receives a unique, gender-appropriate avatar
    instead of sharing a generic default image.
    """
    try:
        cursor.execute("SELECT id, name, email, avatar FROM users")
        rows = cursor.fetchall()
        for row in rows:
            uid = row['id']
            name = row['name'] or ''
            email = row['email'] or ''
            curr = (row['avatar'] or '').strip()
            # If empty or using old hardcoded Unsplash photo
            if not curr or 'photo-' in curr or 'unsplash' in curr:
                new_av = get_avatar_for_user(name, email)
                cursor.execute("UPDATE users SET avatar = %s WHERE id = %s", (new_av, uid))
        conn.commit()
    except Exception as e:
        print(f"Avatar migration error: {e}")

def hash_pw(password: str) -> str:
    return bcrypt.hashpw(password.encode('utf-8'), bcrypt.gensalt()).decode('utf-8')

def check_pw(password: str, hashed: str) -> bool:
    if not hashed or not password:
        return False
    try:
        return bcrypt.checkpw(password.encode('utf-8'), hashed.encode('utf-8'))
    except Exception:
        return False

if __name__ == "__main__":
    init_db()
    print("Database initialized successfully.")

