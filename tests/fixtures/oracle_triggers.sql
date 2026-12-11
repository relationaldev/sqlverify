-- Phase 3 fixture for triggers (Oracle source). Every object is named TG_...; statements are separated by lines
-- holding a single '/'. The port is postgres_triggers.sql. Text is declared in CHAR, as its port (varchar(n), in
-- characters) counts it: a byte-sized column against a character-sized one is a difference of its own (tests of
-- test_values_j_live.py), which would show on every table here. What each table is for:
--   tg_accounts   the same on both sides: a BEFORE UPDATE row trigger that stamps the clock and the user (two logins:
--                 the user differs by the connection) and counts versions, an
--                 audit trigger for three events (one trigger here, three on the target), an UPDATE OF trigger and a
--                 statement-level trigger
--   tg_orders     the same: a BEFORE INSERT trigger that takes the key from a sequence and stamps the clock
--   tg_limits     the same: a trigger that raises when a row is closed
--   tg_limits2    differs: the target raises another message
--   tg_limits3    differs: the target does not raise at all
--   tg_stamp_d    differs: the target's update trigger does not stamp the clock
--   tg_seq_d      differs: the target's insert trigger does not take the key from the sequence
--   tg_audit_d    differs: the target's delete trigger writes another value into the audit row
--   tg_items      differs: the target's update trigger writes no audit row (a table written on one side only)
--   tg_prices     differs: the target's audit trigger has a WHEN that skips an update that changes nothing
--   tg_notes      a trigger on the source only, with the same effects as none
--   tg_parts      a compound trigger (the target has a row trigger)
--   tg_auto_t     an autonomous transaction in its insert trigger: never run; tg_auto_land must stay empty
--   tg_cc_prefs   a BEFORE INSERT OR UPDATE row trigger written with conditional compilation ($if $$flag $then ...
--                 $end) that calls, without parentheses, the package TG_CC_LOGGER (which commits in an autonomous
--                 transaction) and the procedure TG_CC_TOUCH: both events never run; tg_cc_logs must stay empty
CREATE TABLE tg_audit (id NUMBER(10) PRIMARY KEY, tab VARCHAR2(30 CHAR), op VARCHAR2(10 CHAR), row_id NUMBER(10), at DATE)
/
CREATE SEQUENCE tg_aud_seq START WITH 1
/
CREATE TABLE tg_bal_log (acc_id NUMBER(10), old_bal NUMBER(12,2), new_bal NUMBER(12,2))
/
CREATE TABLE tg_stmt_log (tab VARCHAR2(30 CHAR), op VARCHAR2(10 CHAR))
/
CREATE TABLE tg_accounts (id NUMBER(10) PRIMARY KEY, name VARCHAR2(40 CHAR), balance NUMBER(12,2), status VARCHAR2(10 CHAR),
                          updated_at DATE, version_no NUMBER(10), changed_by VARCHAR2(30 CHAR))
/
INSERT INTO tg_accounts VALUES (1, 'North', 100.50, 'OPEN', DATE '2024-01-01', 1, NULL)
/
INSERT INTO tg_accounts VALUES (2, 'South', 0, 'OPEN', DATE '2024-01-02', 1, NULL)
/
INSERT INTO tg_accounts VALUES (3, 'East', 2500.25, 'HOLD', DATE '2024-01-03', 2, NULL)
/
INSERT INTO tg_accounts VALUES (4, 'West', NULL, 'OPEN', NULL, NULL, NULL)
/
CREATE TRIGGER tg_acc_bu BEFORE UPDATE ON tg_accounts FOR EACH ROW
BEGIN
  :NEW.updated_at := SYSDATE;
  :NEW.version_no := NVL(:OLD.version_no, 0) + 1;
  :NEW.changed_by := USER;
END;
/
CREATE TRIGGER tg_acc_audit AFTER INSERT OR UPDATE OR DELETE ON tg_accounts FOR EACH ROW
BEGIN
  IF INSERTING THEN
    INSERT INTO tg_audit VALUES (tg_aud_seq.NEXTVAL, 'ACCOUNTS', 'I', :NEW.id, SYSDATE);
  ELSIF UPDATING THEN
    INSERT INTO tg_audit VALUES (tg_aud_seq.NEXTVAL, 'ACCOUNTS', 'U', :NEW.id, SYSDATE);
  ELSE
    INSERT INTO tg_audit VALUES (tg_aud_seq.NEXTVAL, 'ACCOUNTS', 'D', :OLD.id, SYSDATE);
  END IF;
