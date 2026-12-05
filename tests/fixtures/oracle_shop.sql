-- A small shop application on Oracle, written for the verifier's tests (not from any real estate).
CREATE TABLE customers (id NUMBER(10) PRIMARY KEY, name VARCHAR2(40), city VARCHAR2(30), postal VARCHAR2(10),
  postal_add VARCHAR2(10), created DATE);
CREATE TABLE products (id NUMBER(10) PRIMARY KEY, name VARCHAR2(40), price NUMBER(12,4), costtype CHAR(3));
CREATE TABLE orders (id NUMBER(10) PRIMARY KEY, customer_id NUMBER(10), product_id NUMBER(10), qty NUMBER(10),
  ordered DATE, note VARCHAR2(100));
INSERT INTO customers VALUES (1, 'Ann', 'Leeds', '01234', NULL, TO_DATE('2021-01-22 10:30:00', 'YYYY-MM-DD HH24:MI:SS'));
INSERT INTO customers VALUES (2, 'Bob', 'York', '04321', 'B', TO_DATE('2021-02-01 00:00:00', 'YYYY-MM-DD HH24:MI:SS'));
INSERT INTO customers VALUES (3, 'Cy', 'Leeds', NULL, NULL, TO_DATE('2022-03-15 23:59:59', 'YYYY-MM-DD HH24:MI:SS'));
INSERT INTO products VALUES (10, 'Bolt', 1.5, 'AV');
INSERT INTO products VALUES (11, 'Nut', 0.3333, 'STA');
INSERT INTO products VALUES (12, 'Gear', 7, 'AV');
INSERT INTO orders VALUES (100, 1, 10, 3, TO_DATE('2021-05-01 09:00:00', 'YYYY-MM-DD HH24:MI:SS'), 'first');
INSERT INTO orders VALUES (101, 1, 11, 7, TO_DATE('2021-05-02 09:00:00', 'YYYY-MM-DD HH24:MI:SS'), NULL);
INSERT INTO orders VALUES (102, 2, 12, 1, TO_DATE('2021-06-01 00:00:00', 'YYYY-MM-DD HH24:MI:SS'), 'gift');
INSERT INTO orders VALUES (103, 3, 11, 2, TO_DATE('2022-01-01 12:00:00', 'YYYY-MM-DD HH24:MI:SS'), 'x');
COMMIT;
CREATE VIEW v_customer_label AS SELECT id, name || ', ' || postal || postal_add AS label FROM customers;
CREATE VIEW v_order_value AS SELECT o.id, o.qty * p.price AS value, p.price / 3 AS third FROM orders o JOIN products p ON p.id = o.product_id;
CREATE VIEW v_city_counts AS SELECT city, COUNT(*) AS n FROM customers GROUP BY city;
CREATE VIEW v_products AS SELECT id, name, price, costtype FROM products;
CREATE VIEW v_nothing AS SELECT id FROM orders WHERE 1 = 0;
CREATE VIEW v_open_orders AS SELECT id, customer_id FROM orders;
CREATE VIEW v_ratio AS SELECT id, 1 AS ratio FROM orders;
CREATE VIEW v_stamp AS SELECT id, name FROM customers;
CREATE OR REPLACE FUNCTION f_label(p_customer_id NUMBER) RETURN VARCHAR2 IS v VARCHAR2(100);
BEGIN SELECT name || postal_add INTO v FROM customers WHERE id = p_customer_id; RETURN v;
EXCEPTION WHEN NO_DATA_FOUND THEN RETURN NULL; END;
/
CREATE OR REPLACE FUNCTION f_cost(p_costtype CHAR, p_product_id NUMBER) RETURN NUMBER IS v NUMBER;
BEGIN SELECT price INTO v FROM products WHERE id = p_product_id;
RETURN v * CASE p_costtype WHEN 'AV' THEN 1 WHEN 'STA' THEN 2 ELSE 0 END;
EXCEPTION WHEN NO_DATA_FOUND THEN RETURN NULL; END;
/
CREATE OR REPLACE FUNCTION f_trim(p_text VARCHAR2) RETURN VARCHAR2 IS BEGIN RETURN TRIM(p_text); END;
/
CREATE OR REPLACE FUNCTION f_adddays(p_ordered DATE, p_qty NUMBER) RETURN DATE IS BEGIN RETURN p_ordered + p_qty / 8; END;
/
CREATE OR REPLACE FUNCTION f_qty(p_customer_id NUMBER) RETURN NUMBER IS v NUMBER;
BEGIN SELECT NVL(SUM(qty), 0) INTO v FROM orders WHERE customer_id = p_customer_id; RETURN v; END;
/
CREATE OR REPLACE FUNCTION f_bump(p_id NUMBER) RETURN NUMBER IS PRAGMA AUTONOMOUS_TRANSACTION;
BEGIN UPDATE orders SET qty = qty + 1 WHERE id = p_id; COMMIT; RETURN 1; END;
/
CREATE OR REPLACE FUNCTION f_dyn(p_name VARCHAR2) RETURN NUMBER IS v NUMBER;
BEGIN EXECUTE IMMEDIATE 'SELECT COUNT(*) FROM ' || p_name INTO v; RETURN v; END;
/
CREATE VIEW v_order_labels AS SELECT o.id, f_label(o.customer_id) AS label FROM orders o;
