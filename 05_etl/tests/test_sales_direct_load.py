"""
Tests of the direct load of the synthetic sales (1-Dec-2026): generate_sales.py builds the rows and loads them into
MySQL through load_batch.py; the CSV files are only a backup of what was loaded.

No MySQL or PostgreSQL server is contacted: the connections are mocks, and the market prices come from a stub.

  1. A day of orders and items goes in ONE transaction: one commit; an error in the items rolls the orders back too.
  2. The SQL is still idempotent and never uses INSERT IGNORE (same contract as test_load_batch_idempotency.py).
  3. generate_orders() writes the backup files AND loads exactly the rows that are in the files.
  4. generate_orders(load=False) writes files only and never opens a MySQL connection.
  5. A missing input raises SalesError (not SystemExit), so that Airflow shows the message and retries.

Run: python 05_etl/tests/test_sales_direct_load.py
"""
import csv
import os
import sys
import tempfile
import traceback
from pathlib import Path
from unittest.mock import MagicMock

OLTP = Path(__file__).resolve().parents[2] / "01_oltp" / "scripts"
sys.path.insert(0, str(OLTP))
os.environ["SALES_DATA_DIR"] = tempfile.mkdtemp()          # before the import: the backup folder of this test run

import generate_sales as gs        # noqa: E402
import load_batch as lb            # noqa: E402

DAY = "2026-11-30"


# --------------------------------------------------------------- helpers
def _mock_conn():
    cursor = MagicMock()
    cursor.fetchone = MagicMock(return_value=(0,))
    conn = MagicMock()
    conn.cursor = MagicMock(return_value=cursor)
    return conn, cursor


def _orders_items(n_orders=3):
    orders = [{"order_id": f"O2611300{i}", "customer_id": "C000001", "order_purchase_ts": f"{DAY} 10:00:0{i}",
               "order_status": "delivered", "payment_method": "card"} for i in range(1, n_orders + 1)]
    items = [{"order_id": o["order_id"], "item_no": 1, "product_id": "P00001", "quantity": 1,
              "unit_price_egp": "1000.00"} for o in orders]
    return orders, items


