-- Phase 3 fixture (Oracle source): procedures, functions that change data, cursor results, table functions,
-- sequence and clock columns, and routines that commit, truncate or start a job (never to be called).
-- Statements are separated by lines holding a single '/'. The port is postgres_effects.sql.
CREATE TABLE ef_customers (id NUMBER(10) PRIMARY KEY, name VARCHAR2(40), credit NUMBER(10,2), status VARCHAR2(10))
/
CREATE TABLE ef_orders (id NUMBER(10) PRIMARY KEY, customer_id NUMBER(10) REFERENCES ef_customers (id) ON DELETE CASCADE,
                     amount NUMBER(10,2), created DATE, note VARCHAR2(40))
/
CREATE TABLE ef_order_lines (order_id NUMBER(10) REFERENCES ef_orders (id) ON DELETE CASCADE, line_no NUMBER(5),
                          qty NUMBER(8), PRIMARY KEY (order_id, line_no))
/
CREATE TABLE ef_audit_log (id NUMBER(10) PRIMARY KEY, tab VARCHAR2(30), action VARCHAR2(30), at DATE)
/
CREATE TABLE ef_marker (n NUMBER(10))
/
CREATE TABLE ef_big_t (id NUMBER(10) PRIMARY KEY, v NUMBER(10))
/
CREATE TABLE ef_auto_t (id NUMBER(10))
/
CREATE SEQUENCE ef_ord_seq START WITH 1000
/
CREATE SEQUENCE ef_aud_seq START WITH 1
/
CREATE TYPE ef_num_row AS OBJECT (n NUMBER, sq NUMBER)
/
CREATE TYPE ef_num_tab AS TABLE OF ef_num_row
/
INSERT INTO ef_customers VALUES (1, 'Ada Lovelace', 100.50, 'OPEN')
/
INSERT INTO ef_customers VALUES (2, 'Alan Turing', 0, 'OPEN')
/
INSERT INTO ef_customers VALUES (3, 'Grace Hopper', 2500.25, 'HOLD')
/
INSERT INTO ef_customers VALUES (4, 'Edsger Dijkstra', NULL, 'OPEN')
/
INSERT INTO ef_orders VALUES (1, 1, 10.00, DATE '2024-01-05', 'first')
/
INSERT INTO ef_orders VALUES (2, 1, 0, DATE '2024-02-05', 'free')
/
INSERT INTO ef_orders VALUES (3, 3, 99.99, DATE '2024-03-05', NULL)
/
INSERT INTO ef_order_lines VALUES (1, 1, 2)
/
INSERT INTO ef_order_lines VALUES (1, 2, 5)
/
INSERT INTO ef_order_lines VALUES (3, 1, 1)
/
INSERT INTO ef_big_t SELECT LEVEL, LEVEL * 10 FROM dual CONNECT BY LEVEL <= 5
/
CREATE OR REPLACE TRIGGER ef_trg_orders_created BEFORE INSERT ON ef_orders FOR EACH ROW
BEGIN
  :NEW.created := SYSDATE;
END;
/
CREATE OR REPLACE TRIGGER ef_trg_orders_audit AFTER INSERT ON ef_orders FOR EACH ROW
BEGIN
  INSERT INTO ef_audit_log (id, tab, action, at) VALUES (ef_aud_seq.NEXTVAL, 'EF_ORDERS', 'INSERT', SYSDATE);
END;
/
CREATE OR REPLACE TRIGGER ef_trg_auto_t AFTER INSERT ON ef_auto_t
DECLARE
  PRAGMA AUTONOMOUS_TRANSACTION;
BEGIN
  INSERT INTO ef_marker VALUES (99);
  COMMIT;
END;
/
-- 1. a sequence key and a clock column (by nature), an OUT parameter; the port: a procedure with INOUT
CREATE OR REPLACE PROCEDURE ef_add_order(p_customer IN NUMBER, p_amount IN NUMBER, p_id OUT NUMBER) IS
BEGIN
  INSERT INTO ef_orders (id, customer_id, amount, note) VALUES (ef_ord_seq.NEXTVAL, p_customer, p_amount, 'new')
    RETURNING id INTO p_id;
