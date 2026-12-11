-- The fixture of tests/test_upgrade_live.py: the same code and rows, loaded on an older and a newer PostgreSQL
-- (16 and 18 in the tests). Schema upg is compared; upg_other and upg_ext hold code that is not read.
CREATE SCHEMA upg;
CREATE SCHEMA upg_other;
CREATE SCHEMA upg_ext;
CREATE EXTENSION IF NOT EXISTS pgcrypto SCHEMA upg_ext;
CREATE EXTENSION IF NOT EXISTS dblink SCHEMA upg_ext;
CREATE EXTENSION IF NOT EXISTS postgres_fdw SCHEMA upg_ext;
CREATE SERVER upg_remote FOREIGN DATA WRAPPER postgres_fdw OPTIONS (host '127.0.0.1', dbname 'nowhere');

CREATE TABLE upg.orders (
    id integer PRIMARY KEY,
    amount numeric(10, 2) NOT NULL,
    note text,
    span text,          -- an interval as text
    zone_text text      -- a timestamp with a time zone abbreviation, as text
);
INSERT INTO upg.orders VALUES
    (1, 10.50, 'first', '1 day', '2024-06-01 12:00:00+00'),
    (2, 20.00, 'second', '2 hours', '2024-06-01 12:00:00+00'),
    (3, 30.25, 'third', '1 day ago 2 hours', '2024-06-01 12:00 IST'),
    (4, 40.00, NULL, '3 days ago', '2024-06-01 12:00 IST'),
    (5, 55.55, 'fifth', '10 minutes', '2024-06-01 12:00:00+00');
CREATE TABLE upg.parent (id integer PRIMARY KEY, name text);
CREATE TABLE upg.child (id integer PRIMARY KEY, parent_id integer REFERENCES upg.parent ON DELETE RESTRICT);
INSERT INTO upg.parent VALUES (1, 'kept'), (2, 'free');
INSERT INTO upg.child VALUES (10, 1);
CREATE TABLE upg.audit (order_id integer, what text);
CREATE TABLE upg.marker (n integer);
CREATE SEQUENCE upg.order_seq;
CREATE FOREIGN TABLE upg.remote_rates (code text, rate numeric) SERVER upg_remote;

CREATE FUNCTION upg_other.helper(p integer) RETURNS integer LANGUAGE sql AS 'SELECT p + 1';

-- ---------------------------------------------------------------- agree
CREATE VIEW upg.v_totals AS SELECT count(*) AS n, sum(amount) AS total, max(id) AS last_id FROM upg.orders;
CREATE VIEW upg.v_notes AS SELECT id, upper(coalesce(note, '-')) AS note, round(amount * 1.1, 2) AS gross
    FROM upg.orders;
CREATE FUNCTION upg.f_amount(p_id integer) RETURNS numeric LANGUAGE sql STABLE AS
    'SELECT amount FROM upg.orders WHERE id = p_id';
CREATE FUNCTION upg.f_label(p_id integer) RETURNS text LANGUAGE plpgsql STABLE AS $$
BEGIN
    RETURN (SELECT format('%s-%s', id, lower(coalesce(note, 'none'))) FROM upg.orders WHERE id = p_id);
END $$;
CREATE FUNCTION upg.f_fmt(p integer) RETURNS text LANGUAGE sql IMMUTABLE AS 'SELECT lpad(p::text, 5, ''0'')';
CREATE FUNCTION upg.f_fmt(p text) RETURNS text LANGUAGE sql IMMUTABLE AS 'SELECT rpad(p, 5, ''*'')';
CREATE FUNCTION upg.f_orders_from(p_id integer) RETURNS SETOF upg.orders LANGUAGE sql STABLE AS
    'SELECT * FROM upg.orders WHERE id >= p_id ORDER BY id';

-- ---------------------------------------------------------------- real differences between 16 and 18
-- PostgreSQL 17: "ago" only at the end of an interval value
CREATE FUNCTION upg.f_span(p_id integer) RETURNS interval LANGUAGE sql STABLE AS
    'SELECT span::interval FROM upg.orders WHERE id = p_id';
-- PostgreSQL 18: the session's time zone abbreviations come before timezone_abbreviations (IST in Asia/Kolkata)
CREATE FUNCTION upg.f_local(p_id integer) RETURNS timestamptz LANGUAGE plpgsql STABLE AS $$
BEGIN
    PERFORM set_config('TimeZone', 'Asia/Kolkata', true);
    RETURN (SELECT zone_text::timestamptz FROM upg.orders WHERE id = p_id);
