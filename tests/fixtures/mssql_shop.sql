-- A small SQL Server application for the verifier's tests (not from any real estate).
CREATE DATABASE shop;
GO
USE shop;
GO
CREATE SCHEMA sales;
GO
CREATE TABLE sales.orders (id int PRIMARY KEY, amount money, info xml, flag bit, guid uniqueidentifier,
  created datetime2(3), price decimal(9,2), label nchar(4));
INSERT INTO sales.orders VALUES (1, 1500000, '<r><n>Primary Bank &amp; Reserve</n><e></e></r>', 1,
  'A0EEBC99-9C0B-4EF8-BB6D-6BB9BD380A11', '2021-01-01T10:00:00.123', 10.50, N'ab');
INSERT INTO sales.orders VALUES (2, -1.25, '<r><n>Plain</n><e>x</e></r>', 0, NULL, '2021-01-02T00:00:00', 0.30, NULL);
GO
CREATE VIEW sales.v_amounts AS SELECT id, amount, price, flag, guid, label FROM sales.orders;
GO
CREATE VIEW sales.v_names AS SELECT id, info.value('(/r/n)[1]', 'nvarchar(60)') AS n,
  info.value('(/r/e)[1]', 'nvarchar(60)') AS e FROM sales.orders;
GO
