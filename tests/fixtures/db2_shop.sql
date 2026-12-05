-- A small Db2 application for the verifier's tests (not from any real estate). Run as the user SHOP.
CREATE TABLE products (id INTEGER NOT NULL PRIMARY KEY, name VARCHAR(40), price DECIMAL(12,4), costtype CHAR(3));
INSERT INTO products VALUES (10, 'Bolt', 1.5, 'AV'), (11, 'Nut', 0.3333, 'STA'), (12, 'Gear', 7, 'AV');
CREATE VIEW v_products AS SELECT id, name, price FROM products;
CREATE VIEW v_codes AS SELECT id, costtype || '|' AS code FROM products;
CREATE VIEW v_third AS SELECT id, price / 3 AS third FROM products;
CREATE FUNCTION f_price(p_product_id INTEGER) RETURNS DECIMAL(12,4) LANGUAGE SQL READS SQL DATA
  RETURN (SELECT price FROM products WHERE id = p_product_id);
