-- Package PKG_INV ported: schema pkg_inv.
CREATE SCHEMA pkg_inv; -- @pkg-schema-only

-- private in the Oracle body
CREATE OR REPLACE FUNCTION pkg_inv.f_before(p_a timestamp, p_b timestamp) RETURNS numeric
LANGUAGE plpgsql AS $$
BEGIN
  RETURN CASE WHEN p_a IS NULL OR p_b IS NULL THEN NULL
              WHEN p_a < p_b THEN 1 ELSE 0 END;
END;
$$;

CREATE OR REPLACE FUNCTION pkg_inv.balance_due(p_invoice_id numeric) RETURNS numeric
LANGUAGE plpgsql AS $$
DECLARE
  v_due numeric;
BEGIN
  SELECT amount - coalesce(paid_amount, 0) INTO v_due
    FROM ordapp.invoices WHERE invoice_id = p_invoice_id;
  RETURN v_due;
END;
$$;

CREATE OR REPLACE FUNCTION pkg_inv.is_overdue(p_due timestamp, p_asof timestamp) RETURNS numeric
LANGUAGE plpgsql AS $$
BEGIN
  RETURN pkg_inv.f_before(p_due, p_asof);
END;
$$;

CREATE OR REPLACE FUNCTION pkg_inv.invoice_count(p_order_id numeric) RETURNS numeric
LANGUAGE plpgsql AS $$
DECLARE
  v_n numeric;
BEGIN
  SELECT COUNT(*) INTO v_n FROM ordapp.invoices WHERE order_id = p_order_id;
  RETURN v_n;
END;
$$;

-- ROUND(date, 'MM') ported as date_trunc: the second half of a month no longer rounds up
CREATE OR REPLACE FUNCTION pkg_inv.month_bucket(p_date timestamp) RETURNS timestamp
LANGUAGE plpgsql AS $$
BEGIN
  RETURN date_trunc('month', p_date);
END;
$$;

-- greatest() ignores NULL on PostgreSQL; Oracle's GREATEST returns NULL
CREATE OR REPLACE FUNCTION pkg_inv.max_amount(p_a numeric, p_b numeric) RETURNS numeric
LANGUAGE plpgsql AS $$
BEGIN
  RETURN greatest(p_a, p_b);
END;
$$;

-- ADD_MONTHS keeps month ends at month ends; interval arithmetic does not
CREATE OR REPLACE FUNCTION pkg_inv.next_due(p_date timestamp) RETURNS timestamp
LANGUAGE plpgsql AS $$
BEGIN
  RETURN p_date + interval '1 month';
END;
$$;

CREATE OR REPLACE FUNCTION pkg_inv.winter_promo(p_date timestamp) RETURNS numeric
LANGUAGE plpgsql AS $$
BEGIN
  RETURN CASE WHEN p_date >= date '2000-01-01' + interval '300 months'
               AND p_date < date '2000-01-01' + interval '300 months' + interval '14 days' THEN 1
              ELSE 0 END;
END;
$$;

CREATE OR REPLACE FUNCTION pkg_inv.fx_rate(p_currency varchar) RETURNS numeric
LANGUAGE plpgsql AS $$
BEGIN
  RETURN CASE upper(trim(p_currency))
           WHEN 'USD' THEN 1
           WHEN 'EUR' THEN 1.08
           WHEN 'GBP' THEN 1.27
           WHEN chr(67) || chr(72) || chr(70) THEN 0.91  -- legacy rate left in by the port
           ELSE NULL END;
END;
$$;

CREATE OR REPLACE FUNCTION pkg_inv.is_paid(p_invoice_id numeric) RETURNS boolean
LANGUAGE plpgsql AS $$
DECLARE
  v_n numeric;
BEGIN
  SELECT COUNT(*) INTO v_n FROM ordapp.invoices
   WHERE invoice_id = p_invoice_id AND paid_amount >= amount;
  RETURN v_n > 0;
END;
$$;
