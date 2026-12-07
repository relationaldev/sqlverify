-- Package PKG_ADMIN ported: schema pkg_admin. Package variables live in session
-- settings ordapp_ctx.*; the initialisation block became pkg_admin.init_state().
CREATE SCHEMA pkg_admin; -- @pkg-schema-only

CREATE OR REPLACE FUNCTION pkg_admin.init_state() RETURNS void
LANGUAGE plpgsql AS $$
BEGIN
  IF coalesce(current_setting('ordapp_ctx.initialised', true), '') <> 'Y' THEN
    PERFORM set_config('ordapp_ctx.currency', 'USD', false);
    PERFORM set_config('ordapp_ctx.counter', '0', false);
    PERFORM set_config('ordapp_ctx.loaded_at', localtimestamp(0)::text, false);
    PERFORM set_config('ordapp_ctx.initialised', 'Y', false);
  END IF;
END;
$$;

CREATE OR REPLACE PROCEDURE pkg_admin.write_touch(p_order_id numeric)
LANGUAGE plpgsql AS $$
BEGIN
  UPDATE ordapp.orders SET note = 'touched' WHERE order_id = p_order_id;
END;
$$;

CREATE OR REPLACE FUNCTION pkg_admin.add_note(p_order_id numeric, p_text varchar) RETURNS numeric
LANGUAGE plpgsql AS $$
BEGIN
  INSERT INTO ordapp.audit_log (log_id, logged_at, actor, message)
    SELECT coalesce(MAX(log_id), 0) + 1, localtimestamp(0), 'app', p_text || ' #' || p_order_id
      FROM ordapp.audit_log;
  RETURN 1;
END;
$$;

CREATE OR REPLACE FUNCTION pkg_admin.next_invoice_no() RETURNS numeric
LANGUAGE plpgsql AS $$
BEGIN
  RETURN nextval('ordapp.invoice_no_seq');
END;
$$;

-- no autonomous transaction on PostgreSQL: the insert joins the caller's transaction
CREATE OR REPLACE FUNCTION pkg_admin.log_autonomous(p_text varchar) RETURNS numeric
LANGUAGE plpgsql AS $$
BEGIN
  INSERT INTO ordapp.audit_log (log_id, logged_at, actor, message)
    SELECT coalesce(MAX(log_id), 0) + 1, localtimestamp(0), 'auto', p_text FROM ordapp.audit_log;
  RETURN 1;
END;
$$;

CREATE OR REPLACE FUNCTION pkg_admin.touch_order(p_order_id numeric) RETURNS numeric
LANGUAGE plpgsql AS $$
BEGIN
  CALL pkg_admin.write_touch(p_order_id);
  RETURN 1;
END;
$$;

CREATE OR REPLACE FUNCTION pkg_admin.count_rows(p_table varchar) RETURNS numeric
LANGUAGE plpgsql AS $$
DECLARE
  v_n numeric;
BEGIN
  EXECUTE format('SELECT COUNT(*) FROM ordapp.%I', lower(p_table)) INTO v_n;
  RETURN v_n;
END;
$$;

CREATE OR REPLACE FUNCTION pkg_admin.get_currency() RETURNS varchar
LANGUAGE plpgsql AS $$
BEGIN
  PERFORM pkg_admin.init_state();
  RETURN nullif(current_setting('ordapp_ctx.currency'), '');
END;
$$;

CREATE OR REPLACE FUNCTION pkg_admin.set_currency(p_currency varchar) RETURNS varchar
LANGUAGE plpgsql AS $$
DECLARE
  v_old varchar(10);
  v_new varchar(10);
BEGIN
  PERFORM pkg_admin.init_state();
  v_old := nullif(current_setting('ordapp_ctx.currency'), '');
  v_new := p_currency;  -- raises when longer than 10, as the Oracle VARCHAR2(10) does
  PERFORM set_config('ordapp_ctx.currency', coalesce(v_new, ''), false);
  RETURN v_old;
END;
$$;

CREATE OR REPLACE FUNCTION pkg_admin.next_counter() RETURNS numeric
LANGUAGE plpgsql AS $$
DECLARE
  v_n numeric;
BEGIN
  PERFORM pkg_admin.init_state();
  v_n := current_setting('ordapp_ctx.counter')::numeric + 1;
  PERFORM set_config('ordapp_ctx.counter', v_n::text, false);
  RETURN v_n;
END;
$$;

CREATE OR REPLACE PROCEDURE pkg_admin.reset_counter()
LANGUAGE plpgsql AS $$
BEGIN
  PERFORM pkg_admin.init_state();
  PERFORM set_config('ordapp_ctx.counter', '0', false);
END;
$$;