END;
/
-- 2. the same, with a status: the port is a function with OUT parameters
CREATE OR REPLACE PROCEDURE ef_add_order2(p_customer IN NUMBER, p_amount IN NUMBER, p_id OUT NUMBER,
                                       p_status OUT VARCHAR2) IS
BEGIN
  IF p_amount IS NULL OR p_amount < 0 THEN
    p_status := 'REFUSED';
    RETURN;
  END IF;
  INSERT INTO ef_orders (id, customer_id, amount, note) VALUES (ef_ord_seq.NEXTVAL, p_customer, p_amount, 'new')
    RETURNING id INTO p_id;
  p_status := 'OK';
END;
/
-- 3. a value written differently by the port (it rounds)
CREATE OR REPLACE PROCEDURE ef_set_credit(p_customer IN NUMBER, p_credit IN NUMBER) IS
BEGIN
  UPDATE ef_customers SET credit = p_credit WHERE id = p_customer;
END;
/
-- 4. a delete that cascades to ef_orders and order lines
CREATE OR REPLACE PROCEDURE ef_close_customer(p_id IN NUMBER) IS
BEGIN
  DELETE FROM ef_customers WHERE id = p_id;
END;
/
-- 5. a row written on one side only (the port also writes for an empty note)
CREATE OR REPLACE PROCEDURE ef_log_note(p_note IN VARCHAR2) IS
BEGIN
  IF p_note IS NOT NULL THEN
    INSERT INTO ef_audit_log (id, tab, action, at) VALUES (ef_aud_seq.NEXTVAL, 'NOTE', p_note, SYSDATE);
  END IF;
END;
/
-- 6. a different OUT value (the port gives the old name in capitals)
CREATE OR REPLACE PROCEDURE ef_rename_customer(p_id IN NUMBER, p_name IN VARCHAR2, p_old OUT VARCHAR2) IS
BEGIN
  SELECT name INTO p_old FROM ef_customers WHERE id = p_id;
  UPDATE ef_customers SET name = p_name WHERE id = p_id;
EXCEPTION
  WHEN NO_DATA_FOUND THEN p_old := NULL;
END;
/
-- 7. a cursor; the port is a set-returning function
CREATE OR REPLACE PROCEDURE ef_customer_orders(p_customer IN NUMBER, p_cur OUT SYS_REFCURSOR) IS
BEGIN
  OPEN p_cur FOR SELECT id, amount FROM ef_orders WHERE customer_id = p_customer;
END;
/
-- 8. a cursor; the port is a procedure with an INOUT refcursor that leaves out free ef_orders
CREATE OR REPLACE PROCEDURE ef_customer_orders2(p_customer IN NUMBER, p_cur OUT SYS_REFCURSOR) IS
BEGIN
  OPEN p_cur FOR SELECT id, amount FROM ef_orders WHERE customer_id = p_customer;
END;
/
-- 9. a function that changes data
CREATE OR REPLACE FUNCTION ef_bump_credit(p_customer IN NUMBER) RETURN NUMBER IS
  v NUMBER;
BEGIN
  UPDATE ef_customers SET credit = NVL(credit, 0) + 10 WHERE id = p_customer;
  SELECT credit INTO v FROM ef_customers WHERE id = p_customer;
  RETURN v;
EXCEPTION
  WHEN NO_DATA_FOUND THEN RETURN -1;
END;
/
-- 10. a function that changes no data, with an OUT parameter (called from PL/SQL without the door)
CREATE OR REPLACE FUNCTION ef_name_parts(p_full IN VARCHAR2, p_first OUT VARCHAR2) RETURN VARCHAR2 IS
BEGIN
  p_first := SUBSTR(p_full, 1, INSTR(p_full || ' ', ' ') - 1);
  RETURN SUBSTR(p_full, INSTR(p_full || ' ', ' ') + 1);
END;
/
-- 11. a result longer than SQL returns (4000 bytes): compared through PL/SQL
CREATE OR REPLACE FUNCTION ef_long_text(p_n IN NUMBER) RETURN VARCHAR2 IS
BEGIN
  IF p_n > 4500 THEN
    RETURN RPAD('x', p_n, 'x');
  END IF;
  RETURN 'short';
END;
/
-- 12. table functions: the same rows, and rows that the port computes differently
CREATE OR REPLACE FUNCTION ef_squares(p_n IN NUMBER) RETURN ef_num_tab PIPELINED IS
BEGIN
  FOR i IN 1 .. LEAST(NVL(p_n, 0), 20) LOOP
    PIPE ROW (ef_num_row(i, i * i));
  END LOOP;
  RETURN;
