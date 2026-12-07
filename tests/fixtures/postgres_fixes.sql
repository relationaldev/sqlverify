-- The application of oracle_fixes.sql ported to PostgreSQL under the convention of a schema per package, written
-- for the verifier's tests (tests/test_fixes_live.py). The differences are on purpose; see oracle_fixes.sql.
CREATE SCHEMA app;
CREATE SCHEMA fx_xml;
CREATE SCHEMA fx_bool;
CREATE SCHEMA fx_num;
CREATE SCHEMA fx_time;
CREATE SCHEMA fx_text;
CREATE SCHEMA fx_day;
CREATE TABLE app.fx_items (id numeric(10) PRIMARY KEY, name varchar(40));
CREATE TABLE app.fx_events (id numeric(10) PRIMARY KEY, happened timestamp(0));
CREATE FUNCTION fx_xml.load_rows(p_xml varchar) RETURNS numeric LANGUAGE sql AS $$ SELECT 0::numeric $$;
CREATE FUNCTION fx_xml.hashed(p_s varchar) RETURNS numeric LANGUAGE sql AS $$ SELECT octet_length(p_s)::numeric $$;
CREATE FUNCTION fx_xml.appended(p_s varchar) RETURNS numeric LANGUAGE sql AS $$ SELECT length(p_s)::numeric $$;
CREATE FUNCTION app.fx_store_rows(p_xml varchar) RETURNS numeric LANGUAGE sql AS $$ SELECT 0::numeric $$;
CREATE FUNCTION fx_bool.pick(p_on boolean, p_a varchar, p_b varchar) RETURNS varchar LANGUAGE sql AS
$$ SELECT CASE WHEN p_on IS NOT FALSE THEN p_a ELSE p_b END $$;
CREATE FUNCTION fx_bool.is_long(p_s varchar) RETURNS boolean LANGUAGE sql AS $$ SELECT length(p_s) > 3 $$;
CREATE FUNCTION app.fx_negate(p_b boolean) RETURNS boolean LANGUAGE sql AS $$ SELECT NOT p_b $$;
CREATE FUNCTION fx_num.twice(p_n bigint) RETURNS numeric LANGUAGE sql AS $$ SELECT (p_n * 2)::numeric $$;
CREATE FUNCTION fx_time.epoch_of(p_ts timestamp) RETURNS numeric LANGUAGE sql AS
$$ SELECT round(extract(epoch FROM p_ts::timestamptz)) $$;
CREATE FUNCTION fx_text.domain_of(p_addr varchar) RETURNS varchar LANGUAGE sql AS
$$ SELECT CASE WHEN strpos(p_addr, '@') > 0 THEN split_part(p_addr, '@', 2) END $$;
CREATE FUNCTION fx_text.inner_of(p_text varchar, p_tag varchar) RETURNS varchar LANGUAGE plpgsql AS $$
DECLARE
  s integer := strpos(p_text, '<' || p_tag || '>');
  e integer := strpos(p_text, '</' || p_tag || '>');
BEGIN
  IF s > 0 AND e > s THEN
    RETURN substr(p_text, s + length(p_tag) + 1, e - s - length(p_tag) - 1);
  END IF;
  RETURN NULL;
END $$;
CREATE FUNCTION fx_day.count_day(p_day timestamp) RETURNS numeric LANGUAGE sql AS
$$ SELECT count(*)::numeric FROM app.fx_events WHERE happened = p_day $$;
