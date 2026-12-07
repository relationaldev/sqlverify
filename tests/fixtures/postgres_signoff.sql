-- The application of oracle_signoff.sql ported to PostgreSQL: the first state of the target. The differences are on
-- purpose; see oracle_signoff.sql. postgres_signoff_b.sql changes it into the second state.
CREATE SCHEMA app;
CREATE TABLE app.so_items (id numeric(10) PRIMARY KEY, name varchar(30), code char(6), price numeric(12,2),
  qty numeric(10), note varchar(30), made timestamp(6));
CREATE VIEW app.so_v_same AS SELECT id, name FROM app.so_items;
CREATE VIEW app.so_v_digits AS SELECT id, price / qty AS unit FROM app.so_items;
CREATE VIEW app.so_v_mix AS SELECT id, price / qty AS unit,
  CASE WHEN id = 2 THEN upper(name) ELSE name END::varchar AS label, qty AS amount FROM app.so_items;
CREATE VIEW app.so_v_pad AS SELECT id, rtrim(code)::varchar AS code FROM app.so_items;
CREATE VIEW app.so_v_lead AS SELECT id, name::varchar AS lead FROM app.so_items;
CREATE VIEW app.so_v_empty AS SELECT id, coalesce(note, '')::varchar AS note FROM app.so_items;
CREATE VIEW app.so_v_blank AS SELECT id, coalesce(note, ' ')::varchar AS note FROM app.so_items;
CREATE VIEW app.so_v_round AS SELECT id, made::timestamp(0) AS made FROM app.so_items;
CREATE VIEW app.so_v_cut AS SELECT id, date_trunc('second', made) AS made FROM app.so_items;
CREATE VIEW app.so_v_hour AS SELECT id, made + interval '1 hour' AS made FROM app.so_items;
CREATE VIEW app.so_v_int AS SELECT id, qty * 1000003 + CASE WHEN id = 3 THEN 1 ELSE 0 END AS big FROM app.so_items;
CREATE VIEW app.so_v_sign AS SELECT id, CASE WHEN id = 4 THEN -1 ELSE 1 END * price / qty AS unit FROM app.so_items;
CREATE VIEW app.so_v_shape AS SELECT id FROM app.so_items WHERE id < 5;
CREATE VIEW app.so_v_clock AS SELECT id, localtimestamp(0) AS seen FROM app.so_items WHERE id = 1;
CREATE VIEW app.so_v_rand AS SELECT id, random() AS r FROM app.so_items;
CREATE VIEW app.so_v_drop AS SELECT id FROM app.so_items;
CREATE FUNCTION app.so_f_ratio(p_a numeric, p_b numeric) RETURNS numeric LANGUAGE sql AS $$ SELECT p_a / p_b $$;
CREATE FUNCTION app.so_f_pad(p_s varchar) RETURNS varchar LANGUAGE sql AS $$ SELECT rtrim(rpad(p_s, 12)) $$;
CREATE FUNCTION app.so_f_trim(p_s varchar) RETURNS varchar LANGUAGE sql AS $$ SELECT btrim(p_s) $$;
CREATE FUNCTION app.so_f_stamp(p_day timestamp) RETURNS timestamp LANGUAGE sql AS $$ SELECT p_day $$;
CREATE FUNCTION app.so_f_real(p_n numeric) RETURNS numeric LANGUAGE sql AS
$$ SELECT p_n + CASE WHEN p_n > 5 THEN 2 ELSE 1 END $$;
CREATE FUNCTION app.so_f_mixed(p_n numeric) RETURNS numeric LANGUAGE sql AS
$$ SELECT CASE WHEN p_n = 7 THEN 0 ELSE p_n / 3 END $$;
CREATE FUNCTION app.so_f_same(p_n numeric) RETURNS numeric LANGUAGE sql AS $$ SELECT p_n * 2 $$;
CREATE FUNCTION app.so_f_now() RETURNS timestamp LANGUAGE sql AS $$ SELECT localtimestamp(0) $$;
