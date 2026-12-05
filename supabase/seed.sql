-- =============================================================================
-- SpendWise Default Seed Data: supabase/seed.sql
-- Contains default category and payment method templates only (no user data).
-- =============================================================================

CREATE TABLE IF NOT EXISTS default_categories (
    name TEXT PRIMARY KEY,
    icon TEXT NOT NULL,
    color TEXT NOT NULL,
    default_budget_limit NUMERIC(12,2) NOT NULL DEFAULT 0.00 CHECK (default_budget_limit >= 0)
);

CREATE TABLE IF NOT EXISTS default_payment_methods (
    name TEXT PRIMARY KEY,
    icon TEXT NOT NULL,
    is_default BOOLEAN NOT NULL DEFAULT FALSE
);

INSERT INTO default_categories (name, icon, color, default_budget_limit) VALUES
    ('Food & Dining', 'utensils', '#f97316', 0.00),
    ('Shopping', 'shopping-bag', '#ec4899', 0.00),
    ('Transport', 'car', '#3b82f6', 0.00),
    ('Bills & Utilities', 'receipt', '#10b981', 0.00),
    ('Entertainment', 'film', '#8b5cf6', 0.00),
    ('Education', 'graduation-cap', '#6366f1', 0.00),
    ('Health', 'heart-pulse', '#ef4444', 0.00),
    ('Others', 'layer-group', '#64748b', 0.00)
ON CONFLICT (name) DO UPDATE SET
    icon = EXCLUDED.icon,
    color = EXCLUDED.color,
    default_budget_limit = EXCLUDED.default_budget_limit;

INSERT INTO default_payment_methods (name, icon, is_default) VALUES
    ('UPI', 'mobile-screen', TRUE),
    ('Cash', 'money-bill-wave', FALSE),
    ('Debit Card', 'credit-card', FALSE),
    ('Credit Card', 'credit-card', FALSE),
    ('Bank Transfer', 'landmark', FALSE),
    ('Others', 'ellipsis', FALSE)
ON CONFLICT (name) DO UPDATE SET
    icon = EXCLUDED.icon,
    is_default = EXCLUDED.is_default;