END $$;
-- PostgreSQL 18: a RESTRICT foreign key violation is SQLSTATE 23001 (was 23503); compared with the door open
CREATE FUNCTION upg.f_try_remove(p_id integer) RETURNS text LANGUAGE plpgsql AS $$
BEGIN
    DELETE FROM upg.parent WHERE id = p_id;
    RETURN 'removed';
EXCEPTION WHEN OTHERS THEN
    RETURN SQLSTATE;
END $$;

-- ---------------------------------------------------------------- left out: default deny on the source
CREATE FUNCTION upg.f_next_id() RETURNS bigint LANGUAGE sql AS 'SELECT nextval(''upg.order_seq'')';
CREATE FUNCTION upg.f_notify(p_id integer) RETURNS integer LANGUAGE plpgsql AS $$
BEGIN PERFORM pg_notify('orders', p_id::text); RETURN p_id; END $$;
CREATE FUNCTION upg.f_notify_stmt(p_id integer) RETURNS integer LANGUAGE plpgsql AS $$
BEGIN NOTIFY orders; RETURN p_id; END $$;
CREATE FUNCTION upg.f_lock(p_id integer) RETURNS boolean LANGUAGE sql AS 'SELECT pg_try_advisory_lock(p_id)';
CREATE FUNCTION upg.f_kill(p_id integer) RETURNS boolean LANGUAGE sql AS 'SELECT pg_cancel_backend(p_id)';
CREATE FUNCTION upg.f_nap(p_id integer) RETURNS integer LANGUAGE plpgsql AS $$
BEGIN PERFORM pg_sleep(5); RETURN p_id; END $$;
CREATE FUNCTION upg.f_short_nap(p_id integer) RETURNS integer LANGUAGE plpgsql AS $$
BEGIN PERFORM pg_sleep(0.01); RETURN p_id; END $$;
CREATE FUNCTION upg.f_set_session(p_id integer) RETURNS integer LANGUAGE plpgsql AS $$
BEGIN PERFORM set_config('upg.last', p_id::text, false); RETURN p_id; END $$;
CREATE FUNCTION upg.f_set_stmt(p_id integer) RETURNS integer LANGUAGE plpgsql AS $$
BEGIN SET work_mem = '8MB'; RETURN p_id; END $$;
CREATE FUNCTION upg.f_read_file(p_id integer) RETURNS text LANGUAGE sql AS 'SELECT pg_read_file(''postgresql.conf'', 0, p_id)';
CREATE FUNCTION upg.f_large_object(p_id integer) RETURNS bytea LANGUAGE sql AS 'SELECT lo_get(p_id)';
CREATE FUNCTION upg.f_copy(p_id integer) RETURNS integer LANGUAGE plpgsql AS $$
BEGIN COPY upg.orders TO PROGRAM 'cat > /dev/null'; RETURN p_id; END $$;
CREATE FUNCTION upg.f_unlisted(p_id integer) RETURNS integer LANGUAGE sql AS 'SELECT pg_column_size(p_id)';
CREATE FUNCTION upg.f_extension(p_id integer) RETURNS text LANGUAGE sql AS
    'SELECT encode(upg_ext.digest(p_id::text, ''sha256''), ''hex'')';
CREATE FUNCTION upg.f_other_schema(p_id integer) RETURNS integer LANGUAGE sql AS 'SELECT upg_other.helper(p_id)';
CREATE FUNCTION upg.f_dblink(p_id integer) RETURNS text LANGUAGE sql AS
    'SELECT upg_ext.dblink_connect(''c'' || p_id, ''dbname=nowhere'')';
CREATE FUNCTION upg.f_remote(p_id integer) RETURNS numeric LANGUAGE sql AS
    'SELECT rate FROM upg.remote_rates WHERE code = p_id::text';
CREATE FUNCTION upg.f_dynamic(p_id integer) RETURNS integer LANGUAGE plpgsql AS $$
DECLARE r integer; BEGIN EXECUTE 'SELECT ' || p_id INTO r; RETURN r; END $$;
CREATE FUNCTION upg.f_calls_notify(p_id integer) RETURNS integer LANGUAGE sql AS 'SELECT upg.f_notify(p_id)';
CREATE VIEW upg.v_next AS SELECT nextval('upg.order_seq') AS next_id;
CREATE VIEW upg.v_notifies AS SELECT id, upg.f_notify(id) AS n FROM upg.orders;

