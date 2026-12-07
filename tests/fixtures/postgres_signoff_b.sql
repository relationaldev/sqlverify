-- The second state of the target of postgres_signoff.sql: applied on top of the first. What changes, and the category
-- each object takes in the section Since the last run (with the strict reading, no rule in force):
--   so_v_pad     repaired (the blanks of CHAR kept)                         FIXED
--   so_v_shape   repaired (every row)                                       FIXED
--   so_f_real    repaired                                                   FIXED
--   so_v_same    a new difference (a name in capitals)                      NEW
--   so_f_same    a new difference                                           NEW
--   so_v_mix     label repaired, amount now differs: other columns          CHANGED
--   so_v_hour    an extra row: SHAPE where it was DIFFERENT                 CHANGED
--   so_v_drop    dropped from the target                                    DISAPPEARED
--   so_v_new     created on the target                                      APPEARED
--   every other object                                                      UNCHANGED (the clock and random views,
--                                                                            and so_f_now, UNDEFINED both times)
DROP VIEW app.so_v_pad;
CREATE VIEW app.so_v_pad AS SELECT id, code::char(6) AS code FROM app.so_items;
DROP VIEW app.so_v_shape;
CREATE VIEW app.so_v_shape AS SELECT id FROM app.so_items;
CREATE OR REPLACE FUNCTION app.so_f_real(p_n numeric) RETURNS numeric LANGUAGE sql AS $$ SELECT p_n + 1 $$;
DROP VIEW app.so_v_same;
CREATE VIEW app.so_v_same AS SELECT id, CASE WHEN id = 5 THEN upper(name) ELSE name END::varchar AS name
  FROM app.so_items;
CREATE OR REPLACE FUNCTION app.so_f_same(p_n numeric) RETURNS numeric LANGUAGE sql AS
$$ SELECT p_n * CASE WHEN p_n = 1 THEN 3 ELSE 2 END $$;
DROP VIEW app.so_v_mix;
CREATE VIEW app.so_v_mix AS SELECT id, price / qty AS unit, name::varchar AS label,
  qty + CASE WHEN id = 3 THEN 1 ELSE 0 END AS amount FROM app.so_items;
DROP VIEW app.so_v_hour;
CREATE VIEW app.so_v_hour AS SELECT id, made + interval '1 hour' AS made FROM app.so_items
  UNION ALL SELECT 99, NULL::timestamp;
DROP VIEW app.so_v_drop;
CREATE VIEW app.so_v_new AS SELECT id, name FROM app.so_items;
