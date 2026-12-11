-- Phase 3 fixture for triggers (PostgreSQL target): the port of oracle_triggers.sql, in the schema app4. Run as one
-- script. Where the port differs on purpose, a comment says so.
CREATE SCHEMA app4;
SET search_path = app4;
CREATE SEQUENCE tg_aud_seq START WITH 1;
CREATE TABLE tg_audit (id numeric(10) PRIMARY KEY DEFAULT nextval('tg_aud_seq'), tab varchar(30), op varchar(10),
                       row_id numeric(10), at timestamp(0));
CREATE TABLE tg_bal_log (acc_id numeric(10), old_bal numeric(12,2), new_bal numeric(12,2));
CREATE TABLE tg_stmt_log (tab varchar(30), op varchar(10));
CREATE TABLE tg_accounts (id numeric(10) PRIMARY KEY, name varchar(40), balance numeric(12,2), status varchar(10),
                          updated_at timestamp(0), version_no numeric(10), changed_by varchar(30));
INSERT INTO tg_accounts VALUES (1, 'North', 100.50, 'OPEN', '2024-01-01', 1, NULL),
                               (2, 'South', 0, 'OPEN', '2024-01-02', 1, NULL),
                               (3, 'East', 2500.25, 'HOLD', '2024-01-03', 2, NULL), (4, 'West', NULL, 'OPEN', NULL, NULL, NULL);

CREATE FUNCTION tg_acc_bu() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  NEW.updated_at := now();
  NEW.version_no := COALESCE(OLD.version_no, 0) + 1;
  NEW.changed_by := current_user;
  RETURN NEW;
END $$;
CREATE TRIGGER tg_acc_bu BEFORE UPDATE ON tg_accounts FOR EACH ROW EXECUTE FUNCTION tg_acc_bu();

-- one Oracle trigger for three events, ported as three triggers on one function
CREATE FUNCTION tg_acc_audit() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'INSERT' THEN
    INSERT INTO tg_audit (tab, op, row_id, at) VALUES ('ACCOUNTS', 'I', NEW.id, now());
  ELSIF TG_OP = 'UPDATE' THEN
    INSERT INTO tg_audit (tab, op, row_id, at) VALUES ('ACCOUNTS', 'U', NEW.id, now());
  ELSE
    INSERT INTO tg_audit (tab, op, row_id, at) VALUES ('ACCOUNTS', 'D', OLD.id, now());
  END IF;
  RETURN NULL;
END $$;
CREATE TRIGGER tg_acc_ai AFTER INSERT ON tg_accounts FOR EACH ROW EXECUTE FUNCTION tg_acc_audit();
CREATE TRIGGER tg_acc_au AFTER UPDATE ON tg_accounts FOR EACH ROW EXECUTE FUNCTION tg_acc_audit();
CREATE TRIGGER tg_acc_ad AFTER DELETE ON tg_accounts FOR EACH ROW EXECUTE FUNCTION tg_acc_audit();

CREATE FUNCTION tg_acc_bal() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  INSERT INTO tg_bal_log VALUES (NEW.id, OLD.balance, NEW.balance);
  RETURN NULL;
END $$;
CREATE TRIGGER tg_acc_bal AFTER UPDATE OF balance ON tg_accounts FOR EACH ROW EXECUTE FUNCTION tg_acc_bal();

-- the statement-level trigger, with a transition table
CREATE FUNCTION tg_acc_stmt() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  INSERT INTO tg_stmt_log SELECT 'ACCOUNTS', 'U' FROM (SELECT 1 FROM changed LIMIT 1) x;
  RETURN NULL;
END $$;
CREATE TRIGGER tg_acc_stmt AFTER UPDATE ON tg_accounts REFERENCING NEW TABLE AS changed FOR EACH STATEMENT
  EXECUTE FUNCTION tg_acc_stmt();

CREATE SEQUENCE tg_ord_seq START WITH 1000;
CREATE TABLE tg_orders (id numeric(10) PRIMARY KEY DEFAULT nextval('tg_ord_seq'), account_id numeric(10),
                        amount numeric(12,2), created timestamp(0));
INSERT INTO tg_orders VALUES (1, 1, 10, '2024-02-01'), (2, 1, 20.5, '2024-02-02'), (3, 3, 30, '2024-02-03');
CREATE FUNCTION tg_ord_bi() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  NEW.created := now();
  RETURN NEW;
END $$;
CREATE TRIGGER tg_ord_bi BEFORE INSERT ON tg_orders FOR EACH ROW EXECUTE FUNCTION tg_ord_bi();

CREATE TABLE tg_limits (id numeric(10) PRIMARY KEY, state varchar(10));
INSERT INTO tg_limits VALUES (1, 'OPEN'), (2, 'CLOSED');
CREATE FUNCTION tg_lim_bu() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF NEW.state = 'CLOSED' AND OLD.state <> 'CLOSED' THEN
    RAISE EXCEPTION 'a row may not be closed here';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER tg_lim_bu BEFORE UPDATE OF state ON tg_limits FOR EACH ROW EXECUTE FUNCTION tg_lim_bu();

