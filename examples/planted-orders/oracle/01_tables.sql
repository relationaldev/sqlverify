-- Orders and invoices application, Oracle side. Run as ORDAPP in FREEPDB1.
CREATE TABLE customers (
  cust_id      NUMBER(6)     PRIMARY KEY,
  cust_code    CHAR(6)       NOT NULL,
  name         VARCHAR2(40)  NOT NULL,
  email        VARCHAR2(60),
  region       CHAR(4)       NOT NULL,
  credit_limit NUMBER(10,2),
  created_at   DATE
);
CREATE TABLE products (
  prod_id    NUMBER(6)    PRIMARY KEY,
  sku        CHAR(8),
  title      VARCHAR2(50) NOT NULL,
  unit_price NUMBER(10,2),
  category   VARCHAR2(20),
  active     CHAR(1)
);
CREATE TABLE orders (
  order_id   NUMBER(8)  PRIMARY KEY,
  cust_id    NUMBER(6)  REFERENCES customers,
  order_date DATE       NOT NULL,
  status     VARCHAR2(10),
  ship_date  DATE,
  note       VARCHAR2(100)
);
CREATE TABLE order_lines (
  order_id     NUMBER(8) REFERENCES orders,
  line_no      NUMBER(3),
  prod_id      NUMBER(6) REFERENCES products,
  qty          NUMBER(8,2),
  unit_price   NUMBER(10,2),
  discount_pct NUMBER(5,2),
  CONSTRAINT order_lines_pk PRIMARY KEY (order_id, line_no)
);
CREATE TABLE invoices (
  invoice_id   NUMBER(8)  PRIMARY KEY,
  order_id     NUMBER(8)  REFERENCES orders,
  invoice_date DATE,
  due_date     DATE,
  amount       NUMBER(12,2),
  paid_amount  NUMBER(12,2),
  currency     CHAR(3)
);
CREATE TABLE audit_log (
  log_id    NUMBER(10)    PRIMARY KEY,
  logged_at DATE,
  actor     VARCHAR2(30),
  message   VARCHAR2(200)
);
CREATE SEQUENCE audit_seq START WITH 100;
CREATE SEQUENCE invoice_no_seq START WITH 9000;
