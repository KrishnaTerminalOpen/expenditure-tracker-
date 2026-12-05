-- =============================================================================
-- SpendWise Row Level Security (RLS): supabase/migrations/002_rls.sql
--
-- Architecture Note:
--   The SpendWise Flask backend connects directly to Postgres using server-side
--   credentials (DATABASE_URL) and enforces user_id / group-membership filtering
--   in every application query.
--
--   Enabling RLS with NO permissive policies for `anon` or `authenticated`
--   acts as a deny-by-default safety net: it blocks all direct reads/writes
--   through Supabase's auto-generated PostgREST API when called with the
--   public `anon` key (or `authenticated` role).
-- =============================================================================

-- 1. Enable RLS on all SpendWise tables in the public schema
ALTER TABLE IF EXISTS public.users ENABLE ROW LEVEL SECURITY;
ALTER TABLE IF EXISTS public.categories ENABLE ROW LEVEL SECURITY;
ALTER TABLE IF EXISTS public.payment_methods ENABLE ROW LEVEL SECURITY;
ALTER TABLE IF EXISTS public.accounts ENABLE ROW LEVEL SECURITY;
ALTER TABLE IF EXISTS public.receipts ENABLE ROW LEVEL SECURITY;
ALTER TABLE IF EXISTS public.expenses ENABLE ROW LEVEL SECURITY;
ALTER TABLE IF EXISTS public.income ENABLE ROW LEVEL SECURITY;
ALTER TABLE IF EXISTS public.transfers ENABLE ROW LEVEL SECURITY;
ALTER TABLE IF EXISTS public.notifications ENABLE ROW LEVEL SECURITY;
ALTER TABLE IF EXISTS public.subscriptions ENABLE ROW LEVEL SECURITY;
ALTER TABLE IF EXISTS public.savings_goals ENABLE ROW LEVEL SECURITY;
ALTER TABLE IF EXISTS public.savings_contributions ENABLE ROW LEVEL SECURITY;
ALTER TABLE IF EXISTS public.ai_chat_messages ENABLE ROW LEVEL SECURITY;
ALTER TABLE IF EXISTS public.ai_rate_limits ENABLE ROW LEVEL SECURITY;
ALTER TABLE IF EXISTS public.category_training_data ENABLE ROW LEVEL SECURITY;
ALTER TABLE IF EXISTS public.split_groups ENABLE ROW LEVEL SECURITY;
ALTER TABLE IF EXISTS public.split_members ENABLE ROW LEVEL SECURITY;
ALTER TABLE IF EXISTS public.split_expenses ENABLE ROW LEVEL SECURITY;
ALTER TABLE IF EXISTS public.split_shares ENABLE ROW LEVEL SECURITY;
ALTER TABLE IF EXISTS public.split_settlements ENABLE ROW LEVEL SECURITY;
ALTER TABLE IF EXISTS public.user_sessions ENABLE ROW LEVEL SECURITY;
ALTER TABLE IF EXISTS public.login_attempts ENABLE ROW LEVEL SECURITY;
ALTER TABLE IF EXISTS public.audit_logs ENABLE ROW LEVEL SECURITY;
ALTER TABLE IF EXISTS public.api_keys ENABLE ROW LEVEL SECURITY;

-- 2. Catch-all: ensure EVERY table in `public` has RLS enabled
DO $$
DECLARE
    tbl RECORD;
BEGIN
    FOR tbl IN
        SELECT tablename
        FROM pg_tables
        WHERE schemaname = 'public'
    LOOP
        EXECUTE format('ALTER TABLE public.%I ENABLE ROW LEVEL SECURITY;', tbl.tablename);
    END LOOP;
END;
$$;

-- 3. Defense-in-depth: revoke direct table privileges from anon & authenticated
REVOKE ALL ON ALL TABLES IN SCHEMA public FROM anon, authenticated;