-- differs: another message
CREATE TABLE tg_limits2 (id numeric(10) PRIMARY KEY, state varchar(10));
INSERT INTO tg_limits2 VALUES (1, 'OPEN'), (2, 'CLOSED');
CREATE FUNCTION tg_lim2_bu() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF NEW.state = 'CLOSED' AND OLD.state <> 'CLOSED' THEN
    RAISE EXCEPTION 'closing this row is not allowed';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER tg_lim2_bu BEFORE UPDATE OF state ON tg_limits2 FOR EACH ROW EXECUTE FUNCTION tg_lim2_bu();

-- differs: does not raise
CREATE TABLE tg_limits3 (id numeric(10) PRIMARY KEY, state varchar(10));
INSERT INTO tg_limits3 VALUES (1, 'OPEN'), (2, 'CLOSED');
CREATE FUNCTION tg_lim3_bu() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  RETURN NEW;
END $$;
CREATE TRIGGER tg_lim3_bu BEFORE UPDATE OF state ON tg_limits3 FOR EACH ROW EXECUTE FUNCTION tg_lim3_bu();

-- differs: does not stamp the clock
CREATE TABLE tg_stamp_d (id numeric(10) PRIMARY KEY, label varchar(20), touched timestamp(0));
INSERT INTO tg_stamp_d VALUES (1, 'one', '2023-05-01'), (2, 'two', '2023-05-02');
CREATE FUNCTION tg_stamp_bu() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  RETURN NEW;
END $$;
CREATE TRIGGER tg_stamp_bu BEFORE UPDATE ON tg_stamp_d FOR EACH ROW EXECUTE FUNCTION tg_stamp_bu();

-- differs: the key is not taken from the sequence
CREATE SEQUENCE tg_seqd_seq START WITH 500;
CREATE TABLE tg_seq_d (id numeric(10) NOT NULL PRIMARY KEY, label varchar(20));
INSERT INTO tg_seq_d VALUES (1, 'one'), (2, 'two');
CREATE FUNCTION tg_seqd_bi() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  RETURN NEW;
END $$;
CREATE TRIGGER tg_seqd_bi BEFORE INSERT ON tg_seq_d FOR EACH ROW EXECUTE FUNCTION tg_seqd_bi();

-- differs: another value in the audit row
CREATE TABLE tg_audit_d (id numeric(10) PRIMARY KEY, label varchar(20));
INSERT INTO tg_audit_d VALUES (1, 'one'), (2, 'two');
CREATE FUNCTION tg_auditd_ad() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  INSERT INTO tg_audit (tab, op, row_id, at) VALUES ('AUDIT_D', 'DEL', OLD.id, now());
  RETURN NULL;
END $$;
CREATE TRIGGER tg_auditd_ad AFTER DELETE ON tg_audit_d FOR EACH ROW EXECUTE FUNCTION tg_auditd_ad();

-- differs: no audit row
CREATE TABLE tg_items (id numeric(10) PRIMARY KEY, qty numeric(10));
INSERT INTO tg_items VALUES (1, 5), (2, 7);
CREATE FUNCTION tg_items_au() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  RETURN NULL;
END $$;
CREATE TRIGGER tg_items_au AFTER UPDATE ON tg_items FOR EACH ROW EXECUTE FUNCTION tg_items_au();

-- differs: an update that changes nothing writes no audit row here
CREATE TABLE tg_prices (id numeric(10) PRIMARY KEY, price numeric(10,2));
INSERT INTO tg_prices VALUES (1, 9.99), (2, 19.99);
CREATE FUNCTION tg_prices_au() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  INSERT INTO tg_audit (tab, op, row_id, at) VALUES ('PRICES', 'U', NEW.id, now());
  RETURN NULL;
END $$;
CREATE TRIGGER tg_prices_au AFTER UPDATE ON tg_prices FOR EACH ROW WHEN (OLD.* IS DISTINCT FROM NEW.*)
  EXECUTE FUNCTION tg_prices_au();

-- no trigger here (the source has one)
CREATE TABLE tg_notes (id numeric(10) PRIMARY KEY, note varchar(40));
INSERT INTO tg_notes VALUES (1, 'ALPHA'), (2, 'BETA');

-- the compound trigger as a row trigger
CREATE TABLE tg_parts (id numeric(10) PRIMARY KEY, name varchar(20));
INSERT INTO tg_parts VALUES (1, 'bolt'), (2, 'nut');
CREATE FUNCTION tg_parts_ad() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  INSERT INTO tg_audit (tab, op, row_id, at) VALUES ('PARTS', 'D', OLD.id, now());
  RETURN NULL;
END $$;
CREATE TRIGGER tg_parts_ad AFTER DELETE ON tg_parts FOR EACH ROW EXECUTE FUNCTION tg_parts_ad();

