-- The Db2 shop ported to PostgreSQL by hand (test fixture); its table is filled by the verifier (--copy-rows).
CREATE SCHEMA shop;
CREATE TABLE shop.products (id integer PRIMARY KEY, name varchar(40), price numeric(12,4), costtype char(3));
CREATE VIEW shop.v_products AS SELECT id, name, price FROM shop.products;
CREATE VIEW shop.v_codes AS SELECT id, costtype || '|' AS code FROM shop.products;
CREATE VIEW shop.v_third AS SELECT id, price / 3 AS third FROM shop.products;
CREATE FUNCTION shop.f_price(p_product_id integer) RETURNS numeric LANGUAGE sql AS
  $$ SELECT price FROM shop.products WHERE id = p_product_id $$;
