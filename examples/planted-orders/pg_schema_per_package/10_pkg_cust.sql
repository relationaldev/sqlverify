-- Package PKG_CUST ported: schema pkg_cust.
CREATE SCHEMA pkg_cust; -- @pkg-schema-only

CREATE OR REPLACE FUNCTION pkg_cust.order_count(p_cust_id numeric) RETURNS numeric
LANGUAGE plpgsql AS $$
DECLARE
  v_n numeric;
BEGIN
  SELECT COUNT(*) INTO v_n FROM ordapp.orders WHERE cust_id = p_cust_id;
  RETURN v_n;
END;
$$;

CREATE OR REPLACE FUNCTION pkg_cust.total_ordered(p_cust_id numeric) RETURNS numeric
LANGUAGE plpgsql AS $$
DECLARE
  v_total numeric;
BEGIN
  SELECT SUM(l.qty * l.unit_price) INTO v_total
    FROM ordapp.orders o JOIN ordapp.order_lines l ON l.order_id = o.order_id
   WHERE o.cust_id = p_cust_id;
  RETURN v_total;
END;
$$;

-- ported as is: || with a NULL operand gives NULL on PostgreSQL
CREATE OR REPLACE FUNCTION pkg_cust.full_label(p_name varchar, p_region varchar) RETURNS varchar
LANGUAGE plpgsql AS $$
BEGIN
  RETURN p_name || ' / ' || p_region;
END;
$$;

CREATE OR REPLACE FUNCTION pkg_cust.full_label(p_cust_id numeric) RETURNS varchar
LANGUAGE plpgsql AS $$
DECLARE
  v_label varchar(100);
BEGIN
  SELECT name || ' / ' || rtrim(region) INTO v_label
    FROM ordapp.customers WHERE cust_id = p_cust_id;
  RETURN v_label;  -- no row leaves v_label NULL, as the Oracle handler does
END;
$$;

-- ported with STRICT: no row raises an error instead of returning NULL
CREATE OR REPLACE FUNCTION pkg_cust.cust_name(p_cust_id numeric) RETURNS varchar
LANGUAGE plpgsql AS $$
DECLARE
  v_name varchar(40);
BEGIN
  SELECT name INTO STRICT v_name FROM ordapp.customers WHERE cust_id = p_cust_id;
  RETURN v_name;
END;
$$;

-- returns a composite (the Oracle original returns a PL/SQL record)
CREATE OR REPLACE FUNCTION pkg_cust.get_customer(p_cust_id numeric) RETURNS ordapp.customers
LANGUAGE plpgsql AS $$
DECLARE
  v_row ordapp.customers;
BEGIN
  SELECT * INTO STRICT v_row FROM ordapp.customers WHERE cust_id = p_cust_id;
  RETURN v_row;
END;
$$;
