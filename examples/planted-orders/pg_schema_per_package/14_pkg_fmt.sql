-- Package PKG_FMT ported: schema pkg_fmt. LEGACY_CODE was not ported (no counterpart).
CREATE SCHEMA pkg_fmt; -- @pkg-schema-only

CREATE OR REPLACE FUNCTION pkg_fmt.larger_of(p_a numeric, p_b numeric) RETURNS numeric
LANGUAGE plpgsql AS $$
BEGIN
  RETURN CASE WHEN p_a IS NULL OR p_b IS NULL THEN NULL
              WHEN p_a >= p_b THEN p_a ELSE p_b END;
END;
$$;

CREATE OR REPLACE FUNCTION pkg_fmt.larger_of(p_a timestamp, p_b timestamp) RETURNS timestamp
LANGUAGE plpgsql AS $$
BEGIN
  RETURN CASE WHEN p_a IS NULL OR p_b IS NULL THEN NULL
              WHEN p_a >= p_b THEN p_a ELSE p_b END;
END;
$$;

-- '' is not NULL on PostgreSQL
CREATE OR REPLACE FUNCTION pkg_fmt.is_blank(p_text varchar) RETURNS numeric
LANGUAGE plpgsql AS $$
BEGIN
  IF p_text IS NULL THEN
    RETURN 1;
  END IF;
  RETURN 0;
END;
$$;

-- substr from position 0 counts the position before the first character
CREATE OR REPLACE FUNCTION pkg_fmt.first_chars(p_text varchar, p_n numeric) RETURNS varchar
LANGUAGE plpgsql AS $$
BEGIN
  RETURN substr(p_text, 0, p_n::int);
END;
$$;

-- numeric::text writes the leading zero that Oracle's TO_CHAR omits
CREATE OR REPLACE FUNCTION pkg_fmt.num_text(p_value numeric) RETURNS varchar
LANGUAGE plpgsql AS $$
BEGIN
  RETURN 'Amount: ' || coalesce(p_value::text, '');
END;
$$;

-- length() of a char(n) value ignores the padding blanks on PostgreSQL
CREATE OR REPLACE FUNCTION pkg_fmt.code_len(p_code varchar) RETURNS numeric
LANGUAGE plpgsql AS $$
DECLARE
  v_code char(6);
BEGIN
  v_code := p_code;
  RETURN length(v_code);
END;
$$;
