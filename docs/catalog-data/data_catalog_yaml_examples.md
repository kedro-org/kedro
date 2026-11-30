---
description: "YAML examples for loading and saving text, CSV, pickle, and Excel files locally and remotely."
---

# Data Catalog YAML examples

This page contains a set of examples to help you structure your YAML configuration file in `conf/base/catalog.yml` or `conf/local/catalog.yml`.

!!! Warning

    Datasets are not included in the core Kedro package from Kedro version **`0.19.0`**. Import them from the [`kedro-datasets`](https://github.com/kedro-org/kedro-plugins/tree/main/kedro-datasets) package instead.
    From version **`2.0.0`** of `kedro-datasets`, all dataset names have changed to replace the capital letter "S" in "DataSet" with a lower case "s". For example, `CSVDataSet` is now `CSVDataset`.

## Load data from a local text file using `utf-8` encoding

The `open_args_load` and `open_args_save` parameters are passed to the filesystem `open` method to configure how a dataset file (on a specific filesystem) is opened during a load or save operation respectively.

```yaml
test_dataset:
  type: ...
  fs_args:
    open_args_load:
      mode: "r"
      encoding: "utf-8"
```

`load_args` and `save_args` configure how a third-party library (for example, `pandas` for `CSVDataset`) loads/saves data from/to a file.

## Save data to a CSV file without row names (index) using `utf-8` encoding

```yaml
test_dataset:
  type: pandas.CSVDataset
  ...
  save_args:
    index: False
    encoding: "utf-8"
```

## Load/save a CSV file from/to a local file system

```yaml
bikes:
  type: pandas.CSVDataset
  filepath: data/01_raw/bikes.csv
```

## Load/save a CSV on a local file system, using specified load/save arguments

```yaml
cars:
  type: pandas.CSVDataset
  filepath: data/01_raw/company/cars.csv
  load_args:
    sep: ','
  save_args:
    index: False
    date_format: '%Y-%m-%d %H:%M'
    decimal: .

```

## Load/save a compressed CSV on a local file system

```yaml
boats:
  type: pandas.CSVDataset
  filepath: data/01_raw/company/boats.csv.gz
  load_args:
    sep: ','
    compression: 'gzip'
  fs_args:
    open_args_load:
      mode: 'rb'
```

## Load a CSV file from a specific S3 bucket, using credentials and load arguments

```yaml
motorbikes:
  type: pandas.CSVDataset
  filepath: s3://your_bucket/data/02_intermediate/company/motorbikes.csv
  credentials: dev_s3
  load_args:
    sep: ','
    skiprows: 5
    skipfooter: 1
    na_values: ['#NA', NA]
```

`s3://` paths are handled by `s3fs`, which targets Amazon S3 by default. To use another S3-compatible object store, such as Backblaze B2, Cloudflare R2, or MinIO, set `client_kwargs.endpoint_url` in the credentials entry. The [MinIO example](#load-data-from-minio-s3-compatible-storage) below shows the syntax.

## Load/save a pickle file from/to a local file system

```yaml
airplanes:
  type: pickle.PickleDataset
  filepath: data/06_models/airplanes.pkl
  backend: pickle
```

## Load an Excel file from Google Cloud Storage

The example includes the `project` value for the underlying filesystem class (`GCSFileSystem`) within Google Cloud Storage (GCS)

```yaml
rockets:
  type: pandas.ExcelDataset
  filepath: gcs://your_bucket/data/02_intermediate/company/motorbikes.xlsx
  fs_args:
    project: my-project
  credentials: my_gcp_credentials
  save_args:
    sheet_name: Sheet1
```

## Load a multi-sheet Excel file from a local file system

```yaml
trains:
  type: pandas.ExcelDataset
  filepath: data/02_intermediate/company/trains.xlsx
  load_args:
    sheet_name: [Sheet1, Sheet2, Sheet3]
```

## Save an image created with Matplotlib on Google Cloud Storage

```yaml
results_plot:
  type: matplotlib.MatplotlibDataset
  filepath: gcs://your_bucket/data/08_results/plots/output_1.jpeg
  fs_args:
    project: my-project
  credentials: my_gcp_credentials
```

## Load/save an HDF file on local file system storage, using specified load/save arguments

```yaml
skateboards:
  type: pandas.HDFDataset
  filepath: data/02_intermediate/skateboards.hdf
  key: name
  load_args:
    columns: [brand, length]
  save_args:
    mode: w  # Overwrite even when the file already exists
    dropna: True
```

## Load/save a parquet file on local file system storage, using specified load/save arguments

```yaml
trucks:
  type: pandas.ParquetDataset
  filepath: data/02_intermediate/trucks.parquet
  load_args:
    columns: [name, gear, disp, wt]
    categories: list
    index: name
  save_args:
    compression: GZIP
    file_scheme: hive
    has_nulls: False
    partition_on: [name]
```

## Load/save a Spark table on S3, using specified load/save arguments

```yaml
weather:
  type: spark.SparkDataset
  filepath: s3a://your_bucket/data/01_raw/weather*
  credentials: dev_s3
  file_format: csv
  load_args:
    header: True
    inferSchema: True
  save_args:
    sep: '|'
    header: True
```

## Load/save a SQL table using credentials, a database connection, and specified load/save arguments

```yaml
scooters:
  type: pandas.SQLTableDataset
  credentials: scooters_credentials
  table_name: scooters
  load_args:
    index_col: [name]
    columns: [name, gear]
  save_args:
    if_exists: replace
```

## Load a SQL table with credentials and a database connection, and apply a SQL query to the table

```yaml
scooters_query:
  type: pandas.SQLQueryDataset
  credentials: scooters_credentials
  sql: select * from cars where gear=4
  load_args:
    index_col: [name]
```

When you use [pandas.SQLTableDataset](https://docs.kedro.org/projects/kedro-datasets/en/feature-8.0/api/kedro_datasets/pandas.SQLTableDataset/), or [pandas.SQLQueryDataset](https://docs.kedro.org/projects/kedro-datasets/en/feature-8.0/api/kedro_datasets/pandas.SQLQueryDataset/) you must provide a database connection string. In the above example, we pass it using the `scooters_credentials` key from the credentials.

`scooters_credentials` must have a top-level key `con` containing a [SQLAlchemy compatible](https://docs.sqlalchemy.org/en/13/core/engines.html#database-urls) connection string. As an alternative to credentials, you could explicitly put `con` into `load_args` and `save_args` when using `pandas.SQLTableDataset`.

## Load data from an API endpoint

This example uses US corn yield data from USDA.

```yaml
us_corn_yield_data:
  type: api.APIDataset
  url: https://quickstats.nass.usda.gov
  credentials: usda_credentials
  load_args:
    params:
      key: SOME_TOKEN
      format: JSON
      commodity_desc: CORN
      statisticcat_des: YIELD
      agg_level_desc: STATE
      year: 2000
```

`usda_credentials` will be passed as the `auth` argument in the `requests` library. Specify the username and password as a list in your `credentials.yml` file as follows:

```yaml
usda_credentials:
  - username
  - password
```

## Load data from MinIO (S3-compatible storage)

```yaml
test:
  type: pandas.CSVDataset
  filepath: s3://your_bucket/test.csv # assume `test.csv` is uploaded to the MinIO server.
  credentials: dev_minio
```

In `credentials.yml`, define the `key`, `secret` and the `endpoint_url` as follows:

```yaml
dev_minio:
  key: token
  secret: key
  client_kwargs:
    endpoint_url : 'http://localhost:9000'
```

!!! note

    The easiest way to setup MinIO is to run a Docker image. After the following command, you can access the MinIO server with `http://localhost:9000` and create a bucket and add files as if it is on S3.

`docker run -p 9000:9000 -e "MINIO_ACCESS_KEY=token" -e "MINIO_SECRET_KEY=key" minio/minio server /data`

## Load a model saved as a pickle from Azure Blob Storage

```yaml
ml_model:
  type: pickle.PickleDataset
  filepath: "abfs://models/ml_models.pickle"
  versioned: True
  credentials: dev_abs
```

In the `credentials.yml` file, define the `account_name` and `account_key`:

```yaml
dev_abs:
  account_name: accountname
  account_key: key
```

## Load a CSV file stored in a remote location through SSH

!!! note

    This example requires [Paramiko](https://www.paramiko.org) to be installed (`pip install paramiko`).

```yaml
cool_dataset:
  type: pandas.CSVDataset
  filepath: "sftp:///path/to/remote_cluster/cool_data.csv"
  credentials: cluster_credentials
```

All parameters required to establish the SFTP connection can be defined through `fs_args` or in the `credentials.yml` file as follows:

```yaml
cluster_credentials:
  username: my_username
  host: host_address
  port: 22
  password: password
```

The list of all available parameters is given in the [Paramiko documentation](https://docs.paramiko.org/en/2.4/api/client.html#paramiko.client.SSHClient.connect).

## Cache a dataset in memory with `CachedDataset`

`CachedDataset` wraps another dataset and keeps a copy of its data in memory. On save, data is written through to the wrapped dataset and stored in the in-memory cache; later loads are then served from memory instead of re-read from storage. This avoids repeated I/O when a dataset saved to slow storage is loaded in several nodes.

```yaml
test_ds:
  type: CachedDataset
  versioned: true
  dataset:
    type: pandas.CSVDataset
    filepath: example.csv
```

If the wrapped dataset is versioned, set `versioned` on the `CachedDataset` wrapper itself, not on the nested dataset definition.

!!! note

    `CachedDataset` cannot be used with the `ParallelRunner` because the in-memory cache is local to a single process. Use the `ThreadRunner` instead if you need concurrency.

!!! note

    Because later loads are served from memory rather than re-read from storage, `CachedDataset` can mask differences between the in-memory object and what a fresh load would return (for example, dtype coercion on a CSV round-trip). It is best suited to data that is written once and re-read verbatim.

## Load multiple datasets with similar configuration using YAML anchors

Different datasets might use the same file format, share the same load and save arguments, and be stored in the same folder. [YAML has a built-in syntax](https://yaml.org/spec/1.2.1/#Syntax) for factorising parts of a YAML file. This means you can decide what is generalisable across your datasets, so that you need not spend time copying and pasting dataset configurations in the `catalog.yml` file.

You can see this in the following example:

```yaml
_csv: &csv
  type: spark.SparkDataset
  file_format: csv
  load_args:
    sep: ','
    na_values: ['#NA', NA]
    header: True
    inferSchema: False

cars:
  <<: *csv
  filepath: s3a://data/01_raw/cars.csv

trucks:
  <<: *csv
  filepath: s3a://data/01_raw/trucks.csv

bikes:
  <<: *csv
  filepath: s3a://data/01_raw/bikes.csv
  load_args:
    header: False
```

The syntax `&csv` names the following block `csv` and the syntax `<<: *csv` inserts the contents of the block named `csv`. Locally declared keys entirely override inserted ones as seen in `bikes`.

!!! note

    It's important that the name of the template entry starts with a `_` so Kedro knows not to try and instantiate it as a dataset.

You can also nest reusable YAML syntax:

```yaml
_csv: &csv
  type: spark.SparkDataset
  file_format: csv
  load_args: &csv_load_args
    header: True
    inferSchema: False

airplanes:
  <<: *csv
  filepath: s3a://data/01_raw/airplanes.csv
  load_args:
    <<: *csv_load_args
    sep: ;
```

In this example, the default `csv` configuration is inserted into `airplanes` and then the `load_args` block is overridden. By default, that would replace the whole dictionary. To extend `load_args`, the defaults for that block are then re-inserted.

## Read the same file using different datasets with transcoding

You might come across a situation where you would like to read the same file using two different `Dataset` implementations. You can achieve this by using transcoding to define separate `DataCatalog` entries that point to the same `filepath`.

### How to use transcoding

Consider an example with Parquet files. Parquet files can be loaded with both the `pandas.ParquetDataset`, and the `spark.SparkDataset` directly. This conversion is typical when coordinating a `Spark` to `pandas` workflow.

To load the same file as both a `pandas.ParquetDataset` and a `spark.SparkDataset`, define two `DataCatalog` entries for the same dataset in your `conf/base/catalog.yml`:

```yaml
my_dataframe@spark:
  type: spark.SparkDataset
  filepath: data/02_intermediate/data.parquet
  file_format: parquet

my_dataframe@pandas:
  type: pandas.ParquetDataset
  filepath: data/02_intermediate/data.parquet
```

When using transcoding you must ensure the file paths defined for each catalog entry share the same format (for example: CSV, JSON, Parquet). These entries can then be used in the pipeline as follows:

```python
Pipeline(
    [
        Node(name="my_func1_node", func=my_func1, inputs="spark_input", outputs="my_dataframe@spark"),
        Node(name="my_func2_node", func=my_func2, inputs="my_dataframe@pandas", outputs="pipeline_output"),
    ]
)
```

In this example, Kedro understands that `my_dataframe` is the same dataset in its `spark.SparkDataset` and `pandas.ParquetDataset` formats and resolves the node execution order.

In the pipeline, Kedro uses the `spark.SparkDataset` implementation for saving and `pandas.ParquetDataset`
for loading, so the first node outputs a `pyspark.sql.DataFrame`, while the second node receives a `pandas.Dataframe`.

### How *not* to use transcoding

Kedro pipelines automatically resolve the node execution order and check to ensure there are no circular dependencies in the pipeline. It is during this process that the transcoded datasets are resolved and the transcoding notation `@...` is stripped. This means within the pipeline the datasets `my_dataframe@spark` and `my_dataframe@pandas` are considered to be one `my_dataframe` dataset. The `DataCatalog`, though, treats transcoded entries as separate datasets because they are resolved as part of the pipeline resolution process. This results in differences between your defined pipeline in `pipeline.py` and the resolved pipeline that is run by Kedro, and these differences may lead to unintended behaviours. Thus, it is important to be aware of this when using transcoding.

```{caution}
Below are some examples where transcoding may produce unwanted side effects and raise errors.
```

#### Defining a node with the same inputs and outputs

Consider the following pipeline:

```python
Pipeline(
    [
        Node(name="my_func1_node", func=my_func1, inputs="my_dataframe@pandas", outputs="my_dataframe@spark"),
    ]
)
```

During the pipeline resolution, the node above is defined as having the dataset `my_dataset` as both its input and output. As a node cannot have the same inputs and outputs, trying to run this pipeline will fail with the following error:

```console
ValueError: Failed to create node my_func1([my_dataframe@pandas]) -> [my_dataframe@spark].
A node cannot have the same inputs and outputs even if they are transcoded: {'my_dataframe'}
```

#### Defining several nodes that share the same output

Consider the following pipeline:

```python
Pipeline(
    [
        Node(name="my_func1_node", func=my_func1, inputs="spark_input", outputs="my_dataframe@spark"),
        Node(name="my_func2_node", func=my_func2, inputs="pandas_input", outputs="my_dataframe@pandas"),
    ]
)
```

When this pipeline is resolved, both nodes are defined as returning the same output `my_dataset`, which is not allowed. Running the pipeline will fail with the following error:

```console
kedro.pipeline.pipeline.OutputNotUniqueError: Output(s) ['my_dataframe'] are returned by more than one nodes. Node outputs must be unique.
```

#### Creating pipelines with hidden dependencies

Consider the following pipeline:

```python
Pipeline(
    [
        Node(name="my_func1_node", func=my_func1, inputs="my_dataframe@spark", outputs="spark_output"),
        Node(name="my_func2_node", func=my_func2, inputs="pandas_input", outputs="my_dataframe@pandas"),
        Node(name="my_func3_node", func=my_func3, inputs="my_dataframe@pandas", outputs="pandas_output"),
    ]
)
```

In this example, there is a single dependency between the nodes `my_func3_node` and `my_func2_node`. Though, when this pipeline is resolved there are some hidden dependencies that will restrict the node execution order. We can expose them by removing the transcoding notation:

```python
resolved_pipeline(
    [
        Node(name="my_func1_node", func=my_func1, inputs="my_dataframe", outputs="spark_output"),
        Node(name="my_func2_node", func=my_func2, inputs="pandas_input", outputs="my_dataframe"),
        Node(name="my_func3_node", func=my_func3, inputs="my_dataframe", outputs="pandas_output"),
    ]
)
```

When the node order is resolved, we can see that the node `my_func1_node` is treated as dependent on the node `my_func2_node`. This pipeline will still run without any errors, but one should be careful about creating hidden dependencies as they can decrease performance, for example, when using the `ParallelRunner`.
