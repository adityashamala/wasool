-- =====================================================================
-- LeakLens + RippleCash : hybrid financial dataset (FICTIONAL DATA ONLY)
-- Business: Deccan Precision Components Pvt Ltd (fictional, Hyderabad)
-- All money is stored as INTEGER PAISE (Rs 1 = 100 paise). Dates ISO-8601.
-- Facts live here (SQL). Narratives are derived from these rows and
-- retained into Hindsight by export_to_hindsight.py.
-- =====================================================================
PRAGMA foreign_keys = ON;

CREATE TABLE suppliers (
  supplier_id INTEGER PRIMARY KEY,
  name TEXT NOT NULL,
  category TEXT NOT NULL,
  payment_terms_days INTEGER NOT NULL,
  contract_ref TEXT
);

CREATE TABLE contract_rates (            -- what the supplier SHOULD charge
  rate_id INTEGER PRIMARY KEY,
  supplier_id INTEGER NOT NULL REFERENCES suppliers(supplier_id),
  item_code TEXT NOT NULL,
  item_desc TEXT NOT NULL,
  unit TEXT NOT NULL,
  agreed_unit_price_paise INTEGER NOT NULL,
  valid_from TEXT NOT NULL,
  valid_to TEXT NOT NULL
);

CREATE TABLE purchase_orders (
  po_id INTEGER PRIMARY KEY,
  po_no TEXT NOT NULL UNIQUE,
  supplier_id INTEGER NOT NULL REFERENCES suppliers(supplier_id),
  po_date TEXT NOT NULL,
  promised_delivery_date TEXT NOT NULL
);

CREATE TABLE supplier_invoices (
  invoice_id INTEGER PRIMARY KEY,
  invoice_no TEXT NOT NULL,
  supplier_id INTEGER NOT NULL REFERENCES suppliers(supplier_id),
  po_id INTEGER REFERENCES purchase_orders(po_id),
  invoice_date TEXT NOT NULL,
  due_date TEXT NOT NULL,
  subtotal_paise INTEGER NOT NULL,
  tax_paise INTEGER NOT NULL,
  total_paise INTEGER NOT NULL,
  status TEXT NOT NULL CHECK (status IN ('paid','approved','pending_review','disputed','part_paid'))
);

CREATE TABLE invoice_lines (
  line_id INTEGER PRIMARY KEY,
  invoice_id INTEGER NOT NULL REFERENCES supplier_invoices(invoice_id),
  line_type TEXT NOT NULL CHECK (line_type IN ('goods','freight','service_fee','surcharge','credit')),
  description TEXT NOT NULL,
  qty REAL NOT NULL,
  unit_price_paise INTEGER NOT NULL,
  amount_paise INTEGER NOT NULL,
  rate_id INTEGER REFERENCES contract_rates(rate_id)  -- NULL = no contract basis
);

CREATE TABLE deliveries (
  delivery_id INTEGER PRIMARY KEY,
  po_id INTEGER NOT NULL REFERENCES purchase_orders(po_id),
  supplier_id INTEGER NOT NULL REFERENCES suppliers(supplier_id),
  promised_date TEXT NOT NULL,
  actual_date TEXT NOT NULL,
  delay_days INTEGER NOT NULL,
  note TEXT
);

CREATE TABLE supplier_payments (
  payment_id INTEGER PRIMARY KEY,
  invoice_id INTEGER NOT NULL REFERENCES supplier_invoices(invoice_id),
  payment_date TEXT NOT NULL,
  amount_paise INTEGER NOT NULL,
  mode TEXT NOT NULL,
  note TEXT
);

CREATE TABLE customers (
  customer_id INTEGER PRIMARY KEY,
  name TEXT NOT NULL,
  segment TEXT NOT NULL,
  payment_terms_days INTEGER NOT NULL
);

CREATE TABLE customer_invoices (
  ci_id INTEGER PRIMARY KEY,
  invoice_no TEXT NOT NULL UNIQUE,
  customer_id INTEGER NOT NULL REFERENCES customers(customer_id),
  invoice_date TEXT NOT NULL,
  due_date TEXT NOT NULL,
  total_paise INTEGER NOT NULL,
  status TEXT NOT NULL CHECK (status IN ('paid','open','overdue'))
);

CREATE TABLE customer_payments (
  cp_id INTEGER PRIMARY KEY,
  ci_id INTEGER NOT NULL REFERENCES customer_invoices(ci_id),
  payment_date TEXT NOT NULL,
  amount_paise INTEGER NOT NULL,
  note TEXT
);

CREATE TABLE customer_orders (            -- customer commitments that can be hit by ripples
  order_id INTEGER PRIMARY KEY,
  customer_id INTEGER NOT NULL REFERENCES customers(customer_id),
  promised_date TEXT NOT NULL,
  actual_date TEXT NOT NULL,
  delay_days INTEGER NOT NULL,
  penalty_paise INTEGER NOT NULL DEFAULT 0,
  note TEXT
);

CREATE TABLE disputes (
  dispute_id INTEGER PRIMARY KEY,
  invoice_id INTEGER NOT NULL REFERENCES supplier_invoices(invoice_id),
  supplier_id INTEGER NOT NULL REFERENCES suppliers(supplier_id),
  dispute_date TEXT NOT NULL,
  issue_type TEXT NOT NULL,
  amount_disputed_paise INTEGER NOT NULL,
  status TEXT NOT NULL CHECK (status IN ('open','resolved_credit','resolved_rejected','resolved_partial')),
  resolution_date TEXT,
  recovered_paise INTEGER NOT NULL DEFAULT 0,
  resolution_note TEXT
);

CREATE TABLE discrepancy_flags (          -- what LeakLens-style checks found
  flag_id INTEGER PRIMARY KEY,
  invoice_id INTEGER NOT NULL REFERENCES supplier_invoices(invoice_id),
  line_id INTEGER REFERENCES invoice_lines(line_id),
  flag_type TEXT NOT NULL CHECK (flag_type IN
    ('unapproved_fee','rate_above_contract','duplicate_invoice','renamed_recurring_fee','freight_surcharge')),
  expected_paise INTEGER NOT NULL,
  actual_paise INTEGER NOT NULL,
  variance_paise INTEGER NOT NULL,
  noticed_at_time INTEGER NOT NULL CHECK (noticed_at_time IN (0,1)),  -- 1 = caught when processed
  note TEXT
);

CREATE TABLE cash_events (                -- RippleCash event stream
  event_id INTEGER PRIMARY KEY,
  event_date TEXT NOT NULL,
  event_type TEXT NOT NULL,
  entity_type TEXT NOT NULL,
  entity_id INTEGER,
  amount_paise INTEGER NOT NULL DEFAULT 0,
  description TEXT NOT NULL
);

CREATE TABLE ripple_chains (
  chain_id INTEGER PRIMARY KEY,
  title TEXT NOT NULL,
  start_date TEXT NOT NULL,
  total_impact_paise INTEGER NOT NULL,
  response_taken TEXT,
  response_outcome TEXT,
  lesson TEXT
);

CREATE TABLE ripple_links (
  link_id INTEGER PRIMARY KEY,
  chain_id INTEGER NOT NULL REFERENCES ripple_chains(chain_id),
  seq INTEGER NOT NULL,
  cause_event_id INTEGER NOT NULL REFERENCES cash_events(event_id),
  effect_event_id INTEGER NOT NULL REFERENCES cash_events(event_id),
  lag_days INTEGER NOT NULL,
  relationship TEXT NOT NULL
);

-- ---------- Handy views ----------
CREATE VIEW v_recurring_charges AS
SELECT s.name AS supplier, l.line_type, COUNT(*) AS occurrences,
       SUM(l.amount_paise) AS total_paise,
       MIN(i.invoice_date) AS first_seen, MAX(i.invoice_date) AS last_seen
FROM invoice_lines l
JOIN supplier_invoices i ON i.invoice_id = l.invoice_id
JOIN suppliers s ON s.supplier_id = i.supplier_id
WHERE l.line_type IN ('service_fee','surcharge') AND l.rate_id IS NULL
GROUP BY s.name, l.line_type;

CREATE VIEW v_supplier_leakage AS
SELECT s.name AS supplier,
       COUNT(f.flag_id) AS flags,
       SUM(f.variance_paise) AS leaked_paise,
       SUM(CASE WHEN f.noticed_at_time = 0 THEN f.variance_paise ELSE 0 END) AS unnoticed_paise
FROM discrepancy_flags f
JOIN supplier_invoices i ON i.invoice_id = f.invoice_id
JOIN suppliers s ON s.supplier_id = i.supplier_id
GROUP BY s.name;

CREATE VIEW v_customer_payment_behaviour AS
SELECT c.name AS customer, COUNT(*) AS invoices_paid,
       ROUND(AVG(julianday(p.payment_date) - julianday(ci.due_date)),1) AS avg_days_late,
       MAX(julianday(p.payment_date) - julianday(ci.due_date)) AS worst_days_late
FROM customer_invoices ci
JOIN customers c ON c.customer_id = ci.customer_id
JOIN customer_payments p ON p.ci_id = ci.ci_id
GROUP BY c.name;