-- ---------------------------------------------------------------- refused by the read-only source
-- a write the reading of the text misses: through a view that calls a writing function
CREATE FUNCTION upg.f_bump(p_id integer) RETURNS integer LANGUAGE plpgsql AS $$
BEGIN INSERT INTO upg.marker VALUES (p_id); RETURN p_id; END $$;
CREATE VIEW upg.v_bumped AS SELECT id, upg.f_bump(id) AS b FROM upg.orders;
CREATE FUNCTION upg.f_through_view(p_id integer) RETURNS integer LANGUAGE sql AS
    'SELECT b FROM upg.v_bumped WHERE id = p_id';
-- a row lock, which a read-only transaction refuses
CREATE FUNCTION upg.f_lock_row(p_id integer) RETURNS numeric LANGUAGE plpgsql AS $$
DECLARE a numeric; BEGIN SELECT amount INTO a FROM upg.orders WHERE id = p_id FOR UPDATE; RETURN a; END $$;

-- ---------------------------------------------------------------- the door: procedures, triggers, the guard
CREATE PROCEDURE upg.p_add_order(p_id integer, p_amount numeric) LANGUAGE plpgsql AS $$
BEGIN
    INSERT INTO upg.orders (id, amount, note) VALUES (p_id + 100, p_amount, 'added');
END $$;
CREATE PROCEDURE upg.p_remove_parent(p_id integer) LANGUAGE plpgsql AS $$
BEGIN
    DELETE FROM upg.parent WHERE id = p_id;
END $$;
CREATE PROCEDURE upg.p_commits(p_n integer) LANGUAGE plpgsql AS $$
BEGIN
    INSERT INTO upg.marker VALUES (p_n);
    COMMIT;
END $$;
CREATE FUNCTION upg.t_audit() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    INSERT INTO upg.audit VALUES (NEW.id, TG_OP || ':' || coalesce(NEW.note, '-'));
    RETURN NEW;
END $$;
CREATE TRIGGER trg_orders_audit AFTER INSERT OR UPDATE ON upg.orders FOR EACH ROW EXECUTE FUNCTION upg.t_audit();

-- ---------------------------------------------------------------- limits (schema upg_lim, a run of its own)
CREATE SCHEMA upg_lim;
CREATE TABLE upg_lim.seed (id integer PRIMARY KEY);
INSERT INTO upg_lim.seed VALUES (1), (2);
CREATE FUNCTION upg_lim.f_slow(p_id integer) RETURNS bigint LANGUAGE sql STABLE AS
    'SELECT count(*) FROM generate_series(1, 2000000000) WHERE p_id IS NOT NULL';
CREATE FUNCTION upg_lim.f_many(p_id integer) RETURNS SETOF integer LANGUAGE sql STABLE AS
    'SELECT generate_series(1, 100005) WHERE p_id IS NOT NULL';
CREATE VIEW upg_lim.v_slow AS SELECT count(*) AS n FROM generate_series(1, 2000000000);

-- ---------------------------------------------------------------- fix round (schema upg_new, a run of its own)
-- things new in the newer version (an error on the source only), changes of a result, the SQLSTATE of an error,
-- a routine's own SET TimeZone, a RESTRICT violation a routine catches as foreign_key_violation, a procedure that
-- writes through an automatically updatable view, and the unusual values (negative intervals, format patterns,
-- characters of Unicode 16.0). PL/pgSQL statements are parsed when they first run: with check_function_bodies off,
-- a syntax of the newer version loads on the older server too, as from a dump.
CREATE SCHEMA upg_new;
CREATE TABLE upg_new.items (id integer PRIMARY KEY, amount numeric(10, 2), roman text, zone_text text);
INSERT INTO upg_new.items VALUES (1, 10.00, 'XIV', '2024-06-01 12:00 IST'), (2, 20.00, 'IX', '2024-06-01 12:00 IST');
CREATE TABLE upg_new.parent (id integer PRIMARY KEY);
CREATE TABLE upg_new.child (id integer PRIMARY KEY, parent_id integer REFERENCES upg_new.parent ON DELETE RESTRICT);
INSERT INTO upg_new.parent VALUES (1), (2);
INSERT INTO upg_new.child VALUES (10, 1), (20, 2);
CREATE VIEW upg_new.v_amounts AS SELECT id, amount FROM upg_new.items;  -- automatically updatable
SET check_function_bodies = off;
CREATE FUNCTION upg_new.f_bin(p_id integer) RETURNS text LANGUAGE plpgsql STABLE AS $$
BEGIN RETURN to_bin(p_id); END $$;
CREATE FUNCTION upg_new.f_sorted(p_id integer) RETURNS integer[] LANGUAGE plpgsql STABLE AS $$
BEGIN RETURN array_sort(ARRAY[p_id, 3, 1]); END $$;
CREATE FUNCTION upg_new.f_at_local(p_id integer) RETURNS text LANGUAGE plpgsql STABLE AS $$
BEGIN RETURN (timestamp '2024-01-01 10:00' AT LOCAL)::text || p_id; END $$;
CREATE FUNCTION upg_new.f_timeout(p_id integer) RETURNS text LANGUAGE plpgsql STABLE AS $$
BEGIN RETURN current_setting('transaction_timeout') || p_id; END $$;
CREATE FUNCTION upg_new.f_roman(p_id integer) RETURNS numeric LANGUAGE plpgsql STABLE AS $$
BEGIN RETURN (SELECT to_number(roman, 'RN') FROM upg_new.items WHERE id = p_id); END $$;
CREATE FUNCTION upg_new.f_xpath(p_id integer) RETURNS text LANGUAGE plpgsql STABLE AS $$
BEGIN RETURN xpath('/a[' || p_id, '<a/>'::xml)::text; END $$;
CREATE FUNCTION upg_new.f_zone(p_id integer) RETURNS timestamptz LANGUAGE sql STABLE SET TimeZone = 'Asia/Kolkata' AS
    'SELECT zone_text::timestamptz FROM upg_new.items WHERE id = p_id';
