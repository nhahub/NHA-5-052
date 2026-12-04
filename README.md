# E-Commerce Data Integration & Analytics Pipeline

An end-to-end data engineering project that **integrates the prices of the same products from three Egyptian online retailers** into one product list, combines them with the sales of our own store, and loads both incrementally into a **PostgreSQL** star-schema warehouse with **Python ETL** orchestrated by **Apache Airflow**, reported with SQL analytics and **Power BI**.

> Graduation project — DEPI Data Engineering track. The module structure follows the reference repository [aymanibrahim/ecommerce](https://github.com/aymanibrahim/ecommerce).

**Project at a glance:** [Info-graphic (PNG)](docs/DEPI_Project_Infographic.png) · [Info-graphic (PDF)](docs/DEPI_Project_Infographic.pdf)

![Project info-graphic](docs/DEPI_Project_Infographic.png)

---

## Table of Contents
- [The Problem](#the-problem)
- [Architecture](#architecture)
- [Data Sources](#data-sources)
- [How the Integration Works](#how-the-integration-works)
- [Data Model](#data-model)
- [Tools and Technologies](#tools-and-technologies)
- [Repository Structure](#repository-structure)
- [Project Phases](#project-phases)
- [Current Status](#current-status)
- [How to Run](#how-to-run)
- [Team](#team)
- [Acknowledgements](#acknowledgements)

---

## The Problem

An electronics retailer wants to know **every day how its prices compare with the market**, and how that affects its sales. The same phone or TV is sold on several websites, each with its own page format, product names (Arabic or English) and way of writing model codes — so the data cannot be compared until it is integrated.

## Architecture

![Architecture](docs/architecture.png)

**Data sources overview:** each data source in one box — our store's daily CSV files, the price websites — and how they are stored, matched and loaded into the warehouse and the reports.

![Data sources overview](docs/data_sources_overview_en.png)

Arabic version: [docs/data_sources_overview.png](docs/data_sources_overview.png)

## Data Sources

| Source | Access | Lands in | Notes |
|---|---|---|---|
| [XPRS](https://myxprs.com) | Public Shopify JSON (`products.json`) | MongoDB `catalog.offers` | English titles with RAM and storage; replaces 2B, which blocks bots |
| [Dream 2000](https://dream2000.com) | Public Shopify JSON (`products.json`) | MongoDB `catalog.offers` | Arabic titles; SKU often an EAN barcode |
| [El Ghazawy](https://elghazawy.com) | HTML search pages (`?page=N`) | MongoDB `catalog.offers` | From 9-Nov-2026, in place of Jumia; English titles |
| [Jumia Egypt](https://www.jumia.com.eg) | HTML category pages | MongoDB `catalog.offers` | **27-Oct to 1-Nov-2026 only**: answers HTTP 403 since 2-Nov, so it is no longer scraped; its prices stay as history |
| Our store | Generated CSV files, one batch per day | MySQL `ecommerce_oltp` | **Synthetic** customers and orders on the real products (approved by the instructor) |

Scope: phones and TVs (air conditioners were dropped after the overlap test: only 6 products on 2+ sites). All amounts in Egyptian pounds (EGP). Every column is described in the [data dictionary](docs/data_dictionary.xlsx).

**Polite scraping:** a User-Agent with the bot name and a contact address, one request every 5 seconds on the JSON sites (XPRS and Dream 2000; 1 second until 10-Nov), one every 2 seconds on El Ghazawy (3–5 seconds on Jumia while it was scraped), raw pages kept for re-parsing. A site that answers HTTP 403 is never worked around: the scraper stops. HTTP 429 ("too many requests") is respected: the scraper waits as long as the site asks, and stops for the day if the site keeps refusing. Sites whose terms ban scraping, or that block bots, were excluded (B.TECH, 2B, Kimo Store and others).

## How the Integration Works

1. Each site keeps its own structure in MongoDB (HTML vs JSON, Arabic vs English titles).
2. The **matching step** normalises the brand (`سامسونج` → `samsung`) and the model code (removes spaces, hyphens and region suffixes), or — for phones — the model name + RAM + storage.
3. Each real product becomes **one row** in `dim_product` (key `brand | category | model`). The table `product_map` records which offer on which site is which product, and how it was matched (`ean`, `model_code`, `name_spec`, `manual`, `new`).
   Matching works in three levels: **barcode** → **composite key** (model + RAM + storage for phones, model code for TVs) → **manual tool** (`05_etl/scripts/match_review.py`) for the rest. The view `v_product_crosswalk` shows our product id next to the id on every site (Shopify id, Jumia SKU, El Ghazawy product id, URL); `v_matching_status` shows what is matched and what is not. Details in [05_etl/05_etl.md](05_etl/05_etl.md).
4. **A new website adds rows, not tables:** a scraper and its list entries only.

Example (overlap test, 25-Oct-2026): *Samsung Galaxy A57 5G 8GB/256GB* — EGP 30,299 on XPRS and EGP 26,295 on Jumia → one product, two offers. The overlap test found 53–63 phones and 19–20 TVs sold on at least two of the three sites.

## Data Model

Two fact tables share the same product and date dimensions:

| Table | Grain |
|---|---|
| `fact_price_daily` | one site offer per day (price, old price, discount, in stock) |
| `fact_sales` | one item in an order of our store (quantity, unit price, line total) |
| `dim_product` · `dim_date` | shared by both facts |
| `dim_site` · `dim_customer` · `product_map` | site, customer, offer-to-product map |

### ERD — data warehouse (PostgreSQL `ecommerce_dw`)

![Data warehouse ERD](docs/erd_dw.png)

The image shows every column and key of the 8 tables. The diagram below shows the main columns only; every column, type, and CHECK rule is in [`03_dwh/scripts/schema.sql`](03_dwh/scripts/schema.sql) and the [data dictionary](docs/data_dictionary.xlsx). The dashed line is a logical link: a price row and its `product_map` row share `site_key` + `site_product_id`, but there is no foreign key between them.

```mermaid
erDiagram
    dim_date     ||--o{ fact_price_daily : "price day"
    dim_site     ||--o{ fact_price_daily : "site"
    dim_product  ||--o{ fact_price_daily : "product"
    dim_date     ||--o{ fact_sales       : "order day"
    dim_customer ||--o{ fact_sales       : "customer"
    dim_product  ||--o{ fact_sales       : "product sold"
    dim_site     ||--o{ product_map      : "offers on the site"
    dim_product  ||--|{ product_map      : "matched offers"
    product_map  ||..o{ fact_price_daily : "same offer (no FK)"

    dim_date {
        int      date_key PK "20261114"
        date     full_date UK
        smallint iso_week
        smallint month_num
        smallint year
        boolean  is_weekend "Fri and Sat"
    }
    dim_site {
        smallint site_key PK
        varchar  site_code UK "xprs, dream2000, jumia, elghazawy"
        varchar  site_name
        varchar  data_format "html or json"
        boolean  is_marketplace
        date     added_at
    }
    dim_customer {
        int     customer_key PK
        varchar customer_id UK
        varchar governorate
        varchar city
        date    signup_date
    }
    dim_product {
        int      product_key PK "our product id"
        varchar  product_code UK "brand|category|model"
        varchar  category "phone or tv"
        varchar  brand
        varchar  model_key
        varchar  display_name
        smallint ram_gb
        smallint storage_gb
        smallint screen_size_in
    }
    product_map {
        smallint site_key PK, FK
        varchar  site_product_id PK "Shopify id, SKU, site id"
        int      product_key FK
        varchar  match_method "ean, model_code, name_spec, manual, new"
        varchar  match_key
        varchar  url
        date     last_seen_date
    }
    fact_price_daily {
        bigint   price_key PK
        int      date_key FK
        smallint site_key FK
        varchar  site_product_id "UK with date_key, site_key"
        int      product_key FK
        numeric  sale_price_egp "greater than 0"
        numeric  original_price_egp
        smallint discount_pct
        boolean  in_stock
    }
    fact_sales {
        bigint   sales_key PK
        varchar  order_id "UK with item_no"
        smallint item_no
        int      date_key FK
        int      customer_key FK
        int      product_key FK
        varchar  order_status "delivered, canceled, returned"
        smallint quantity
        numeric  unit_price_egp
        numeric  line_total_egp "quantity x unit price"
    }
```

### ERD — our store (MySQL `ecommerce_oltp`)

Main columns only; the full definitions are in [`01_oltp/scripts/oltp.sql`](01_oltp/scripts/oltp.sql). `products.product_id` = `P` + `dim_product.product_key`, so a sold item points to the same product as the market prices.

```mermaid
erDiagram
    customers ||--o{ orders      : "places"
    orders    ||--|{ order_items : "contains"
    products  ||--o{ order_items : "sold as"

    customers {
        varchar customer_id PK
        varchar governorate
        varchar city
        date    signup_date
    }
    products {
        varchar product_id PK "P + product_key"
        varchar product_code UK "same key as dim_product"
        varchar category "phone or tv"
        varchar display_name
        decimal list_price_egp "greater than 0"
        tinyint is_active
    }
    orders {
        varchar  order_id PK
        varchar  customer_id FK
        datetime order_purchase_ts "indexed"
        varchar  order_status "delivered, canceled, returned"
        varchar  payment_method
        timestamp loaded_at "ETL watermark"
    }
    order_items {
        varchar  order_id PK, FK
        smallint item_no PK
        varchar  product_id FK
        smallint quantity "greater than 0"
        decimal  unit_price_egp "greater than 0"
    }
```

Six reports: cheapest site per product, price spread between sites, discounts over time, stock availability, our sales (synthetic), and **our price against the lowest market price** with the units we sold.

## Tools and Technologies

| Tool | Purpose |
|---|---|
| Python (pandas, requests, BeautifulSoup, mysql-connector-python, psycopg2, pymongo) | Scrapers, sales generator, ETL |
| MySQL | Operational (OLTP) sales database of our store |
| MongoDB | Raw site offers |
| PostgreSQL | Data warehouse (star schema) |
| Apache Airflow | Two daily DAGs with retries and logging |
| Docker Compose | Runs Airflow and the three databases |
| Power BI Desktop | Dashboard |
| DBeaver | Database management (MySQL and PostgreSQL) |
| Git / GitHub | Version control |

## Repository Structure

```
ecommerce-data-pipeline/
├── 01_oltp/          # MySQL: oltp.sql, generate_sales.py, load_batch.py, datadump.sh, backups/
├── 02_nosql/         # MongoDB: common.py, scrapers (XPRS, Dream 2000, El Ghazawy; Jumia until 1-Nov), mongo_load.py, overlap_test.py, tests/
├── 03_dwh/           # PostgreSQL: schema.sql, ERD
├── 04_analytics/     # analysis_queries.sql, Dashboard/ (Power BI .pbix and PDF)
├── 05_etl/           # matching.py, load_prices.py, automation.py, quality_checks.py, DAGs, config/
├── docs/             # Project_Documentation (.docx/.pdf), data_dictionary.xlsx, proposal.pdf, infographic, architecture diagrams
├── Presentation/     # Defense_Presentation (.pptx/.pdf)
├── sample_data/      # one real day of offers (20-Nov-2026) to test without scraping
├── docker-compose.yaml · .env.example · requirements.txt · .gitignore
└── README.md
```

Each module folder has a guide (`0X_*.md`) with the steps, commands, outputs, and screenshots.

## Project Phases

| Module | Owner | Guide |
|---|---|---|
| 1. OLTP database (MySQL) — our store, synthetic daily batches | Eng. Nouran Elshwehy | [01_oltp.md](01_oltp/01_oltp.md) |
| 2. NoSQL (MongoDB) — scrapers (Python files), daily offers | Eng. Aya Elgarwany | [02_nosql.md](02_nosql/02_nosql.md) |
| 3. Data warehouse (PostgreSQL) — two facts, shared product dimension | Eng. Nouran Elshwehy | [03_dwh.md](03_dwh/03_dwh.md) |
| 4. Analytics and dashboard — six reports, Power BI | Eng. Aya Elgarwany (SQL), Mahmoud Dahroug (Power BI) | [04_analytics.md](04_analytics/04_analytics.md) |
| 5. ETL and pipelines — matching, price and sales loads, two DAGs | Eng. Nouran Elshwehy | [05_etl.md](05_etl/05_etl.md) |

The 36 tasks, owners, due dates and dependencies are in the project tracker (shared with the team).

## Deliverables

| Deliverable | File |
|---|---|
| Source code | this repository |
| Project documentation | [docs/Project_Documentation.pdf](docs/Project_Documentation.pdf) · [.docx](docs/Project_Documentation.docx) |
| Presentation | [Presentation/](Presentation/) |
| Infographic | [PNG](docs/DEPI_Project_Infographic.png) · [PDF](docs/DEPI_Project_Infographic.pdf) |
| Proposal | [docs/proposal.pdf](docs/proposal.pdf) |

## Current Status

Last updated: 4-Dec-2026 (final version for the 5-Dec-2026 defense; the stack runs daily on the team's Azure VM). 1-Dec-2026: the sales DAG now has 5 tasks and loads the orders straight into MySQL; the manual matching tool was run for the first time (6 products, 7 offers); on 2-Dec the 06:00 UTC scheduled run of the new sales DAG finished with all 5 tasks `success`. 20-Nov-2026: Power BI dashboard added. 9-Nov-2026: Jumia replaced by El Ghazawy; all code in `.py` files; fixes after the technical review, see [REVIEW_FIXES.md](REVIEW_FIXES.md). The instructor approved the design on 24-Oct-2026. Overlap test done on 25-Oct-2026.

| Part | Status |
|---|---|
| Data dictionary v4, proposal, architecture | Done |
| Docker Compose, connection modules, `etl_state`, `etl_common.py`, scraper helpers (`common.py`) | Ready (reused from the tested previous version) |
| Overlap test (`overlap_test.py`) | Done: phones and TVs kept, air conditioners dropped |
| MongoDB loader (`mongo_load.py`) | Ready — offline test passes (15 checks) |
| Scrapers, matching, price and sales ETL, generator, schemas, DAGs, SQL report views | Done — tested end to end on the real daily files of 27-Oct to 2-Nov-2026: 143 phones and 30 TVs on 2+ sites on 29-Oct |
| Matching levels 2–3: crosswalk view, matching status view, manual matching tool (`match_review.py`) | Done (6-Nov-2026) |
| El Ghazawy scraper (`scraper_elghazawy.py`) in place of Jumia | Done (8-Nov-2026), brand and price fixes and offline test 9-Nov; daily in Airflow on the Azure VM since 24-Nov |
| Daily run on the Azure VM (Docker stack, `prices_daily_dag` 06:00 and `sales_daily_dag` 08:00 Cairo) | Running since 24-Nov-2026. Figures of 24-Nov: prices of 31-Oct, 13, 14, 20, 23, 24-Nov loaded (4,887 rows; 134 products on 2+ sites on 20 and 24-Nov, the days with the three sites), sales of 31-Oct, 13, 20, 23-Nov. Later days are loaded by the daily runs |
| Power BI dashboard — six pages, one per report (`04_analytics/Dashboard/`, `.pbix` and PDF) | Done; reads the VM warehouse since 24-Nov-2026, last Refresh 4-Dec-2026 — see [04_analytics.md](04_analytics/04_analytics.md) |
| Sales DAG with direct load: `sales_daily_dag` has 5 tasks, `generate_and_load_orders` loads MySQL in one transaction (1-Dec-2026) | Done — first scheduled run on 2-Dec: 5 of 5 tasks `success`; 90 orders and 118 order items of 1-Dec loaded (see [05_etl.md](05_etl/05_etl.md)) |
| First manual matching review (level 3), 1-Dec-2026 | Done — 6 products (7 offers) recorded in `05_etl/config/manual_matches.csv`; the other unmatched products stay single-site on purpose |
| Info-graphic (one slide, [PNG](docs/DEPI_Project_Infographic.png) / [PDF](docs/DEPI_Project_Infographic.pdf)) | Done (2-Dec-2026) |
| Module guides with real outputs, Airflow screenshots | Done — Airflow, OLTP and warehouse screenshots are in each module's images/ folder |

## How to Run

1. Clone the repository and copy `.env.example` to `.env` (set `SCRAPER_CONTACT` and `AIRFLOW_ADMIN_PASSWORD`).
2. `docker compose up -d` — Airflow UI at http://localhost:8081 (user `admin`, the password you set in `.env`).
3. Create the databases: `01_oltp/scripts/oltp.sql` (MySQL), `03_dwh/scripts/schema.sql` then `05_etl/scripts/etl_state.sql`, `05_etl/scripts/matching_views.sql` and `04_analytics/scripts/analysis_queries.sql` (PostgreSQL).
4. Load offers into MongoDB (set `MONGO_USER` and `MONGO_PASSWORD` from `.env` first). The daily offers files are not stored in the repository (`data/` is in `.gitignore`): the scrapers (`python 02_nosql/scripts/scraper_<site>.py`) and `prices_daily_dag` write them to `data/offers/`. To try the pipeline without scraping, load the sample day in [`sample_data/offers/`](sample_data/offers/) (20-Nov-2026, the three sites): `python 02_nosql/scripts/mongo_load.py "sample_data/offers/offers_*.json"`.
5. Unpause `prices_daily_dag` and `sales_daily_dag` in Airflow. The sales DAG creates the customers once and rebuilds the products from the products found on 2+ sites at every run, generates the day's orders and loads them straight into MySQL (the CSV files in `data/sales/` are a backup of what was loaded).
6. Once a week: `python 05_etl/scripts/match_review.py export`, review the file, then `... import <file> --by "<name>" --apply-db` (see `05_etl/05_etl.md`).
7. Open the Power BI dashboard `04_analytics/Dashboard/ecommerce_dashboard.pbix` (or the PDF next to it). It reads `localhost:5433` (the Docker warehouse; on the Azure VM, through a VS Code port forward) and is updated with *Home → Refresh*.


## Team

| Member | Role | Main work |
|---|---|---|
| Mahmoud Dahroug | Team Leader & BI | Created, assigned and followed up the tasks; GitHub repository and documentation; Power BI dashboard; Azure virtual machine and automation; checked that the pipelines run and are connected |
| Aya Elgarwany | Data Extraction & NoSQL | Scrapers and code, MongoDB (NoSQL), analytical SQL; reviewed the team leader's work |
| Nouran Elshwehy | ETL & Orchestration | Docker, ETL, Airflow; also the OLTP database, the data warehouse |

## Acknowledgements

- Reference structure: [aymanibrahim/ecommerce](https://github.com/aymanibrahim/ecommerce) (IBM Data Engineering Capstone).
- Prices: public product data from XPRS, Dream 2000, El Ghazawy, and Jumia Egypt (27-Oct to 1-Nov-2026), collected for educational use under each site's robots.txt.
- Sales data of "our store" is synthetic and is labelled as such in every report.
