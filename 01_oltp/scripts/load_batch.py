"""
load_batch.py - load data into MySQL ecommerce_oltp.        Task H5 (Eng. Hussein).

Two ways in, one set of rules:
  * DIRECT (used by the sales DAG): generate_sales.py builds the rows in memory and calls load_reference_rows /
    load_day_rows below. The CSV files are then only a BACKUP of what was loaded (changed 1-Dec-2026, after the
    instructor's remark that files should not be the hand-over between two steps).
  * FROM FILES (this command line): reload a backup, or load files made by hand.

Run:   python load_batch.py reference            customers.csv + products.csv (insert new rows, update changed ones)
       python load_batch.py day 2026-10-27        orders_<day>.csv then order_items_<day>.csv
Rules: * the same batch loaded twice must not duplicate rows (INSERT ... ON DUPLICATE KEY UPDATE)
       * a row that breaks a foreign key or a CHECK rule must FAIL the load (no INSERT IGNORE: it would turn the
         error into a warning and silently drop the row)
       * one transaction: a failed load leaves nothing half-loaded. A day of orders and its items go in ONE
         transaction (orders and order_items together)
       * check: rows given vs rows that are new in the table (counted with SELECT COUNT(*) before and after;
         cursor.rowcount is not a row count for ON DUPLICATE KEY UPDATE)
       * connection: 05_etl/scripts/mysqlconnect.py (get_mysql_connection)
"""
import csv
import os
import sys
from pathlib import Path

def _find_etl_scripts():
    candidates = [
        os.getenv("ETL_SCRIPTS_PATH"),
        "/opt/airflow/scripts",
        str(Path(__file__).resolve().parents[2] / "05_etl" / "scripts"),
    ]
    for p in candidates:
        if p and Path(p, "mysqlconnect.py").exists():
            return p
    raise RuntimeError(f"Cannot find mysqlconnect.py in any of: {candidates}")


sys.path.insert(0, _find_etl_scripts())
from mysqlconnect import get_mysql_connection  # noqa: E402

DATA = Path(os.getenv("SALES_DATA_DIR", "data/sales"))
BATCH = 1000

CUSTOMER_COLS = ["customer_id", "governorate", "city", "signup_date"]
PRODUCT_COLS = ["product_id", "product_code", "category", "display_name", "list_price_egp", "is_active"]
ORDER_COLS = ["order_id", "customer_id", "order_purchase_ts", "order_status", "payment_method"]
ITEM_COLS = ["order_id", "item_no", "product_id", "quantity", "unit_price_egp"]


def _count(conn, table):
    cur = conn.cursor()
    try:
        cur.execute(f"SELECT COUNT(*) FROM {table}")
        return cur.fetchone()[0]
    finally:
        cur.close()


def _to_tuples(rows, columns):
    """Rows as dicts (CSV reader or the generator) -> tuples in column order; an empty string becomes NULL."""
    return [tuple(r[c] if r[c] != "" else None for c in columns) for r in rows]


def _insert_rows(conn, table, columns, rows, upsert=False):
    """Insert the rows in batches. No commit here: the caller decides what belongs to one transaction.
    Returns (rows_given, rows_new_in_the_table).
    upsert=True : existing rows are updated (reference data: customers, products)
    upsert=False: existing rows are kept as they are (orders of a day already loaded); errors still raise"""
    n_in = len(rows)
    if n_in == 0:
        return 0, 0

    pk_col = columns[0]
    if upsert:
        # update every non-PK column on conflict
        non_pk = [c for c in columns if c != pk_col]
        assignments = ", ".join(f"{c}=VALUES({c})" for c in non_pk)
    else:
        # keep the existing row: a no-op update, so a duplicate key is skipped but any other error still raises
        assignments = f"{pk_col}={pk_col}"
    sql = (f"INSERT INTO {table} ({','.join(columns)}) VALUES ({','.join(['%s']*len(columns))}) "
           f"ON DUPLICATE KEY UPDATE {assignments}")

    before = _count(conn, table)
    cursor = conn.cursor()
    try:
        for i in range(0, n_in, BATCH):
            cursor.executemany(sql, rows[i:i + BATCH])
    finally:
        cursor.close()
    return n_in, _count(conn, table) - before