CREATE FUNCTION upg_new.f_quarter(p_span interval) RETURNS numeric LANGUAGE sql IMMUTABLE AS
    'SELECT extract(quarter FROM p_span)';
CREATE FUNCTION upg_new.f_parse(p_fmt text) RETURNS numeric LANGUAGE plpgsql IMMUTABLE AS $$
BEGIN RETURN to_number('XIV', p_fmt); END $$;
CREATE FUNCTION upg_new.f_norm(p_txt text) RETURNS integer LANGUAGE sql IMMUTABLE AS
    'SELECT length(normalize(p_txt, NFKD))';
CREATE FUNCTION upg_new.f_free(p_id integer) RETURNS text LANGUAGE plpgsql AS $$
BEGIN
    DELETE FROM upg_new.parent WHERE id = p_id;
    RETURN 'removed';
EXCEPTION WHEN foreign_key_violation THEN
    RETURN 'in use';
END $$;
CREATE PROCEDURE upg_new.p_set_amount(p_id integer, p_amount numeric) LANGUAGE plpgsql AS $$
BEGIN
    UPDATE upg_new.v_amounts SET amount = p_amount WHERE id = p_id;
END $$;
CREATE PROCEDURE upg_new.p_xpath(p_id integer) LANGUAGE plpgsql AS $$
BEGIN
    PERFORM xpath('/a[' || p_id, '<a/>'::xml);
END $$;
RESET check_function_bodies;
CREATE VIEW upg_new.v_bin AS SELECT id, upg_new.f_bin(id) AS bin FROM upg_new.items;
CREATE VIEW upg_new.v_grouping AS
    SELECT DISTINCT ON (a, b) a, b FROM (VALUES (1, 1), (2, 2)) AS t (a, b) WHERE a = b
    GROUP BY GROUPING SETS ((a, b), (a)) ORDER BY a, b;

-- ---------------------------------------------------------------- second fix round (schema upg_r2, a run of its own)
-- types of the database (an enum, a composite, a range, a domain, an array of an enum) whose object identifiers
-- differ on the two servers: as many filler types as the server's major version are made first; an enum whose labels
-- differ from PostgreSQL 17 on; names qualified with pg_catalog and a real reader of the catalog; an aggregate and a
-- window function; functions that change data and return void, SETOF, TABLE or OUT parameters
CREATE SCHEMA upg_r2;
DO $$
BEGIN
    FOR i IN 1 .. current_setting('server_version_num')::integer / 10000 LOOP
        EXECUTE format('CREATE TYPE upg_r2.filler_%s AS (a integer)', i);
    END LOOP;
END $$;
CREATE TYPE upg_r2.rating AS ENUM ('low', 'mid', 'high');
CREATE TYPE upg_r2.grade AS ENUM ('a', 'b');
DO $$
BEGIN
    IF current_setting('server_version_num')::integer >= 170000 THEN
        ALTER TYPE upg_r2.grade ADD VALUE 'c';
    END IF;
END $$;
CREATE TYPE upg_r2.addr AS (street text, zip integer);
CREATE TYPE upg_r2.floatrange AS RANGE (subtype = float8);
CREATE DOMAIN upg_r2.posint AS integer CHECK (VALUE > 0);
CREATE TABLE upg_r2.items (id integer PRIMARY KEY, name text NOT NULL, r upg_r2.rating, q upg_r2.posint,
                           a upg_r2.addr, fr upg_r2.floatrange, rs upg_r2.rating[]);
