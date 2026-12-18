---
description: "Starts an HTTP server to trigger pipeline runs and inspect metadata through REST endpoints."
---

# Serving Kedro pipelines over HTTP

Kedro includes a built-in HTTP server that lets external systems interact with a Kedro project over REST — triggering pipeline runs, inspecting project metadata, and more. It is backed by [`KedroServiceSession`](./session.md#create-a-kedroservicesession), which keeps the session alive across multiple requests.

The HTTP server requires optional dependencies. Install them with:

```bash
pip install 'kedro[server]'
```

!!! note

    The HTTP server is intentionally minimal and meant to provide an interface that can be extended for custom use cases. It does not include authentication, authorisation, request queuing, async job execution, run history, or per-request session isolation. Do not expose it publicly without adding appropriate security controls.

## Starting the server

From inside a Kedro project, run:

```bash
kedro server start
```

This starts the server at `http://127.0.0.1:8000` by default.

### Options

| Option          | Short | Default     | Description                                                                             |
| --------------- | ----- | ----------- | --------------------------------------------------------------------------------------- |
| `--host`        | `-H`  | `127.0.0.1` | Host to bind the server to                                                              |
| `--port`        | `-p`  | `8000`      | Port to bind the server to                                                              |
| `--reload`      |       | `False`     | Enable auto-reload on code changes. Intended for development, do not use in production. |
| `--env`         | `-e`  |             | Kedro configuration environment                                                         |
| `--conf-source` |       |             | Path to a custom configuration directory                                                |

Examples:

```bash
# Bind to localhost on port 8080
kedro server start --host 127.0.0.1 --port 8080

# Use the staging environment with auto-reload
kedro server start --env staging --reload
```

## Endpoints

### `GET /health`

Returns server status and the Kedro version in use.

```bash
curl http://127.0.0.1:8000/health
```

```json
{
  "status": "healthy",
  "kedro_version": "<installed-kedro-version>"
}
```

`kedro_version` is the version of the Kedro package running the server, not the version declared in the project's `pyproject.toml`.

### `GET /snapshot`

Returns a snapshot of the project structure: metadata, registered pipelines, catalog datasets, and parameter keys.

```bash
curl http://127.0.0.1:8000/snapshot
```

```json
{
  "status": "success",
  "metadata": {
    "project_name": "My Project",
    "package_name": "my_project",
    "kedro_version": "1.0.0"
  },
  "pipelines": [
    {
      "name": "__default__",
      "nodes": [
        {
          "name": "split_data_node",
          "func_name": "split_data",
          "inputs": ["example_iris_data"],
          "outputs": ["X_train", "X_test"],
          "tags": [],
          "namespace": null,
          "source": {
            "filepath": "src/my_project/pipelines/data_science/nodes.py",
            "line_start": 12,
            "line_end": 25
          }
        }
      ],
      "inputs": ["example_iris_data"],
      "outputs": ["X_test", "X_train"],
      "group_by": "namespace",
      "groups": [
        {
          "name": "split_data_node",
          "type": "nodes",
          "nodes": ["split_data_node"],
          "dependencies": [],
          "inputs": ["example_iris_data"],
          "outputs": ["X_test", "X_train"]
        }
      ]
    }
  ],
  "datasets": {
    "example_iris_data": {
      "name": "example_iris_data",
      "type": "pandas.CSVDataset",
      "filepath": "data/01_raw/iris.csv"
    }
  },
  "parameters": ["example_learning_rate", "example_num_train_iter"]
}
```

If the snapshot cannot be built (for example, due to a catalog error), the response still returns HTTP 200 with `"status": "failure"`. The `error` field contains the exception type and message, and the data fields (`metadata`, `pipelines`, `datasets`, `parameters`) are absent:

```json
{
  "status": "failure",
  "error": {
    "type": "MissingConfigException",
    "message": "No config files found matching the pattern(s) 'catalog*'"
  }
}
```

Each pipeline also lists its node groups, the units a deployment tool can run as separate tasks:

- `group_by` is the strategy that produced the groups, `"namespace"` or `"none"`.
- `groups` has one entry per group. `type` is `"namespace"` for a group built from a namespace and `"nodes"` for a node without a namespace. `nodes` are the node names in execution order, `dependencies` are the groups that must run first, `inputs` are the datasets and parameters the group reads but does not produce, and `outputs` are the datasets it produces for other groups or as final pipeline outputs.

See [How to read deployable node groups](../inspect/inspect-project.md#how-to-read-deployable-node-groups) for details.

#### Grouping strategy for a single snapshot

By default the endpoint groups nodes by top-level namespace. Pass `group_by=none` to get one group per node instead:

```bash
curl "http://127.0.0.1:8000/snapshot?group_by=none"
```

Any other value is rejected with HTTP 422. The response records the strategy used in each pipeline's `group_by` field.

#### Runtime parameters for a single snapshot

If your catalog or parameters configuration uses `${runtime_params:...}` interpolation, pass a `params` query string to resolve those placeholders for this request. The same comma-separated `key=value` format as `kedro run --params`.

For example, given a `parameters.yml` entry that has not yet been resolved:

```yaml
version: ${runtime_params:version}
model:
  lr: ${runtime_params:model.lr}
```

```bash
curl "http://127.0.0.1:8000/snapshot?params=version=02,model.lr=0.01"
```

This resolves `version` and `model.lr` to `{"version": 2, "model": {"lr": 0.01}}`. Dot-separated keys nest, and values are type-coerced the same way as `kedro run --params`. The result is forwarded as `runtime_params` to `get_project_snapshot`, the same as passing `runtime_params` programmatically — see [How to pass runtime parameters](../inspect/inspect-project.md#how-to-pass-runtime-parameters).

`${runtime_params:...}` can specify a fallback value, for example `${runtime_params:model.lr, 0.001}`. When a fallback is given, that key resolves even if it is absent from `params`, so passing it for that key becomes optional.

!!! warning "Limitations of the `params` query format"

    - **Not for secrets.** Query strings are commonly recorded in server access logs, proxy logs, and browser history. Do not pass credentials or other sensitive values through `?params=`.
    - **No commas within a value.** The query value is split on every comma to find individual `key=value` pairs, so a value containing a literal comma — an inline list (`a=[1,2,3]`), a nested structure, or any string with a comma in it — cannot be represented and is rejected as a failure response. Call `get_project_snapshot(runtime_params=...)` programmatically instead — it takes a real dict with no such restriction (see [How to pass runtime parameters](../inspect/inspect-project.md#how-to-pass-runtime-parameters)).
    - **Query string length limits.** `params` travels in the URL, which most HTTP servers, proxies, and browsers cap somewhere around 2–8 KB. A very large parameter set can exceed this before it reaches the server. Prefer the programmatic API for large parameter sets.

!!! note

    The `/snapshot` endpoint uses the environment and configuration source configured at server startup (`--env` / `KEDRO_SERVER_ENV` and `--conf-source` / `KEDRO_SERVER_CONF_SOURCE`). It does not accept per-request `env` or `conf_source` parameters. Per-request overrides are limited to `params` (runtime parameters) and `group_by` (grouping strategy), described above.

See [Inspect a Kedro project](../inspect/inspect-project.md) for the programmatic API and details on the snapshot structure.

### `POST /run`

Triggers a pipeline run. All fields are optional; send an empty JSON object (`{}`) to run the default pipeline with default settings.

Run the default pipeline:

```bash
curl -X POST http://127.0.0.1:8000/run \
  -H "Content-Type: application/json" \
  -d '{}'
```

Run a specific pipeline with runtime parameters:

```bash
curl -X POST http://127.0.0.1:8000/run \
  -H "Content-Type: application/json" \
  -d '{"pipeline_names": ["training"], "params": {"n_splits": 5}}'
```

Run a pipeline with an ad-hoc input dataset:

```bash
curl -X POST http://127.0.0.1:8000/run \
  -H "Content-Type: application/json" \
  -d '{"pipeline_names": ["training"], "runtime_datasets": {"input_df": [[1, 2], [3, 4]]}}'
```

Key request fields:

| Field                  | Type             | Description                                                                                                                |
| ---------------------- | ---------------- | -------------------------------------------------------------------------------------------------------------------------- |
| `from_inputs`          | `list[str]`      | Start the pipeline from these dataset names                                                                                |
| `to_outputs`           | `list[str]`      | End the pipeline at these dataset names                                                                                    |
| `from_nodes`           | `list[str]`      | Start the pipeline from these node names                                                                                   |
| `to_nodes`             | `list[str]`      | End the pipeline at these node names                                                                                       |
| `node_names`           | `list[str]`      | Run specific nodes                                                                                                         |
| `runner`               | `str`            | Runner class name or full dotted path, should be a subclass of `kedro.runner.AbstractRunner` (default: `SequentialRunner`) |
| `is_async`             | `bool`           | Load and save node inputs and outputs asynchronously with threads (default: `false`)                                       |
| `tags`                 | `list[str]`      | Run nodes with these tags                                                                                                  |
| `load_versions`        | `dict[str, str]` | Pin specific dataset versions for loading, as `{"dataset_name": "version"}`                                                |
| `pipeline_names`       | `list[str]`      | Pipelines to run (default pipeline if omitted)                                                                             |
| `namespaces`           | `list[str]`      | Run nodes in these namespaces                                                                                              |
| `params`               | `dict`           | Runtime parameters passed to the context                                                                                   |
| `runtime_datasets`     | `dict`           | Runtime datasets to inject into the catalog for this run, keyed by name; values are wrapped in a `MemoryDataset`           |
| `only_missing_outputs` | `bool`           | Skip nodes whose outputs already exist and are persisted                                                                   |

!!! note

    `runtime_datasets` can only override free inputs of the pipeline being run (after filtering with options such as `from_nodes`), and values are always wrapped as a `MemoryDataset`, never selecting an arbitrary dataset `type`. Parameters (`parameters` and `params:*`) cannot be injected; use `params` so they go through parameter validation. Intermediate and output datasets are rejected, so injection cannot skip upstream nodes or replace persisted outputs. Any [validator](../catalog-data/dataset_validation.md) declared for an injected entry is applied to the injected value when the request is handled, including validators declared with `on: [save]`.

On success the response contains `run_id`, `status`, and `duration_ms`:

```json
{
  "status": "success",
  "run_id": "2024-01-01T00.00.00.000Z",
  "duration_ms": 142.3
}
```

On failure the response also contains an `error` object with the exception type and message:

```json
{
  "status": "failure",
  "run_id": "2024-01-01T00.00.00.000Z",
  "duration_ms": 12.1,
  "error": {
    "type": "DatasetError",
    "message": "Failed to load dataset 'raw_data'"
  }
}
```

!!! note

    `RunRequest` model uses strict validation, unknown fields return an error rather than being ignored.

The first `/run` request creates a `KedroServiceSession` which the following requests reuse. The endpoint runs in a thread pool, so concurrent `/run` requests share the same session and pipeline runs are not isolated from each other.

The server creates this session with `serving_mode=True` (see [Create a `KedroServiceSession`](./session.md#create-a-kedroservicesession)), which preloads all registered pipelines upfront so that concurrent requests can safely look up pipelines without mutating shared state.

!!! note

    `env` and `conf_source` are not accepted per-request. Set them at server startup through the `--env` and `--conf-source` options instead.

#### Configuration loading

We strongly recommend `LazyOmegaConfigLoader` for the server. Set it in your project's settings, keep your existing `CONFIG_LOADER_ARGS`, then start or restart the server:

```python
# src/<package_name>/settings.py
from kedro.config import LazyOmegaConfigLoader

CONFIG_LOADER_CLASS = LazyOmegaConfigLoader
```

Without this change, the first `/run` request logs a warning that recommends it. The loader changes how the server handles `/run` requests:

|                              | `LazyOmegaConfigLoader` (recommended)                                                                                                                                                      | `OmegaConfigLoader` (default)                               |
| ---------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ | ----------------------------------------------------------- |
| First `/run` request         | Reads, validates, and caches all configuration files.                                                                                                                                      | Logs a warning that recommends `LazyOmegaConfigLoader`.     |
| Each `/run` request          | Resolves the cached files with the request's `params`.                                                                                                                                     | Reads the configuration files again.                        |
| Concurrent `/run` requests   | Resolve their configuration at the same time.                                                                                                                                              | Set up one at a time. Pipelines still run at the same time. |
| Edits to files under `conf/` | Restart the server to apply them.                                                                                                                                                          | Apply to the next request.                                  |
| Credentials                  | Resolved on the first `/run` request, without request `params`; see [how to refresh cached configuration](../configure/how_to_cache_configuration.md#how-to-refresh-cached-configuration). | Resolved for each request, with its `params`.               |

`GET /snapshot` creates its own loader for each request, so it reads the current files even when `/run` uses cached configuration. With `OmegaConfigLoader`, a `GET /snapshot` request that runs at the same time as a `/run` request can interfere with that run's configuration.

Custom loaders that don't subclass `OmegaConfigLoader` also work, but Kedro can't apply [dataset type security](#dataset-type-security) to them. For more on concurrent runs, see [Use `LazyOmegaConfigLoader` with `KedroServiceSession`](./session.md#use-lazyomegaconfigloader-with-kedroservicesession).

#### Runner security

Short names (for example, `SequentialRunner`) always resolve against `kedro.runner`. Fully-qualified names (for example, `mypackage.runners.MyRunner`) must belong to `kedro.runner`, the project's own package, or a module listed in `RUNNER_MODULE_ALLOWLIST` in `settings.py`. The module is never imported otherwise.

```python
# settings.py
RUNNER_MODULE_ALLOWLIST = ["external_lib.runners"]
```

#### Dataset type security

A catalog entry's `type` field selects which dataset class Kedro imports and instantiates, so the HTTP server's `params` must never be able to choose it. The server rejects a catalog `type` that resolves through the [`runtime_params` resolver](../configure/how_to_use_templating.md#how-to-override-configuration-with-runtime-parameters-with-the-omegaconfigloader) to a request-supplied value, at any nesting depth, and returns an `InterpolationResolutionError`. This includes a `type` that reaches `runtime_params` through another interpolation, such as `type: "${_chosen_type}"`. It also includes a nested dataset configuration or a whole catalog entry supplied by `params`, and a string `dataset` field, which wrapper datasets such as `PartitionedDataset` use as a `type`.

The server applies this check when `CONFIG_LOADER_CLASS` is `OmegaConfigLoader`, `LazyOmegaConfigLoader`, or a subclass. With another custom loader, the first `/run` request logs a warning: make sure your loader rejects these types itself.

This restriction applies only to requests served over HTTP. Using `runtime_params` to select a catalog dataset's `type` remains supported for trusted, non-server use, such as `kedro run --params`.

```yaml
# Rejected over HTTP: `type` resolves from runtime_params
companies:
  type: "${runtime_params:dataset.type}"
  filepath: data/01_raw/companies.csv

# Rejected over HTTP: `type` reaches runtime_params through a template key
_chosen_type: "${runtime_params:dataset.type}"
companies:
  type: "${_chosen_type}"

# Rejected over HTTP: params supply the whole catalog entry, including its `type`
companies: "${runtime_params:dataset}"

# Rejected over HTTP: a string `dataset` selects the class of each partition
companies:
  type: partitions.PartitionedDataset
  path: data/01_raw/companies
  dataset: "${runtime_params:dataset.type}"

# Accepted: `type` is fixed; only other fields (e.g. filepath) use runtime_params
companies:
  type: pandas.CSVDataset
  filepath: "${runtime_params:folder, 'data/01_raw'}/companies.csv"
```

The check is strict. A whole dictionary from `params` that contains a key named `type` is rejected, even when that key does not select a dataset class. Kedro cannot tell which arguments a dataset uses to choose a class, so it treats every `type` key the same way. To avoid this, take individual values from `params` instead of whole dictionaries:

```yaml
# Rejected over HTTP: `load_args` comes from params and contains a `type` key,
# for example {"dtype": {"type": "str"}}
companies:
  type: pandas.CSVDataset
  filepath: data/01_raw/companies.csv
  load_args: "${runtime_params:load_args}"

# Accepted: each value is taken from params individually
companies:
  type: pandas.CSVDataset
  filepath: data/01_raw/companies.csv
  load_args:
    sep: "${runtime_params:load_args.sep}"
```

!!! warning "Do not let `params` choose what a dataset loads code from"

    This check covers how a dataset class is selected, not what the dataset loads. A request that controls other fields can still make Kedro load and run untrusted code. For example, a request that controls the `filepath` of a `pickle.PickleDataset` can point it at a remote URL such as `https://...`, and loading that file can run arbitrary code. Do not use `params` in the file path of a dataset that loads Python objects from files, such as `pickle` or `joblib` files. Where `params` must choose a location, keep the protocol and base directory fixed in the catalog, and use `params` for the file name or partition alone.

### Interactive API reference

When the server is running, [FastAPI](https://fastapi.tiangolo.com/) automatically generates interactive API documentation at `http://127.0.0.1:8000/docs`. This page lists all available endpoints, their request and response schemas, and lets you try them out directly in the browser.

## Using `create_http_server` programmatically

You can create the FastAPI application directly and serve it. If `project_path` is not provided, it is resolved from the `KEDRO_PROJECT_PATH` environment variable. `env` and `conf_source` can be set in the `create_http_server` arguments or through the `KEDRO_SERVER_ENV` and `KEDRO_SERVER_CONF_SOURCE` environment variables.

```python
from kedro.server import create_http_server

app = create_http_server(
    project_path="/path/to/project",
    env="prod",
)

# Serve with uvicorn
import uvicorn
uvicorn.run(app, host="127.0.0.1", port=8000)
```

## Extending the server

`create_http_server` returns a standard FastAPI application, so you can mount additional routes or add middleware directly onto it.

### Adding a custom endpoint

If you need to expose project-specific information — for example, the list of registered pipelines — add an extra route after creating the app:

```python
from kedro.framework.project import pipelines
from kedro.server import create_http_server

app = create_http_server(project_path="/path/to/project")


@app.get("/pipelines")
def list_pipelines() -> dict:
    return {"pipelines": list(pipelines.keys())}
```

The new `/pipelines` endpoint sits alongside the built-in `/health`, `/snapshot`, and `/run` routes and benefits from the same session lifecycle.
