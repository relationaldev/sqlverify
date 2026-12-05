-- The shop application migrated by hand to PostgreSQL (test fixture). Deliberate differences: the label view
-- concatenates with || (NULL on PostgreSQL), division rounds, an extra filter, a view that fails, one that reads the
-- clock; the functions keep '' and drop the time of day.
CREATE SCHEMA shop;
SET search_path = shop;
CREATE TABLE customers (id numeric(10) PRIMARY KEY, name varchar(40), city varchar(30), postal varchar(10),
  postal_add varchar(10), created timestamp(0));
CREATE TABLE products (id numeric(10) PRIMARY KEY, name varchar(40), price numeric(12,4), costtype char(3));
CREATE TABLE orders (id numeric(10) PRIMARY KEY, customer_id numeric(10), product_id numeric(10), qty numeric(10),
  ordered timestamp(0), note varchar(100));
CREATE FUNCTION f_label(p_customer_id numeric) RETURNS varchar LANGUAGE plpgsql AS $$
DECLARE v varchar; BEGIN SELECT name || postal_add INTO v FROM customers WHERE id = p_customer_id; RETURN v; END $$;
CREATE FUNCTION f_cost(p_costtype character, p_product_id numeric) RETURNS numeric LANGUAGE plpgsql AS $$
DECLARE v numeric; BEGIN SELECT price INTO v FROM products WHERE id = p_product_id;
RETURN v * CASE p_costtype WHEN 'AV' THEN 1 WHEN 'STA' THEN 2 ELSE 0 END; END $$;
CREATE FUNCTION f_trim(p_text varchar) RETURNS varchar LANGUAGE sql AS $$ SELECT trim(p_text) $$;
CREATE FUNCTION f_adddays(p_ordered timestamp, p_qty numeric) RETURNS timestamp LANGUAGE sql AS
$$ SELECT CAST(p_ordered + p_qty / 8 * interval '1 day' AS date)::timestamp $$;
CREATE FUNCTION f_qty(p_customer_id numeric) RETURNS numeric LANGUAGE plpgsql AS $$
DECLARE v numeric; BEGIN SELECT COALESCE(SUM(qty), 0) INTO v FROM orders WHERE customer_id = p_customer_id; RETURN v; END $$;
CREATE FUNCTION f_bump(p_id numeric) RETURNS numeric LANGUAGE plpgsql AS $$
BEGIN UPDATE orders SET qty = qty + 1 WHERE id = p_id; RETURN 1; END $$;
CREATE FUNCTION f_dyn(p_name varchar) RETURNS numeric LANGUAGE plpgsql AS $$
DECLARE v numeric; BEGIN EXECUTE 'SELECT count(*) FROM ' || p_name INTO v; RETURN v; END $$;
CREATE VIEW v_customer_label AS SELECT id, name || ', ' || postal || postal_add AS label FROM customers;
CREATE VIEW v_order_value AS SELECT o.id, o.qty * p.price AS value, p.price / 3 AS third FROM orders o JOIN products p ON p.id = o.product_id;
CREATE VIEW v_city_counts AS SELECT city, count(*) AS n FROM customers GROUP BY city;
CREATE VIEW v_products AS SELECT id, name, price, costtype FROM products;
CREATE VIEW v_nothing AS SELECT id FROM orders WHERE false;
CREATE VIEW v_open_orders AS SELECT id, customer_id FROM orders WHERE note IS NOT NULL;
CREATE VIEW v_ratio AS SELECT id, 1 / (qty - qty) AS ratio FROM orders;
CREATE VIEW v_stamp AS SELECT id, name || to_char(clock_timestamp(), 'US') AS name FROM customers;
CREATE VIEW v_order_labels AS SELECT o.id, f_label(o.customer_id) AS label FROM orders o;
