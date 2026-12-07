-- A small application on Oracle for the tests of the phase 1 polish round (tests/test_polish_live.py), written for
-- the verifier's tests (not from any real estate). Every object is named px_... Statements are separated by a line
-- holding only '/'. Line numbers matter in PX_LONG: Oracle's error stack names the line of the statement that failed.
CREATE TABLE px_days (id NUMBER(10) PRIMARY KEY, the_day DATE)
/
INSERT INTO px_days VALUES (1, TO_DATE('2021-03-04 10:15:00', 'YYYY-MM-DD HH24:MI:SS'))
/
INSERT INTO px_days VALUES (2, TO_DATE('2022-11-30 00:00:00', 'YYYY-MM-DD HH24:MI:SS'))
/
COMMIT
/
CREATE OR REPLACE TYPE px_num_list AS TABLE OF NUMBER
/
CREATE OR REPLACE TYPE px_point AS OBJECT (x NUMBER, y NUMBER)
/
-- Q1: dates. DAY_OF agrees on every day both engines hold (1582-10-10 does not exist on Oracle: never passed);
-- DAYS_TO_2000 counts days, which differ before 1582-10-05 (the calendars), and its port takes a date, which keeps no
-- time of day (a narrowing); MONTH_OF's port returns the day: it differs on most days, not only the early ones.
CREATE OR REPLACE PACKAGE px_cal AS
  FUNCTION day_of(p_day DATE) RETURN NUMBER;
  FUNCTION days_to_2000(p_day DATE) RETURN NUMBER;
  FUNCTION month_of(p_day DATE) RETURN NUMBER;
END px_cal;
/
CREATE OR REPLACE PACKAGE BODY px_cal AS
  FUNCTION day_of(p_day DATE) RETURN NUMBER IS
  BEGIN
    RETURN EXTRACT(DAY FROM p_day);
  END day_of;
  FUNCTION days_to_2000(p_day DATE) RETURN NUMBER IS
  BEGIN
    RETURN DATE '2000-01-01' - TRUNC(p_day);
  END days_to_2000;
  FUNCTION month_of(p_day DATE) RETURN NUMBER IS
  BEGIN
    RETURN EXTRACT(MONTH FROM p_day);
  END month_of;
END px_cal;
/
-- Q2: results longer than SQL returns. LONG_TEXT returns up to 5000 characters (more than 4000 bytes fail at its
-- RETURN when called from SQL); ALWAYS_LONG always returns more than 4000; SMALL_BUF fails inside, at an assignment
-- to a variable of 10 characters: a real error on one side.
CREATE OR REPLACE PACKAGE px_long AS
  FUNCTION long_text(p_n NUMBER) RETURN VARCHAR2;
  FUNCTION always_long(p_s VARCHAR2) RETURN VARCHAR2;
  FUNCTION small_buf(p_n NUMBER) RETURN VARCHAR2;
END px_long;
/
CREATE OR REPLACE PACKAGE BODY px_long AS
  FUNCTION long_text(p_n NUMBER) RETURN VARCHAR2 IS
  BEGIN
    IF p_n IS NULL THEN RETURN NULL; END IF;
    RETURN RPAD('x', LEAST(GREATEST(TRUNC(p_n), 1), 5000), 'x');
  END long_text;
  FUNCTION always_long(p_s VARCHAR2) RETURN VARCHAR2 IS
  BEGIN
    RETURN RPAD('y', 4500, 'y') || p_s;
  END always_long;
  FUNCTION small_buf(p_n NUMBER) RETURN VARCHAR2 IS
    v VARCHAR2(10);
  BEGIN
    v := RPAD('x', LEAST(GREATEST(TRUNC(NVL(p_n, 1)), 1), 5000), 'x');
    RETURN v;
  END small_buf;
END px_long;
/
-- Q3: a package text with the shapes a reader can take for calls: a header, comments naming the package and its
-- routines, a qualified call, a collection type, conditional compilation among the declarations.
CREATE OR REPLACE PACKAGE px_kw AS
  -- PACKAGE BODY px_kw AS (a header in a comment)
  TYPE t_list IS TABLE OF NUMBER INDEX BY PLS_INTEGER;
  FUNCTION pure_a(p_n NUMBER) RETURN NUMBER;
  FUNCTION pure_b(p_s VARCHAR2) RETURN VARCHAR2;
  FUNCTION pure_c(p_n NUMBER) RETURN NUMBER;
  FUNCTION writes(p_n NUMBER) RETURN NUMBER;
