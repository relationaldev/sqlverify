-- Package PKG_PROD: products and pricing.
CREATE OR REPLACE PACKAGE pkg_prod AS
  c_bulk_step CONSTANT NUMBER := 12;
  FUNCTION price_of(p_prod_id NUMBER) RETURN NUMBER;
  FUNCTION in_category(p_prod_id NUMBER, p_cat VARCHAR2) RETURN NUMBER;
  FUNCTION pack_count(p_qty NUMBER, p_pack NUMBER) RETURN NUMBER;
  FUNCTION round_price(p_price NUMBER) RETURN NUMBER;
  FUNCTION qty_or_default(p_qty NUMBER, p_default VARCHAR2) RETURN VARCHAR2;
  FUNCTION bulk_discount(p_qty NUMBER) RETURN NUMBER;
  FUNCTION weight_band(p_weight NUMBER) RETURN VARCHAR2;
END pkg_prod;
/
CREATE OR REPLACE PACKAGE BODY pkg_prod AS
  -- private: not in the specification
  FUNCTION f_round2(p_value NUMBER) RETURN NUMBER IS
  BEGIN
    RETURN ROUND(p_value, 2);
  END;

  FUNCTION price_of(p_prod_id NUMBER) RETURN NUMBER IS
    v_price NUMBER;
  BEGIN
    SELECT unit_price INTO v_price FROM products WHERE prod_id = p_prod_id;
    RETURN f_round2(v_price);
  EXCEPTION
    WHEN NO_DATA_FOUND THEN RETURN NULL;
  END;

  FUNCTION in_category(p_prod_id NUMBER, p_cat VARCHAR2) RETURN NUMBER IS
    v_n NUMBER;
  BEGIN
    SELECT COUNT(*) INTO v_n FROM products
     WHERE prod_id = p_prod_id AND category = p_cat;
    RETURN v_n;
  END;

  FUNCTION pack_count(p_qty NUMBER, p_pack NUMBER) RETURN NUMBER IS
  BEGIN
    RETURN p_qty / p_pack;
  END;

  FUNCTION round_price(p_price NUMBER) RETURN NUMBER IS
  BEGIN
    RETURN ROUND(p_price);
  END;

  FUNCTION qty_or_default(p_qty NUMBER, p_default VARCHAR2) RETURN VARCHAR2 IS
  BEGIN
    RETURN NVL(p_qty, p_default);
  END;

  FUNCTION bulk_discount(p_qty NUMBER) RETURN NUMBER IS
  BEGIN
    RETURN CASE WHEN p_qty >= c_bulk_step * c_bulk_step THEN 10
                WHEN p_qty >= 4 * c_bulk_step THEN 5
                ELSE 0 END;
  END;

  FUNCTION weight_band(p_weight NUMBER) RETURN VARCHAR2 IS
  BEGIN
    RETURN CASE WHEN p_weight IS NULL THEN NULL
                WHEN p_weight <= 3 * 7 THEN 'LIGHT'
                WHEN p_weight <= 10 * 7 THEN 'MEDIUM'
                ELSE 'HEAVY' END;
  END;
END pkg_prod;
/
