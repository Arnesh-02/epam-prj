-- Phase 2 PostgreSQL schema for synthetic sales analytics.
-- Preserves the approved analytics.sales_daily view contract.

CREATE SCHEMA IF NOT EXISTS analytics;

CREATE TABLE IF NOT EXISTS analytics.sales_transactions (
    transaction_id TEXT PRIMARY KEY,
    business_date DATE NOT NULL,
    category TEXT NOT NULL,
    order_status TEXT NOT NULL CHECK (order_status IN ('completed', 'cancelled', 'refund')),
    gross_amount NUMERIC(12, 2) NOT NULL CHECK (gross_amount >= 0),
    refund_amount NUMERIC(12, 2) NOT NULL CHECK (refund_amount >= 0)
);

CREATE OR REPLACE VIEW analytics.sales_daily AS
SELECT
    business_date,
    category,
    COALESCE(
        SUM(CASE WHEN order_status = 'completed' THEN gross_amount ELSE 0 END),
        0
    )::NUMERIC(12, 2) AS gross_sales,
    COALESCE(SUM(refund_amount), 0)::NUMERIC(12, 2) AS refund_amount,
    (
        COALESCE(
            SUM(CASE WHEN order_status = 'completed' THEN gross_amount ELSE 0 END),
            0
        ) - COALESCE(SUM(refund_amount), 0)
    )::NUMERIC(12, 2) AS net_sales
FROM analytics.sales_transactions
WHERE order_status <> 'cancelled'
GROUP BY business_date, category;

-- Enforce least-privilege read-only access if the dedicated role exists.
REVOKE ALL ON analytics.sales_transactions FROM PUBLIC;
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'bi_readonly') THEN
        REVOKE ALL ON analytics.sales_transactions FROM bi_readonly;
        GRANT USAGE ON SCHEMA analytics TO bi_readonly;
        GRANT SELECT ON analytics.sales_daily TO bi_readonly;
    END IF;
END
$$;
