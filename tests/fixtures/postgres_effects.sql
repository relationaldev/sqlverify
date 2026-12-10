-- Phase 3 fixture (PostgreSQL target): the port of oracle_effects.sql, in the schema app3 (and the schema ef_pkg_ord
-- for the package). Run as one script.
CREATE SCHEMA app3;
CREATE SCHEMA ef_pkg_ord;
SET search_path = app3;
CREATE TABLE ef_customers (id numeric(10) PRIMARY KEY, name varchar(40), credit numeric(10,2), status varchar(10));
CREATE TABLE ef_orders (id numeric(10) PRIMARY KEY, customer_id numeric(10) REFERENCES ef_customers (id) ON DELETE CASCADE,
                     amount numeric(10,2), created timestamp(0) DEFAULT now(), note varchar(40));
CREATE TABLE ef_order_lines (order_id numeric(10) REFERENCES ef_orders (id) ON DELETE CASCADE, line_no numeric(5),
                          qty numeric(8), PRIMARY KEY (order_id, line_no));
CREATE SEQUENCE ef_aud_seq START WITH 1;
CREATE TABLE ef_audit_log (id numeric(10) PRIMARY KEY DEFAULT nextval('ef_aud_seq'), tab varchar(30), action varchar(30),
                        at timestamp(0));
CREATE TABLE ef_marker (n numeric(10));
CREATE TABLE ef_big_t (id numeric(10) PRIMARY KEY, v numeric(10));
CREATE TABLE ef_auto_t (id numeric(10));
CREATE SEQUENCE ef_ord_seq START WITH 1000;
INSERT INTO ef_customers VALUES (1, 'Ada Lovelace', 100.50, 'OPEN'), (2, 'Alan Turing', 0, 'OPEN'),
                             (3, 'Grace Hopper', 2500.25, 'HOLD'), (4, 'Edsger Dijkstra', NULL, 'OPEN');
INSERT INTO ef_orders VALUES (1, 1, 10.00, '2024-01-05', 'first'), (2, 1, 0, '2024-02-05', 'free'),
                          (3, 3, 99.99, '2024-03-05', NULL);
INSERT INTO ef_order_lines VALUES (1, 1, 2), (1, 2, 5), (3, 1, 1);
INSERT INTO ef_big_t SELECT g, g * 10 FROM generate_series(1, 5) g;

CREATE FUNCTION ef_trg_orders_audit() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  INSERT INTO ef_audit_log (tab, action, at) VALUES ('EF_ORDERS', 'INSERT', now());
  RETURN NEW;
END $$;
CREATE TRIGGER ef_trg_orders_audit AFTER INSERT ON ef_orders FOR EACH ROW EXECUTE FUNCTION ef_trg_orders_audit();

CREATE PROCEDURE ef_add_order(p_customer numeric, p_amount numeric, INOUT p_id numeric) LANGUAGE plpgsql AS $$
BEGIN
  INSERT INTO ef_orders (id, customer_id, amount, note) VALUES (nextval('ef_ord_seq'), p_customer, p_amount, 'new')
    RETURNING id INTO p_id;
END $$;

CREATE FUNCTION ef_add_order2(p_customer numeric, p_amount numeric, OUT p_id numeric, OUT p_status varchar)
LANGUAGE plpgsql AS $$
BEGIN
  IF p_amount IS NULL OR p_amount < 0 THEN
    p_status := 'REFUSED';
    RETURN;
  END IF;
  INSERT INTO ef_orders (id, customer_id, amount, note) VALUES (nextval('ef_ord_seq'), p_customer, p_amount, 'new')
    RETURNING id INTO p_id;
  p_status := 'OK';
END $$;

CREATE PROCEDURE ef_set_credit(p_customer numeric, p_credit numeric) LANGUAGE plpgsql AS $$
BEGIN
  UPDATE ef_customers SET credit = round(p_credit) WHERE id = p_customer;
END $$;

CREATE PROCEDURE ef_close_customer(p_id numeric) LANGUAGE plpgsql AS $$
BEGIN
  DELETE FROM ef_customers WHERE id = p_id;
END $$;

CREATE PROCEDURE ef_log_note(p_note varchar) LANGUAGE plpgsql AS $$
BEGIN
  IF p_note IS NOT NULL THEN
    INSERT INTO ef_audit_log (tab, action, at) VALUES ('NOTE', p_note, now());
  END IF;
END $$;

CREATE PROCEDURE ef_rename_customer(p_id numeric, p_name varchar, INOUT p_old varchar) LANGUAGE plpgsql AS $$
BEGIN
  SELECT upper(name) INTO p_old FROM ef_customers WHERE id = p_id;
  UPDATE ef_customers SET name = p_name WHERE id = p_id;
END $$;

