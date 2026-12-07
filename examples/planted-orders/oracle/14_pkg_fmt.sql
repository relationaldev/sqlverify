-- Package PKG_FMT: formatting helpers.
CREATE OR REPLACE PACKAGE pkg_fmt AS
  FUNCTION larger_of(p_a NUMBER, p_b NUMBER) RETURN NUMBER;
  FUNCTION larger_of(p_a DATE, p_b DATE) RETURN DATE;
  FUNCTION is_blank(p_text VARCHAR2) RETURN NUMBER;
  FUNCTION first_chars(p_text VARCHAR2, p_n NUMBER) RETURN VARCHAR2;
  FUNCTION num_text(p_value NUMBER) RETURN VARCHAR2;
  FUNCTION code_len(p_code VARCHAR2) RETURN NUMBER;
  FUNCTION legacy_code(p_id NUMBER) RETURN VARCHAR2;
END pkg_fmt;
/
CREATE OR REPLACE PACKAGE BODY pkg_fmt AS
  FUNCTION larger_of(p_a NUMBER, p_b NUMBER) RETURN NUMBER IS
  BEGIN
    RETURN CASE WHEN p_a IS NULL OR p_b IS NULL THEN NULL
                WHEN p_a >= p_b THEN p_a ELSE p_b END;
  END;

  FUNCTION larger_of(p_a DATE, p_b DATE) RETURN DATE IS
  BEGIN
    RETURN CASE WHEN p_a IS NULL OR p_b IS NULL THEN NULL
                WHEN p_a >= p_b THEN p_a ELSE p_b END;
  END;

  FUNCTION is_blank(p_text VARCHAR2) RETURN NUMBER IS
  BEGIN
    IF p_text IS NULL THEN
      RETURN 1;
    END IF;
    RETURN 0;
  END;

  FUNCTION first_chars(p_text VARCHAR2, p_n NUMBER) RETURN VARCHAR2 IS
  BEGIN
    RETURN SUBSTR(p_text, 0, p_n);
  END;

  FUNCTION num_text(p_value NUMBER) RETURN VARCHAR2 IS
  BEGIN
    RETURN 'Amount: ' || TO_CHAR(p_value);
  END;

  FUNCTION code_len(p_code VARCHAR2) RETURN NUMBER IS
    v_code CHAR(6);
  BEGIN
    v_code := p_code;
    RETURN LENGTH(v_code);
  END;

  FUNCTION legacy_code(p_id NUMBER) RETURN VARCHAR2 IS
  BEGIN
    RETURN 'L-' || LPAD(TO_CHAR(p_id), 5, '0');
  END;
END pkg_fmt;
/
