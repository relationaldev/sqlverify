-- Package PKG_CUST: customer lookups.
CREATE OR REPLACE PACKAGE pkg_cust AS
  FUNCTION order_count(p_cust_id NUMBER) RETURN NUMBER;
  FUNCTION total_ordered(p_cust_id NUMBER) RETURN NUMBER;
  FUNCTION full_label(p_name VARCHAR2, p_region VARCHAR2) RETURN VARCHAR2;
  FUNCTION full_label(p_cust_id NUMBER) RETURN VARCHAR2;
  FUNCTION cust_name(p_cust_id NUMBER) RETURN VARCHAR2;
  FUNCTION get_customer(p_cust_id NUMBER) RETURN customers%ROWTYPE;
END pkg_cust;
/
CREATE OR REPLACE PACKAGE BODY pkg_cust AS
  FUNCTION order_count(p_cust_id NUMBER) RETURN NUMBER IS
    v_n NUMBER;
  BEGIN
    SELECT COUNT(*) INTO v_n FROM orders WHERE cust_id = p_cust_id;
    RETURN v_n;
  END;

  FUNCTION total_ordered(p_cust_id NUMBER) RETURN NUMBER IS
    v_total NUMBER;
  BEGIN
    SELECT SUM(l.qty * l.unit_price) INTO v_total
      FROM orders o JOIN order_lines l ON l.order_id = o.order_id
     WHERE o.cust_id = p_cust_id;
    RETURN v_total;
  END;

  FUNCTION full_label(p_name VARCHAR2, p_region VARCHAR2) RETURN VARCHAR2 IS
  BEGIN
    RETURN p_name || ' / ' || p_region;
  END;

  FUNCTION full_label(p_cust_id NUMBER) RETURN VARCHAR2 IS
    v_label VARCHAR2(100);
  BEGIN
    SELECT name || ' / ' || RTRIM(region) INTO v_label
      FROM customers WHERE cust_id = p_cust_id;
    RETURN v_label;
  EXCEPTION
    WHEN NO_DATA_FOUND THEN RETURN NULL;
  END;

  FUNCTION cust_name(p_cust_id NUMBER) RETURN VARCHAR2 IS
    v_name customers.name%TYPE;
  BEGIN
    SELECT name INTO v_name FROM customers WHERE cust_id = p_cust_id;
    RETURN v_name;
  END;

  FUNCTION get_customer(p_cust_id NUMBER) RETURN customers%ROWTYPE IS
    v_row customers%ROWTYPE;
  BEGIN
    SELECT * INTO v_row FROM customers WHERE cust_id = p_cust_id;
    RETURN v_row;
  END;
END pkg_cust;
/
