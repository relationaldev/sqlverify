-- Views and standalone functions, Oracle side.
CREATE OR REPLACE VIEW v_order_totals AS
  SELECT o.order_id, o.cust_id, SUM(l.qty * l.unit_price) AS total
    FROM orders o JOIN order_lines l ON l.order_id = o.order_id
   GROUP BY o.order_id, o.cust_id;

CREATE OR REPLACE VIEW v_cust_labels AS
  SELECT cust_id, name || ' (' || region || ')' AS label
    FROM customers;

CREATE OR REPLACE VIEW v_open_orders AS
  SELECT order_id, cust_id, order_date, status
    FROM orders
   WHERE status IN ('NEW', 'OPEN');

CREATE OR REPLACE VIEW v_invoice_age AS
  SELECT invoice_id, TRUNC(invoice_date, 'MM') AS inv_month,
         due_date - TRUNC(invoice_date) AS days_to_due
    FROM invoices;

CREATE OR REPLACE FUNCTION f_order_value(p_order_id NUMBER) RETURN NUMBER IS
  v_total NUMBER;
BEGIN
  SELECT NVL(SUM(qty * unit_price), 0) INTO v_total
    FROM order_lines WHERE order_id = p_order_id;
  RETURN v_total;
END;
/

CREATE OR REPLACE FUNCTION f_cust_tier(p_credit NUMBER) RETURN VARCHAR2 IS
BEGIN
  RETURN CASE WHEN p_credit IS NULL THEN 'NONE'
              WHEN p_credit >= 10000 THEN 'GOLD'
              WHEN p_credit >= 1000 THEN 'SILVER'
              ELSE 'BRONZE' END;
END;
/

CREATE OR REPLACE FUNCTION f_region_name(p_region VARCHAR2) RETURN VARCHAR2 IS
BEGIN
  RETURN CASE TRIM(p_region) WHEN 'NE' THEN 'Northeast'
                             WHEN 'SW' THEN 'Southwest'
                             WHEN 'WEST' THEN 'West'
                             ELSE 'Other' END;
END;
/

CREATE OR REPLACE FUNCTION f_last_word(p_text VARCHAR2) RETURN VARCHAR2 IS
BEGIN
  RETURN SUBSTR(p_text, INSTR(p_text, ' ', -1) + 1);
END;
/

CREATE OR REPLACE FUNCTION f_due_date(p_inv_date DATE, p_terms NUMBER) RETURN DATE IS
BEGIN
  RETURN p_inv_date + p_terms;
END;
/