def _load_in_one_transaction(conn, jobs):
    """jobs = [(table, columns, tuple_rows, upsert), ...] -> one commit at the end, one rollback on any error.
    Returns [(rows_given, rows_new), ...] in the same order."""
    try:
        results = [_insert_rows(conn, table, columns, rows, upsert) for table, columns, rows, upsert in jobs]
        conn.commit()                       # one commit: a failed load leaves nothing half-loaded
    except Exception:
        conn.rollback()
        raise
    return results


# ---------------------------------------------------------------------------
# from files (backup reload, or files made by hand)
# ---------------------------------------------------------------------------
def load_csv(conn, table, path, columns, upsert=False):
    """Read the CSV, insert in batches, commit, return (rows_in_file, rows_new_in_table)."""
    path = Path(path)
    if not path.exists():
        sys.exit(f"missing file: {path}")
    with open(path, newline="", encoding="utf-8") as f:
        rows = _to_tuples(list(csv.DictReader(f)), columns)

    if not rows:
        print(f"{table}: file {path.name} is empty -> 0 rows in, 0 inserted")
        return 0, 0

    (n_in, inserted), = _load_in_one_transaction(conn, [(table, columns, rows, upsert)])
    print(f"{table}: file {path.name} -> {n_in} rows in, {inserted} new in the table")
    return n_in, inserted


# ---------------------------------------------------------------------------
# direct (rows already in memory: no file in between)
# ---------------------------------------------------------------------------
def load_reference_rows(conn, customers, products):
    """customers and products (lists of dicts) -> MySQL. Each table in its own transaction, like the file path."""
    results = {}
    for table, columns, rows in (("customers", CUSTOMER_COLS, customers), ("products", PRODUCT_COLS, products)):
        if not rows:
            results[table] = (0, 0)         # nothing given for this table (for example: customers only)
            continue
        tuples = _to_tuples(rows, columns)
        (n_in, new), = _load_in_one_transaction(conn, [(table, columns, tuples, True)])
        print(f"{table}: direct load -> {n_in} rows in, {new} new in the table")
        results[table] = (n_in, new)
    return results


def load_day_rows(conn, orders, items):
    """One day of orders and their items (lists of dicts) -> MySQL in ONE transaction.
    If any item breaks a rule, the orders of that day are rolled back too."""
    jobs = [("orders", ORDER_COLS, _to_tuples(orders, ORDER_COLS), False),
            ("order_items", ITEM_COLS, _to_tuples(items, ITEM_COLS), False)]
    (o_in, o_new), (i_in, i_new) = _load_in_one_transaction(conn, jobs)
    print(f"orders: direct load -> {o_in} rows in, {o_new} new in the table")
    print(f"order_items: direct load -> {i_in} rows in, {i_new} new in the table")
    return {"orders": (o_in, o_new), "order_items": (i_in, i_new)}


def main(argv):
    conn = get_mysql_connection()
    try:
        if argv[:1] == ["reference"]:
            c_in, c_out = load_csv(conn, "customers", DATA / "customers.csv", CUSTOMER_COLS, upsert=True)
            p_in, p_out = load_csv(conn, "products", DATA / "products.csv", PRODUCT_COLS, upsert=True)
            print(f"reference total: customers {c_out}/{c_in}, products {p_out}/{p_in}")
        elif argv[:1] == ["day"] and len(argv) == 2:
            day = argv[1]
            o_in, o_out = load_csv(conn, "orders", DATA / f"orders_{day}.csv", ORDER_COLS, upsert=False)
            oi_in, oi_out = load_csv(conn, "order_items", DATA / f"order_items_{day}.csv", ITEM_COLS, upsert=False)
            print(f"day {day} total: orders {o_out}/{o_in}, order_items {oi_out}/{oi_in}")
        else:
            sys.exit(__doc__)
    finally:
        conn.close()


if __name__ == "__main__":
    main(sys.argv[1:])
