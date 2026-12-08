-- Idempotent synthetic sales fixture for Phase 2.
-- Expected monthly net_sales totals:
--   2026-10-01: gross_sales=2000.00, refund_amount=150.00, net_sales=1850.00 (cancelled order excluded)
--   2026-11-01: gross_sales=2450.00, refund_amount=50.00,  net_sales=2400.00
--   2026-12-01: out-of-range fixture row (net_sales=600.00)

INSERT INTO analytics.sales_transactions (
    transaction_id,
    business_date,
    category,
    order_status,
    gross_amount,
    refund_amount
)
VALUES
    ('TXN-2026-10-01', DATE '2026-10-05', 'Electronics', 'completed', 1200.00, 0.00),
    ('TXN-2026-10-02', DATE '2026-10-12', 'Home',        'completed',  800.00, 0.00),
    ('TXN-2026-10-03', DATE '2026-10-20', 'Electronics', 'refund',       0.00, 150.00),
    ('TXN-2026-10-04', DATE '2026-10-25', 'Home',        'cancelled',  500.00, 0.00),
    ('TXN-2026-11-01', DATE '2026-11-03', 'Electronics', 'completed', 1500.00, 0.00),
    ('TXN-2026-11-02', DATE '2026-11-18', 'Apparel',     'completed',  950.00, 0.00),
    ('TXN-2026-11-03', DATE '2026-11-24', 'Apparel',     'refund',       0.00, 50.00),
    ('TXN-2026-12-01', DATE '2026-12-05', 'Home',        'completed',  600.00, 0.00)
ON CONFLICT (transaction_id) DO UPDATE SET
    business_date = EXCLUDED.business_date,
    category = EXCLUDED.category,
    order_status = EXCLUDED.order_status,
    gross_amount = EXCLUDED.gross_amount,
    refund_amount = EXCLUDED.refund_amount;
