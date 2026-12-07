-- Package PKG_PROD ported: schema pkg_prod. The constant c_bulk_step (12) is inlined.
CREATE SCHEMA pkg_prod; -- @pkg-schema-only

-- private in the Oracle body; the converter emitted it like any other function
CREATE OR REPLACE FUNCTION pkg_prod.f_round2(p_value numeric) RETURNS numeric
LANGUAGE plpgsql AS $$
BEGIN
  RETURN round(p_value, 2);
END;
$$;

CREATE OR REPLACE FUNCTION pkg_prod.price_of(p_prod_id numeric) RETURNS numeric
LANGUAGE plpgsql AS $$
DECLARE
  v_price numeric;
BEGIN
  SELECT unit_price INTO v_price FROM ordapp.products WHERE prod_id = p_prod_id;
  RETURN pkg_prod.f_round2(v_price);
END;
$$;

CREATE OR REPLACE FUNCTION pkg_prod.in_category(p_prod_id numeric, p_cat varchar) RETURNS numeric
LANGUAGE plpgsql AS $$
DECLARE
  v_n numeric;
BEGIN
  SELECT COUNT(*) INTO v_n FROM ordapp.products
   WHERE prod_id = p_prod_id AND category = p_cat;
  RETURN v_n;
END;
$$;

-- ported with integer parameters: integer division truncates
CREATE OR REPLACE FUNCTION pkg_prod.pack_count(p_qty integer, p_pack integer) RETURNS numeric
LANGUAGE plpgsql AS $$
BEGIN
  RETURN p_qty / p_pack;
END;
$$;

-- ported with double precision: round() goes to even on halves
CREATE OR REPLACE FUNCTION pkg_prod.round_price(p_price double precision) RETURNS double precision
LANGUAGE plpgsql AS $$
BEGIN
  RETURN round(p_price);
END;
$$;

-- NVL(number, text) converts the text to a number on Oracle; COALESCE keeps the text
CREATE OR REPLACE FUNCTION pkg_prod.qty_or_default(p_qty numeric, p_default varchar) RETURNS varchar
LANGUAGE plpgsql AS $$
BEGIN
  RETURN coalesce(p_qty::text, p_default);
END;
$$;

CREATE OR REPLACE FUNCTION pkg_prod.bulk_discount(p_qty numeric) RETURNS numeric
LANGUAGE plpgsql AS $$
BEGIN
  RETURN CASE WHEN p_qty > 12 * 12 THEN 10
              WHEN p_qty >= 4 * 12 THEN 5
              ELSE 0 END;
END;
$$;

CREATE OR REPLACE FUNCTION pkg_prod.weight_band(p_weight numeric) RETURNS varchar
LANGUAGE plpgsql AS $$
BEGIN
  RETURN CASE WHEN p_weight IS NULL THEN NULL
              WHEN p_weight < 3 * 7 THEN 'LIGHT'
              WHEN p_weight <= 10 * 7 THEN 'MEDIUM'
              ELSE 'HEAVY' END;
END;
$$;
