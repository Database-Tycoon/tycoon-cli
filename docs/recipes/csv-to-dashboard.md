# Recipe: CSV files to a live dashboard

End-to-end walkthrough — drop a CSV, ingest it, transform it, and put it on a dashboard. Fully offline.

## Setup

```bash
mkdir analytics-demo && cd analytics-demo
tycoon init --template csv-import --name analytics-demo
```

The `csv-import` template ships:

- A `data/input/widgets.csv` sample
- A working `dbt_project/` with one staging model and one mart
- An empty `rill/` ready for dashboards

## 1. Drop your real CSVs

Copy your own files in, and remove the sample along with the two models that read it:

```bash
cp ~/Downloads/orders.csv data/input/orders.csv
cp ~/Downloads/customers.csv data/input/customers.csv
rm data/input/widgets.csv
rm dbt_project/models/staging/stg_widgets.sql dbt_project/models/staging/schema.yml
rm -r dbt_project/models/marts
```

The template's `files` source merges every CSV in `data/input/` into one table called `files`. That suits several files with the same columns, such as one export per month. Orders and customers have different columns, so give each file its own table. In `tycoon.yml`, replace the `sources:` block with:

```yaml
sources:
  files:
    type: filesystem
    schema: raw_files
    resources:
      - table_name: orders
        path: data/input
        file_glob: orders.csv
      - table_name: customers
        path: data/input
        file_glob: customers.csv
```

This recipe assumes `orders.csv` has the columns `order_id`, `customer_id`, `order_total` and `order_date`, and `customers.csv` has `customer_id` and `customer_name`.

## 2. Ingest

```bash
tycoon data sources run files
```

Each resource lands as a table under the `raw_files` schema in `data/files_raw.duckdb`. Quick sanity check:

```bash
tycoon data query --source files "SELECT count(*) FROM raw_files.orders"
tycoon data schema --raw
```

## 3. Generate staging models

The first ingest already wrote one staging model per table under `dbt_project/models/staging/files/`:

```
dbt_project/models/staging/files/
├── stg_files__orders.sql
├── stg_files__customers.sql
└── _files__models.yml
```

Each `.sql` selects every column of the raw table except dlt's own `_dlt_*` columns. Edit them to add filtering, renaming and casting. After you add a table to the source, write its model with:

```bash
tycoon data analyze files --force
```

`--force` rewrites the models you already have too, so commit your edits first.

## 4. Build mart models (your business logic)

This is the part tycoon doesn't generate — it's your project. Add a mart model:

```bash
mkdir -p dbt_project/models/marts
cat > dbt_project/models/marts/fct_orders.sql <<'EOF'
{{ config(materialized='table') }}

SELECT
  o.order_id,
  o.customer_id,
  c.customer_name,
  o.order_total,
  o.order_date
FROM {{ ref('stg_files__orders') }} o
JOIN {{ ref('stg_files__customers') }} c USING (customer_id)
EOF
```

Keep the `materialized='table'` line. dbt builds views by default, and a view over the staging models needs the raw database attached, which `tycoon data query` doesn't do.

Run dbt:

```bash
tycoon data transform run
```

`fct_orders` lands in the `main` schema of `data/files_warehouse.duckdb`. Inspect:

```bash
tycoon data query "SELECT * FROM fct_orders LIMIT 10"
```

## 5. Generate dashboards

```bash
tycoon data analyze files --rill
```

Exports each raw table to Parquet and writes Rill `source / metrics_view / dashboard` YAMLs for it. The staging models already exist, so this says it's skipping them. For mart-level dashboards (the more useful ones), hand-edit `rill/dashboards/fct_orders.yaml`:

```yaml
type: explore
display_name: "Orders by customer"
metrics_view: fct_orders_mv
```

## 6. Open the dashboard

```bash
tycoon start --only rill
```

Browse to `http://localhost:9009`. You'll see:

- Your auto-generated `stg_files__*` dashboards
- Your hand-customized `fct_orders` dashboard (if you wrote it)
- Two `_tycoon_*` dashboards showing pipeline health

## 7. Refresh

When the underlying CSVs change:

```bash
# Full rebuild
tycoon data run-all

# Or piecemeal
tycoon data sources run files
tycoon data transform run
```

Both update the warehouse and the `_tycoon_*` dashboards. The dashboards from step 5 read a copy of the raw tables, so export them again to see the new rows:

```bash
tycoon data analyze files --no-dbt --rill
```

This also rewrites their YAML files, so keep your own edits in differently named files.

## Tear down

```bash
tycoon stop
rm -rf analytics-demo                 # tycoon writes nothing outside it
```

## Related

- [Templates: `csv-import`](../reference/templates.md#csv-import)
- [`tycoon data sources run`](../commands/data/sources.md)
- [`tycoon data analyze`](../commands/data/analyze.md)