END;
/
CREATE OR REPLACE FUNCTION ef_cubes(p_n IN NUMBER) RETURN ef_num_tab PIPELINED IS
BEGIN
  FOR i IN 1 .. LEAST(NVL(p_n, 0), 20) LOOP
    PIPE ROW (ef_num_row(i, i * i * i));
  END LOOP;
  RETURN;
END;
/
-- 13. an error on one side only (the port refuses zero as well)
CREATE OR REPLACE PROCEDURE ef_check_amount(p_amount IN NUMBER) IS
BEGIN
  IF p_amount < 0 THEN
    RAISE_APPLICATION_ERROR(-20001, 'negative amount');
  END IF;
  UPDATE ef_big_t SET v = v WHERE id = -1;
END;
/
-- 14. a write to another table on the target only (the port also logs)
CREATE OR REPLACE PROCEDURE ef_archive_order(p_id IN NUMBER) IS
BEGIN
  UPDATE ef_orders SET note = 'archived' WHERE id = p_id;
END;
/
-- 15. writes a table larger than a small --effects-max-rows
CREATE OR REPLACE PROCEDURE ef_touch_big(p_id IN NUMBER) IS
BEGIN
  UPDATE ef_big_t SET v = v + 1 WHERE id = p_id;
END;
/
-- never called, whatever the options
CREATE OR REPLACE PROCEDURE ef_p_commits(p_n IN NUMBER) IS
BEGIN
  INSERT INTO ef_marker VALUES (p_n);
  COMMIT;
END;
/
CREATE OR REPLACE PROCEDURE ef_p_calls_committer(p_n IN NUMBER) IS
BEGIN
  ef_p_commits(p_n);
END;
/
CREATE OR REPLACE PROCEDURE ef_p_truncates IS
BEGIN
  EXECUTE IMMEDIATE 'TRUNCATE TABLE ef_marker';
END;
/
CREATE OR REPLACE PROCEDURE ef_p_job(p_n IN NUMBER) IS
BEGIN
  DBMS_SCHEDULER.CREATE_JOB(job_name => 'SQLVERIFY_FIXTURE_JOB', job_type => 'PLSQL_BLOCK',
                            job_action => 'BEGIN NULL; END;', enabled => FALSE);
END;
/
CREATE OR REPLACE PROCEDURE ef_p_autonomous(p_n IN NUMBER) IS
  PRAGMA AUTONOMOUS_TRANSACTION;
BEGIN
  INSERT INTO ef_marker VALUES (p_n);
  COMMIT;
END;
/
CREATE OR REPLACE PROCEDURE ef_p_auto_trigger(p_n IN NUMBER) IS
BEGIN
  INSERT INTO ef_auto_t VALUES (p_n);
END;
/
CREATE OR REPLACE PROCEDURE ef_only_on_oracle(p_n IN NUMBER) IS
BEGIN
  UPDATE ef_marker SET n = p_n WHERE 1 = 0;
END;
/
-- a package: a procedure and a pipelined function (the port: a schema per package)
CREATE OR REPLACE PACKAGE ef_pkg_ord AS
  PROCEDURE add_line(p_order IN NUMBER, p_line IN NUMBER, p_qty IN NUMBER);
  FUNCTION totals(p_customer IN NUMBER) RETURN ef_num_tab PIPELINED;
END ef_pkg_ord;
/
CREATE OR REPLACE PACKAGE BODY ef_pkg_ord AS
  PROCEDURE add_line(p_order IN NUMBER, p_line IN NUMBER, p_qty IN NUMBER) IS
  BEGIN
    INSERT INTO ef_order_lines (order_id, line_no, qty) VALUES (p_order, p_line, p_qty);
  END add_line;
  FUNCTION totals(p_customer IN NUMBER) RETURN ef_num_tab PIPELINED IS
  BEGIN
    FOR r IN (SELECT id, amount FROM ef_orders WHERE customer_id = p_customer ORDER BY id) LOOP
      PIPE ROW (ef_num_row(r.id, r.amount));
    END LOOP;
    RETURN;
  END totals;
END ef_pkg_ord;
/