END px_kw;
/
CREATE OR REPLACE PACKAGE BODY px_kw AS
  /* PACKAGE BODY px_kw AS: px_kw.writes is named in a comment only */
  TYPE t_tab IS TABLE OF NUMBER;
  $IF DBMS_DB_VERSION.VER_LE_19 $THEN g_n NUMBER := 0; $ELSE g_n NUMBER := 1; $END
  FUNCTION pure_a(p_n NUMBER) RETURN NUMBER IS
    l t_tab := t_tab(1, 2);
  BEGIN
    RETURN p_n + l.COUNT; -- px_kw.writes(p_n) in a comment
  END pure_a;
  FUNCTION pure_b(p_s VARCHAR2) RETURN VARCHAR2 IS
  BEGIN
    RETURN UPPER(p_s) || 'px_kw.package';
  END pure_b;
  FUNCTION pure_c(p_n NUMBER) RETURN NUMBER IS
  BEGIN
    RETURN px_kw.pure_a(p_n) * 2;
  END pure_c;
  FUNCTION writes(p_n NUMBER) RETURN NUMBER IS
  BEGIN
    INSERT INTO px_days VALUES (p_n, SYSDATE);
    RETURN p_n;
  END writes;
END px_kw;
/
-- Q5: schema-level SQL types (CREATE TYPE) and a collection declared in the package
CREATE OR REPLACE PACKAGE px_types AS
  TYPE t_tab IS TABLE OF NUMBER;
  FUNCTION list_count(p_list px_num_list) RETURN NUMBER;
  FUNCTION point_x(p_point px_point) RETURN NUMBER;
  FUNCTION tab_count(p_tab t_tab) RETURN NUMBER;
  FUNCTION make_list(p_n NUMBER) RETURN px_num_list;
END px_types;
/
CREATE OR REPLACE PACKAGE BODY px_types AS
  FUNCTION list_count(p_list px_num_list) RETURN NUMBER IS BEGIN RETURN p_list.COUNT; END list_count;
  FUNCTION point_x(p_point px_point) RETURN NUMBER IS BEGIN RETURN p_point.x; END point_x;
  FUNCTION tab_count(p_tab t_tab) RETURN NUMBER IS BEGIN RETURN p_tab.COUNT; END tab_count;
  FUNCTION make_list(p_n NUMBER) RETURN px_num_list IS BEGIN RETURN px_num_list(p_n); END make_list;
END px_types;
/
-- Q4 and Q8: integer types. HALF_UP takes PLS_INTEGER, ported to integer (the same whole numbers: no narrowing);
-- NEXT_OF takes NUMBER, ported to bigint, and adds one: the largest bigint overflows on the port.
CREATE OR REPLACE PACKAGE px_int AS
  FUNCTION half_up(p_n PLS_INTEGER) RETURN NUMBER;
  FUNCTION next_of(p_n NUMBER) RETURN NUMBER;
END px_int;
/
CREATE OR REPLACE PACKAGE BODY px_int AS
  FUNCTION half_up(p_n PLS_INTEGER) RETURN NUMBER IS BEGIN RETURN p_n + 0.5; END half_up;
  FUNCTION next_of(p_n NUMBER) RETURN NUMBER IS BEGIN RETURN p_n + 1; END next_of;
END px_int;
/
-- Q7: NULL_MARK tells NULL from a text: it differs only when '' is passed (NULL on Oracle). FIRST_CHAR's port takes
-- two characters: it differs on most texts.
CREATE OR REPLACE PACKAGE px_txt AS
  FUNCTION null_mark(p_s VARCHAR2) RETURN NUMBER;
  FUNCTION first_char(p_s VARCHAR2) RETURN VARCHAR2;
END px_txt;
/
CREATE OR REPLACE PACKAGE BODY px_txt AS
  FUNCTION null_mark(p_s VARCHAR2) RETURN NUMBER IS
  BEGIN
    RETURN CASE WHEN p_s IS NULL THEN -1 ELSE LENGTH(p_s) END;
  END null_mark;
  FUNCTION first_char(p_s VARCHAR2) RETURN VARCHAR2 IS BEGIN RETURN SUBSTR(p_s, 1, 1); END first_char;
END px_txt;
/
-- Q9: a parameter compared with package constants (one in the specification, one in the body, one named with the
-- package), not with literals. The port's bearing takes a bigint: 360 minus the smallest bigint overflows there.
-- PX_HEADING, a standalone function, compares with PX_GEO.G_DIR_WEST; its port compares with 'w'.
CREATE OR REPLACE PACKAGE px_geo AS
  g_dir_west CONSTANT VARCHAR2(1) := 'W';
  FUNCTION bearing(p_direction VARCHAR2, p_degree NUMBER) RETURN NUMBER;
END px_geo;
/
CREATE OR REPLACE PACKAGE BODY px_geo AS
  g_dir_south CONSTANT VARCHAR2(1) := 'S';
  FUNCTION bearing(p_direction VARCHAR2, p_degree NUMBER) RETURN NUMBER IS
    l NUMBER;
  BEGIN
    IF p_direction IN (g_dir_west, px_geo.g_dir_south) THEN
      l := 360 - p_degree;
    ELSE
      l := p_degree;
    END IF;
    RETURN l;
  END bearing;
END px_geo;
/
CREATE OR REPLACE FUNCTION px_heading(p_direction VARCHAR2) RETURN NUMBER IS
BEGIN
  IF p_direction = px_geo.g_dir_west THEN
    RETURN 1;
  END IF;
  RETURN 0;
END;
/