CREATE TABLE tg_auto_land (id numeric(10), at timestamp(0));
CREATE TABLE tg_auto_t (id numeric(10) PRIMARY KEY, label varchar(20));
INSERT INTO tg_auto_t VALUES (1, 'one'), (2, 'two');
CREATE FUNCTION tg_auto_ai() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  INSERT INTO tg_auto_land VALUES (NEW.id, now());
  RETURN NULL;
END $$;
CREATE TRIGGER tg_auto_ai AFTER INSERT ON tg_auto_t FOR EACH ROW EXECUTE FUNCTION tg_auto_ai();
CREATE FUNCTION tg_auto_bu() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  NEW.label := lower(NEW.label);
  RETURN NEW;
END $$;
CREATE TRIGGER tg_auto_bu BEFORE UPDATE ON tg_auto_t FOR EACH ROW EXECUTE FUNCTION tg_auto_bu();

-- tg_cc_prefs: the port writes its log row in the same transaction (no package, no autonomous transaction)
CREATE TABLE tg_cc_logs (id numeric(10), text varchar(200));
CREATE TABLE tg_cc_prefs (pref_name varchar(30) PRIMARY KEY, pref_value varchar(30));
INSERT INTO tg_cc_prefs VALUES ('LEVEL', 'DEBUG'), ('PROTECT', 'Y');
CREATE FUNCTION tg_cc_biu() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  INSERT INTO tg_cc_logs VALUES (1, NEW.pref_name);
  RETURN NEW;
END $$;
CREATE TRIGGER tg_cc_biu BEFORE INSERT OR UPDATE ON tg_cc_prefs FOR EACH ROW EXECUTE FUNCTION tg_cc_biu();

CREATE VIEW tg_acc_v AS SELECT id, name FROM tg_accounts;

-- procedures ported as set-returning functions: a cursor becomes the rows, OUT parameters the columns of the row
CREATE FUNCTION tg_acc_list(p_status varchar) RETURNS TABLE (id numeric, name varchar) LANGUAGE sql AS $$
  SELECT a.id, a.name FROM tg_accounts a WHERE a.status = p_status ORDER BY a.id
$$;
CREATE FUNCTION tg_acc_info(p_id numeric) RETURNS TABLE (name varchar, balance numeric) LANGUAGE sql AS $$
  SELECT a.name, a.balance FROM tg_accounts a WHERE a.id = p_id
$$;
-- a procedure on the target only (Unmatched objects)
CREATE PROCEDURE tg_only_here() LANGUAGE plpgsql AS $$
BEGIN
  NULL;
END $$;

-- differs: only the rows at midnight of the day are returned (a date compared with a timestamp)
CREATE TABLE tg_events (id numeric(10) PRIMARY KEY, happened timestamp(0), label varchar(20));
INSERT INTO tg_events VALUES (1, '2024-03-01 00:00:00', 'midnight'), (2, '2024-03-01 09:15:00', 'morning'),
                             (3, '2024-03-02 17:40:00', 'evening');
CREATE FUNCTION tg_events_on(p_day timestamp) RETURNS TABLE (id numeric, label varchar) LANGUAGE sql AS $$
  SELECT e.id, e.label FROM tg_events e WHERE e.happened = p_day::date ORDER BY e.id
$$;

-- differs: only the leading blanks are removed
CREATE TABLE tg_names (id numeric(10) PRIMARY KEY, name varchar(30));
INSERT INTO tg_names VALUES (1, 'Ada'), (2, 'Brian');
CREATE FUNCTION tg_names_biu() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  NEW.name := ltrim(NEW.name);
  RETURN NEW;
END $$;
CREATE TRIGGER tg_names_biu BEFORE INSERT OR UPDATE ON tg_names FOR EACH ROW EXECUTE FUNCTION tg_names_biu();

-- differs: no default for NULL
CREATE TABLE tg_codes (id numeric(10) PRIMARY KEY, code varchar(10));
INSERT INTO tg_codes VALUES (1, 'AB'), (2, 'CD');
CREATE FUNCTION tg_codes_biu() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  NEW.code := upper(NEW.code);
  RETURN NEW;
END $$;
CREATE TRIGGER tg_codes_biu BEFORE INSERT OR UPDATE ON tg_codes FOR EACH ROW EXECUTE FUNCTION tg_codes_biu();

-- the same
CREATE TABLE tg_codes_ok (id numeric(10) PRIMARY KEY, code varchar(10));
INSERT INTO tg_codes_ok VALUES (1, 'AB'), (2, NULL);
CREATE FUNCTION tg_codes_ok_biu() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF NEW.code = 'ZZ' THEN
    NEW.code := 'Z';
  END IF;
  NEW.code := upper(coalesce(NEW.code, 'NONE'));
  RETURN NEW;
END $$;
CREATE TRIGGER tg_codes_ok_biu BEFORE INSERT OR UPDATE ON tg_codes_ok FOR EACH ROW EXECUTE FUNCTION tg_codes_ok_biu();