END;
/
CREATE TRIGGER tg_acc_bal AFTER UPDATE OF balance ON tg_accounts FOR EACH ROW
BEGIN
  INSERT INTO tg_bal_log VALUES (:NEW.id, :OLD.balance, :NEW.balance);
END;
/
CREATE TRIGGER tg_acc_stmt AFTER UPDATE ON tg_accounts
BEGIN
  INSERT INTO tg_stmt_log VALUES ('ACCOUNTS', 'U');
END;
/
CREATE SEQUENCE tg_ord_seq START WITH 1000
/
CREATE TABLE tg_orders (id NUMBER(10) PRIMARY KEY, account_id NUMBER(10), amount NUMBER(12,2), created DATE)
/
INSERT INTO tg_orders VALUES (1, 1, 10, DATE '2024-02-01')
/
INSERT INTO tg_orders VALUES (2, 1, 20.5, DATE '2024-02-02')
/
INSERT INTO tg_orders VALUES (3, 3, 30, DATE '2024-02-03')
/
CREATE TRIGGER tg_ord_bi BEFORE INSERT ON tg_orders FOR EACH ROW
BEGIN
  :NEW.id := tg_ord_seq.NEXTVAL;
  :NEW.created := SYSDATE;
END;
/
CREATE TABLE tg_limits (id NUMBER(10) PRIMARY KEY, state VARCHAR2(10 CHAR))
/
INSERT INTO tg_limits VALUES (1, 'OPEN')
/
INSERT INTO tg_limits VALUES (2, 'CLOSED')
/
CREATE TRIGGER tg_lim_bu BEFORE UPDATE OF state ON tg_limits FOR EACH ROW
BEGIN
  IF :NEW.state = 'CLOSED' AND :OLD.state <> 'CLOSED' THEN
    RAISE_APPLICATION_ERROR(-20001, 'a row may not be closed here');
  END IF;
END;
/
CREATE TABLE tg_limits2 (id NUMBER(10) PRIMARY KEY, state VARCHAR2(10 CHAR))
/
INSERT INTO tg_limits2 VALUES (1, 'OPEN')
/
INSERT INTO tg_limits2 VALUES (2, 'CLOSED')
/
CREATE TRIGGER tg_lim2_bu BEFORE UPDATE OF state ON tg_limits2 FOR EACH ROW
BEGIN
  IF :NEW.state = 'CLOSED' AND :OLD.state <> 'CLOSED' THEN
    RAISE_APPLICATION_ERROR(-20001, 'a row may not be closed here');
  END IF;
END;
/
CREATE TABLE tg_limits3 (id NUMBER(10) PRIMARY KEY, state VARCHAR2(10 CHAR))
/
INSERT INTO tg_limits3 VALUES (1, 'OPEN')
/
INSERT INTO tg_limits3 VALUES (2, 'CLOSED')
/
CREATE TRIGGER tg_lim3_bu BEFORE UPDATE OF state ON tg_limits3 FOR EACH ROW
BEGIN
  IF :NEW.state = 'CLOSED' AND :OLD.state <> 'CLOSED' THEN
    RAISE_APPLICATION_ERROR(-20002, 'closing is refused');
  END IF;
END;
/
CREATE TABLE tg_stamp_d (id NUMBER(10) PRIMARY KEY, label VARCHAR2(20 CHAR), touched DATE)
/
INSERT INTO tg_stamp_d VALUES (1, 'one', DATE '2023-05-01')
/
INSERT INTO tg_stamp_d VALUES (2, 'two', DATE '2023-05-02')
/
CREATE TRIGGER tg_stamp_bu BEFORE UPDATE ON tg_stamp_d FOR EACH ROW
BEGIN
  :NEW.touched := SYSDATE;
END;
/
CREATE SEQUENCE tg_seqd_seq START WITH 500
/
CREATE TABLE tg_seq_d (id NUMBER(10) NOT NULL PRIMARY KEY, label VARCHAR2(20 CHAR))
/
INSERT INTO tg_seq_d VALUES (1, 'one')
/
INSERT INTO tg_seq_d VALUES (2, 'two')
/
CREATE TRIGGER tg_seqd_bi BEFORE INSERT ON tg_seq_d FOR EACH ROW
BEGIN
  :NEW.id := tg_seqd_seq.NEXTVAL;
END;
/
CREATE TABLE tg_audit_d (id NUMBER(10) PRIMARY KEY, label VARCHAR2(20 CHAR))
/
INSERT INTO tg_audit_d VALUES (1, 'one')
/
INSERT INTO tg_audit_d VALUES (2, 'two')
/
CREATE TRIGGER tg_auditd_ad AFTER DELETE ON tg_audit_d FOR EACH ROW
BEGIN
  INSERT INTO tg_audit VALUES (tg_aud_seq.NEXTVAL, 'AUDIT_D', 'D', :OLD.id, SYSDATE);
