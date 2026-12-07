-- The application of oracle_polish.sql ported to PostgreSQL under the convention of a schema per package, written
-- for the verifier's tests (tests/test_polish_live.py). The differences are on purpose; see oracle_polish.sql.
CREATE SCHEMA app;
CREATE SCHEMA px_cal;
CREATE SCHEMA px_long;
CREATE SCHEMA px_kw;
CREATE SCHEMA px_int;
CREATE SCHEMA px_txt;
CREATE SCHEMA px_geo;
CREATE TABLE app.px_days (id numeric(10) PRIMARY KEY, the_day timestamp(0));
CREATE FUNCTION px_cal.day_of(p_day timestamp) RETURNS numeric LANGUAGE sql AS
$$ SELECT extract(day FROM p_day) $$;
CREATE FUNCTION px_cal.days_to_2000(p_day date) RETURNS numeric LANGUAGE sql AS
$$ SELECT (date '2000-01-01' - p_day)::numeric $$;
CREATE FUNCTION px_cal.month_of(p_day timestamp) RETURNS numeric LANGUAGE sql AS
$$ SELECT extract(day FROM p_day) $$;
CREATE FUNCTION px_long.long_text(p_n numeric) RETURNS varchar LANGUAGE sql AS
$$ SELECT CASE WHEN p_n IS NOT NULL THEN rpad('x', least(greatest(trunc(p_n), 1), 5000)::int, 'x') END $$;
CREATE FUNCTION px_long.always_long(p_s varchar) RETURNS varchar LANGUAGE sql AS
$$ SELECT rpad('y', 4500, 'y') || coalesce(p_s, '') $$;
CREATE FUNCTION px_long.small_buf(p_n numeric) RETURNS varchar LANGUAGE sql AS
$$ SELECT rpad('x', least(greatest(trunc(coalesce(p_n, 1)), 1), 5000)::int, 'x') $$;
CREATE FUNCTION px_kw.pure_a(p_n numeric) RETURNS numeric LANGUAGE sql AS $$ SELECT p_n + 2 $$;
CREATE FUNCTION px_kw.pure_b(p_s varchar) RETURNS varchar LANGUAGE sql AS $$ SELECT concat(upper(p_s), 'px_kw.package') $$;
CREATE FUNCTION px_kw.pure_c(p_n numeric) RETURNS numeric LANGUAGE sql AS $$ SELECT (p_n + 2) * 2 $$;
CREATE FUNCTION px_kw.writes(p_n numeric) RETURNS numeric LANGUAGE sql AS $$ SELECT p_n $$;
CREATE FUNCTION px_int.half_up(p_n integer) RETURNS numeric LANGUAGE sql AS $$ SELECT p_n + 0.5 $$;
CREATE FUNCTION px_int.next_of(p_n bigint) RETURNS numeric LANGUAGE sql AS $$ SELECT (p_n + 1)::numeric $$;
CREATE FUNCTION px_txt.null_mark(p_s varchar) RETURNS numeric LANGUAGE sql AS
$$ SELECT CASE WHEN p_s IS NULL THEN -1 ELSE length(p_s) END $$;
CREATE FUNCTION px_txt.first_char(p_s varchar) RETURNS varchar LANGUAGE sql AS $$ SELECT left(p_s, 2) $$;
CREATE FUNCTION px_geo.bearing(p_direction varchar, p_degree bigint) RETURNS numeric LANGUAGE sql AS
$$ SELECT CASE WHEN p_direction IN (chr(87), chr(83)) THEN 360 - p_degree ELSE p_degree END::numeric $$;
-- (chr(87) is 'W', chr(83) is 'S': the port's text holds no literal that would give these values)
CREATE FUNCTION app.px_heading(p_direction varchar) RETURNS numeric LANGUAGE sql AS
$$ SELECT CASE WHEN p_direction = 'w' THEN 1 ELSE 0 END::numeric $$;