-- =====================================================================
-- SEED DATA (fictional)
-- =====================================================================
BEGIN TRANSACTION;
INSERT INTO "suppliers" VALUES(1,'Godavari Packaging Solutions','packaging',30,'GPS-MSA-2025');
INSERT INTO "suppliers" VALUES(2,'Vizag Steel Traders','raw material',30,'VST-SUP-2026');
INSERT INTO "suppliers" VALUES(3,'Charminar Logistics','freight',15,'CL-RATE-2026');
INSERT INTO "suppliers" VALUES(4,'Nizam Electricals','components',45,'NE-SUP-2025');
INSERT INTO "suppliers" VALUES(5,'Krishna Lubricants','consumables',30,'KL-SUP-2026');
INSERT INTO "suppliers" VALUES(6,'Hyderabad Tooling Co.','tooling',30,'HTC-SUP-2026');
INSERT INTO "contract_rates" VALUES(1,1,'PK-CRT','5-ply carton box (std)','unit',4200,'2026-01-01','2026-12-31');
INSERT INTO "contract_rates" VALUES(2,2,'ST-MS','MS round bar','tonne',6200000,'2026-01-01','2026-12-31');
INSERT INTO "contract_rates" VALUES(3,3,'LG-FRT','Freight Hyderabad-Pune (per trip)','trip',1800000,'2026-01-01','2026-12-31');
INSERT INTO "contract_rates" VALUES(4,4,'EL-CMP','Relay assembly','unit',31000,'2026-01-01','2026-12-31');
INSERT INTO "contract_rates" VALUES(5,5,'LB-OIL','Cutting oil','drum',840000,'2026-01-01','2026-12-31');
INSERT INTO "contract_rates" VALUES(6,6,'TL-INS','Carbide insert pack','pack',1250000,'2026-01-01','2026-12-31');
INSERT INTO "purchase_orders" VALUES(1,'PO-2026-0001',1,'2026-01-03','2026-01-10');
INSERT INTO "purchase_orders" VALUES(2,'PO-2026-0002',2,'2026-01-05','2026-01-12');
INSERT INTO "purchase_orders" VALUES(3,'PO-2026-0003',3,'2026-01-10','2026-01-17');
INSERT INTO "purchase_orders" VALUES(4,'PO-2026-0004',4,'2026-01-08','2026-01-15');
INSERT INTO "purchase_orders" VALUES(5,'PO-2026-0005',5,'2026-01-12','2026-01-19');
INSERT INTO "purchase_orders" VALUES(6,'PO-2026-0006',6,'2026-01-15','2026-01-22');
INSERT INTO "purchase_orders" VALUES(7,'PO-2026-0007',1,'2026-02-03','2026-02-10');
INSERT INTO "purchase_orders" VALUES(8,'PO-2026-0008',2,'2026-02-05','2026-02-12');
INSERT INTO "purchase_orders" VALUES(9,'PO-2026-0009',3,'2026-02-10','2026-02-17');
INSERT INTO "purchase_orders" VALUES(10,'PO-2026-0010',4,'2026-02-08','2026-02-15');
INSERT INTO "purchase_orders" VALUES(11,'PO-2026-0011',5,'2026-02-12','2026-02-19');
INSERT INTO "purchase_orders" VALUES(12,'PO-2026-0012',6,'2026-02-15','2026-02-22');
INSERT INTO "purchase_orders" VALUES(13,'PO-2026-0013',1,'2026-03-03','2026-03-10');
INSERT INTO "purchase_orders" VALUES(14,'PO-2026-0014',2,'2026-03-05','2026-03-12');
INSERT INTO "purchase_orders" VALUES(15,'PO-2026-0015',3,'2026-03-10','2026-03-17');
INSERT INTO "purchase_orders" VALUES(16,'PO-2026-0016',4,'2026-03-08','2026-03-15');
INSERT INTO "purchase_orders" VALUES(17,'PO-2026-0017',5,'2026-03-12','2026-03-19');
INSERT INTO "purchase_orders" VALUES(18,'PO-2026-0018',6,'2026-03-15','2026-03-22');
INSERT INTO "purchase_orders" VALUES(19,'PO-2026-0019',1,'2026-04-03','2026-04-10');
INSERT INTO "purchase_orders" VALUES(20,'PO-2026-0020',2,'2026-04-05','2026-04-12');
INSERT INTO "purchase_orders" VALUES(21,'PO-2026-0021',3,'2026-04-10','2026-04-17');
INSERT INTO "purchase_orders" VALUES(22,'PO-2026-0022',4,'2026-04-08','2026-04-15');
INSERT INTO "purchase_orders" VALUES(23,'PO-2026-0023',5,'2026-04-12','2026-04-19');
INSERT INTO "purchase_orders" VALUES(24,'PO-2026-0024',6,'2026-04-15','2026-04-22');
INSERT INTO "purchase_orders" VALUES(25,'PO-2026-0025',1,'2026-05-03','2026-05-10');
INSERT INTO "purchase_orders" VALUES(26,'PO-2026-0026',2,'2026-05-05','2026-05-12');
INSERT INTO "purchase_orders" VALUES(27,'PO-2026-0027',3,'2026-05-10','2026-05-17');
INSERT INTO "purchase_orders" VALUES(28,'PO-2026-0028',4,'2026-05-08','2026-05-15');
INSERT INTO "purchase_orders" VALUES(29,'PO-2026-0029',5,'2026-05-12','2026-05-19');
INSERT INTO "purchase_orders" VALUES(30,'PO-2026-0030',6,'2026-05-15','2026-05-22');
INSERT INTO "purchase_orders" VALUES(31,'PO-2026-0031',1,'2026-06-03','2026-06-10');
INSERT INTO "purchase_orders" VALUES(32,'PO-2026-0032',2,'2026-06-05','2026-06-12');
INSERT INTO "purchase_orders" VALUES(33,'PO-2026-0033',3,'2026-06-10','2026-06-17');
INSERT INTO "purchase_orders" VALUES(34,'PO-2026-0034',4,'2026-06-08','2026-06-15');
INSERT INTO "purchase_orders" VALUES(35,'PO-2026-0035',5,'2026-06-12','2026-06-19');
INSERT INTO "purchase_orders" VALUES(36,'PO-2026-0036',6,'2026-06-15','2026-06-22');
INSERT INTO "purchase_orders" VALUES(37,'PO-2026-0037',1,'2026-07-03','2026-07-10');
INSERT INTO "purchase_orders" VALUES(38,'PO-2026-0038',2,'2026-07-05','2026-07-12');
INSERT INTO "purchase_orders" VALUES(39,'PO-2026-0039',3,'2026-07-10','2026-07-17');
INSERT INTO "purchase_orders" VALUES(40,'PO-2026-0040',4,'2026-07-08','2026-07-15');
INSERT INTO "purchase_orders" VALUES(41,'PO-2026-0041',5,'2026-07-12','2026-07-19');
INSERT INTO "purchase_orders" VALUES(42,'PO-2026-0042',6,'2026-07-15','2026-07-22');
INSERT INTO "purchase_orders" VALUES(43,'PO-2026-0043',1,'2026-08-03','2026-08-10');
INSERT INTO "purchase_orders" VALUES(44,'PO-2026-0044',2,'2026-07-25','2026-08-01');
INSERT INTO "purchase_orders" VALUES(45,'PO-2026-0045',3,'2026-08-10','2026-08-17');
INSERT INTO "purchase_orders" VALUES(46,'PO-2026-0046',4,'2026-08-08','2026-08-15');
INSERT INTO "purchase_orders" VALUES(47,'PO-2026-0047',5,'2026-08-12','2026-08-19');
INSERT INTO "purchase_orders" VALUES(48,'PO-2026-0048',6,'2026-08-15','2026-08-22');
INSERT INTO "purchase_orders" VALUES(49,'PO-2026-0049',1,'2026-09-03','2026-09-10');
INSERT INTO "purchase_orders" VALUES(50,'PO-2026-0050',2,'2026-09-05','2026-09-12');
INSERT INTO "purchase_orders" VALUES(51,'PO-2026-0051',3,'2026-09-10','2026-09-17');
INSERT INTO "purchase_orders" VALUES(52,'PO-2026-0052',4,'2026-09-08','2026-09-15');
INSERT INTO "purchase_orders" VALUES(53,'PO-2026-0053',5,'2026-09-12','2026-09-19');
INSERT INTO "purchase_orders" VALUES(54,'PO-2026-0054',6,'2026-09-15','2026-09-22');
INSERT INTO "purchase_orders" VALUES(55,'PO-2026-0055',1,'2026-10-03','2026-10-10');
INSERT INTO "purchase_orders" VALUES(56,'PO-2026-0056',2,'2026-10-05','2026-10-12');
INSERT INTO "purchase_orders" VALUES(57,'PO-2026-0057',3,'2026-10-10','2026-10-17');
INSERT INTO "purchase_orders" VALUES(58,'PO-2026-0058',4,'2026-10-08','2026-10-15');
INSERT INTO "purchase_orders" VALUES(59,'PO-2026-0059',5,'2026-10-12','2026-10-19');
INSERT INTO "purchase_orders" VALUES(60,'PO-2026-0060',6,'2026-10-15','2026-10-22');
INSERT INTO "purchase_orders" VALUES(61,'PO-2026-0061',1,'2026-11-03','2026-11-10');
INSERT INTO "purchase_orders" VALUES(62,'PO-2026-0062',2,'2026-11-05','2026-11-12');
INSERT INTO "purchase_orders" VALUES(63,'PO-2026-0063',3,'2026-11-10','2026-11-17');
INSERT INTO "purchase_orders" VALUES(64,'PO-2026-0064',4,'2026-11-08','2026-11-15');
INSERT INTO "purchase_orders" VALUES(65,'PO-2026-0065',5,'2026-11-12','2026-11-19');
INSERT INTO "purchase_orders" VALUES(66,'PO-2026-0066',6,'2026-11-15','2026-11-22');
INSERT INTO "purchase_orders" VALUES(67,'PO-2026-0067',1,'2026-12-05','2026-12-12');
INSERT INTO "supplier_invoices" VALUES(1,'GPS/26/001',1,1,'2026-01-10','2026-02-09',17050000,3069000,20119000,'paid');
INSERT INTO "supplier_invoices" VALUES(2,'VST-1007',2,2,'2026-01-12','2026-02-11',62000000,11160000,73160000,'paid');
INSERT INTO "supplier_invoices" VALUES(3,'CL/2026/0001',3,3,'2026-01-17','2026-02-01',1800000,324000,2124000,'paid');
INSERT INTO "supplier_invoices" VALUES(4,'NE/0001',4,4,'2026-01-15','2026-03-01',62000000,11160000,73160000,'paid');
INSERT INTO "supplier_invoices" VALUES(5,'KL-26-001',5,5,'2026-01-19','2026-02-18',5040000,907200,5947200,'paid');
INSERT INTO "supplier_invoices" VALUES(6,'HTC/26/001',6,6,'2026-01-22','2026-02-21',10000000,1800000,11800000,'paid');
INSERT INTO "supplier_invoices" VALUES(7,'GPS/26/002',1,7,'2026-02-10','2026-03-12',21000000,3780000,24780000,'paid');
INSERT INTO "supplier_invoices" VALUES(8,'VST-1014',2,8,'2026-02-12','2026-03-14',62000000,11160000,73160000,'paid');
INSERT INTO "supplier_invoices" VALUES(9,'CL/2026/0002',3,9,'2026-02-17','2026-03-04',1800000,324000,2124000,'paid');
INSERT INTO "supplier_invoices" VALUES(10,'NE/0002',4,10,'2026-02-15','2026-04-01',62000000,11160000,73160000,'paid');
INSERT INTO "supplier_invoices" VALUES(11,'KL-26-002',5,11,'2026-02-19','2026-03-21',5040000,907200,5947200,'paid');
INSERT INTO "supplier_invoices" VALUES(12,'HTC/26/002',6,12,'2026-02-22','2026-03-24',10000000,1800000,11800000,'paid');
INSERT INTO "supplier_invoices" VALUES(13,'GPS/26/003',1,13,'2026-03-11','2026-04-10',20860000,3754800,24614800,'paid');
INSERT INTO "supplier_invoices" VALUES(14,'VST-1021',2,14,'2026-03-12','2026-04-11',62000000,11160000,73160000,'paid');
INSERT INTO "supplier_invoices" VALUES(15,'CL/2026/0003',3,15,'2026-03-18','2026-04-02',1800000,324000,2124000,'paid');
INSERT INTO "supplier_invoices" VALUES(16,'NE/0003',4,16,'2026-03-15','2026-04-29',62000000,11160000,73160000,'paid');
INSERT INTO "supplier_invoices" VALUES(17,'KL-26-003',5,17,'2026-03-20','2026-04-19',5040000,907200,5947200,'paid');
INSERT INTO "supplier_invoices" VALUES(18,'HTC/26/003',6,18,'2026-03-28','2026-04-27',10000000,1800000,11800000,'paid');
INSERT INTO "supplier_invoices" VALUES(19,'GPS/26/004',1,19,'2026-04-10','2026-05-10',18480000,3326400,21806400,'paid');
INSERT INTO "supplier_invoices" VALUES(20,'VST-1028',2,20,'2026-04-13','2026-05-13',63500000,11430000,74930000,'paid');
INSERT INTO "supplier_invoices" VALUES(21,'CL/2026/0004',3,21,'2026-04-17','2026-05-02',1890000,340200,2230200,'paid');
INSERT INTO "supplier_invoices" VALUES(22,'NE/0004',4,22,'2026-04-15','2026-05-30',62000000,11160000,73160000,'paid');
INSERT INTO "supplier_invoices" VALUES(23,'KL-26-004',5,23,'2026-04-19','2026-05-19',5040000,907200,5947200,'paid');
INSERT INTO "supplier_invoices" VALUES(24,'HTC/26/004',6,24,'2026-04-22','2026-05-22',10000000,1800000,11800000,'paid');
INSERT INTO "supplier_invoices" VALUES(25,'GPS/26/005',1,25,'2026-05-10','2026-06-09',18340000,3301200,21641200,'paid');
INSERT INTO "supplier_invoices" VALUES(26,'VST-1035',2,26,'2026-05-12','2026-06-11',63500000,11430000,74930000,'paid');
INSERT INTO "supplier_invoices" VALUES(27,'CL/2026/0005',3,27,'2026-05-17','2026-06-01',1800000,324000,2124000,'paid');
INSERT INTO "supplier_invoices" VALUES(28,'NE/0005',4,28,'2026-05-16','2026-06-30',62000000,11160000,73160000,'paid');
INSERT INTO "supplier_invoices" VALUES(29,'KL-26-005',5,29,'2026-05-20','2026-06-19',5040000,907200,5947200,'paid');
INSERT INTO "supplier_invoices" VALUES(30,'HTC/26/005',6,30,'2026-05-22','2026-06-21',10000000,1800000,11800000,'paid');
INSERT INTO "supplier_invoices" VALUES(31,'GPS/26/006',1,31,'2026-06-11','2026-07-11',18900000,3402000,22302000,'paid');
INSERT INTO "supplier_invoices" VALUES(32,'VST-1042',2,32,'2026-06-12','2026-07-12',63500000,11430000,74930000,'paid');
INSERT INTO "supplier_invoices" VALUES(33,'CL/2026/0006',3,33,'2026-06-17','2026-07-02',1800000,324000,2124000,'paid');
INSERT INTO "supplier_invoices" VALUES(34,'CL/2026/0006-A',3,33,'2026-06-19','2026-07-04',1800000,324000,2124000,'paid');
INSERT INTO "supplier_invoices" VALUES(35,'NE/0006',4,34,'2026-06-15','2026-07-30',62000000,11160000,73160000,'paid');
INSERT INTO "supplier_invoices" VALUES(36,'KL-26-006',5,35,'2026-06-19','2026-07-19',5040000,907200,5947200,'paid');
INSERT INTO "supplier_invoices" VALUES(37,'HTC/26/006',6,36,'2026-06-22','2026-07-22',10000000,1800000,11800000,'paid');
INSERT INTO "supplier_invoices" VALUES(38,'GPS/26/007',1,37,'2026-07-10','2026-08-09',17080000,3074400,20154400,'paid');
INSERT INTO "supplier_invoices" VALUES(39,'VST-1049',2,38,'2026-07-12','2026-08-11',64200000,11556000,75756000,'paid');
INSERT INTO "supplier_invoices" VALUES(40,'CL/2026/0007',3,39,'2026-07-17','2026-08-01',0,0,0,'paid');
INSERT INTO "supplier_invoices" VALUES(41,'NE/0007',4,40,'2026-07-15','2026-08-29',62000000,11160000,73160000,'paid');
INSERT INTO "supplier_invoices" VALUES(42,'KL-26-007',5,41,'2026-07-19','2026-08-18',5040000,907200,5947200,'paid');
INSERT INTO "supplier_invoices" VALUES(43,'HTC/26/007',6,42,'2026-07-22','2026-08-21',10000000,1800000,11800000,'paid');
INSERT INTO "supplier_invoices" VALUES(44,'GPS/26/008',1,43,'2026-08-11','2026-09-10',18480000,3326400,21806400,'paid');
INSERT INTO "supplier_invoices" VALUES(45,'VST-1056',2,44,'2026-08-01','2026-08-31',64200000,11556000,75756000,'paid');
INSERT INTO "supplier_invoices" VALUES(46,'CL/2026/0008',3,45,'2026-08-17','2026-09-01',1890000,340200,2230200,'paid');
INSERT INTO "supplier_invoices" VALUES(47,'NE/0008',4,46,'2026-08-15','2026-09-29',62000000,11160000,73160000,'paid');
INSERT INTO "supplier_invoices" VALUES(48,'KL-26-008',5,47,'2026-08-19','2026-09-18',5040000,907200,5947200,'paid');
INSERT INTO "supplier_invoices" VALUES(49,'HTC/26/008',6,48,'2026-08-22','2026-09-21',10000000,1800000,11800000,'paid');
INSERT INTO "supplier_invoices" VALUES(50,'GPS/26/009',1,49,'2026-09-10','2026-10-10',17940000,3229200,21169200,'paid');
INSERT INTO "supplier_invoices" VALUES(51,'VST-1063',2,50,'2026-09-22','2026-10-22',64200000,11556000,75756000,'paid');
INSERT INTO "supplier_invoices" VALUES(52,'CL/2026/0009',3,51,'2026-09-17','2026-10-02',1800000,324000,2124000,'paid');
INSERT INTO "supplier_invoices" VALUES(53,'NE/0009',4,52,'2026-09-15','2026-10-30',62000000,11160000,73160000,'paid');
INSERT INTO "supplier_invoices" VALUES(54,'KL-26-009',5,53,'2026-09-19','2026-10-19',5040000,907200,5947200,'paid');
INSERT INTO "supplier_invoices" VALUES(55,'HTC/26/009',6,54,'2026-09-23','2026-10-23',10000000,1800000,11800000,'paid');
INSERT INTO "supplier_invoices" VALUES(56,'GPS/26/010',1,55,'2026-10-10','2026-11-09',17220000,3099600,20319600,'paid');
INSERT INTO "supplier_invoices" VALUES(57,'VST-1070',2,56,'2026-10-12','2026-11-11',65000000,11700000,76700000,'paid');
INSERT INTO "supplier_invoices" VALUES(58,'CL/2026/0010',3,57,'2026-10-17','2026-11-01',1890000,340200,2230200,'paid');
INSERT INTO "supplier_invoices" VALUES(59,'NE/0010',4,58,'2026-10-15','2026-11-29',62000000,11160000,73160000,'paid');
INSERT INTO "supplier_invoices" VALUES(60,'KL-26-010',5,59,'2026-10-19','2026-11-18',5040000,907200,5947200,'paid');
INSERT INTO "supplier_invoices" VALUES(61,'HTC/26/010',6,60,'2026-11-03','2026-12-03',10000000,1800000,11800000,'paid');
INSERT INTO "supplier_invoices" VALUES(62,'GPS/26/011',1,61,'2026-11-10','2026-12-10',20040000,3607200,23647200,'paid');
INSERT INTO "supplier_invoices" VALUES(63,'VST-1077',2,62,'2026-11-12','2026-12-12',65000000,11700000,76700000,'paid');
INSERT INTO "supplier_invoices" VALUES(64,'CL/2026/0011',3,63,'2026-11-17','2026-12-02',1800000,324000,2124000,'paid');
INSERT INTO "supplier_invoices" VALUES(65,'NE/0011',4,64,'2026-11-15','2026-12-30',62000000,11160000,73160000,'approved');
INSERT INTO "supplier_invoices" VALUES(66,'KL-26-011',5,65,'2026-11-19','2026-12-19',5040000,907200,5947200,'approved');
INSERT INTO "supplier_invoices" VALUES(67,'HTC/26/011',6,66,'2026-11-22','2026-12-22',10000000,1800000,11800000,'approved');
INSERT INTO "supplier_invoices" VALUES(68,'GPS/26/012',1,67,'2026-12-14','2027-01-13',19630000,3533400,23163400,'pending_review');
INSERT INTO "invoice_lines" VALUES(1,1,'goods','5-ply carton box (std)',4000.0,4200,16800000,1);
INSERT INTO "invoice_lines" VALUES(2,1,'service_fee','Handling & Service Fee',1.0,250000,250000,NULL);
INSERT INTO "invoice_lines" VALUES(3,2,'goods','MS round bar',10.0,6200000,62000000,2);
INSERT INTO "invoice_lines" VALUES(4,3,'goods','Freight Hyderabad-Pune (per trip)',1.0,1800000,1800000,3);
INSERT INTO "invoice_lines" VALUES(5,4,'goods','Relay assembly',2000.0,31000,62000000,4);
INSERT INTO "invoice_lines" VALUES(6,5,'goods','Cutting oil',6.0,840000,5040000,5);
INSERT INTO "invoice_lines" VALUES(7,6,'goods','Carbide insert pack',8.0,1250000,10000000,6);
INSERT INTO "invoice_lines" VALUES(8,7,'goods','5-ply carton box (std)',5000.0,4200,21000000,1);
INSERT INTO "invoice_lines" VALUES(9,7,'credit','Credit note CN-114 - reversal of Jan handling fee',1.0,-250000,-250000,NULL);
INSERT INTO "invoice_lines" VALUES(10,7,'service_fee','Handling & Service Fee',1.0,250000,250000,NULL);
INSERT INTO "invoice_lines" VALUES(11,8,'goods','MS round bar',10.0,6200000,62000000,2);
INSERT INTO "invoice_lines" VALUES(12,9,'goods','Freight Hyderabad-Pune (per trip)',1.0,1800000,1800000,3);
INSERT INTO "invoice_lines" VALUES(13,10,'goods','Relay assembly',2000.0,31000,62000000,4);
INSERT INTO "invoice_lines" VALUES(14,11,'goods','Cutting oil',6.0,840000,5040000,5);
INSERT INTO "invoice_lines" VALUES(15,12,'goods','Carbide insert pack',8.0,1250000,10000000,6);
INSERT INTO "invoice_lines" VALUES(16,13,'goods','5-ply carton box (std)',4900.0,4200,20580000,1);
INSERT INTO "invoice_lines" VALUES(17,13,'surcharge','Facility Surcharge',1.0,280000,280000,NULL);
INSERT INTO "invoice_lines" VALUES(18,14,'goods','MS round bar',10.0,6200000,62000000,2);
INSERT INTO "invoice_lines" VALUES(19,15,'goods','Freight Hyderabad-Pune (per trip)',1.0,1800000,1800000,3);
INSERT INTO "invoice_lines" VALUES(20,16,'goods','Relay assembly',2000.0,31000,62000000,4);
INSERT INTO "invoice_lines" VALUES(21,17,'goods','Cutting oil',6.0,840000,5040000,5);
INSERT INTO "invoice_lines" VALUES(22,18,'goods','Carbide insert pack',8.0,1250000,10000000,6);
INSERT INTO "invoice_lines" VALUES(23,19,'goods','5-ply carton box (std)',4400.0,4200,18480000,1);
INSERT INTO "invoice_lines" VALUES(24,20,'goods','MS round bar',10.0,6350000,63500000,2);
INSERT INTO "invoice_lines" VALUES(25,21,'goods','Freight Hyderabad-Pune (per trip)',1.0,1800000,1800000,3);
INSERT INTO "invoice_lines" VALUES(26,21,'surcharge','Fuel Adjustment Surcharge',1.0,90000,90000,NULL);
INSERT INTO "invoice_lines" VALUES(27,22,'goods','Relay assembly',2000.0,31000,62000000,4);
INSERT INTO "invoice_lines" VALUES(28,23,'goods','Cutting oil',6.0,840000,5040000,5);
INSERT INTO "invoice_lines" VALUES(29,24,'goods','Carbide insert pack',8.0,1250000,10000000,6);
INSERT INTO "invoice_lines" VALUES(30,25,'goods','5-ply carton box (std)',4300.0,4200,18060000,1);
INSERT INTO "invoice_lines" VALUES(31,25,'surcharge','Facility Surcharge',1.0,280000,280000,NULL);
INSERT INTO "invoice_lines" VALUES(32,26,'goods','MS round bar',10.0,6350000,63500000,2);
INSERT INTO "invoice_lines" VALUES(33,27,'goods','Freight Hyderabad-Pune (per trip)',1.0,1800000,1800000,3);
INSERT INTO "invoice_lines" VALUES(34,28,'goods','Relay assembly',2000.0,31000,62000000,4);
INSERT INTO "invoice_lines" VALUES(35,29,'goods','Cutting oil',6.0,840000,5040000,5);
INSERT INTO "invoice_lines" VALUES(36,30,'goods','Carbide insert pack',8.0,1250000,10000000,6);
INSERT INTO "invoice_lines" VALUES(37,31,'goods','5-ply carton box (std)',4500.0,4200,18900000,1);
INSERT INTO "invoice_lines" VALUES(38,32,'goods','MS round bar',10.0,6350000,63500000,2);
INSERT INTO "invoice_lines" VALUES(39,33,'goods','Freight Hyderabad-Pune (per trip)',1.0,1800000,1800000,3);
INSERT INTO "invoice_lines" VALUES(40,34,'goods','Freight Hyderabad-Pune (per trip)',1.0,1800000,1800000,3);
INSERT INTO "invoice_lines" VALUES(41,35,'goods','Relay assembly',2000.0,31000,62000000,4);
INSERT INTO "invoice_lines" VALUES(42,36,'goods','Cutting oil',6.0,840000,5040000,5);
INSERT INTO "invoice_lines" VALUES(43,37,'goods','Carbide insert pack',8.0,1250000,10000000,6);
INSERT INTO "invoice_lines" VALUES(44,38,'goods','5-ply carton box (std)',4000.0,4200,16800000,1);
INSERT INTO "invoice_lines" VALUES(45,38,'surcharge','Facility Surcharge',1.0,280000,280000,NULL);
INSERT INTO "invoice_lines" VALUES(46,39,'goods','MS round bar',10.0,6420000,64200000,2);
INSERT INTO "invoice_lines" VALUES(47,40,'goods','Freight Hyderabad-Pune (per trip)',1.0,1800000,1800000,3);
INSERT INTO "invoice_lines" VALUES(48,40,'credit','Adjustment - duplicate invoice CL/2026/0006-A',1.0,-1800000,-1800000,NULL);
INSERT INTO "invoice_lines" VALUES(49,41,'goods','Relay assembly',2000.0,31000,62000000,4);
INSERT INTO "invoice_lines" VALUES(50,42,'goods','Cutting oil',6.0,840000,5040000,5);
INSERT INTO "invoice_lines" VALUES(51,43,'goods','Carbide insert pack',8.0,1250000,10000000,6);
INSERT INTO "invoice_lines" VALUES(52,44,'goods','5-ply carton box (std)',4400.0,4200,18480000,1);
INSERT INTO "invoice_lines" VALUES(53,45,'goods','MS round bar',10.0,6420000,64200000,2);
INSERT INTO "invoice_lines" VALUES(54,46,'goods','Freight Hyderabad-Pune (per trip)',1.0,1800000,1800000,3);
INSERT INTO "invoice_lines" VALUES(55,46,'surcharge','Fuel Adjustment Surcharge',1.0,90000,90000,NULL);
INSERT INTO "invoice_lines" VALUES(56,47,'goods','Relay assembly',2000.0,31000,62000000,4);
INSERT INTO "invoice_lines" VALUES(57,48,'goods','Cutting oil',6.0,840000,5040000,5);
INSERT INTO "invoice_lines" VALUES(58,49,'goods','Carbide insert pack',8.0,1250000,10000000,6);
INSERT INTO "invoice_lines" VALUES(59,50,'goods','5-ply carton box (std)',4200.0,4200,17640000,1);
INSERT INTO "invoice_lines" VALUES(60,50,'surcharge','Facility Surcharge',1.0,300000,300000,NULL);
INSERT INTO "invoice_lines" VALUES(61,51,'goods','MS round bar',10.0,6420000,64200000,2);
INSERT INTO "invoice_lines" VALUES(62,52,'goods','Freight Hyderabad-Pune (per trip)',1.0,1800000,1800000,3);
INSERT INTO "invoice_lines" VALUES(63,53,'goods','Relay assembly',2000.0,31000,62000000,4);
INSERT INTO "invoice_lines" VALUES(64,54,'goods','Cutting oil',6.0,840000,5040000,5);
INSERT INTO "invoice_lines" VALUES(65,55,'goods','Carbide insert pack',8.0,1250000,10000000,6);
INSERT INTO "invoice_lines" VALUES(66,56,'goods','5-ply carton box (std)',4100.0,4200,17220000,1);
INSERT INTO "invoice_lines" VALUES(67,57,'goods','MS round bar',10.0,6500000,65000000,2);
INSERT INTO "invoice_lines" VALUES(68,58,'goods','Freight Hyderabad-Pune (per trip)',1.0,1800000,1800000,3);
INSERT INTO "invoice_lines" VALUES(69,58,'surcharge','Fuel Adjustment Surcharge',1.0,90000,90000,NULL);
INSERT INTO "invoice_lines" VALUES(70,59,'goods','Relay assembly',2000.0,31000,62000000,4);
INSERT INTO "invoice_lines" VALUES(71,60,'goods','Cutting oil',6.0,840000,5040000,5);
INSERT INTO "invoice_lines" VALUES(72,61,'goods','Carbide insert pack',8.0,1250000,10000000,6);
INSERT INTO "invoice_lines" VALUES(73,62,'goods','5-ply carton box (std)',4700.0,4200,19740000,1);
INSERT INTO "invoice_lines" VALUES(74,62,'surcharge','Facility Surcharge',1.0,300000,300000,NULL);
INSERT INTO "invoice_lines" VALUES(75,63,'goods','MS round bar',10.0,6500000,65000000,2);
INSERT INTO "invoice_lines" VALUES(76,64,'goods','Freight Hyderabad-Pune (per trip)',1.0,1800000,1800000,3);
INSERT INTO "invoice_lines" VALUES(77,65,'goods','Relay assembly',2000.0,31000,62000000,4);
INSERT INTO "invoice_lines" VALUES(78,66,'goods','Cutting oil',6.0,840000,5040000,5);
INSERT INTO "invoice_lines" VALUES(79,67,'goods','Carbide insert pack',8.0,1250000,10000000,6);
INSERT INTO "invoice_lines" VALUES(80,68,'goods','5-ply carton box (std)',4600.0,4200,19320000,1);
INSERT INTO "invoice_lines" VALUES(81,68,'service_fee','Service Handling Charge',1.0,310000,310000,NULL);
INSERT INTO "deliveries" VALUES(1,1,1,'2026-01-10','2026-01-10',0,NULL);
INSERT INTO "deliveries" VALUES(2,2,2,'2026-01-12','2026-01-12',0,NULL);
INSERT INTO "deliveries" VALUES(3,3,3,'2026-01-17','2026-01-17',0,NULL);
INSERT INTO "deliveries" VALUES(4,4,4,'2026-01-15','2026-01-15',0,NULL);
INSERT INTO "deliveries" VALUES(5,5,5,'2026-01-19','2026-01-19',0,NULL);
INSERT INTO "deliveries" VALUES(6,6,6,'2026-01-22','2026-01-22',0,NULL);
INSERT INTO "deliveries" VALUES(7,7,1,'2026-02-10','2026-02-10',0,NULL);
INSERT INTO "deliveries" VALUES(8,8,2,'2026-02-12','2026-02-12',0,NULL);
INSERT INTO "deliveries" VALUES(9,9,3,'2026-02-17','2026-02-17',0,NULL);
INSERT INTO "deliveries" VALUES(10,10,4,'2026-02-15','2026-02-15',0,NULL);
INSERT INTO "deliveries" VALUES(11,11,5,'2026-02-19','2026-02-19',0,NULL);
INSERT INTO "deliveries" VALUES(12,12,6,'2026-02-22','2026-02-22',0,NULL);
INSERT INTO "deliveries" VALUES(13,13,1,'2026-03-10','2026-03-11',1,NULL);
INSERT INTO "deliveries" VALUES(14,14,2,'2026-03-12','2026-03-12',0,NULL);
INSERT INTO "deliveries" VALUES(15,15,3,'2026-03-17','2026-03-18',1,NULL);
INSERT INTO "deliveries" VALUES(16,16,4,'2026-03-15','2026-03-15',0,NULL);
INSERT INTO "deliveries" VALUES(17,17,5,'2026-03-19','2026-03-20',1,NULL);
INSERT INTO "deliveries" VALUES(18,18,6,'2026-03-22','2026-03-28',6,'Raw-material shortage at supplier');
INSERT INTO "deliveries" VALUES(19,19,1,'2026-04-10','2026-04-10',0,NULL);
INSERT INTO "deliveries" VALUES(20,20,2,'2026-04-12','2026-04-13',1,NULL);
INSERT INTO "deliveries" VALUES(21,21,3,'2026-04-17','2026-04-17',0,NULL);
INSERT INTO "deliveries" VALUES(22,22,4,'2026-04-15','2026-04-15',0,NULL);
INSERT INTO "deliveries" VALUES(23,23,5,'2026-04-19','2026-04-19',0,NULL);
INSERT INTO "deliveries" VALUES(24,24,6,'2026-04-22','2026-04-22',0,NULL);
INSERT INTO "deliveries" VALUES(25,25,1,'2026-05-10','2026-05-10',0,NULL);
INSERT INTO "deliveries" VALUES(26,26,2,'2026-05-12','2026-05-12',0,NULL);
INSERT INTO "deliveries" VALUES(27,27,3,'2026-05-17','2026-05-17',0,NULL);
INSERT INTO "deliveries" VALUES(28,28,4,'2026-05-15','2026-05-16',1,NULL);
INSERT INTO "deliveries" VALUES(29,29,5,'2026-05-19','2026-05-20',1,NULL);
INSERT INTO "deliveries" VALUES(30,30,6,'2026-05-22','2026-05-22',0,NULL);
INSERT INTO "deliveries" VALUES(31,31,1,'2026-06-10','2026-06-11',1,NULL);
INSERT INTO "deliveries" VALUES(32,32,2,'2026-06-12','2026-06-12',0,NULL);
INSERT INTO "deliveries" VALUES(33,33,3,'2026-06-17','2026-06-17',0,NULL);
INSERT INTO "deliveries" VALUES(34,34,4,'2026-06-15','2026-06-15',0,NULL);
INSERT INTO "deliveries" VALUES(35,35,5,'2026-06-19','2026-06-19',0,NULL);
INSERT INTO "deliveries" VALUES(36,36,6,'2026-06-22','2026-06-22',0,NULL);
INSERT INTO "deliveries" VALUES(37,37,1,'2026-07-10','2026-07-10',0,NULL);
INSERT INTO "deliveries" VALUES(38,38,2,'2026-07-12','2026-07-12',0,NULL);
INSERT INTO "deliveries" VALUES(39,39,3,'2026-07-17','2026-07-17',0,NULL);
INSERT INTO "deliveries" VALUES(40,40,4,'2026-07-15','2026-07-15',0,NULL);
INSERT INTO "deliveries" VALUES(41,41,5,'2026-07-19','2026-07-19',0,NULL);
INSERT INTO "deliveries" VALUES(42,42,6,'2026-07-22','2026-07-22',0,NULL);
INSERT INTO "deliveries" VALUES(43,43,1,'2026-08-10','2026-08-11',1,NULL);
INSERT INTO "deliveries" VALUES(44,44,2,'2026-08-01','2026-08-01',0,NULL);
INSERT INTO "deliveries" VALUES(45,45,3,'2026-08-17','2026-08-17',0,NULL);
INSERT INTO "deliveries" VALUES(46,46,4,'2026-08-15','2026-08-15',0,NULL);
INSERT INTO "deliveries" VALUES(47,47,5,'2026-08-19','2026-08-19',0,NULL);
INSERT INTO "deliveries" VALUES(48,48,6,'2026-08-22','2026-08-22',0,NULL);
INSERT INTO "deliveries" VALUES(49,49,1,'2026-09-10','2026-09-10',0,NULL);
INSERT INTO "deliveries" VALUES(50,50,2,'2026-09-12','2026-09-22',10,'Supplier held shipment pending clearance of overdue August invoice');
INSERT INTO "deliveries" VALUES(51,51,3,'2026-09-17','2026-09-17',0,NULL);
INSERT INTO "deliveries" VALUES(52,52,4,'2026-09-15','2026-09-15',0,NULL);
INSERT INTO "deliveries" VALUES(53,53,5,'2026-09-19','2026-09-19',0,NULL);
INSERT INTO "deliveries" VALUES(54,54,6,'2026-09-22','2026-09-23',1,NULL);
INSERT INTO "deliveries" VALUES(55,55,1,'2026-10-10','2026-10-10',0,NULL);
INSERT INTO "deliveries" VALUES(56,56,2,'2026-10-12','2026-10-12',0,NULL);
INSERT INTO "deliveries" VALUES(57,57,3,'2026-10-17','2026-10-17',0,NULL);
INSERT INTO "deliveries" VALUES(58,58,4,'2026-10-15','2026-10-15',0,NULL);
INSERT INTO "deliveries" VALUES(59,59,5,'2026-10-19','2026-10-19',0,NULL);
INSERT INTO "deliveries" VALUES(60,60,6,'2026-10-22','2026-11-03',12,'Supplier capacity issue; carbide inserts delayed');
INSERT INTO "deliveries" VALUES(61,61,1,'2026-11-10','2026-11-10',0,NULL);
INSERT INTO "deliveries" VALUES(62,62,2,'2026-11-12','2026-11-12',0,NULL);
INSERT INTO "deliveries" VALUES(63,63,3,'2026-11-17','2026-11-17',0,NULL);
INSERT INTO "deliveries" VALUES(64,64,4,'2026-11-15','2026-11-15',0,NULL);
INSERT INTO "deliveries" VALUES(65,65,5,'2026-11-19','2026-11-19',0,NULL);
INSERT INTO "deliveries" VALUES(66,66,6,'2026-11-22','2026-11-22',0,NULL);
INSERT INTO "deliveries" VALUES(67,67,1,'2026-12-12','2026-12-12',0,NULL);
INSERT INTO "supplier_payments" VALUES(1,1,'2026-02-12',20119000,'RTGS',NULL);
INSERT INTO "supplier_payments" VALUES(2,2,'2026-02-10',73160000,'NEFT',NULL);
INSERT INTO "supplier_payments" VALUES(3,3,'2026-02-04',2124000,'NEFT',NULL);
INSERT INTO "supplier_payments" VALUES(4,4,'2026-03-02',73160000,'NEFT',NULL);
INSERT INTO "supplier_payments" VALUES(5,5,'2026-02-17',5947200,'NEFT',NULL);
INSERT INTO "supplier_payments" VALUES(6,6,'2026-02-19',11800000,'NEFT',NULL);
INSERT INTO "supplier_payments" VALUES(7,7,'2026-03-15',24780000,'NEFT','Paid under protest - handling fee disputed');
INSERT INTO "supplier_payments" VALUES(8,8,'2026-03-15',73160000,'NEFT',NULL);
INSERT INTO "supplier_payments" VALUES(9,9,'2026-03-02',2124000,'NEFT',NULL);
INSERT INTO "supplier_payments" VALUES(10,10,'2026-04-01',73160000,'RTGS',NULL);
INSERT INTO "supplier_payments" VALUES(11,11,'2026-03-21',5947200,'NEFT',NULL);
INSERT INTO "supplier_payments" VALUES(12,12,'2026-03-22',11800000,'RTGS',NULL);
INSERT INTO "supplier_payments" VALUES(13,13,'2026-04-10',24614800,'NEFT',NULL);
INSERT INTO "supplier_payments" VALUES(14,14,'2026-04-13',73160000,'NEFT',NULL);
INSERT INTO "supplier_payments" VALUES(15,15,'2026-04-03',2124000,'NEFT',NULL);
INSERT INTO "supplier_payments" VALUES(16,16,'2026-05-02',73160000,'NEFT',NULL);
INSERT INTO "supplier_payments" VALUES(17,17,'2026-04-19',5947200,'NEFT',NULL);
INSERT INTO "supplier_payments" VALUES(18,18,'2026-04-25',11800000,'NEFT',NULL);
INSERT INTO "supplier_payments" VALUES(19,19,'2026-05-08',21806400,'NEFT',NULL);
INSERT INTO "supplier_payments" VALUES(20,20,'2026-05-14',74930000,'RTGS',NULL);
INSERT INTO "supplier_payments" VALUES(21,21,'2026-05-02',2230200,'NEFT',NULL);
INSERT INTO "supplier_payments" VALUES(22,22,'2026-05-29',73160000,'NEFT',NULL);
INSERT INTO "supplier_payments" VALUES(23,23,'2026-05-22',5947200,'NEFT',NULL);
INSERT INTO "supplier_payments" VALUES(24,24,'2026-05-25',11800000,'NEFT',NULL);
INSERT INTO "supplier_payments" VALUES(25,25,'2026-06-08',21641200,'RTGS',NULL);
INSERT INTO "supplier_payments" VALUES(26,26,'2026-06-14',74930000,'NEFT',NULL);
INSERT INTO "supplier_payments" VALUES(27,27,'2026-06-04',2124000,'RTGS',NULL);
INSERT INTO "supplier_payments" VALUES(28,28,'2026-06-28',73160000,'NEFT',NULL);
INSERT INTO "supplier_payments" VALUES(29,29,'2026-06-19',5947200,'RTGS',NULL);
INSERT INTO "supplier_payments" VALUES(30,30,'2026-06-20',11800000,'NEFT',NULL);
INSERT INTO "supplier_payments" VALUES(31,31,'2026-07-10',22302000,'NEFT',NULL);
INSERT INTO "supplier_payments" VALUES(32,32,'2026-07-15',74930000,'RTGS',NULL);
INSERT INTO "supplier_payments" VALUES(33,33,'2026-07-01',2124000,'NEFT',NULL);
INSERT INTO "supplier_payments" VALUES(34,34,'2026-07-03',2124000,'NEFT','Duplicate - paid twice in error');
INSERT INTO "supplier_payments" VALUES(35,35,'2026-07-30',73160000,'NEFT',NULL);
INSERT INTO "supplier_payments" VALUES(36,36,'2026-07-21',5947200,'RTGS',NULL);
INSERT INTO "supplier_payments" VALUES(37,37,'2026-07-21',11800000,'NEFT',NULL);
INSERT INTO "supplier_payments" VALUES(38,38,'2026-08-07',20154400,'NEFT',NULL);
INSERT INTO "supplier_payments" VALUES(39,39,'2026-08-14',75756000,'RTGS',NULL);
INSERT INTO "supplier_payments" VALUES(40,40,'2026-08-02',0,'RTGS',NULL);
INSERT INTO "supplier_payments" VALUES(41,41,'2026-08-30',73160000,'NEFT',NULL);
INSERT INTO "supplier_payments" VALUES(42,42,'2026-08-20',5947200,'NEFT',NULL);
INSERT INTO "supplier_payments" VALUES(43,43,'2026-08-19',11800000,'NEFT',NULL);
INSERT INTO "supplier_payments" VALUES(44,44,'2026-09-13',21806400,'RTGS',NULL);
INSERT INTO "supplier_payments" VALUES(45,45,'2026-09-18',75756000,'NEFT',NULL);
INSERT INTO "supplier_payments" VALUES(46,46,'2026-09-04',2230200,'NEFT',NULL);
INSERT INTO "supplier_payments" VALUES(47,47,'2026-10-01',73160000,'NEFT',NULL);
INSERT INTO "supplier_payments" VALUES(48,48,'2026-09-16',5947200,'NEFT',NULL);
INSERT INTO "supplier_payments" VALUES(49,49,'2026-09-24',11800000,'NEFT',NULL);
INSERT INTO "supplier_payments" VALUES(50,50,'2026-10-10',21169200,'NEFT',NULL);
INSERT INTO "supplier_payments" VALUES(51,51,'2026-10-24',75756000,'NEFT',NULL);
INSERT INTO "supplier_payments" VALUES(52,52,'2026-10-03',2124000,'NEFT',NULL);
INSERT INTO "supplier_payments" VALUES(53,53,'2026-10-30',73160000,'RTGS',NULL);
INSERT INTO "supplier_payments" VALUES(54,54,'2026-10-18',5947200,'NEFT',NULL);
INSERT INTO "supplier_payments" VALUES(55,55,'2026-10-21',11800000,'NEFT',NULL);
INSERT INTO "supplier_payments" VALUES(56,56,'2026-11-11',20319600,'NEFT',NULL);
INSERT INTO "supplier_payments" VALUES(57,57,'2026-11-12',76700000,'NEFT',NULL);
INSERT INTO "supplier_payments" VALUES(58,58,'2026-11-03',2230200,'NEFT',NULL);
INSERT INTO "supplier_payments" VALUES(59,59,'2026-11-28',73160000,'NEFT',NULL);
INSERT INTO "supplier_payments" VALUES(60,60,'2026-11-21',5947200,'NEFT',NULL);
INSERT INTO "supplier_payments" VALUES(61,61,'2026-12-04',11800000,'NEFT',NULL);
INSERT INTO "supplier_payments" VALUES(62,62,'2026-12-12',23647200,'RTGS',NULL);
INSERT INTO "supplier_payments" VALUES(63,63,'2026-12-14',76700000,'NEFT',NULL);
INSERT INTO "supplier_payments" VALUES(64,64,'2026-11-30',2124000,'NEFT',NULL);
INSERT INTO "customers" VALUES(1,'Sharma Traders','dealer',30);
INSERT INTO "customers" VALUES(2,'Anand Auto Works','OEM vendor',30);
INSERT INTO "customers" VALUES(3,'Rao Engineering','OEM vendor',30);
INSERT INTO "customers" VALUES(4,'Bright Pumps','pump maker',30);
INSERT INTO "customers" VALUES(5,'Deccan Agro Implements','agri equipment',30);
INSERT INTO "customers" VALUES(6,'Lakshmi Machinery','machine shop',30);
INSERT INTO "customer_invoices" VALUES(1,'DPC/26/0001',1,'2026-01-16','2026-02-15',27000000,'paid');
INSERT INTO "customer_invoices" VALUES(2,'DPC/26/0002',2,'2026-01-05','2026-02-04',29000000,'paid');
INSERT INTO "customer_invoices" VALUES(3,'DPC/26/0003',3,'2026-01-09','2026-02-08',17000000,'paid');
INSERT INTO "customer_invoices" VALUES(4,'DPC/26/0004',4,'2026-01-12','2026-02-11',34000000,'paid');
INSERT INTO "customer_invoices" VALUES(5,'DPC/26/0005',5,'2026-01-20','2026-02-19',13000000,'paid');
INSERT INTO "customer_invoices" VALUES(6,'DPC/26/0006',6,'2026-01-25','2026-02-24',13000000,'paid');
INSERT INTO "customer_invoices" VALUES(7,'DPC/26/0007',1,'2026-02-16','2026-03-18',24000000,'paid');
INSERT INTO "customer_invoices" VALUES(8,'DPC/26/0008',2,'2026-02-05','2026-03-07',29500000,'paid');
INSERT INTO "customer_invoices" VALUES(9,'DPC/26/0009',3,'2026-02-09','2026-03-11',21000000,'paid');
INSERT INTO "customer_invoices" VALUES(10,'DPC/26/0010',4,'2026-02-12','2026-03-14',25500000,'paid');
INSERT INTO "customer_invoices" VALUES(11,'DPC/26/0011',5,'2026-02-20','2026-03-22',15500000,'paid');
INSERT INTO "customer_invoices" VALUES(12,'DPC/26/0012',6,'2026-02-25','2026-03-27',11500000,'paid');
INSERT INTO "customer_invoices" VALUES(13,'DPC/26/0013',1,'2026-03-16','2026-04-15',33500000,'paid');
INSERT INTO "customer_invoices" VALUES(14,'DPC/26/0014',2,'2026-03-05','2026-04-04',21500000,'paid');
INSERT INTO "customer_invoices" VALUES(15,'DPC/26/0015',3,'2026-03-09','2026-04-08',19000000,'paid');
INSERT INTO "customer_invoices" VALUES(16,'DPC/26/0016',4,'2026-03-12','2026-04-11',19500000,'paid');
INSERT INTO "customer_invoices" VALUES(17,'DPC/26/0017',5,'2026-03-20','2026-04-19',19000000,'paid');
INSERT INTO "customer_invoices" VALUES(18,'DPC/26/0018',6,'2026-03-25','2026-04-24',10500000,'paid');
INSERT INTO "customer_invoices" VALUES(19,'DPC/26/0019',1,'2026-04-16','2026-05-16',30500000,'paid');
INSERT INTO "customer_invoices" VALUES(20,'DPC/26/0020',2,'2026-04-05','2026-05-05',28500000,'paid');
INSERT INTO "customer_invoices" VALUES(21,'DPC/26/0021',3,'2026-04-09','2026-05-09',15500000,'paid');
INSERT INTO "customer_invoices" VALUES(22,'DPC/26/0022',4,'2026-04-12','2026-05-12',24000000,'paid');
INSERT INTO "customer_invoices" VALUES(23,'DPC/26/0023',5,'2026-04-20','2026-05-20',16000000,'paid');
INSERT INTO "customer_invoices" VALUES(24,'DPC/26/0024',6,'2026-04-25','2026-05-25',16500000,'paid');
INSERT INTO "customer_invoices" VALUES(25,'DPC/26/0025',1,'2026-05-16','2026-06-15',28500000,'paid');
INSERT INTO "customer_invoices" VALUES(26,'DPC/26/0026',2,'2026-05-05','2026-06-04',18500000,'paid');
INSERT INTO "customer_invoices" VALUES(27,'DPC/26/0027',3,'2026-05-09','2026-06-08',19000000,'paid');
INSERT INTO "customer_invoices" VALUES(28,'DPC/26/0028',4,'2026-05-12','2026-06-11',21000000,'paid');
INSERT INTO "customer_invoices" VALUES(29,'DPC/26/0029',5,'2026-05-20','2026-06-19',19000000,'paid');
INSERT INTO "customer_invoices" VALUES(30,'DPC/26/0030',6,'2026-05-25','2026-06-24',11000000,'paid');
INSERT INTO "customer_invoices" VALUES(31,'DPC/26/0031',1,'2026-06-16','2026-07-16',25000000,'paid');
INSERT INTO "customer_invoices" VALUES(32,'DPC/26/0032',2,'2026-06-05','2026-07-05',22500000,'paid');
INSERT INTO "customer_invoices" VALUES(33,'DPC/26/0033',3,'2026-06-09','2026-07-09',15000000,'paid');
INSERT INTO "customer_invoices" VALUES(34,'DPC/26/0034',4,'2026-06-12','2026-07-12',30500000,'paid');
INSERT INTO "customer_invoices" VALUES(35,'DPC/26/0035',5,'2026-06-20','2026-07-20',11500000,'paid');
INSERT INTO "customer_invoices" VALUES(36,'DPC/26/0036',6,'2026-06-25','2026-07-25',10000000,'paid');
INSERT INTO "customer_invoices" VALUES(37,'DPC/26/0037',1,'2026-07-16','2026-08-15',48000000,'paid');
INSERT INTO "customer_invoices" VALUES(38,'DPC/26/0038',2,'2026-07-05','2026-08-04',27500000,'paid');
INSERT INTO "customer_invoices" VALUES(39,'DPC/26/0039',3,'2026-07-09','2026-08-08',16500000,'paid');
INSERT INTO "customer_invoices" VALUES(40,'DPC/26/0040',4,'2026-07-12','2026-08-11',33500000,'paid');
INSERT INTO "customer_invoices" VALUES(41,'DPC/26/0041',5,'2026-07-20','2026-08-19',12000000,'paid');
INSERT INTO "customer_invoices" VALUES(42,'DPC/26/0042',6,'2026-07-25','2026-08-24',13000000,'paid');
INSERT INTO "customer_invoices" VALUES(43,'DPC/26/0043',1,'2026-08-16','2026-09-15',38500000,'paid');
INSERT INTO "customer_invoices" VALUES(44,'DPC/26/0044',2,'2026-08-05','2026-09-04',23500000,'paid');
INSERT INTO "customer_invoices" VALUES(45,'DPC/26/0045',3,'2026-08-09','2026-09-08',23500000,'paid');
INSERT INTO "customer_invoices" VALUES(46,'DPC/26/0046',4,'2026-08-12','2026-09-11',19500000,'paid');
INSERT INTO "customer_invoices" VALUES(47,'DPC/26/0047',5,'2026-08-20','2026-09-19',18000000,'paid');
INSERT INTO "customer_invoices" VALUES(48,'DPC/26/0048',6,'2026-08-25','2026-09-24',18000000,'paid');
INSERT INTO "customer_invoices" VALUES(49,'DPC/26/0049',1,'2026-09-16','2026-10-16',25000000,'paid');
INSERT INTO "customer_invoices" VALUES(50,'DPC/26/0050',2,'2026-09-05','2026-10-05',23000000,'paid');
INSERT INTO "customer_invoices" VALUES(51,'DPC/26/0051',3,'2026-09-09','2026-10-09',14500000,'paid');
INSERT INTO "customer_invoices" VALUES(52,'DPC/26/0052',4,'2026-09-12','2026-10-12',20000000,'paid');
INSERT INTO "customer_invoices" VALUES(53,'DPC/26/0053',5,'2026-09-20','2026-10-20',12500000,'paid');
INSERT INTO "customer_invoices" VALUES(54,'DPC/26/0054',6,'2026-09-25','2026-10-25',11500000,'paid');
INSERT INTO "customer_invoices" VALUES(55,'DPC/26/0055',1,'2026-10-16','2026-11-15',36000000,'overdue');
INSERT INTO "customer_invoices" VALUES(56,'DPC/26/0056',2,'2026-10-05','2026-11-04',24500000,'paid');
INSERT INTO "customer_invoices" VALUES(57,'DPC/26/0057',3,'2026-10-09','2026-11-08',21500000,'paid');
INSERT INTO "customer_invoices" VALUES(58,'DPC/26/0058',4,'2026-10-12','2026-11-11',31000000,'paid');
INSERT INTO "customer_invoices" VALUES(59,'DPC/26/0059',5,'2026-10-20','2026-11-19',18000000,'paid');
INSERT INTO "customer_invoices" VALUES(60,'DPC/26/0060',6,'2026-10-25','2026-11-24',14000000,'paid');
INSERT INTO "customer_invoices" VALUES(61,'DPC/26/0061',4,'2026-11-12','2026-12-12',26500000,'overdue');
INSERT INTO "customer_payments" VALUES(1,1,'2026-03-03',27000000,NULL);
INSERT INTO "customer_payments" VALUES(2,2,'2026-02-05',29000000,NULL);
INSERT INTO "customer_payments" VALUES(3,3,'2026-02-10',17000000,NULL);
INSERT INTO "customer_payments" VALUES(4,4,'2026-02-27',34000000,NULL);
INSERT INTO "customer_payments" VALUES(5,5,'2026-03-03',13000000,NULL);
INSERT INTO "customer_payments" VALUES(6,6,'2026-02-26',13000000,NULL);
INSERT INTO "customer_payments" VALUES(7,7,'2026-04-13',24000000,NULL);
INSERT INTO "customer_payments" VALUES(8,8,'2026-03-12',29500000,NULL);
INSERT INTO "customer_payments" VALUES(9,9,'2026-03-16',21000000,NULL);
INSERT INTO "customer_payments" VALUES(10,10,'2026-04-03',25500000,NULL);
INSERT INTO "customer_payments" VALUES(11,11,'2026-03-30',15500000,NULL);
INSERT INTO "customer_payments" VALUES(12,12,'2026-03-25',11500000,NULL);
INSERT INTO "customer_payments" VALUES(13,13,'2026-05-05',33500000,NULL);
INSERT INTO "customer_payments" VALUES(14,14,'2026-04-08',21500000,NULL);
INSERT INTO "customer_payments" VALUES(15,15,'2026-04-16',19000000,NULL);
INSERT INTO "customer_payments" VALUES(16,16,'2026-04-26',19500000,NULL);
INSERT INTO "customer_payments" VALUES(17,17,'2026-04-25',19000000,NULL);
INSERT INTO "customer_payments" VALUES(18,18,'2026-04-25',10500000,NULL);
INSERT INTO "customer_payments" VALUES(19,19,'2026-06-12',30500000,NULL);
INSERT INTO "customer_payments" VALUES(20,20,'2026-05-06',28500000,NULL);
INSERT INTO "customer_payments" VALUES(21,21,'2026-05-12',15500000,NULL);
INSERT INTO "customer_payments" VALUES(22,22,'2026-05-18',24000000,NULL);
INSERT INTO "customer_payments" VALUES(23,23,'2026-05-27',16000000,NULL);
INSERT INTO "customer_payments" VALUES(24,24,'2026-05-24',16500000,NULL);
INSERT INTO "customer_payments" VALUES(25,25,'2026-07-07',28500000,NULL);
INSERT INTO "customer_payments" VALUES(26,26,'2026-06-05',18500000,NULL);
INSERT INTO "customer_payments" VALUES(27,27,'2026-06-16',19000000,NULL);
INSERT INTO "customer_payments" VALUES(28,28,'2026-06-25',21000000,NULL);
INSERT INTO "customer_payments" VALUES(29,29,'2026-06-24',19000000,NULL);
INSERT INTO "customer_payments" VALUES(30,30,'2026-06-23',11000000,NULL);
INSERT INTO "customer_payments" VALUES(31,31,'2026-08-06',25000000,NULL);
INSERT INTO "customer_payments" VALUES(32,32,'2026-07-09',22500000,NULL);
INSERT INTO "customer_payments" VALUES(33,33,'2026-07-17',15000000,NULL);
INSERT INTO "customer_payments" VALUES(34,34,'2026-07-26',30500000,NULL);
INSERT INTO "customer_payments" VALUES(35,35,'2026-07-31',11500000,NULL);
INSERT INTO "customer_payments" VALUES(36,36,'2026-07-26',10000000,NULL);
INSERT INTO "customer_payments" VALUES(37,37,'2026-09-16',20000000,'Part payment after owner''s call on 10 Sep');
INSERT INTO "customer_payments" VALUES(38,37,'2026-09-20',28000000,'Balance payment');
INSERT INTO "customer_payments" VALUES(39,38,'2026-08-08',27500000,NULL);
INSERT INTO "customer_payments" VALUES(40,39,'2026-08-13',16500000,NULL);
INSERT INTO "customer_payments" VALUES(41,40,'2026-08-27',33500000,NULL);
INSERT INTO "customer_payments" VALUES(42,41,'2026-08-28',12000000,NULL);
INSERT INTO "customer_payments" VALUES(43,42,'2026-08-22',13000000,NULL);
INSERT INTO "customer_payments" VALUES(44,43,'2026-10-11',38500000,NULL);
INSERT INTO "customer_payments" VALUES(45,44,'2026-09-05',23500000,NULL);
INSERT INTO "customer_payments" VALUES(46,45,'2026-09-12',23500000,NULL);
INSERT INTO "customer_payments" VALUES(47,46,'2026-09-25',19500000,NULL);
INSERT INTO "customer_payments" VALUES(48,47,'2026-10-01',18000000,NULL);
INSERT INTO "customer_payments" VALUES(49,48,'2026-09-26',18000000,NULL);
INSERT INTO "customer_payments" VALUES(50,49,'2026-10-31',25000000,NULL);
INSERT INTO "customer_payments" VALUES(51,50,'2026-10-06',23000000,NULL);
INSERT INTO "customer_payments" VALUES(52,51,'2026-10-11',14500000,NULL);
INSERT INTO "customer_payments" VALUES(53,52,'2026-10-27',20000000,NULL);
INSERT INTO "customer_payments" VALUES(54,53,'2026-10-31',12500000,NULL);
INSERT INTO "customer_payments" VALUES(55,54,'2026-10-27',11500000,NULL);
INSERT INTO "customer_payments" VALUES(56,56,'2026-11-05',24500000,NULL);
INSERT INTO "customer_payments" VALUES(57,57,'2026-11-10',21500000,NULL);
INSERT INTO "customer_payments" VALUES(58,58,'2026-11-26',31000000,NULL);
INSERT INTO "customer_payments" VALUES(59,59,'2026-11-29',18000000,NULL);
INSERT INTO "customer_payments" VALUES(60,60,'2026-11-23',14000000,NULL);
INSERT INTO "customer_orders" VALUES(1,1,'2026-02-20','2026-02-20',0,0,'Delivered on time');
INSERT INTO "customer_orders" VALUES(2,1,'2026-05-18','2026-05-18',0,0,'Delivered on time');
INSERT INTO "customer_orders" VALUES(3,2,'2026-02-20','2026-02-20',0,0,'Delivered on time');
INSERT INTO "customer_orders" VALUES(4,2,'2026-05-18','2026-05-18',0,0,'Delivered on time');
INSERT INTO "customer_orders" VALUES(5,3,'2026-02-20','2026-02-20',0,0,'Delivered on time');
INSERT INTO "customer_orders" VALUES(6,3,'2026-05-18','2026-05-18',0,0,'Delivered on time');
INSERT INTO "customer_orders" VALUES(7,4,'2026-02-20','2026-02-20',0,0,'Delivered on time');
INSERT INTO "customer_orders" VALUES(8,4,'2026-05-18','2026-05-18',0,0,'Delivered on time');
INSERT INTO "customer_orders" VALUES(9,5,'2026-02-20','2026-02-20',0,0,'Delivered on time');
INSERT INTO "customer_orders" VALUES(10,5,'2026-05-18','2026-05-18',0,0,'Delivered on time');
INSERT INTO "customer_orders" VALUES(11,6,'2026-02-20','2026-02-20',0,0,'Delivered on time');
INSERT INTO "customer_orders" VALUES(12,6,'2026-05-18','2026-05-18',0,0,'Delivered on time');
INSERT INTO "customer_orders" VALUES(13,2,'2026-09-26','2026-10-03',7,1500000,'Late due to delayed steel delivery; late-delivery penalty per PO terms');
INSERT INTO "customer_orders" VALUES(14,3,'2026-11-05','2026-11-10',5,800000,'Late due to delayed carbide inserts');
INSERT INTO "disputes" VALUES(1,1,1,'2026-01-22','unapproved_fee',295000,'resolved_credit','2026-02-10',295000,'Supplier agreed fee was charged in error; credit note CN-114 issued and applied on February invoice');
INSERT INTO "disputes" VALUES(2,7,1,'2026-03-02','unapproved_fee',295000,'resolved_rejected','2026-03-18',0,'Supplier rejected, citing revised terms v2 emailed 5 Jan; owner never signed these terms. Paid under protest');
INSERT INTO "disputes" VALUES(3,34,3,'2026-07-14','duplicate_invoice',2124000,'resolved_credit','2026-07-30',1800000,'Supplier confirmed duplicate; Rs 18,000 adjusted against July invoice (GST portion refunded separately)');
INSERT INTO "disputes" VALUES(4,39,2,'2026-08-20','rate_above_contract',2596000,'resolved_partial','2026-09-30',1500000,'Supplier cited price revision letter dated 28 Mar; owner says never accepted. Rs 15,000 goodwill credit; higher rate continued');
INSERT INTO "discrepancy_flags" VALUES(1,1,2,'unapproved_fee',0,250000,250000,1,'Handling & Service Fee not in contract GPS-MSA-2025');
INSERT INTO "discrepancy_flags" VALUES(2,7,10,'unapproved_fee',0,250000,250000,1,'Same Handling & Service Fee billed again after Jan credit note');
INSERT INTO "discrepancy_flags" VALUES(3,13,17,'renamed_recurring_fee',0,280000,280000,0,'Facility Surcharge is a renamed form of the earlier Handling & Service Fee; no contract basis; not noticed when processed');
INSERT INTO "discrepancy_flags" VALUES(4,20,24,'rate_above_contract',62000000,63500000,1500000,0,'Billed Rs 63,500/tonne vs contract Rs 62,000/tonne; no signed amendment');
INSERT INTO "discrepancy_flags" VALUES(5,21,26,'freight_surcharge',0,90000,90000,0,'Fuel Adjustment Surcharge not in rate contract CL-RATE-2026');
INSERT INTO "discrepancy_flags" VALUES(6,25,31,'renamed_recurring_fee',0,280000,280000,0,'Facility Surcharge is a renamed form of the earlier Handling & Service Fee; no contract basis; not noticed when processed');
INSERT INTO "discrepancy_flags" VALUES(7,26,32,'rate_above_contract',62000000,63500000,1500000,0,'Billed Rs 63,500/tonne vs contract Rs 62,000/tonne; no signed amendment');
INSERT INTO "discrepancy_flags" VALUES(8,32,38,'rate_above_contract',62000000,63500000,1500000,0,'Billed Rs 63,500/tonne vs contract Rs 62,000/tonne; no signed amendment');
INSERT INTO "discrepancy_flags" VALUES(9,34,40,'duplicate_invoice',0,1800000,1800000,0,'Same trip billed twice (CL/2026/0006 and CL/2026/0006-A)');
INSERT INTO "discrepancy_flags" VALUES(10,38,45,'renamed_recurring_fee',0,280000,280000,0,'Facility Surcharge is a renamed form of the earlier Handling & Service Fee; no contract basis; not noticed when processed');
INSERT INTO "discrepancy_flags" VALUES(11,39,46,'rate_above_contract',62000000,64200000,2200000,0,'Billed Rs 64,200/tonne vs contract Rs 62,000/tonne; no signed amendment');
INSERT INTO "discrepancy_flags" VALUES(12,45,53,'rate_above_contract',62000000,64200000,2200000,0,'Billed Rs 64,200/tonne vs contract Rs 62,000/tonne; no signed amendment');
INSERT INTO "discrepancy_flags" VALUES(13,46,55,'freight_surcharge',0,90000,90000,0,'Fuel Adjustment Surcharge not in rate contract CL-RATE-2026');
INSERT INTO "discrepancy_flags" VALUES(14,50,60,'renamed_recurring_fee',0,300000,300000,0,'Facility Surcharge is a renamed form of the earlier Handling & Service Fee; no contract basis; not noticed when processed');
INSERT INTO "discrepancy_flags" VALUES(15,51,61,'rate_above_contract',62000000,64200000,2200000,0,'Billed Rs 64,200/tonne vs contract Rs 62,000/tonne; no signed amendment');
INSERT INTO "discrepancy_flags" VALUES(16,57,67,'rate_above_contract',62000000,65000000,3000000,0,'Billed Rs 65,000/tonne vs contract Rs 62,000/tonne; no signed amendment');
INSERT INTO "discrepancy_flags" VALUES(17,58,69,'freight_surcharge',0,90000,90000,0,'Fuel Adjustment Surcharge not in rate contract CL-RATE-2026');
INSERT INTO "discrepancy_flags" VALUES(18,62,74,'renamed_recurring_fee',0,300000,300000,0,'Facility Surcharge is a renamed form of the earlier Handling & Service Fee; no contract basis; not noticed when processed');
INSERT INTO "discrepancy_flags" VALUES(19,63,75,'rate_above_contract',62000000,65000000,3000000,0,'Billed Rs 65,000/tonne vs contract Rs 62,000/tonne; no signed amendment');
INSERT INTO "cash_events" VALUES(1,'2026-08-15','customer_payment_missed','customer_invoice',37,48000000,'Sharma Traders invoice of Rs 4,80,000 not paid by due date 15 Aug');
INSERT INTO "cash_events" VALUES(2,'2026-08-31','cash_shortfall','supplier_invoice',45,75756000,'Cash insufficient to pay Vizag Steel August invoice due 31 Aug while Sharma Traders Rs 4,80,000 outstanding');
INSERT INTO "cash_events" VALUES(3,'2026-09-06','supply_hold','supplier',2,0,'Vizag Steel put next shipment on hold pending clearance of overdue August invoice');
INSERT INTO "cash_events" VALUES(4,'2026-09-18','supplier_payment_late','supplier_invoice',45,75756000,'Vizag Steel August invoice paid 18 days late; Rs 4,200 late-payment interest charged');
INSERT INTO "cash_events" VALUES(5,'2026-09-22','supplier_delivery_delay','delivery',50,0,'Steel delivery arrived 10 days late (promised 12 Sep)');
INSERT INTO "cash_events" VALUES(6,'2026-10-03','customer_delivery_late','customer_order',13,1500000,'Anand Auto Works order delivered 7 days late; Rs 15,000 penalty');
INSERT INTO "cash_events" VALUES(7,'2026-11-15','customer_payment_missed','customer_invoice',55,36000000,'Sharma Traders invoice of Rs 3,60,000 not paid by due date 15 Nov');
INSERT INTO "cash_events" VALUES(8,'2026-11-17','cash_shortfall_forecast','supplier_invoice',63,76700000,'Forecast shortfall for Vizag Steel November invoice due 12 Dec');
INSERT INTO "cash_events" VALUES(9,'2026-11-18','supplier_extension_agreed','supplier',2,0,'Vizag Steel agreed to extend due date to 15 Dec');
INSERT INTO "cash_events" VALUES(10,'2026-12-14','supplier_payment_made','supplier_invoice',63,76700000,'Vizag Steel November invoice paid within extension; no hold');
INSERT INTO "cash_events" VALUES(11,'2026-11-03','supplier_delivery_delay','delivery',60,0,'Carbide inserts arrived 12 days late (promised 22 Oct)');
INSERT INTO "cash_events" VALUES(12,'2026-11-10','customer_delivery_late','customer_order',14,800000,'Rao Engineering order delivered 5 days late; Rs 8,000 penalty');
INSERT INTO "cash_events" VALUES(13,'2026-03-03','customer_payment_late','customer_invoice',1,27000000,'Sharma Traders paid 16 days after due date');
INSERT INTO "cash_events" VALUES(14,'2026-02-27','customer_payment_late','customer_invoice',4,34000000,'Bright Pumps paid 16 days after due date');
INSERT INTO "cash_events" VALUES(15,'2026-04-13','customer_payment_late','customer_invoice',7,24000000,'Sharma Traders paid 26 days after due date');
INSERT INTO "cash_events" VALUES(16,'2026-04-03','customer_payment_late','customer_invoice',10,25500000,'Bright Pumps paid 20 days after due date');
INSERT INTO "cash_events" VALUES(17,'2026-05-05','customer_payment_late','customer_invoice',13,33500000,'Sharma Traders paid 20 days after due date');
INSERT INTO "cash_events" VALUES(18,'2026-04-26','customer_payment_late','customer_invoice',16,19500000,'Bright Pumps paid 15 days after due date');
INSERT INTO "cash_events" VALUES(19,'2026-06-12','customer_payment_late','customer_invoice',19,30500000,'Sharma Traders paid 27 days after due date');
INSERT INTO "cash_events" VALUES(20,'2026-07-07','customer_payment_late','customer_invoice',25,28500000,'Sharma Traders paid 22 days after due date');
INSERT INTO "cash_events" VALUES(21,'2026-08-06','customer_payment_late','customer_invoice',31,25000000,'Sharma Traders paid 21 days after due date');
INSERT INTO "cash_events" VALUES(22,'2026-08-27','customer_payment_late','customer_invoice',40,33500000,'Bright Pumps paid 16 days after due date');
INSERT INTO "cash_events" VALUES(23,'2026-10-11','customer_payment_late','customer_invoice',43,38500000,'Sharma Traders paid 26 days after due date');
INSERT INTO "cash_events" VALUES(24,'2026-10-31','customer_payment_late','customer_invoice',49,25000000,'Sharma Traders paid 15 days after due date');
INSERT INTO "cash_events" VALUES(25,'2026-10-27','customer_payment_late','customer_invoice',52,20000000,'Bright Pumps paid 15 days after due date');
INSERT INTO "cash_events" VALUES(26,'2026-11-26','customer_payment_late','customer_invoice',58,31000000,'Bright Pumps paid 15 days after due date');
INSERT INTO "ripple_chains" VALUES(1,'Sharma Traders delay cascades into Anand Auto penalty','2026-08-15',1920000,'Owner phoned Sharma Traders on 10 Sep and obtained Rs 2,00,000 part payment on 16 Sep; used it to pay Vizag Steel on 18 Sep and get the supply hold lifted','Hold lifted 18 Sep but steel arrived 22 Sep, 10 days late; Anand Auto penalty of Rs 15,000 and Rs 4,200 late-payment interest still incurred','A Sharma Traders invoice of Rs 4L+ paid 15+ days late left no cash to pay Vizag Steel on time; Vizag holds shipments after about 6 days overdue. Act on Sharma at the due date, not after the hold.');
INSERT INTO "ripple_chains" VALUES(2,'Sharma Traders delay again - handled early using September lesson','2026-11-15',0,'Forecast shortfall on 17 Nov; asked Vizag Steel on 18 Nov for a 5-day extension (citing prior good payment record); funded payment from Bright Pumps part receipts','Extension granted; Vizag Steel Nov invoice paid 14 Dec; no supply hold, no delivery delay, no customer penalty','Early supplier negotiation when a Sharma Traders invoice goes overdue prevented a repeat of the August-September cascade. Sharma Traders Rs 3.6L invoice still unpaid at 16 Dec.');
INSERT INTO "ripple_chains" VALUES(3,'Hyderabad Tooling delay causes Rao Engineering penalty','2026-10-22',800000,'Owner informed Rao Engineering on 1 Nov of likely delay and prioritised their batch','Order still 5 days late; Rs 8,000 penalty applied (reduced from the PO rate after early notice)','Hyderabad Tooling Co. has now delayed twice (6 days in March, 12 days in October). Keep two weeks of insert buffer stock for Rao Engineering orders.');
INSERT INTO "ripple_links" VALUES(1,1,1,1,2,16,'delayed receivable left insufficient cash for supplier payment');
INSERT INTO "ripple_links" VALUES(2,1,2,2,3,6,'unpaid supplier invoice triggered supply hold');
INSERT INTO "ripple_links" VALUES(3,1,3,3,5,16,'supply hold delayed the steel delivery');
INSERT INTO "ripple_links" VALUES(4,1,4,5,6,11,'material delay delayed customer order and triggered penalty');
INSERT INTO "ripple_links" VALUES(5,1,5,2,4,18,'supplier eventually paid late after part-payment from customer');
INSERT INTO "ripple_links" VALUES(6,2,1,7,8,2,'delayed receivable flagged as risk to upcoming supplier payment');
INSERT INTO "ripple_links" VALUES(7,2,2,8,9,1,'owner acted early, applying lesson from earlier chain');
INSERT INTO "ripple_links" VALUES(8,2,3,9,10,26,'payment made within agreed extension; cascade avoided');
INSERT INTO "ripple_links" VALUES(9,3,1,11,12,7,'tooling shortage delayed production and customer delivery');
COMMIT;
