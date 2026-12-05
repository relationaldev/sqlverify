-- The SQL Server shop ported to PostgreSQL by hand (test fixture). Its tables stay empty: the verifier copies the
-- rows. The XML view keeps escaping and gives NULL for an empty element.
CREATE SCHEMA sales;
CREATE TABLE sales.orders (id integer PRIMARY KEY, amount money, info xml, flag boolean, guid uuid,
  created timestamp(3), price numeric(9,2), label char(4));
CREATE VIEW sales.v_amounts AS SELECT id, amount, price, flag, guid, label FROM sales.orders;
CREATE VIEW sales.v_names AS SELECT id, ((xpath('/r/n/text()', info))[1])::varchar AS n,
  ((xpath('/r/e/text()', info))[1])::varchar AS e FROM sales.orders;
