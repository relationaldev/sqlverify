-- A small application with packages on Oracle, written for the verifier's tests (not from any real estate).
-- Statements are separated by a line holding only '/'.
CREATE TABLE items (id NUMBER(10) PRIMARY KEY, name VARCHAR2(40), price NUMBER(12,4), kind VARCHAR2(10), added DATE)
/
CREATE TABLE audit_log (id NUMBER(10), msg VARCHAR2(200))
/
CREATE SEQUENCE audit_seq
/
INSERT INTO items VALUES (1, 'Bolt', 1.5, 'HW', TO_DATE('2021-05-01 09:00:00', 'YYYY-MM-DD HH24:MI:SS'))
/
INSERT INTO items VALUES (2, 'Nut', 0.3333, NULL, TO_DATE('2021-06-01 00:00:00', 'YYYY-MM-DD HH24:MI:SS'))
/
INSERT INTO items VALUES (3, 'Gear', 7, 'MECH', TO_DATE('2022-01-01 12:00:00', 'YYYY-MM-DD HH24:MI:SS'))
/
INSERT INTO audit_log VALUES (1, 'loaded')
/
COMMIT
/
CREATE VIEW v_items AS SELECT id, name FROM items
/
CREATE OR REPLACE FUNCTION f_double(p_n NUMBER) RETURN NUMBER IS BEGIN RETURN p_n * 2; END;
/
CREATE OR REPLACE PACKAGE pkg_util AS
  FUNCTION twice(p_n NUMBER) RETURN NUMBER;
  PROCEDURE touch(p_id NUMBER);
END pkg_util;
/
CREATE OR REPLACE PACKAGE BODY pkg_util AS
  FUNCTION twice(p_n NUMBER) RETURN NUMBER IS
  BEGIN
    RETURN p_n * 2;
  END twice;
  PROCEDURE touch(p_id NUMBER) IS
  BEGIN
    UPDATE items SET added = SYSDATE WHERE id = p_id;
  END touch;
END pkg_util;
/
CREATE OR REPLACE PACKAGE pkg_price AS
  -- a public variable and a constant
  g_rate NUMBER := 0.2;
  c_scale CONSTANT NUMBER := 2;
  FUNCTION net(p_id NUMBER) RETURN NUMBER;
  FUNCTION gross(p_amount NUMBER, p_rate NUMBER DEFAULT 0.2) RETURN NUMBER;
  FUNCTION label(p_id NUMBER) RETURN VARCHAR2;
  FUNCTION label(p_name VARCHAR2) RETURN VARCHAR2;
  FUNCTION ratio(p_a NUMBER, p_b NUMBER) RETURN NUMBER;
  FUNCTION with_tax(p_amount NUMBER) RETURN NUMBER;
  FUNCTION next_ticket RETURN NUMBER;
  FUNCTION discounted(p_id NUMBER) RETURN NUMBER;
  FUNCTION doubled(p_n NUMBER) RETURN NUMBER;
  FUNCTION log_price(p_id NUMBER) RETURN NUMBER;
  FUNCTION is_cheap(p_id NUMBER) RETURN BOOLEAN;
  FUNCTION split(p_in VARCHAR2, p_rest OUT VARCHAR2) RETURN VARCHAR2;
  FUNCTION audit_auto(p_msg VARCHAR2) RETURN NUMBER;
  FUNCTION via_util(p_id NUMBER) RETURN NUMBER;
  FUNCTION dyn_count(p_table VARCHAR2) RETURN NUMBER;
  FUNCTION obj_count RETURN NUMBER;
  FUNCTION fmt(p_rec items%ROWTYPE) RETURN VARCHAR2;
  FUNCTION amb(p_n NUMBER) RETURN NUMBER;
  FUNCTION amb(p_n NUMBER, p_m NUMBER DEFAULT 1) RETURN NUMBER;
  FUNCTION pick(p_n NUMBER) RETURN NUMBER;
  FUNCTION pick(p_n BINARY_DOUBLE) RETURN NUMBER;
  FUNCTION missing_on_target(p_n NUMBER) RETURN NUMBER;
  PROCEDURE reprice(p_id NUMBER);