INSERT INTO upg_r2.items VALUES (1, 'one', 'low', 3, ROW('main', 100), '[1.5,2.5)', '{low,high}'),
                                (2, 'two', 'high', 7, ROW('side', 200), '[3,4]', '{mid}'),
                                (3, 'three', NULL, NULL, NULL, NULL, NULL);
CREATE TABLE upg_r2.grades (id integer PRIMARY KEY, g upg_r2.grade);
INSERT INTO upg_r2.grades VALUES (1, 'a'), (2, 'b');
CREATE TABLE upg_r2.log (id serial PRIMARY KEY, msg text);
CREATE VIEW upg_r2.v_typed AS SELECT id, name, r, q, a, fr, rs FROM upg_r2.items;
CREATE VIEW upg_r2.v_grade AS SELECT id, g FROM upg_r2.grades;
CREATE FUNCTION upg_r2.f_rating_of(p_id integer) RETURNS upg_r2.rating LANGUAGE sql STABLE AS
    'SELECT r FROM upg_r2.items WHERE id = p_id';
CREATE FUNCTION upg_r2.f_addr_of(p_id integer) RETURNS upg_r2.addr LANGUAGE sql STABLE AS
    'SELECT a FROM upg_r2.items WHERE id = p_id';
CREATE FUNCTION upg_r2.f_label(p_id integer) RETURNS text LANGUAGE sql STABLE AS
    'SELECT name OPERATOR(pg_catalog.||) ''#'' OPERATOR(pg_catalog.||) id::text FROM upg_r2.items WHERE id = p_id';
CREATE FUNCTION upg_r2.f_upper(p_id integer) RETURNS text LANGUAGE sql STABLE AS
    'SELECT pg_catalog.upper(name)::pg_catalog.text FROM upg_r2.items WHERE id = p_id';
CREATE FUNCTION upg_r2.f_columns(p_table text) RETURNS bigint LANGUAGE sql STABLE AS
    'SELECT count(*) FROM pg_catalog.pg_attribute a JOIN pg_catalog.pg_class c ON c.oid = a.attrelid
     WHERE c.relname = p_table AND a.attnum > 0';
CREATE FUNCTION upg_r2.gc_step(acc text, x text) RETURNS text LANGUAGE sql IMMUTABLE AS
    'SELECT CASE WHEN acc IS NULL THEN x ELSE acc || '','' || x END';
CREATE AGGREGATE upg_r2.group_concat(text) (SFUNC = upg_r2.gc_step, STYPE = text);
CREATE FUNCTION upg_r2.f_row_number() RETURNS bigint LANGUAGE internal WINDOW IMMUTABLE AS 'window_row_number';
CREATE FUNCTION upg_r2.f_add_log(p_msg text) RETURNS void LANGUAGE plpgsql AS $$
BEGIN INSERT INTO upg_r2.log (msg) VALUES (p_msg); END $$;
CREATE FUNCTION upg_r2.f_add_logs(p_msg text) RETURNS SETOF upg_r2.log LANGUAGE plpgsql AS $$
BEGIN RETURN QUERY INSERT INTO upg_r2.log (msg) VALUES (p_msg), (p_msg || '2') RETURNING *; END $$;
CREATE FUNCTION upg_r2.f_add_log_t(p_msg text) RETURNS TABLE (log_id integer, log_msg text) LANGUAGE plpgsql AS $$
BEGIN RETURN QUERY INSERT INTO upg_r2.log (msg) VALUES (p_msg) RETURNING id, msg; END $$;
CREATE FUNCTION upg_r2.f_add_log_out(p_msg text, OUT o_id integer, OUT o_msg text) LANGUAGE plpgsql AS $$
BEGIN INSERT INTO upg_r2.log (msg) VALUES (p_msg) RETURNING id, msg INTO o_id, o_msg; END $$;
CREATE FUNCTION upg_r2.f_promote(p_id integer) RETURNS void LANGUAGE plpgsql AS $$
BEGIN UPDATE upg_r2.items SET r = 'high', rs = rs || 'high'::upg_r2.rating WHERE id = p_id; END $$;
CREATE FUNCTION upg_r2.f_regrade(p_id integer) RETURNS void LANGUAGE plpgsql AS $$
BEGIN UPDATE upg_r2.grades SET g = 'a' WHERE id = p_id; END $$;
CREATE FUNCTION upg_r2.f_dyn_log(p_msg text) RETURNS void LANGUAGE plpgsql AS $$
BEGIN EXECUTE 'INSERT INTO upg_r2.log (msg) VALUES ($1)' USING p_msg; END $$;
CREATE FUNCTION upg_r2.f_notify_log(p_msg text) RETURNS void LANGUAGE plpgsql AS $$
BEGIN PERFORM pg_notify('upg_r2', p_msg); END $$;