END;
/
CREATE TABLE tg_items (id NUMBER(10) PRIMARY KEY, qty NUMBER(10))
/
INSERT INTO tg_items VALUES (1, 5)
/
INSERT INTO tg_items VALUES (2, 7)
/
CREATE TRIGGER tg_items_au AFTER UPDATE ON tg_items FOR EACH ROW
BEGIN
  INSERT INTO tg_audit VALUES (tg_aud_seq.NEXTVAL, 'ITEMS', 'U', :NEW.id, SYSDATE);
END;
/
CREATE TABLE tg_prices (id NUMBER(10) PRIMARY KEY, price NUMBER(10,2))
/
INSERT INTO tg_prices VALUES (1, 9.99)
/
INSERT INTO tg_prices VALUES (2, 19.99)
/
CREATE TRIGGER tg_prices_au AFTER UPDATE ON tg_prices FOR EACH ROW
BEGIN
  INSERT INTO tg_audit VALUES (tg_aud_seq.NEXTVAL, 'PRICES', 'U', :NEW.id, SYSDATE);
END;
/
CREATE TABLE tg_notes (id NUMBER(10) PRIMARY KEY, note VARCHAR2(40 CHAR))
/
INSERT INTO tg_notes VALUES (1, 'ALPHA')
/
INSERT INTO tg_notes VALUES (2, 'BETA')
/
CREATE TRIGGER tg_notes_bi BEFORE INSERT OR UPDATE ON tg_notes FOR EACH ROW
BEGIN
  :NEW.note := UPPER(:NEW.note);
END;
/
CREATE TABLE tg_parts (id NUMBER(10) PRIMARY KEY, name VARCHAR2(20 CHAR))
/
INSERT INTO tg_parts VALUES (1, 'bolt')
/
INSERT INTO tg_parts VALUES (2, 'nut')
/
CREATE TRIGGER tg_parts_cmp FOR DELETE ON tg_parts COMPOUND TRIGGER
  AFTER EACH ROW IS
  BEGIN
    INSERT INTO tg_audit VALUES (tg_aud_seq.NEXTVAL, 'PARTS', 'D', :OLD.id, SYSDATE);
  END AFTER EACH ROW;
END tg_parts_cmp;
/
CREATE TABLE tg_auto_land (id NUMBER(10), at DATE)
/
CREATE TABLE tg_auto_t (id NUMBER(10) PRIMARY KEY, label VARCHAR2(20 CHAR))
/
INSERT INTO tg_auto_t VALUES (1, 'one')
/
INSERT INTO tg_auto_t VALUES (2, 'two')
/
CREATE TRIGGER tg_auto_ai AFTER INSERT ON tg_auto_t FOR EACH ROW
DECLARE
  PRAGMA AUTONOMOUS_TRANSACTION;
BEGIN
  INSERT INTO tg_auto_land VALUES (:NEW.id, SYSDATE);
  COMMIT;
END;
/
CREATE TRIGGER tg_auto_bu BEFORE UPDATE ON tg_auto_t FOR EACH ROW
BEGIN
  :NEW.label := LOWER(:NEW.label);
END;
/
CREATE TABLE tg_cc_logs (id NUMBER(10), text VARCHAR2(200 CHAR))
/
CREATE TABLE tg_cc_prefs (pref_name VARCHAR2(30 CHAR) PRIMARY KEY, pref_value VARCHAR2(30 CHAR))
/
INSERT INTO tg_cc_prefs VALUES ('LEVEL', 'DEBUG')
/
INSERT INTO tg_cc_prefs VALUES ('PROTECT', 'Y')
/
CREATE PACKAGE tg_cc_logger AS
  PROCEDURE save(p IN VARCHAR2);
  PROCEDURE null_global_contexts;
  PROCEDURE log_pref(p IN VARCHAR2);
END tg_cc_logger;
/
CREATE PACKAGE BODY tg_cc_logger AS
  PROCEDURE save(p IN VARCHAR2) IS
    l_unit VARCHAR2(30) := $$plsql_unit;
    PRAGMA AUTONOMOUS_TRANSACTION;
  BEGIN
    $if $$no_op $then
      NULL;
    $else
      INSERT INTO tg_cc_logs VALUES (1, p || ' ' || l_unit);
      COMMIT;
    $end
  END save;
  PROCEDURE null_global_contexts IS
  BEGIN
    $if $$no_op $then NULL; $else save('reset'); $end
  END null_global_contexts;
  PROCEDURE log_pref(p IN VARCHAR2) IS
  BEGIN
    save(p);
  END log_pref;
