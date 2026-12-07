-- A small application on Oracle for the tests of the sign-off workflow (tests/test_signoff_live.py): tolerance rules,
-- acceptance entries, the comparison with the last run, recheck and repeatability. Every object is named so_...
-- Its ports are postgres_signoff.sql (the first state of the target) and postgres_signoff_b.sql (the changes that
-- make the second state). Statements are separated by a line holding only a slash.
CREATE TABLE so_items (id NUMBER(10) PRIMARY KEY, name VARCHAR2(30), code CHAR(6), price NUMBER(12,2),
  qty NUMBER(10), note VARCHAR2(30), made TIMESTAMP(6))
/
INSERT INTO so_items VALUES (1, 'Alpha', 'A1', 10, 3, 'first', TIMESTAMP '2024-01-15 10:00:00.700000')
/
INSERT INTO so_items VALUES (2, 'Beta', 'B22', 7.5, 7, NULL, TIMESTAMP '2024-02-01 08:30:15.200000')
/
INSERT INTO so_items VALUES (3, 'Gamma', 'C333', 1, 3, 'third', TIMESTAMP '2024-03-10 23:59:59.600000')
/
INSERT INTO so_items VALUES (4, 'Delta', 'D4', 20, 6, NULL, TIMESTAMP '2024-04-01 12:00:00')
/
INSERT INTO so_items VALUES (5, 'Epsilon', 'E5', 2.2, 9, 'fifth', TIMESTAMP '2024-05-05 05:05:05.500000')
/
-- agrees
CREATE VIEW so_v_same AS SELECT id, name FROM so_items
/
-- digits of a division: Oracle keeps up to 40 significant digits, PostgreSQL 20 (significant_digits)
CREATE VIEW so_v_digits AS SELECT id, price / qty AS unit FROM so_items
/
-- a trap: digits in unit (a rule covers them) and a real difference in label on one row
CREATE VIEW so_v_mix AS SELECT id, price / qty AS unit, name AS label, qty AS amount FROM so_items
/
-- CHAR(6) keeps its blanks on Oracle; the port trims them (trailing_blanks)
CREATE VIEW so_v_pad AS SELECT id, code FROM so_items
/
-- a trap: a leading blank is not a trailing one
CREATE VIEW so_v_lead AS SELECT id, ' ' || name AS lead FROM so_items
/
-- '' is NULL on Oracle; the port returns '' (empty_string_as_null)
CREATE VIEW so_v_empty AS SELECT id, NVL(note, '') AS note FROM so_items
/
-- a trap: NULL against a single blank is no empty string
CREATE VIEW so_v_blank AS SELECT id, note AS note FROM so_items
/
-- fractions of a second: the port rounds them (timestamp(0)) or cuts them (date_trunc) (timestamps_to_the_second)
CREATE VIEW so_v_round AS SELECT id, made FROM so_items
/
CREATE VIEW so_v_cut AS SELECT id, made FROM so_items
/
-- a trap: an hour is not a fraction of a second
CREATE VIEW so_v_hour AS SELECT id, made FROM so_items
/
-- a trap: two whole numbers that agree to 6 digits still differ
CREATE VIEW so_v_int AS SELECT id, qty * 1000003 AS big FROM so_items
/
-- a trap: the sign
CREATE VIEW so_v_sign AS SELECT id, price / qty AS unit FROM so_items
/
-- another row count
CREATE VIEW so_v_shape AS SELECT id FROM so_items
/
-- the clock (whole seconds) and a random value
CREATE VIEW so_v_clock AS SELECT id, SYSDATE AS seen FROM so_items WHERE id = 1
/
CREATE VIEW so_v_rand AS SELECT id, DBMS_RANDOM.VALUE AS r FROM so_items
/
-- present in both states of the target, then dropped from the second (DISAPPEARED)
CREATE VIEW so_v_drop AS SELECT id FROM so_items
/
-- only in the second state of the target (APPEARED)
CREATE VIEW so_v_new AS SELECT id, name FROM so_items
/
CREATE FUNCTION so_f_ratio(p_a NUMBER, p_b NUMBER) RETURN NUMBER IS
BEGIN
  RETURN p_a / p_b;
END;
/
CREATE FUNCTION so_f_pad(p_s VARCHAR2) RETURN VARCHAR2 IS
BEGIN
  RETURN RPAD(p_s, 12);
END;
/
CREATE FUNCTION so_f_trim(p_s VARCHAR2) RETURN VARCHAR2 IS
BEGIN
  RETURN TRIM(p_s);
END;
/
CREATE FUNCTION so_f_stamp(p_day TIMESTAMP) RETURN TIMESTAMP IS
BEGIN
  RETURN p_day + NUMTODSINTERVAL(0.4, 'SECOND');
END;
/
CREATE FUNCTION so_f_real(p_n NUMBER) RETURN NUMBER IS
BEGIN
  RETURN p_n + 1;
END;
/
CREATE FUNCTION so_f_mixed(p_n NUMBER) RETURN NUMBER IS
BEGIN
  RETURN p_n / 3;
END;
/
CREATE FUNCTION so_f_same(p_n NUMBER) RETURN NUMBER IS
BEGIN
  RETURN p_n * 2;
END;
/
CREATE FUNCTION so_f_now RETURN DATE IS
BEGIN
  RETURN SYSDATE;
END;
/