-- ---------------------------------------------------------------- read only without the door (schema upg_ro, a run of its own)
-- functions that write as a message queue's do: by dynamic SQL into a table with an identity column (SETOF bigint), a
-- dynamic UPDATE ... RETURNING (SETOF a composite), a DROP TABLE IF EXISTS by dynamic SQL reached from a function that
-- returns boolean, a void function that updates a row, a function that calls the first, and an overload that calls
-- it; and functions that only read (rows, one value). Without the door none that may write is called on either side.
CREATE SCHEMA upg_ro;
CREATE TYPE upg_ro.message AS (msg_id bigint, read_ct integer, message text);
CREATE TABLE upg_ro.q_jobs (msg_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, read_ct integer NOT NULL DEFAULT 0,
                            message text);
INSERT INTO upg_ro.q_jobs (message) VALUES ('one'), ('two'), ('three');
CREATE TABLE upg_ro.q_spare (id integer PRIMARY KEY);
INSERT INTO upg_ro.q_spare VALUES (1);
CREATE TABLE upg_ro.queues (queue_name text PRIMARY KEY, n integer);
INSERT INTO upg_ro.queues VALUES ('jobs', 1), ('spare', 2);
CREATE FUNCTION upg_ro.f_send(queue_name text, msg text) RETURNS SETOF bigint LANGUAGE plpgsql AS $$
DECLARE
    sql text;
BEGIN
    sql := format($QUERY$ INSERT INTO upg_ro.%I (message) VALUES ($1) RETURNING msg_id $QUERY$, 'q_' || queue_name);
    RETURN QUERY EXECUTE sql USING msg;
END $$;
CREATE FUNCTION upg_ro.f_send(queue_name text, msg text, copies integer) RETURNS SETOF bigint LANGUAGE plpgsql AS $$
BEGIN
    FOR i IN 1 .. copies LOOP
        RETURN QUERY SELECT * FROM upg_ro.f_send(queue_name, msg);
    END LOOP;
END $$;
CREATE FUNCTION upg_ro.f_read(queue_name text, qty integer) RETURNS SETOF upg_ro.message LANGUAGE plpgsql AS $$
DECLARE
    sql text;
BEGIN
    sql := format($QUERY$ UPDATE upg_ro.%I m SET read_ct = m.read_ct + 1 WHERE m.msg_id <= $1
                  RETURNING m.msg_id, m.read_ct, m.message $QUERY$, 'q_' || queue_name);
    RETURN QUERY EXECUTE sql USING qty;
END $$;
CREATE FUNCTION upg_ro.f_drop_table(queue_name text) RETURNS void LANGUAGE plpgsql AS $$
BEGIN
    EXECUTE format($QUERY$ DROP TABLE IF EXISTS upg_ro.%I $QUERY$, 'q_' || queue_name);
END $$;
CREATE FUNCTION upg_ro.f_drop_queue(queue_name text) RETURNS boolean LANGUAGE plpgsql AS $$
BEGIN
    PERFORM upg_ro.f_drop_table(queue_name);
    RETURN true;
END $$;
CREATE FUNCTION upg_ro.f_touch(p_id bigint) RETURNS void LANGUAGE plpgsql AS $$
BEGIN
    UPDATE upg_ro.q_jobs SET read_ct = read_ct + 1 WHERE msg_id = p_id;
END $$;
CREATE FUNCTION upg_ro.f_send_one(msg text) RETURNS bigint LANGUAGE plpgsql AS $$
DECLARE
    id bigint;
BEGIN
    SELECT s INTO id FROM upg_ro.f_send('jobs', msg) AS s;
    RETURN id;
END $$;
CREATE FUNCTION upg_ro.f_messages(p_min bigint) RETURNS SETOF upg_ro.q_jobs LANGUAGE sql STABLE AS
    'SELECT * FROM upg_ro.q_jobs WHERE msg_id >= p_min ORDER BY msg_id';
CREATE FUNCTION upg_ro.f_count(p_min bigint) RETURNS bigint LANGUAGE sql STABLE AS
    'SELECT count(*) FROM upg_ro.q_jobs WHERE msg_id >= p_min';

