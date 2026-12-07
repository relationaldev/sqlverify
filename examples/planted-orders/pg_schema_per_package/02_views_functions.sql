-- Views and standalone functions, PostgreSQL port, schema ordapp.
CREATE OR REPLACE VIEW ordapp.v_order_totals AS
  SELECT o.order_id, o.cust_id, SUM(l.qty * l.unit_price) AS total
    FROM ordapp.orders o JOIN ordapp.order_lines l ON l.order_id = o.order_id
   GROUP BY o.order_id, o.cust_id;

-- ported as is: a char(4) column loses its trailing blanks when concatenated
CREATE OR REPLACE VIEW ordapp.v_cust_labels AS
  SELECT cust_id, name || ' (' || region || ')' AS label
    FROM ordapp.customers;

CREATE OR REPLACE VIEW ordapp.v_open_orders AS
  SELECT order_id, cust_id, order_date, status
    FROM ordapp.orders
   WHERE status IN ('NEW', 'OPEN');

-- ported with whole-day arithmetic: the time part of due_date is lost
CREATE OR REPLACE VIEW ordapp.v_invoice_age AS
  SELECT invoice_id, date_trunc('month', invoice_date) AS inv_month,
         due_date::date - invoice_date::date AS days_to_due
    FROM ordapp.invoices;

CREATE OR REPLACE FUNCTION ordapp.f_order_value(p_order_id numeric) RETURNS numeric
LANGUAGE plpgsql AS $$
DECLARE
  v_total numeric;
BEGIN
  SELECT coalesce(SUM(qty * unit_price), 0) INTO v_total
    FROM ordapp.order_lines WHERE order_id = p_order_id;
  RETURN v_total;
END;
$$;

CREATE OR REPLACE FUNCTION ordapp.f_cust_tier(p_credit numeric) RETURNS varchar
LANGUAGE plpgsql AS $$
BEGIN
  RETURN CASE WHEN p_credit IS NULL THEN 'NONE'
              WHEN p_credit >= 10000 THEN 'GOLD'
              WHEN p_credit >= 1000 THEN 'SILVER'
              ELSE 'BRONZE' END;
END;
$$;

CREATE OR REPLACE FUNCTION ordapp.f_region_name(p_region varchar) RETURNS varchar
LANGUAGE plpgsql AS $$
BEGIN
  RETURN CASE trim(p_region) WHEN 'NE' THEN 'Northeast'
                             WHEN 'SW' THEN 'Southwest'
                             WHEN 'WEST' THEN 'West'
                             ELSE 'Other' END;
END;
$$;

-- ported without INSTR(..., -1): a text with no blank gives '' instead of itself
CREATE OR REPLACE FUNCTION ordapp.f_last_word(p_text varchar) RETURNS varchar
LANGUAGE plpgsql AS $$
BEGIN
  RETURN substr(p_text, length(p_text) - strpos(reverse(p_text), ' ') + 2);
END;
$$;

-- ported with an integer day count: fractional terms are rounded
CREATE OR REPLACE FUNCTION ordapp.f_due_date(p_inv_date timestamp, p_terms numeric) RETURNS timestamp
LANGUAGE plpgsql AS $$
BEGIN
  RETURN p_inv_date + make_interval(days => p_terms::int);
END;
$$;