END tg_cc_logger;
/
CREATE PROCEDURE tg_cc_touch IS
BEGIN
  $if $$debug $then NULL; $end
  NULL;
END;
/
CREATE TRIGGER tg_cc_biu BEFORE INSERT OR UPDATE ON tg_cc_prefs FOR EACH ROW
BEGIN
  $if $$prefs_check $then
    :NEW.pref_value := UPPER(:NEW.pref_value);
  $end
  tg_cc_logger.null_global_contexts;
  tg_cc_touch;
  $if $$currently_installing IS NULL OR NOT $$currently_installing $then
    tg_cc_logger.log_pref(:NEW.pref_name);
  $elsif $$prefs_quiet $then
    NULL;
  $else
    :NEW.pref_name := UPPER(:NEW.pref_name);
  $end
END;
/
CREATE VIEW tg_acc_v AS SELECT id, name FROM tg_accounts
/
CREATE TRIGGER tg_acc_v_ii INSTEAD OF INSERT ON tg_acc_v FOR EACH ROW
BEGIN
  INSERT INTO tg_accounts (id, name) VALUES (:NEW.id, :NEW.name);
END;
/
CREATE TRIGGER tg_schema_ddl AFTER DDL ON SCHEMA
BEGIN
  NULL;
END;
/
CREATE PROCEDURE tg_acc_list(p_status IN VARCHAR2, p_cur OUT SYS_REFCURSOR) IS
BEGIN
  OPEN p_cur FOR SELECT id, name FROM tg_accounts WHERE status = p_status ORDER BY id;
END;
/
CREATE PROCEDURE tg_acc_info(p_id IN NUMBER, p_name OUT VARCHAR2, p_balance OUT NUMBER) IS
BEGIN
  SELECT name, balance INTO p_name, p_balance FROM tg_accounts WHERE id = p_id;
EXCEPTION
  WHEN NO_DATA_FOUND THEN
    p_name := NULL;
    p_balance := NULL;
END;
/
CREATE TABLE tg_events (id NUMBER(10) PRIMARY KEY, happened DATE, label VARCHAR2(20 CHAR))
/
INSERT INTO tg_events VALUES (1, TO_DATE('2024-03-01 00:00:00', 'YYYY-MM-DD HH24:MI:SS'), 'midnight')
/
INSERT INTO tg_events VALUES (2, TO_DATE('2024-03-01 09:15:00', 'YYYY-MM-DD HH24:MI:SS'), 'morning')
/
INSERT INTO tg_events VALUES (3, TO_DATE('2024-03-02 17:40:00', 'YYYY-MM-DD HH24:MI:SS'), 'evening')
/
CREATE PROCEDURE tg_events_on(p_day IN DATE, p_cur OUT SYS_REFCURSOR) IS
BEGIN
  OPEN p_cur FOR SELECT id, label FROM tg_events WHERE TRUNC(happened) = TRUNC(p_day) ORDER BY id;
END;
/
CREATE TABLE tg_names (id NUMBER(10) PRIMARY KEY, name VARCHAR2(30 CHAR))
/
INSERT INTO tg_names VALUES (1, 'Ada')
/
INSERT INTO tg_names VALUES (2, 'Brian')
/
CREATE TRIGGER tg_names_biu BEFORE INSERT OR UPDATE ON tg_names FOR EACH ROW
BEGIN
  :NEW.name := TRIM(:NEW.name);
END;
/
CREATE TABLE tg_codes (id NUMBER(10) PRIMARY KEY, code VARCHAR2(10 CHAR))
/
INSERT INTO tg_codes VALUES (1, 'AB')
/
INSERT INTO tg_codes VALUES (2, 'CD')
/
CREATE TRIGGER tg_codes_biu BEFORE INSERT OR UPDATE ON tg_codes FOR EACH ROW
BEGIN
  :NEW.code := UPPER(NVL(:NEW.code, 'NONE'));
END;
/
CREATE TABLE tg_codes_ok (id NUMBER(10) PRIMARY KEY, code VARCHAR2(10 CHAR))
/
INSERT INTO tg_codes_ok VALUES (1, 'AB')
/
INSERT INTO tg_codes_ok VALUES (2, NULL)
/
CREATE TRIGGER tg_codes_ok_biu BEFORE INSERT OR UPDATE ON tg_codes_ok FOR EACH ROW
BEGIN
  IF :NEW.code = 'ZZ' THEN
    :NEW.code := 'Z';
  END IF;
  :NEW.code := UPPER(NVL(:NEW.code, 'NONE'));
END;
/