-- ---------------------------------------------------------------- last fix round (schemas upg_r3 and upg_r3b, a run of their own)
-- routines named like statement words (delete, create, send, read, archive) beside routines whose statements use those
-- words; routines of one name in two schemas; a quote inside a dollar-quoted string; trigger functions a trigger uses
-- and one no trigger uses; void routines that run DDL, take locks or run dynamic SQL; a VARIADIC parameter; a
-- partitioned table; a foreign key ON DELETE CASCADE under a table with an INSERT OR DELETE trigger; array and enum
-- parameters; a routine that validates its argument against a pattern; a range type and its constructors.
CREATE SCHEMA upg_r3;
CREATE SCHEMA upg_r3b;
CREATE TYPE upg_r3.mood AS ENUM ('sad', 'ok', 'happy');
CREATE TYPE upg_r3.floatrange AS RANGE (subtype = float8);
CREATE TABLE upg_r3.jobs (id bigint PRIMARY KEY, msg text, mood upg_r3.mood);
INSERT INTO upg_r3.jobs VALUES (1, 'one', 'sad'), (2, 'two', 'ok'), (3, 'three', 'happy');
CREATE TABLE upg_r3.events (id integer, y integer, PRIMARY KEY (id, y)) PARTITION BY RANGE (y);
CREATE TABLE upg_r3.events_2024 PARTITION OF upg_r3.events FOR VALUES FROM (2024) TO (2025);
CREATE TABLE upg_r3.events_2025 PARTITION OF upg_r3.events FOR VALUES FROM (2025) TO (2026);
INSERT INTO upg_r3.events VALUES (1, 2024), (2, 2024), (3, 2024), (4, 2025), (5, 2025);
CREATE TABLE upg_r3.orders (id integer PRIMARY KEY, note text);
CREATE TABLE upg_r3.order_lines (id integer PRIMARY KEY, order_id integer REFERENCES upg_r3.orders ON DELETE CASCADE);
CREATE TABLE upg_r3.audit (id integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY, op text);
INSERT INTO upg_r3.orders VALUES (1, 'a'), (2, 'b');
INSERT INTO upg_r3.order_lines VALUES (10, 1), (11, 1), (20, 2);
CREATE FUNCTION upg_r3.t_used() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN INSERT INTO upg_r3.audit (op) VALUES (TG_OP); RETURN NULL; END $$;
CREATE TRIGGER orders_audit AFTER INSERT OR DELETE ON upg_r3.orders FOR EACH ROW EXECUTE FUNCTION upg_r3.t_used();
CREATE FUNCTION upg_r3.t_unused() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN RETURN NEW; END $$;
-- named like statement words
CREATE FUNCTION upg_r3.delete(p_id bigint) RETURNS boolean LANGUAGE plpgsql AS $$
BEGIN EXECUTE format('DELETE FROM upg_r3.%I WHERE id = $1', 'jobs') USING p_id; RETURN true; END $$;
CREATE FUNCTION upg_r3."create"(p_name text) RETURNS void LANGUAGE plpgsql AS $$
BEGIN CREATE TABLE IF NOT EXISTS upg_r3.create_non_partitioned (id integer); PERFORM upg_r3.acquire_queue_lock(p_name);
END $$;
CREATE FUNCTION upg_r3.acquire_queue_lock(p_name text) RETURNS void LANGUAGE plpgsql AS $$
BEGIN PERFORM pg_advisory_xact_lock(hashtext(p_name)); END $$;
CREATE FUNCTION upg_r3.send(p_msg text) RETURNS bigint LANGUAGE plpgsql AS $$
DECLARE n bigint; BEGIN INSERT INTO upg_r3.jobs (id, msg) VALUES (100, p_msg) RETURNING id INTO n; RETURN n; END $$;
CREATE FUNCTION upg_r3.read(p_min bigint) RETURNS SETOF upg_r3.jobs LANGUAGE sql STABLE AS
    'SELECT * FROM upg_r3.jobs WHERE id >= p_min ORDER BY id';
CREATE FUNCTION upg_r3.archive(p_id bigint) RETURNS boolean LANGUAGE plpgsql AS $$
BEGIN EXECUTE 'UPDATE upg_r3.jobs SET msg = msg WHERE id = $1' USING p_id; RETURN true; END $$;
CREATE FUNCTION upg_r3.f_purge(p_id bigint) RETURNS void LANGUAGE plpgsql AS $$
BEGIN DELETE FROM upg_r3.jobs WHERE id = p_id; END $$;
CREATE FUNCTION upg_r3.f_count(p_min bigint) RETURNS bigint LANGUAGE plpgsql STABLE AS $$
BEGIN RETURN (SELECT count(*) FROM upg_r3.jobs WHERE id IN (p_min, p_min + 1) AND EXISTS (SELECT 1 FROM upg_r3.orders)
              AND coalesce(msg, '') <> ''); END $$;
