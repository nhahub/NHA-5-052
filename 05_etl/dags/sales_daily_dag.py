"""
sales_daily_dag - synthetic sales of the day -> MySQL -> warehouse.   Task N6 (Eng. Nouran).

  refresh reference data -> generate the day's orders and load them straight into MySQL -> incremental ETL to
  fact_sales -> quality check -> refresh the materialized view of report 6

The day: {{ ds }} = the start of the data interval = YESTERDAY for this daily DAG. Yesterday's orders are generated
from yesterday's market prices, which prices_daily_dag loaded at 06:00 yesterday. The check uses the same day.
Reference data (revised 3-Nov-2026 after the review): customers are made once (customers.csv); products are
rebuilt every run from the products found on 2+ sites (ids stay stable: P + product_key); both go into MySQL, so a
fresh clone can run the DAG and new matched products start selling.

Changed 1-Dec-2026:
  * direct load: generate_sales builds the rows and loads them into MySQL itself (load_batch.load_day_rows, one
    transaction, idempotent). The CSV files in data/sales are a backup of what was loaded, not the hand-over between
    two tasks. The tasks "generate_orders_csv" and "load_orders_mysql" became one task, "generate_and_load_orders".
  * no subprocess: the tasks call the functions directly, so the full error message of a failure is now in the
    Airflow log (Eng. Alberto's suggestion).
"""
import os
import sys
from datetime import timedelta

import pendulum
from airflow import DAG
from airflow.operators.python import PythonOperator

os.environ.setdefault("SALES_DATA_DIR", "/opt/airflow/data/sales")      # the backup CSV folder, whatever the working folder
for _path in ("/opt/airflow/scripts", "/opt/airflow/oltp"):
    if _path not in sys.path:
        sys.path.insert(0, _path)

default_args = {"owner": "Nouran", "retries": 3, "retry_delay": timedelta(minutes=10), "email_on_failure": False}


def _refresh_reference(**_):
    from generate_sales import refresh_reference
    return refresh_reference()


def _generate_and_load_orders(ds, **_):
    from generate_sales import generate_orders
    return generate_orders(ds)


def _run_etl(**_):
    from automation import run_etl
    return run_etl()


def _quality_check(ds, **_):
    from mysqlconnect import get_mysql_engine
    from postgresqlconnect import get_postgres_dw_connection
    from quality_checks import check_sales
    pg_conn = get_postgres_dw_connection()
    engine = get_mysql_engine()
    try:
        return check_sales(pg_conn, engine, ds)
    finally:
        pg_conn.close()
        engine.dispose()


def _refresh_report_view(**_):
    from postgresqlconnect import get_postgres_dw_connection
    pg_conn = get_postgres_dw_connection()
    try:
        with pg_conn.cursor() as cur:
            cur.execute("SELECT to_regclass('public.mv_our_price_vs_market')")
            if cur.fetchone()[0] is None:
                return "mv_our_price_vs_market not created yet: run 04_analytics/scripts/analysis_queries.sql"
            cur.execute("REFRESH MATERIALIZED VIEW mv_our_price_vs_market")
        pg_conn.commit()
        return "refreshed"
    finally:
        pg_conn.close()


with DAG(
    dag_id="sales_daily_dag",
    default_args=default_args,
    description="Generate the day's synthetic orders straight into MySQL, then load fact_sales incrementally",
    start_date=pendulum.datetime(2026, 10, 27, tz="Africa/Cairo"),
    schedule="0 8 * * *",          # 08:00 Cairo time, after prices_daily_dag (06:00)
    catchup=False,
    max_active_runs=1,
    tags=["module-05", "sales"],
) as dag:
    reference = PythonOperator(task_id="refresh_reference_data", python_callable=_refresh_reference)
    generate_load = PythonOperator(task_id="generate_and_load_orders", python_callable=_generate_and_load_orders)
    etl = PythonOperator(task_id="extract_validate_transform_load", python_callable=_run_etl)
    check = PythonOperator(task_id="quality_check", python_callable=_quality_check)
    refresh = PythonOperator(task_id="refresh_report_view", python_callable=_refresh_report_view)

    reference >> generate_load >> etl >> check >> refresh
