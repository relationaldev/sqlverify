-- The application of oracle_packages.sql ported to PostgreSQL, written for the verifier's tests. A template: a name
-- in at-signs is written by the test under one naming convention (tests/test_packages_live.py, `render`):
-- @app.x@ a table, view or standalone function of the application; @pkg.f@ the routine f of the package pkg.
-- label(numeric) differs on purpose (a NULL kind makes the whole text NULL here), and ratio keeps fewer digits.
CREATE TABLE @app.items@ (id numeric(10) PRIMARY KEY, name varchar(40), price numeric(12,4), kind varchar(10),
  added timestamp(0));
CREATE TABLE @app.audit_log@ (id numeric(10), msg varchar(200));
CREATE SEQUENCE @app.audit_seq@;
CREATE VIEW @app.v_items@ AS SELECT id, name FROM @app.items@;
CREATE FUNCTION @app.f_double@(p_n numeric) RETURNS numeric LANGUAGE sql AS $$ SELECT p_n * 2 $$;
CREATE FUNCTION @app.only_on_target@(p_n numeric) RETURNS numeric LANGUAGE sql AS $$ SELECT p_n $$;

CREATE FUNCTION @pkg_util.twice@(p_n numeric) RETURNS numeric LANGUAGE sql AS $$ SELECT p_n * 2 $$;
CREATE PROCEDURE @pkg_util.touch@(p_id numeric) LANGUAGE plpgsql AS $$
BEGIN UPDATE @app.items@ SET added = localtimestamp(0) WHERE id = p_id; END $$;

CREATE FUNCTION @pkg_price.net@(p_id numeric) RETURNS numeric LANGUAGE sql AS
$$ SELECT price FROM @app.items@ WHERE id = p_id $$;
CREATE FUNCTION @pkg_price.gross@(p_amount numeric, p_rate numeric DEFAULT 0.2) RETURNS numeric LANGUAGE sql AS
$$ SELECT round(p_amount * (1 + p_rate), 2) $$;
CREATE FUNCTION @pkg_price.label@(p_id numeric) RETURNS varchar LANGUAGE sql AS
$$ SELECT name || ' ' || kind FROM @app.items@ WHERE id = p_id $$;
CREATE FUNCTION @pkg_price.label@(p_name varchar) RETURNS varchar LANGUAGE sql AS
$$ SELECT CASE WHEN p_name IS NULL OR p_name = '' THEN 'none' ELSE upper(p_name) END $$;
CREATE FUNCTION @pkg_price.ratio@(p_a numeric, p_b numeric) RETURNS numeric LANGUAGE sql AS
$$ SELECT CASE WHEN p_b = 0 THEN NULL ELSE p_a / p_b END $$;
CREATE FUNCTION @pkg_price.with_tax@(p_amount numeric) RETURNS numeric LANGUAGE sql AS
$$ SELECT round(p_amount * 1.25, 2) $$;
CREATE FUNCTION @pkg_price.next_ticket@() RETURNS numeric LANGUAGE plpgsql AS $$
DECLARE n numeric;
BEGIN
  n := coalesce(nullif(current_setting('pkg_price.g_counter', true), '')::numeric, 0) + 1;
  PERFORM set_config('pkg_price.g_counter', n::text, false);
  RETURN n;
END $$;
CREATE FUNCTION @pkg_price.discounted@(p_id numeric) RETURNS numeric LANGUAGE sql AS
$$ SELECT round(price * 0.9, 1) FROM @app.items@ WHERE id = p_id $$;
CREATE FUNCTION @pkg_price.doubled@(p_n numeric) RETURNS numeric LANGUAGE sql AS
$$ SELECT @pkg_util.twice@(p_n) + 1 $$;
CREATE FUNCTION @pkg_price.log_price@(p_id numeric) RETURNS numeric LANGUAGE plpgsql AS $$
BEGIN INSERT INTO @app.audit_log@ (id, msg) VALUES (nextval('@app.audit_seq@'), 'price ' || p_id);
RETURN @pkg_price.net@(p_id); END $$;
CREATE FUNCTION @pkg_price.is_cheap@(p_id numeric) RETURNS boolean LANGUAGE sql AS
$$ SELECT @pkg_price.net@(p_id) < 1 $$;
CREATE FUNCTION @pkg_price.split@(p_in varchar, OUT p_first varchar, OUT p_rest varchar) LANGUAGE sql AS
$$ SELECT substr(p_in, 1, 1), substr(p_in, 2) $$;
CREATE FUNCTION @pkg_price.audit_auto@(p_msg varchar) RETURNS numeric LANGUAGE sql AS $$ SELECT 1::numeric $$;
CREATE FUNCTION @pkg_price.via_util@(p_id numeric) RETURNS numeric LANGUAGE plpgsql AS $$
BEGIN CALL @pkg_util.touch@(p_id); RETURN 1; END $$;
CREATE FUNCTION @pkg_price.dyn_count@(p_table varchar) RETURNS numeric LANGUAGE plpgsql AS $$
DECLARE v numeric; BEGIN EXECUTE 'SELECT count(*) FROM ' || p_table INTO v; RETURN v; END $$;
CREATE FUNCTION @pkg_price.obj_count@() RETURNS numeric LANGUAGE sql AS $$ SELECT count(*) FROM pg_class $$;
CREATE FUNCTION @pkg_price.fmt@(p_rec @app.items@) RETURNS varchar LANGUAGE sql AS $$ SELECT (p_rec).name $$;
CREATE FUNCTION @pkg_price.amb@(p_n numeric) RETURNS numeric LANGUAGE sql AS $$ SELECT p_n $$;
CREATE FUNCTION @pkg_price.amb@(p_n numeric, p_m numeric DEFAULT 1) RETURNS numeric LANGUAGE sql AS
$$ SELECT p_n + p_m $$;
CREATE FUNCTION @pkg_price.pick@(p_n numeric) RETURNS numeric LANGUAGE sql AS $$ SELECT 1::numeric $$;
CREATE FUNCTION @pkg_price.pick@(p_n double precision) RETURNS numeric LANGUAGE sql AS $$ SELECT 2::numeric $$;
CREATE FUNCTION @pkg_price.missing_on_targt@(p_n numeric) RETURNS numeric LANGUAGE sql AS $$ SELECT p_n $$;
CREATE PROCEDURE @pkg_price.reprice@(p_id numeric) LANGUAGE sql AS
$$ UPDATE @app.items@ SET price = price * 1.1 WHERE id = p_id $$;
CREATE FUNCTION @mixedpkg.calc@(p_n numeric) RETURNS numeric LANGUAGE sql AS
$$ SELECT CASE WHEN p_n > 10 THEN p_n * 2 ELSE p_n END $$;
