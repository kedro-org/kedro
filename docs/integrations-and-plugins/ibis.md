---
description: "Runs SQL queries in Kedro pipelines with Ibis and the ibis.TableDataset."
---

# SQL data processing with Kedro and Ibis

[Ibis](https://ibis-project.org/) is a Python library that provides a dataframe API for SQL backends. It compiles Python expressions into SQL and runs them on the database, so you can keep your pipeline logic in Python while pushing computation to the database. The [`ibis.TableDataset`](https://docs.kedro.org/projects/kedro-datasets/en/stable/api/kedro_datasets/ibis.TableDataset/) in Kedro-Datasets connects Kedro to any backend that Ibis supports.

This guide shows how to use `ibis.TableDataset` with [DuckDB](https://duckdb.org/) to:

- Load tables from a database into a Kedro pipeline.
- Transform the tables with the Ibis expression API.
- Run a raw SQL query in a node.
- Save the results as views.

## Prerequisites

Create a new Kedro project with the data directory structure and install the DuckDB extra for Kedro-Datasets:

```bash
uvx kedro new --name=kedro-ibis --tools=data --example=n
cd kedro-ibis
uv add "kedro-datasets[ibis-duckdb]" "duckdb<2"
```

The `ibis-duckdb` extra installs `ibis-framework` with the DuckDB backend. The guide pins `duckdb<2` because Ibis 12.0.0 does not yet support DuckDB 2.0. See [ibis-project/ibis#12206](https://github.com/ibis-project/ibis/issues/12206) for progress on the fix.

To use a different backend, install the matching extra instead, such as `ibis-bigquery`, `ibis-snowflake`, or `ibis-postgres`. See the [Ibis backend documentation](https://ibis-project.org/install) for the full list.

## Create the example database

Create a file called `seed_data.py` in the project root with the following code:

```python
"""Create an example DuckDB database for the Ibis guide."""

import duckdb

DATABASE_PATH = "data/01_raw/example.duckdb"

with duckdb.connect(DATABASE_PATH) as connection:
    connection.execute(
        """
        CREATE OR REPLACE TABLE customers AS
        SELECT * FROM (VALUES
            (1, 'United Kingdom'),
            (2, 'Germany'),
            (3, 'France')
        ) AS customers(customer_id, country)
        """
    )
    connection.execute(
        """
        CREATE OR REPLACE TABLE orders AS
        SELECT * FROM (VALUES
            (1001, 1, DATE '2025-01-15', 120.50, 'completed'),
            (1002, 1, DATE '2025-02-03', 80.00, 'completed'),
            (1003, 2, DATE '2025-01-20', 200.00, 'completed'),
            (1004, 2, DATE '2025-02-10', 50.00, 'cancelled'),
            (1005, 3, DATE '2025-03-05', 300.00, 'completed')
        ) AS orders(order_id, customer_id, order_date, amount, status)
        """
    )
```

Run the script:

```bash
uv run python seed_data.py
```

This creates `data/01_raw/example.duckdb` with two tables: `customers` and `orders`.

## Configure the Data Catalog

Add the following datasets to `conf/base/catalog.yml`:

```yaml
customers:
  type: ibis.TableDataset
  table_name: customers
  connection:
    backend: duckdb
    database: data/01_raw/example.duckdb

orders:
  type: ibis.TableDataset
  table_name: orders
  connection:
    backend: duckdb
    database: data/01_raw/example.duckdb

revenue_by_country:
  type: ibis.TableDataset
  table_name: revenue_by_country
  connection:
    backend: duckdb
    database: data/01_raw/example.duckdb
  save_args:
    materialized: view
    mode: overwrite

monthly_revenue:
  type: ibis.TableDataset
  table_name: monthly_revenue
  connection:
    backend: duckdb
    database: data/01_raw/example.duckdb
  save_args:
    materialized: view
    mode: overwrite
```

`customers` and `orders` load the tables from DuckDB. `revenue_by_country` and `monthly_revenue` save their results as views. The `save_args.materialized` setting controls whether the dataset creates a table or a view, and `mode` controls what happens when the database object already exists.

## Write the nodes

Create a new pipeline:

```bash
uv run kedro pipeline create data_processing
```

Replace the contents of `src/kedro_ibis/pipelines/data_processing/nodes.py` with the following code. If your project uses a different package name, replace `kedro_ibis` with that name.

```python
"""Nodes for the Ibis data processing pipeline."""

from __future__ import annotations

import ibis


def calculate_revenue_by_country(
    orders: ibis.Table, customers: ibis.Table
) -> ibis.Table:
    """Return completed order revenue grouped by customer country."""
    completed_orders = orders.filter(orders.status == "completed")
    enriched = completed_orders.inner_join(customers, "customer_id")
    return (
        enriched.group_by(enriched.country)
        .aggregate(
            revenue=enriched.amount.sum(),
            order_count=enriched.order_id.count(),
        )
        .order_by(ibis.desc("revenue"))
    )


def calculate_monthly_revenue(orders: ibis.Table) -> ibis.Table:
    """Return completed order revenue grouped by month using raw SQL."""
    return orders.sql(
        """
        SELECT
            date_trunc('month', order_date) AS month,
            SUM(amount) AS revenue
        FROM orders
        WHERE status = 'completed'
        GROUP BY 1
        ORDER BY 1
        """
    )
```

`calculate_revenue_by_country` uses the Ibis expression API. It filters the orders, joins the customers table, aggregates revenue by country, and orders the result.

`calculate_monthly_revenue` uses `Table.sql()` to run a raw SQL query against the same backend and returns the result as an Ibis table expression. The query references the database table name `orders`, not the Kedro dataset name. If your dataset name and table name differ, use the table name in the SQL string.

## Build the pipeline

Replace the contents of `src/kedro_ibis/pipelines/data_processing/pipeline.py` with the following code:

```python
"""Pipeline for the Ibis data processing example."""

from kedro.pipeline import Pipeline, node, pipeline

from .nodes import calculate_monthly_revenue, calculate_revenue_by_country


def create_pipeline(**kwargs) -> Pipeline:
    return pipeline(
        [
            node(
                func=calculate_revenue_by_country,
                inputs=["orders", "customers"],
                outputs="revenue_by_country",
                name="calculate_revenue_by_country_node",
            ),
            node(
                func=calculate_monthly_revenue,
                inputs="orders",
                outputs="monthly_revenue",
                name="calculate_monthly_revenue_node",
            ),
        ]
    )
```

The default `pipeline_registry.py` uses `find_pipelines`, so Kedro discovers the new pipeline automatically.

## Run the pipeline

Run the pipeline from the project root:

```bash
uv run kedro run
```

## Inspect the results

Open an IPython session with the Kedro project loaded:

```bash
uv run kedro ipython
```

Load the output datasets and execute them:

```python
catalog.load("revenue_by_country").execute()
catalog.load("monthly_revenue").execute()
```

The first output shows the completed order revenue by country:

```text
       country  revenue  order_count
        France    300.0            1
United Kingdom    200.5            2
       Germany    200.0            1
```

The second output shows the completed order revenue by month:

```text
     month  revenue
2025-01-01    320.5
2025-02-01     80.0
2025-03-01    300.0
```

## How Ibis works with Kedro

- **Lazy execution.** `TableDataset.load()` returns an Ibis table expression. Ibis does not fetch the data when the dataset is loaded. The expression is passed to the node, and the output dataset materialises it when the node finishes. In this example, DuckDB performs the filtering, join, aggregation, and SQL query.
- **Connection configuration.** The `connection` dictionary is passed to `ibis.<backend>.connect()`. For a remote backend such as BigQuery or Snowflake, add the connection details and install the matching extra. The Ibis expression API is backend-agnostic, so the node code usually stays the same. Check the backend documentation for unsupported operations.
- **Credentials.** Store credentials in `conf/local/credentials.yml` and reference them with the `credentials` argument of the dataset. See [parameters and credentials](../configure/parameters_and_credentials.md) for more information.
- **Materialisation.** The example saves results as views, so rerunning the pipeline replaces the previous output. The `save_args.materialized` option also accepts `table`, and `mode` controls how existing objects are handled. The dataset supports `overwrite`, `append`, `upsert`, `error`, `errorifexists`, and `ignore` modes. See the [`ibis.TableDataset` API documentation](https://docs.kedro.org/projects/kedro-datasets/en/stable/api/kedro_datasets/ibis.TableDataset/) for details.

## Related resources

- [Ibis documentation](https://ibis-project.org/)
- [Building scalable data pipelines with Kedro and Ibis](https://kedro.org/blog/building-scalable-data-pipelines-with-kedro-and-ibis)
- [Streamlining SQL data processing in Kedro ML pipelines](https://kedro.org/blog/sql-data-processing-in-kedro-ml-pipelines)
