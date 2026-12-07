-- Orders and invoices application, PostgreSQL port (Ora2Pg-style type mapping).
-- Convention 1: application schema ordapp; each Oracle package is a schema.
CREATE SCHEMA ordapp;
CREATE TABLE ordapp.customers (
  cust_id      numeric(6)     PRIMARY KEY,
  cust_code    char(6)        NOT NULL,
  name         varchar(40)    NOT NULL,
  email        varchar(60),
  region       char(4)        NOT NULL,
  credit_limit numeric(10,2),
  created_at   timestamp(0)
);
CREATE TABLE ordapp.products (
  prod_id    numeric(6)   PRIMARY KEY,
  sku        char(8),
  title      varchar(50)  NOT NULL,
  unit_price numeric(10,2),
  category   varchar(20),
  active     char(1)
);
CREATE TABLE ordapp.orders (
  order_id   numeric(8)   PRIMARY KEY,
  cust_id    numeric(6)   REFERENCES ordapp.customers,
  order_date timestamp(0) NOT NULL,
  status     varchar(10),
  ship_date  timestamp(0),
  note       varchar(100)
);
CREATE TABLE ordapp.order_lines (
  order_id     numeric(8) REFERENCES ordapp.orders,
  line_no      numeric(3),
  prod_id      numeric(6) REFERENCES ordapp.products,
  qty          numeric(8,2),
  unit_price   numeric(10,2),
  discount_pct numeric(5,2),
  CONSTRAINT order_lines_pk PRIMARY KEY (order_id, line_no)
);
CREATE TABLE ordapp.invoices (
  invoice_id   numeric(8)   PRIMARY KEY,
  order_id     numeric(8)   REFERENCES ordapp.orders,
  invoice_date timestamp(0),
  due_date     timestamp(0),
  amount       numeric(12,2),
  paid_amount  numeric(12,2),
  currency     char(3)
);
CREATE TABLE ordapp.audit_log (
  log_id    numeric(10)   PRIMARY KEY,
  logged_at timestamp(0),
  actor     varchar(30),
  message   varchar(200)
);
CREATE SEQUENCE ordapp.audit_seq START WITH 100;
CREATE SEQUENCE ordapp.invoice_no_seq START WITH 9000;