CREATE FUNCTION upg_r3.f_trigger_text(p_table text) RETURNS text LANGUAGE plpgsql IMMUTABLE AS $$
BEGIN RETURN format($q$CREATE TRIGGER t AFTER INSERT ON upg_r3.%I FOR EACH ROW EXECUTE FUNCTION upg_r3.send()$q$,
                    p_table); END $$;
CREATE FUNCTION upg_r3b.f_tmp_count(p integer) RETURNS bigint LANGUAGE plpgsql AS $$
DECLARE n bigint;
BEGIN CREATE TEMPORARY TABLE IF NOT EXISTS tmp_c (a integer) ON COMMIT DROP; INSERT INTO tmp_c VALUES (p);
      SELECT count(*) INTO n FROM tmp_c; RETURN n; END $$;
-- one name in two schemas
CREATE FUNCTION upg_r3.helper(p integer) RETURNS integer LANGUAGE plpgsql AS $$
BEGIN EXECUTE 'SELECT 1'; RETURN p; END $$;
CREATE FUNCTION upg_r3b.helper(p integer) RETURNS integer LANGUAGE sql IMMUTABLE AS 'SELECT p + 1';
CREATE FUNCTION upg_r3.f_a(p integer) RETURNS integer LANGUAGE sql AS 'SELECT upg_r3.helper(p)';
CREATE FUNCTION upg_r3b.f_b(p integer) RETURNS integer LANGUAGE sql AS 'SELECT upg_r3b.helper(p)';
-- a quote inside a dollar-quoted string
CREATE FUNCTION upg_r3.f_quote(p_id bigint) RETURNS void LANGUAGE plpgsql AS $$
DECLARE v text := $m$it's$m$; BEGIN DELETE FROM upg_r3.jobs WHERE id = p_id; END $$;
CREATE FUNCTION upg_r3.f_fmt_count(p_table text) RETURNS bigint LANGUAGE plpgsql AS $$
DECLARE v text := $m$it's$m$; n bigint;
BEGIN EXECUTE format($f$SELECT count(*) FROM upg_r3.%I$f$, p_table) INTO n; RETURN n; END $$;
-- void routines whose reason is another; a VARIADIC parameter
CREATE FUNCTION upg_r3.f_ddl_void() RETURNS void LANGUAGE plpgsql AS $$
BEGIN CREATE TABLE IF NOT EXISTS upg_r3.extra (a integer); END $$;
CREATE FUNCTION upg_r3.f_lock_session(p text) RETURNS void LANGUAGE plpgsql AS $$
BEGIN PERFORM pg_advisory_lock(hashtext(p)); END $$;
CREATE FUNCTION upg_r3.f_lock_xact(p text) RETURNS void LANGUAGE plpgsql AS $$
BEGIN PERFORM pg_advisory_xact_lock(hashtextextended(p, 0)); END $$;
CREATE FUNCTION upg_r3.f_dyn_void(p text) RETURNS void LANGUAGE plpgsql AS $$
BEGIN EXECUTE format('TRUNCATE upg_r3.%I', p); END $$;
CREATE FUNCTION upg_r3.f_join(VARIADIC p_items text[]) RETURNS text LANGUAGE sql IMMUTABLE AS
    'SELECT array_to_string(p_items, ''|'')';
-- array and enum parameters; a routine that validates its argument against a pattern
CREATE FUNCTION upg_r3.f_with_a(p_msgs jsonb[]) RETURNS integer LANGUAGE sql IMMUTABLE AS
    'SELECT count(*)::integer FROM unnest(p_msgs) m WHERE m ? ''a''';
CREATE FUNCTION upg_r3.f_jobs_in(p_ids bigint[]) RETURNS bigint LANGUAGE sql STABLE AS
    'SELECT count(*) FROM upg_r3.jobs WHERE id = ANY (p_ids)';
CREATE FUNCTION upg_r3.f_mood_text(p_feeling upg_r3.mood) RETURNS text LANGUAGE sql IMMUTABLE AS
    'SELECT p_feeling::text || ''!''';
CREATE FUNCTION upg_r3.f_check_name(p_name text) RETURNS integer LANGUAGE plpgsql IMMUTABLE AS $$
BEGIN
    IF p_name IS NULL OR p_name !~ '^q_[0-9]{3}x$' THEN RAISE EXCEPTION 'invalid queue name: %', p_name; END IF;
    RETURN 1;
END $$;
