-- A small application on Oracle for the tests of the phase 1 fix round (tests/test_fixes_live.py), written for the
-- verifier's tests (not from any real estate). Every object is named fx_... Statements are separated by a line
-- holding only '/'. FX_BADSPEC does not compile on purpose: its specification declares a function as a body.
CREATE TABLE fx_items (id NUMBER(10) PRIMARY KEY, name VARCHAR2(40))
/
CREATE TABLE fx_events (id NUMBER(10) PRIMARY KEY, happened DATE)
/
INSERT INTO fx_items VALUES (1, 'first')
/
INSERT INTO fx_events VALUES (1, TO_DATE('2021-03-04 10:15:00', 'YYYY-MM-DD HH24:MI:SS'))
/
INSERT INTO fx_events VALUES (2, TO_DATE('2021-07-08 18:00:00', 'YYYY-MM-DD HH24:MI:SS'))
/
INSERT INTO fx_events VALUES (3, TO_DATE('2022-11-30 07:45:30', 'YYYY-MM-DD HH24:MI:SS'))
/
COMMIT
/
-- D1: Oracle-supplied code. LOAD_ROWS inserts rows through DBMS_XMLSTORE (not on the list: left out, never called);
-- HASHED uses only routines on the list (compared); APPENDED writes into a LOB (DBMS_LOB.WRITEAPPEND: left out).
CREATE OR REPLACE PACKAGE fx_xml AS
  FUNCTION load_rows(p_xml VARCHAR2) RETURN NUMBER;
  FUNCTION hashed(p_s VARCHAR2) RETURN NUMBER;
  FUNCTION appended(p_s VARCHAR2) RETURN NUMBER;
END fx_xml;
/
CREATE OR REPLACE PACKAGE BODY fx_xml AS
  FUNCTION load_rows(p_xml VARCHAR2) RETURN NUMBER IS
    ctx DBMS_XMLSTORE.ctxType;
    n NUMBER;
  BEGIN
    ctx := DBMS_XMLSTORE.newContext('FX_ITEMS');
    n := DBMS_XMLSTORE.insertXML(ctx, p_xml);
    DBMS_XMLSTORE.closeContext(ctx);
    RETURN n;
  END load_rows;
  FUNCTION hashed(p_s VARCHAR2) RETURN NUMBER IS
  BEGIN
    RETURN UTL_RAW.LENGTH(UTL_RAW.CAST_TO_RAW(p_s)) + DBMS_LOB.GETLENGTH(TO_CLOB(p_s)) * 0
           + LEAST(DBMS_LOB.LOBMAXSIZE, 0);
  END hashed;
  FUNCTION appended(p_s VARCHAR2) RETURN NUMBER IS
    c CLOB;
  BEGIN
    DBMS_LOB.CREATETEMPORARY(c, TRUE);
    DBMS_LOB.WRITEAPPEND(c, LENGTH(p_s), p_s);
    RETURN DBMS_LOB.GETLENGTH(c);
  END appended;
END fx_xml;
/
CREATE OR REPLACE FUNCTION fx_store_rows(p_xml VARCHAR2) RETURN NUMBER IS
  ctx DBMS_XMLSTORE.ctxType;
  n NUMBER;
BEGIN
  ctx := DBMS_XMLSTORE.newContext('FX_ITEMS');
  n := DBMS_XMLSTORE.insertXML(ctx, p_xml);
  DBMS_XMLSTORE.closeContext(ctx);
  RETURN n;
END;
/
-- D2: BOOLEAN in SQL (Oracle 23ai and later). PICK differs on a NULL flag, IS_LONG on an empty string.
CREATE OR REPLACE PACKAGE fx_bool AS
  FUNCTION pick(p_on BOOLEAN, p_a VARCHAR2, p_b VARCHAR2) RETURN VARCHAR2;
  FUNCTION is_long(p_s VARCHAR2) RETURN BOOLEAN;