def _prepare_inputs(tmp: Path):
    """customers.csv and products.csv in the backup folder, and a stub for the warehouse prices."""
    gs.OUT = tmp
    with open(tmp / "customers.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=lb.CUSTOMER_COLS)
        w.writeheader()
        w.writerows([{"customer_id": f"C{i:06d}", "governorate": "Cairo", "city": "Cairo",
                      "signup_date": "2026-01-01"} for i in range(1, 6)])
    with open(tmp / "products.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=lb.PRODUCT_COLS)
        w.writeheader()
        w.writerows([{"product_id": "P00001", "product_code": "a|phone|x", "category": "phone",
                      "display_name": "Phone X", "list_price_egp": "1000.00", "is_active": 1}])
    gs.get_postgres_dw_connection = lambda: MagicMock()
    gs.load_market_prices = lambda conn, day: {"a|phone|x": 1000.0}


# --------------------------------------------------------------- one transaction per day
def test_load_day_rows_commits_once_for_orders_and_items():
    conn, cursor = _mock_conn()
    orders, items = _orders_items()
    lb.load_day_rows(conn, orders, items)
    assert conn.commit.call_count == 1, "orders and order_items must share ONE commit"
    assert not conn.rollback.called
    tables = [c[0][0].split("INSERT INTO ")[1].split(" ")[0] for c in cursor.executemany.call_args_list]
    assert tables == ["orders", "order_items"], tables


def test_load_day_rows_rolls_back_the_orders_when_an_item_fails():
    conn, cursor = _mock_conn()
    calls = {"n": 0}

    def fail_on_second(sql, rows):
        calls["n"] += 1
        if calls["n"] == 2:
            raise RuntimeError("1452 Cannot add or update a child row: a foreign key constraint fails")
    cursor.executemany.side_effect = fail_on_second
    orders, items = _orders_items()
    try:
        lb.load_day_rows(conn, orders, items)
    except RuntimeError:
        assert conn.rollback.called, "an error in the items must roll the whole day back"
        assert not conn.commit.called, "nothing may be committed after an error"
        return
    raise AssertionError("the MySQL error must be re-raised")


def test_direct_load_sql_is_idempotent_and_never_insert_ignore():
    conn, cursor = _mock_conn()
    orders, items = _orders_items()
    lb.load_day_rows(conn, orders, items)
    for call in cursor.executemany.call_args_list:
        sql = call[0][0]
        assert "ON DUPLICATE KEY UPDATE" in sql, sql
        assert "IGNORE" not in sql.upper(), sql


def test_load_rows_are_tuples_in_column_order_and_empty_text_is_null():
    rows = [{"order_id": "O1", "customer_id": "", "order_purchase_ts": "t", "order_status": "s",
             "payment_method": "p"}]
    assert lb._to_tuples(rows, lb.ORDER_COLS) == [("O1", None, "t", "s", "p")]


def test_reference_rows_use_upsert_and_skip_an_empty_table():
    conn, cursor = _mock_conn()
    customers = [{"customer_id": "C000001", "governorate": "Cairo", "city": "Cairo", "signup_date": "2026-01-01"}]
    done = lb.load_reference_rows(conn, customers, [])
    assert done["products"] == (0, 0)
    assert cursor.executemany.call_count == 1, "an empty list must not send any SQL"
    assert "customers=VALUES" not in cursor.executemany.call_args[0][0]
    assert "governorate=VALUES(governorate)" in cursor.executemany.call_args[0][0], "reference data is an upsert"


# --------------------------------------------------------------- generate_orders
def test_generate_orders_writes_the_backup_and_loads_the_same_rows():
    tmp = Path(tempfile.mkdtemp())
    _prepare_inputs(tmp)
    seen = {}
    fake_lb = MagicMock()
    fake_lb.get_mysql_connection.return_value = MagicMock()
    fake_lb.load_day_rows.side_effect = lambda conn, o, i: seen.update(orders=o, items=i) or \
        {"orders": (len(o), len(o)), "order_items": (len(i), len(i))}
    sys.modules["load_batch"], real_lb = fake_lb, sys.modules["load_batch"]
    try:
        text = gs.generate_orders(DAY)
    finally:
        sys.modules["load_batch"] = real_lb
    assert fake_lb.load_day_rows.called, "the rows must be loaded into MySQL by the function itself"
    with open(tmp / f"orders_{DAY}.csv", newline="", encoding="utf-8") as f:
        file_rows = list(csv.DictReader(f))
    assert len(file_rows) == len(seen["orders"]) > 0, "backup file and loaded rows must be the same orders"
    assert [r["order_id"] for r in file_rows] == [r["order_id"] for r in seen["orders"]]
    with open(tmp / f"order_items_{DAY}.csv", newline="", encoding="utf-8") as f:
        assert len(list(csv.DictReader(f))) == len(seen["items"])
    assert text.startswith(DAY) and "(new/given)" in text, text


def test_generate_orders_without_load_writes_files_only():
    tmp = Path(tempfile.mkdtemp())
    _prepare_inputs(tmp)
    fake_lb = MagicMock()
    sys.modules["load_batch"], real_lb = fake_lb, sys.modules["load_batch"]
    try:
        text = gs.generate_orders(DAY, load=False)
    finally:
        sys.modules["load_batch"] = real_lb
    assert not fake_lb.get_mysql_connection.called, "load=False must not open a MySQL connection"
    assert (tmp / f"orders_{DAY}.csv").exists() and "files only" in text


def test_generate_orders_is_deterministic_for_the_same_day():
    tmp = Path(tempfile.mkdtemp())
    _prepare_inputs(tmp)
    gs.generate_orders(DAY, load=False)
    first = (tmp / f"orders_{DAY}.csv").read_text(encoding="utf-8")
    gs.generate_orders(DAY, load=False)
    assert (tmp / f"orders_{DAY}.csv").read_text(encoding="utf-8") == first, "same seed, same day, same rows"


# --------------------------------------------------------------- errors are raised, not sys.exit
def test_missing_market_prices_raises_sales_error_with_the_message():
    tmp = Path(tempfile.mkdtemp())
    _prepare_inputs(tmp)
    gs.load_market_prices = lambda conn, day: {}
    try:
        gs.generate_orders(DAY)
    except gs.SalesError as e:
        assert "No market prices" in str(e) and DAY in str(e), str(e)
        return
    except SystemExit:
        raise AssertionError("must raise SalesError, not SystemExit (Airflow would not show the message)")
    raise AssertionError("no prices for the day must stop the task")


def test_missing_customers_file_raises_sales_error():
    tmp = Path(tempfile.mkdtemp())
    gs.OUT = tmp
    try:
        gs.generate_orders(DAY)
    except gs.SalesError as e:
        assert "customers.csv is missing" in str(e)
        return
    raise AssertionError("a missing customers.csv must stop the task")


# --------------------------------------------------------------- main
if __name__ == "__main__":
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    passed = failed = 0
    for fn in tests:
        try:
            fn()
            print(f"  ok  {fn.__name__}")
            passed += 1
        except Exception:
            print(f"  FAIL {fn.__name__}")
            traceback.print_exc()
            failed += 1
    print(f"\n{passed} passed, {failed} failed")
    sys.exit(0 if failed == 0 else 1)
