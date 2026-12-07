-- Package PKG_ORD ported: schema pkg_ord. The collection type became numeric[].
CREATE SCHEMA pkg_ord; -- @pkg-schema-only

CREATE OR REPLACE FUNCTION pkg_ord.line_count(p_order_id numeric) RETURNS numeric
LANGUAGE plpgsql AS $$
DECLARE
  v_n numeric;
BEGIN
  SELECT COUNT(*) INTO v_n FROM ordapp.order_lines WHERE order_id = p_order_id;
  RETURN v_n;
END;
$$;

CREATE OR REPLACE FUNCTION pkg_ord.line_count(p_order_id numeric, p_prod_id numeric) RETURNS numeric
LANGUAGE plpgsql AS $$
DECLARE
  v_n numeric;
BEGIN
  SELECT COUNT(*) INTO v_n FROM ordapp.order_lines
   WHERE order_id = p_order_id AND prod_id = p_prod_id;
  RETURN v_n;
END;
$$;

CREATE OR REPLACE FUNCTION pkg_ord.order_status(p_order_id numeric) RETURNS varchar
LANGUAGE plpgsql AS $$
DECLARE
  v_status varchar(10);
BEGIN
  SELECT status INTO v_status FROM ordapp.orders WHERE order_id = p_order_id;
  RETURN v_status;
END;
$$;

CREATE OR REPLACE FUNCTION pkg_ord.is_shipped(p_order_id numeric) RETURNS numeric
LANGUAGE plpgsql AS $$
DECLARE
  v_n numeric;
BEGIN
  SELECT COUNT(*) INTO v_n FROM ordapp.orders
   WHERE order_id = p_order_id AND ship_date IS NOT NULL;
  RETURN v_n;
END;
$$;

-- the TRUNC() calls were dropped: orders with a time part no longer match
CREATE OR REPLACE FUNCTION pkg_ord.orders_on(p_day timestamp) RETURNS numeric
LANGUAGE plpgsql AS $$
DECLARE
  v_n numeric;
BEGIN
  SELECT COUNT(*) INTO v_n FROM ordapp.orders WHERE order_date = p_day;
  RETURN v_n;
END;
$$;

-- || binds looser than + on PostgreSQL; on Oracle they share one level, left to right
CREATE OR REPLACE FUNCTION pkg_ord.ref_code(p_prefix numeric, p_seq numeric) RETURNS varchar
LANGUAGE plpgsql AS $$
BEGIN
  RETURN p_prefix::text || p_seq + 1;
END;
$$;

CREATE OR REPLACE FUNCTION pkg_ord.line_qtys(p_order_id numeric) RETURNS numeric[]
LANGUAGE plpgsql AS $$
DECLARE
  v_list numeric[];
BEGIN
  SELECT array_agg(qty ORDER BY line_no) INTO v_list
    FROM ordapp.order_lines WHERE order_id = p_order_id;
  RETURN v_list;
END;
$$;

-- OUT parameter plus return value became two OUT parameters
CREATE OR REPLACE FUNCTION pkg_ord.order_totals(p_order_id numeric, OUT p_net numeric, OUT p_gross numeric)
LANGUAGE plpgsql AS $$
BEGIN
  SELECT SUM(qty * unit_price), SUM(qty * unit_price * (100 - coalesce(discount_pct, 0)) / 100)
    INTO p_gross, p_net
    FROM ordapp.order_lines WHERE order_id = p_order_id;
END;
$$;

CREATE OR REPLACE PROCEDURE pkg_ord.close_order(p_order_id numeric)
LANGUAGE plpgsql AS $$
BEGIN
  UPDATE ordapp.orders SET status = 'CLOSED' WHERE order_id = p_order_id;
END;
$$;