END fx_bool;
/
CREATE OR REPLACE PACKAGE BODY fx_bool AS
  FUNCTION pick(p_on BOOLEAN, p_a VARCHAR2, p_b VARCHAR2) RETURN VARCHAR2 IS
  BEGIN
    RETURN CASE WHEN p_on THEN p_a ELSE p_b END;
  END pick;
  FUNCTION is_long(p_s VARCHAR2) RETURN BOOLEAN IS
  BEGIN
    RETURN LENGTH(p_s) > 3;
  END is_long;
END fx_bool;
/
CREATE OR REPLACE FUNCTION fx_negate(p_b BOOLEAN) RETURN BOOLEAN IS
BEGIN
  RETURN NOT p_b;
END;
/
-- D3: a NUMBER parameter that the port made bigint: the two agree on every whole number.
CREATE OR REPLACE PACKAGE fx_num AS
  FUNCTION twice(p_n NUMBER) RETURN NUMBER;
END fx_num;
/
CREATE OR REPLACE PACKAGE BODY fx_num AS
  FUNCTION twice(p_n NUMBER) RETURN NUMBER IS
  BEGIN
    RETURN p_n * 2;
  END twice;
END fx_num;
/
-- D4: a result that depends on the session time zone, written so that both sides follow their session's zone.
CREATE OR REPLACE PACKAGE fx_time AS
  FUNCTION epoch_of(p_ts DATE) RETURN NUMBER;
END fx_time;
/
CREATE OR REPLACE PACKAGE BODY fx_time AS
  FUNCTION epoch_of(p_ts DATE) RETURN NUMBER IS
  BEGIN
    RETURN ROUND((CAST(SYS_EXTRACT_UTC(FROM_TZ(CAST(p_ts AS TIMESTAMP), SESSIONTIMEZONE)) AS DATE)
                  - DATE '1970-01-01') * 86400);
  END epoch_of;
END fx_time;
/
-- D5 and D6: a specification that does not compile (a function declared with a body).
CREATE OR REPLACE PACKAGE fx_badspec AS
  FUNCTION ok_first(p_n NUMBER) RETURN NUMBER;
  FUNCTION wrong(p_n NUMBER) RETURN NUMBER IS BEGIN RETURN p_n; END wrong;
  FUNCTION ok_last(p_s VARCHAR2) RETURN VARCHAR2;
END fx_badspec;
/
-- D7: values close to the literals of the function's own text. DOMAIN_OF differs on 'a@' and 'a@b@c'; INNER_OF
-- differs when the text holds the tag (the port starts one character early).
CREATE OR REPLACE PACKAGE fx_text AS
  FUNCTION domain_of(p_addr VARCHAR2) RETURN VARCHAR2;
  FUNCTION inner_of(p_text VARCHAR2, p_tag VARCHAR2) RETURN VARCHAR2;
END fx_text;
/
CREATE OR REPLACE PACKAGE BODY fx_text AS
  FUNCTION domain_of(p_addr VARCHAR2) RETURN VARCHAR2 IS
  BEGIN
    RETURN CASE WHEN INSTR(p_addr, '@') > 0 THEN SUBSTR(p_addr, INSTR(p_addr, '@') + 1) END;
  END domain_of;
  FUNCTION inner_of(p_text VARCHAR2, p_tag VARCHAR2) RETURN VARCHAR2 IS
    s NUMBER := INSTR(p_text, '<' || p_tag || '>');
    e NUMBER := INSTR(p_text, '</' || p_tag || '>');
  BEGIN
    IF s > 0 AND e > s THEN
      RETURN SUBSTR(p_text, s + LENGTH(p_tag) + 2, e - s - LENGTH(p_tag) - 2);
    END IF;
    RETURN NULL;
  END inner_of;
END fx_text;
/
-- D8: the rows of one day. The port compares the timestamp itself, and differs only for a day given at midnight.
CREATE OR REPLACE PACKAGE fx_day AS
  FUNCTION count_day(p_day DATE) RETURN NUMBER;
END fx_day;
/
CREATE OR REPLACE PACKAGE BODY fx_day AS
  FUNCTION count_day(p_day DATE) RETURN NUMBER IS
    n NUMBER;
  BEGIN
    SELECT COUNT(*) INTO n FROM fx_events WHERE TRUNC(happened) = TRUNC(p_day);
    RETURN n;
  END count_day;
END fx_day;
/