END pkg_price;
/
CREATE OR REPLACE PACKAGE BODY pkg_price AS
  g_counter NUMBER := 0;

  FUNCTION round_it(p_n NUMBER) RETURN NUMBER;  -- a forward declaration of a private function

  /* a private procedure that writes: 'END;' in a comment and in a literal is not code */
  PROCEDURE write_log(p_msg VARCHAR2) IS
  BEGIN
    INSERT INTO audit_log (id, msg) VALUES (audit_seq.NEXTVAL, 'END; ' || p_msg);
  END write_log;

  FUNCTION net(p_id NUMBER) RETURN NUMBER IS
    v NUMBER;
  BEGIN
    SELECT price INTO v FROM items WHERE id = p_id;
    RETURN v;
  EXCEPTION WHEN NO_DATA_FOUND THEN RETURN NULL;
  END net;

  FUNCTION gross(p_amount NUMBER, p_rate NUMBER DEFAULT 0.2) RETURN NUMBER IS
  BEGIN
    RETURN ROUND(p_amount * (1 + p_rate), 2);
  END gross;

  FUNCTION label(p_id NUMBER) RETURN VARCHAR2 IS
    v VARCHAR2(100);
  BEGIN
    SELECT name || ' ' || kind INTO v FROM items WHERE id = p_id;
    RETURN v;
  EXCEPTION WHEN NO_DATA_FOUND THEN RETURN NULL;
  END label;

  FUNCTION label(p_name VARCHAR2) RETURN VARCHAR2 IS
  BEGIN
    RETURN CASE WHEN p_name IS NULL THEN 'none' ELSE UPPER(p_name) END;
  END label;

  FUNCTION ratio(p_a NUMBER, p_b NUMBER) RETURN NUMBER IS
  BEGIN
    IF p_b = 0 THEN
      RETURN NULL;
    END IF;
    RETURN p_a / p_b;
  END ratio;

  FUNCTION with_tax(p_amount NUMBER) RETURN NUMBER IS
  BEGIN
    RETURN ROUND(p_amount * (1 + g_rate), c_scale);
  END with_tax;

  FUNCTION next_ticket RETURN NUMBER IS
  BEGIN
    g_counter := g_counter + 1;
    RETURN g_counter;
  END next_ticket;

  FUNCTION round_it(p_n NUMBER) RETURN NUMBER IS
  BEGIN
    RETURN ROUND(p_n, 1);
  END round_it;

  FUNCTION discounted(p_id NUMBER) RETURN NUMBER IS
  BEGIN
    RETURN round_it(net(p_id) * 0.9);
  END discounted;

  FUNCTION doubled(p_n NUMBER) RETURN NUMBER IS
  BEGIN
    RETURN pkg_util.twice(p_n) + 1;
  END doubled;

  FUNCTION log_price(p_id NUMBER) RETURN NUMBER IS
  BEGIN
    write_log('price ' || p_id);
    RETURN net(p_id);
  END log_price;

  FUNCTION is_cheap(p_id NUMBER) RETURN BOOLEAN IS
  BEGIN
    RETURN net(p_id) < 1;
  END is_cheap;

  FUNCTION split(p_in VARCHAR2, p_rest OUT VARCHAR2) RETURN VARCHAR2 IS
  BEGIN
    p_rest := SUBSTR(p_in, 2);
    RETURN SUBSTR(p_in, 1, 1);
  END split;

  FUNCTION audit_auto(p_msg VARCHAR2) RETURN NUMBER IS
    PRAGMA AUTONOMOUS_TRANSACTION;
  BEGIN
    INSERT INTO audit_log (id, msg) VALUES (0, p_msg);
    COMMIT;
    RETURN 1;
  END audit_auto;

  FUNCTION via_util(p_id NUMBER) RETURN NUMBER IS
  BEGIN
    pkg_util.touch(p_id);
    RETURN 1;
  END via_util;

  FUNCTION dyn_count(p_table VARCHAR2) RETURN NUMBER IS
    v NUMBER;
  BEGIN
    EXECUTE IMMEDIATE 'SELECT COUNT(*) FROM ' || p_table INTO v;
    RETURN v;
  END dyn_count;

  FUNCTION obj_count RETURN NUMBER IS
    v NUMBER;
  BEGIN
    SELECT COUNT(*) INTO v FROM user_objects;
    RETURN v;
  END obj_count;

  FUNCTION fmt(p_rec items%ROWTYPE) RETURN VARCHAR2 IS
  BEGIN
    RETURN p_rec.name;
  END fmt;

  FUNCTION amb(p_n NUMBER) RETURN NUMBER IS
  BEGIN
    RETURN p_n;
  END amb;

  FUNCTION amb(p_n NUMBER, p_m NUMBER DEFAULT 1) RETURN NUMBER IS
  BEGIN
    RETURN p_n + p_m;
  END amb;

  FUNCTION pick(p_n NUMBER) RETURN NUMBER IS
  BEGIN
    RETURN 1;
  END pick;

  FUNCTION pick(p_n BINARY_DOUBLE) RETURN NUMBER IS
  BEGIN
    RETURN 2;
  END pick;

  FUNCTION missing_on_target(p_n NUMBER) RETURN NUMBER IS
  BEGIN
    RETURN p_n;
  END missing_on_target;

  PROCEDURE reprice(p_id NUMBER) IS
  BEGIN
    UPDATE items SET price = price * 1.1 WHERE id = p_id;
  END reprice;
BEGIN
  g_rate := 0.25;
END pkg_price;
/
CREATE OR REPLACE PACKAGE "MixedPkg" AS
  FUNCTION "Calc"(p_n NUMBER) RETURN NUMBER;
END "MixedPkg";
/
CREATE OR REPLACE PACKAGE BODY "MixedPkg" AS
  FUNCTION "Calc"(p_n NUMBER) RETURN NUMBER IS
  BEGIN
    RETURN CASE WHEN p_n > 10 THEN p_n * 2 ELSE p_n END;
  END "Calc";
END "MixedPkg";
/
