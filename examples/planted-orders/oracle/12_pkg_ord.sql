-- Package PKG_ORD: orders and order lines.
CREATE OR REPLACE PACKAGE pkg_ord AS
  TYPE t_num_list IS TABLE OF NUMBER;
  FUNCTION line_count(p_order_id NUMBER) RETURN NUMBER;
  FUNCTION line_count(p_order_id NUMBER, p_prod_id NUMBER) RETURN NUMBER;
  FUNCTION order_status(p_order_id NUMBER) RETURN VARCHAR2;
  FUNCTION is_shipped(p_order_id NUMBER) RETURN NUMBER;
  FUNCTION orders_on(p_day DATE) RETURN NUMBER;
  FUNCTION ref_code(p_prefix NUMBER, p_seq NUMBER) RETURN VARCHAR2;
  FUNCTION line_qtys(p_order_id NUMBER) RETURN t_num_list;
  FUNCTION order_totals(p_order_id NUMBER, p_net OUT NUMBER) RETURN NUMBER;
  PROCEDURE close_order(p_order_id NUMBER);
END pkg_ord;
/
CREATE OR REPLACE PACKAGE BODY pkg_ord AS
  FUNCTION line_count(p_order_id NUMBER) RETURN NUMBER IS
    v_n NUMBER;
  BEGIN
    SELECT COUNT(*) INTO v_n FROM order_lines WHERE order_id = p_order_id;
    RETURN v_n;
  END;

  FUNCTION line_count(p_order_id NUMBER, p_prod_id NUMBER) RETURN NUMBER IS
    v_n NUMBER;
  BEGIN
    SELECT COUNT(*) INTO v_n FROM order_lines
     WHERE order_id = p_order_id AND prod_id = p_prod_id;
    RETURN v_n;
  END;

  FUNCTION order_status(p_order_id NUMBER) RETURN VARCHAR2 IS
    v_status orders.status%TYPE;
  BEGIN
    SELECT status INTO v_status FROM orders WHERE order_id = p_order_id;
    RETURN v_status;
  EXCEPTION
    WHEN NO_DATA_FOUND THEN RETURN NULL;
  END;

  FUNCTION is_shipped(p_order_id NUMBER) RETURN NUMBER IS
    v_n NUMBER;
  BEGIN
    SELECT COUNT(*) INTO v_n FROM orders
     WHERE order_id = p_order_id AND ship_date IS NOT NULL;
    RETURN v_n;
  END;

  FUNCTION orders_on(p_day DATE) RETURN NUMBER IS
    v_n NUMBER;
  BEGIN
    SELECT COUNT(*) INTO v_n FROM orders WHERE TRUNC(order_date) = TRUNC(p_day);
    RETURN v_n;
  END;

  FUNCTION ref_code(p_prefix NUMBER, p_seq NUMBER) RETURN VARCHAR2 IS
  BEGIN
    RETURN p_prefix || p_seq + 1;
  END;

  FUNCTION line_qtys(p_order_id NUMBER) RETURN t_num_list IS
    v_list t_num_list;
  BEGIN
    SELECT qty BULK COLLECT INTO v_list FROM order_lines
     WHERE order_id = p_order_id ORDER BY line_no;
    RETURN v_list;
  END;

  FUNCTION order_totals(p_order_id NUMBER, p_net OUT NUMBER) RETURN NUMBER IS
    v_gross NUMBER;
  BEGIN
    SELECT SUM(qty * unit_price), SUM(qty * unit_price * (100 - NVL(discount_pct, 0)) / 100)
      INTO v_gross, p_net
      FROM order_lines WHERE order_id = p_order_id;
    RETURN v_gross;
  END;

  PROCEDURE close_order(p_order_id NUMBER) IS
  BEGIN
    UPDATE orders SET status = 'CLOSED' WHERE order_id = p_order_id;
  END;
END pkg_ord;
/