CREATE FUNCTION ef_customer_orders(p_customer numeric) RETURNS TABLE (id numeric, amount numeric) LANGUAGE sql AS $$
  SELECT o.id, o.amount FROM ef_orders o WHERE o.customer_id = p_customer
$$;

CREATE PROCEDURE ef_customer_orders2(p_customer numeric, INOUT p_cur refcursor) LANGUAGE plpgsql AS $$
BEGIN
  OPEN p_cur FOR SELECT id, amount FROM ef_orders WHERE customer_id = p_customer AND amount > 0;
END $$;

CREATE FUNCTION ef_bump_credit(p_customer numeric) RETURNS numeric LANGUAGE plpgsql AS $$
DECLARE v numeric;
BEGIN
  UPDATE ef_customers SET credit = coalesce(credit, 0) + 10 WHERE id = p_customer;
  SELECT credit INTO v FROM ef_customers WHERE id = p_customer;
  IF NOT FOUND THEN RETURN -1; END IF;
  RETURN v;
END $$;

CREATE FUNCTION ef_name_parts(p_full varchar, OUT p_first varchar, OUT p_last varchar) LANGUAGE plpgsql AS $$
BEGIN
  p_first := split_part(p_full, ' ', 1);
  p_last := substr(p_full, strpos(p_full || ' ', ' ') + 1);
  IF p_first = '' THEN p_first := NULL; END IF;
  IF p_last = '' THEN p_last := NULL; END IF;
END $$;

CREATE FUNCTION ef_long_text(p_n numeric) RETURNS varchar LANGUAGE plpgsql AS $$
BEGIN
  IF p_n > 4500 THEN
    RETURN rpad('x', p_n::int, 'x');
  END IF;
  RETURN 'short';
END $$;

CREATE FUNCTION ef_squares(p_n numeric) RETURNS TABLE (n numeric, sq numeric) LANGUAGE sql AS $$
  SELECT i, i * i FROM generate_series(1, least(coalesce(p_n, 0), 20)::int) i
$$;

CREATE FUNCTION ef_cubes(p_n numeric) RETURNS TABLE (n numeric, sq numeric) LANGUAGE sql AS $$
  SELECT i, i * i * i + CASE WHEN i = 3 THEN 1 ELSE 0 END FROM generate_series(1, least(coalesce(p_n, 0), 20)::int) i
$$;

CREATE PROCEDURE ef_check_amount(p_amount numeric) LANGUAGE plpgsql AS $$
BEGIN
  IF p_amount <= 0 THEN
    RAISE EXCEPTION 'amount must be positive';
  END IF;
  UPDATE ef_big_t SET v = v WHERE id = -1;
END $$;

CREATE PROCEDURE ef_archive_order(p_id numeric) LANGUAGE plpgsql AS $$
BEGIN
  UPDATE ef_orders SET note = 'archived' WHERE id = p_id;
  INSERT INTO ef_marker VALUES (p_id);
END $$;

CREATE PROCEDURE ef_touch_big(p_id numeric) LANGUAGE plpgsql AS $$
BEGIN
  UPDATE ef_big_t SET v = v + 1 WHERE id = p_id;
END $$;

CREATE PROCEDURE ef_p_commits(p_n numeric) LANGUAGE plpgsql AS $$
BEGIN
  INSERT INTO ef_marker VALUES (p_n);
  COMMIT;
END $$;

CREATE PROCEDURE ef_p_calls_committer(p_n numeric) LANGUAGE plpgsql AS $$
BEGIN
  CALL ef_p_commits(p_n);
END $$;

CREATE PROCEDURE ef_p_truncates() LANGUAGE plpgsql AS $$
BEGIN
  TRUNCATE ef_marker;
END $$;

CREATE PROCEDURE ef_p_job(p_n numeric) LANGUAGE plpgsql AS $$
BEGIN
  COPY ef_marker TO PROGRAM 'cat';
END $$;

CREATE PROCEDURE ef_p_autonomous(p_n numeric) LANGUAGE plpgsql AS $$
BEGIN
  INSERT INTO ef_marker VALUES (p_n);
END $$;

CREATE PROCEDURE ef_p_auto_trigger(p_n numeric) LANGUAGE plpgsql AS $$
BEGIN
  INSERT INTO ef_auto_t VALUES (p_n);
END $$;

CREATE PROCEDURE ef_pkg_ord.add_line(p_order numeric, p_line numeric, p_qty numeric) LANGUAGE plpgsql AS $$
BEGIN
  INSERT INTO app3.ef_order_lines (order_id, line_no, qty) VALUES (p_order, p_line, p_qty);
END $$;

CREATE FUNCTION ef_pkg_ord.totals(p_customer numeric) RETURNS TABLE (n numeric, sq numeric) LANGUAGE sql AS $$
  SELECT o.id, o.amount FROM app3.ef_orders o WHERE o.customer_id = p_customer
$$;
