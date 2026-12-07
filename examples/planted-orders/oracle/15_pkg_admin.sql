-- Package PKG_ADMIN: audit, numbering and session settings.
CREATE OR REPLACE PACKAGE pkg_admin AS
  c_default_currency CONSTANT VARCHAR2(3) := 'USD';
  g_loaded_at DATE;
  FUNCTION add_note(p_order_id NUMBER, p_text VARCHAR2) RETURN NUMBER;
  FUNCTION next_invoice_no RETURN NUMBER;
  FUNCTION log_autonomous(p_text VARCHAR2) RETURN NUMBER;
  FUNCTION touch_order(p_order_id NUMBER) RETURN NUMBER;
  FUNCTION count_rows(p_table VARCHAR2) RETURN NUMBER;
  FUNCTION get_currency RETURN VARCHAR2;
  FUNCTION set_currency(p_currency VARCHAR2) RETURN VARCHAR2;
  FUNCTION next_counter RETURN NUMBER;
  PROCEDURE reset_counter;
END pkg_admin;
/
CREATE OR REPLACE PACKAGE BODY pkg_admin AS
  g_currency VARCHAR2(10);
  g_counter  NUMBER;

  -- private procedure that writes
  PROCEDURE write_touch(p_order_id NUMBER) IS
  BEGIN
    UPDATE orders SET note = 'touched' WHERE order_id = p_order_id;
  END;

  FUNCTION add_note(p_order_id NUMBER, p_text VARCHAR2) RETURN NUMBER IS
  BEGIN
    INSERT INTO audit_log (log_id, logged_at, actor, message)
      SELECT NVL(MAX(log_id), 0) + 1, SYSDATE, 'app', p_text || ' #' || p_order_id
        FROM audit_log;
    RETURN 1;
  END;

  FUNCTION next_invoice_no RETURN NUMBER IS
  BEGIN
    RETURN invoice_no_seq.NEXTVAL;
  END;

  FUNCTION log_autonomous(p_text VARCHAR2) RETURN NUMBER IS
    PRAGMA AUTONOMOUS_TRANSACTION;
  BEGIN
    INSERT INTO audit_log (log_id, logged_at, actor, message)
      SELECT NVL(MAX(log_id), 0) + 1, SYSDATE, 'auto', p_text FROM audit_log;
    COMMIT;
    RETURN 1;
  END;

  FUNCTION touch_order(p_order_id NUMBER) RETURN NUMBER IS
  BEGIN
    write_touch(p_order_id);
    RETURN 1;
  END;

  FUNCTION count_rows(p_table VARCHAR2) RETURN NUMBER IS
    v_n NUMBER;
  BEGIN
    EXECUTE IMMEDIATE 'SELECT COUNT(*) FROM ' || DBMS_ASSERT.SIMPLE_SQL_NAME(p_table) INTO v_n;
    RETURN v_n;
  END;

  FUNCTION get_currency RETURN VARCHAR2 IS
  BEGIN
    RETURN g_currency;
  END;

  FUNCTION set_currency(p_currency VARCHAR2) RETURN VARCHAR2 IS
    v_old VARCHAR2(10) := g_currency;
  BEGIN
    g_currency := p_currency;
    RETURN v_old;
  END;

  FUNCTION next_counter RETURN NUMBER IS
  BEGIN
    g_counter := g_counter + 1;
    RETURN g_counter;
  END;

  PROCEDURE reset_counter IS
  BEGIN
    g_counter := 0;
  END;
BEGIN
  -- initialisation block: runs once per session, on first use of the package
  g_currency := c_default_currency;
  g_counter := 0;
  g_loaded_at := SYSDATE;
END pkg_admin;
/
