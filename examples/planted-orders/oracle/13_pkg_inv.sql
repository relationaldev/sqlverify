-- Package PKG_INV: invoices.
CREATE OR REPLACE PACKAGE pkg_inv AS
  FUNCTION balance_due(p_invoice_id NUMBER) RETURN NUMBER;
  FUNCTION is_overdue(p_due DATE, p_asof DATE) RETURN NUMBER;
  FUNCTION invoice_count(p_order_id NUMBER) RETURN NUMBER;
  FUNCTION month_bucket(p_date DATE) RETURN DATE;
  FUNCTION max_amount(p_a NUMBER, p_b NUMBER) RETURN NUMBER;
  FUNCTION next_due(p_date DATE) RETURN DATE;
  FUNCTION winter_promo(p_date DATE) RETURN NUMBER;
  FUNCTION fx_rate(p_currency VARCHAR2) RETURN NUMBER;
  FUNCTION is_paid(p_invoice_id NUMBER) RETURN BOOLEAN;
END pkg_inv;
/
CREATE OR REPLACE PACKAGE BODY pkg_inv AS
  -- private: not in the specification
  FUNCTION f_before(p_a DATE, p_b DATE) RETURN NUMBER IS
  BEGIN
    RETURN CASE WHEN p_a IS NULL OR p_b IS NULL THEN NULL
                WHEN p_a < p_b THEN 1 ELSE 0 END;
  END;

  FUNCTION balance_due(p_invoice_id NUMBER) RETURN NUMBER IS
    v_due NUMBER;
  BEGIN
    SELECT amount - NVL(paid_amount, 0) INTO v_due
      FROM invoices WHERE invoice_id = p_invoice_id;
    RETURN v_due;
  EXCEPTION
    WHEN NO_DATA_FOUND THEN RETURN NULL;
  END;

  FUNCTION is_overdue(p_due DATE, p_asof DATE) RETURN NUMBER IS
  BEGIN
    RETURN f_before(p_due, p_asof);
  END;

  FUNCTION invoice_count(p_order_id NUMBER) RETURN NUMBER IS
    v_n NUMBER;
  BEGIN
    SELECT COUNT(*) INTO v_n FROM invoices WHERE order_id = p_order_id;
    RETURN v_n;
  END;

  FUNCTION month_bucket(p_date DATE) RETURN DATE IS
  BEGIN
    RETURN ROUND(p_date, 'MM');
  END;

  FUNCTION max_amount(p_a NUMBER, p_b NUMBER) RETURN NUMBER IS
  BEGIN
    RETURN GREATEST(p_a, p_b);
  END;

  FUNCTION next_due(p_date DATE) RETURN DATE IS
  BEGIN
    RETURN ADD_MONTHS(p_date, 1);
  END;

  FUNCTION winter_promo(p_date DATE) RETURN NUMBER IS
  BEGIN
    RETURN CASE WHEN p_date >= ADD_MONTHS(DATE '2000-01-01', 300)
                 AND p_date < ADD_MONTHS(DATE '2000-01-01', 301) THEN 1
                ELSE 0 END;
  END;

  FUNCTION fx_rate(p_currency VARCHAR2) RETURN NUMBER IS
  BEGIN
    RETURN CASE UPPER(TRIM(p_currency))
             WHEN 'USD' THEN 1
             WHEN 'EUR' THEN 1.08
             WHEN 'GBP' THEN 1.27
             ELSE NULL END;
  END;

  FUNCTION is_paid(p_invoice_id NUMBER) RETURN BOOLEAN IS
    v_n NUMBER;
  BEGIN
    SELECT COUNT(*) INTO v_n FROM invoices
     WHERE invoice_id = p_invoice_id AND paid_amount >= amount;
    RETURN v_n > 0;
  END;
END pkg_inv;
/
