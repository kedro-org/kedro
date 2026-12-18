---
description: "Manages Kedro run lifecycles with `KedroSession`, `KedroServiceSession`, and project bootstrapping."
---

# Lifecycle management with `KedroSession` and `KedroServiceSession`

## Overview

A session allows you to manage the lifecycle of Kedro runs, decoupling Kedro's library components, managed by `KedroContext`, and any session data (both static and dynamic data). As a result, Kedro components and plugins can access session data without the need to import the `KedroContext` object and library components.

Kedro provides two session classes, based on the abstract base class `AbstractSession`:

- `KedroSession`:

    - Manages the lifecycle of a Kedro run, for single-run execution of Kedro pipelines.
    - Persists runtime parameters with corresponding session IDs.
    - Captures session metadata, including CLI context and environment information, alongside runtime parameters.

- `KedroServiceSession`:

    - Manages the lifecycle of Kedro components in a multi-run execution environment.
    - Allows you to run pipelines multiple times in the same session, with different runtime parameters for each run.
    - Ideal for service use cases, where you want to keep the session alive and run pipelines on demand, such as in a web service or API.

!!! note

    `KedroServiceSession` is in active development and might be subject to occasional breaking changes. We encourage you to try it out and share your feedback with us.

The main methods and properties of both `KedroSession` and `KedroServiceSession` are:

- `create()`: Create a new instance of session class with session data
- `load_context()`: Instantiate `KedroContext` object. For `KedroServiceSession`, this method accepts an optional `runtime_params` argument, which allows you to update the `KedroContext` parameters for that run
- `close()`: Close the current session. For `KedroSession`, this also saves the session data to disk if `save_on_close` is set to `True`.
- `run()`: Run the pipeline with the arguments provided; see [Running pipelines](../build/run_a_pipeline.md) for details. For `KedroServiceSession`, this method also accepts an optional `runtime_datasets` argument, which injects data or datasets into that run's catalog.

## Create a `KedroSession`

The following code creates a `KedroSession` object as a context manager and runs a pipeline inside the context, with session data provided. This script can be called from anywhere in your Kedro project as the root folder will automatically be located. The session automatically closes after exit:

```python
from pathlib import Path

from kedro.framework.session import KedroSession
from kedro.framework.startup import bootstrap_project
from kedro.utils import find_kedro_project

# Get project root
current_dir = Path(__file__).resolve().parent
project_root = find_kedro_project(current_dir)
bootstrap_project(Path(project_root))

# Create and use the session
with KedroSession.create(project_path=project_root) as session:
    session.run()
```

You can provide the following optional arguments in `KedroSession.create()`:

- `project_path`: Path to the project root directory
- `save_on_close`: A Boolean value that indicates whether to save the session to disk when it closes
- `env`: Environment for the `KedroContext`
- `runtime_params`: Optional dictionary containing runtime project parameters for the underlying **`KedroContext`**; if specified, this updates (and takes precedence over) parameters retrieved from the project configuration
- `conf_source`: Optional argument to specify the configuration source for the `KedroContext`

## Create a `KedroServiceSession`

The following code creates a `KedroServiceSession` object as a context manager and runs a pipeline inside the context, with session data provided. Like the above example, this script can be called from anywhere in your Kedro project as the root folder will automatically be located. The session automatically closes after exit:

```python
from pathlib import Path

from kedro.framework.session import KedroServiceSession
from kedro.framework.startup import bootstrap_project
from kedro.utils import find_kedro_project

# Get project root
current_dir = Path(__file__).resolve().parent
project_root = find_kedro_project(current_dir)
bootstrap_project(Path(project_root))

# Create and use the session
session = KedroServiceSession.create(project_path=project_root)
# first run
session.run(runtime_params={"param1": "value1"})

# second run with different runtime parameters
session.run(runtime_params={"param1": "value2"})

# third run with an ad-hoc runtime dataset, without touching catalog config
session.run(runtime_datasets={"input_df": some_dataframe})

# close the session when done
session.close()
```

`run()` also accepts an optional `runtime_datasets` argument. It maps dataset names to values. Kedro injects these values into the run's catalog before execution starts. Each value is either raw data or an `AbstractDataset` instance. Raw data is wrapped in a `MemoryDataset`, and a dataset instance is stored as it is. Use this to feed ad-hoc or externally produced data into a single run without writing it to disk or declaring it in `catalog.yml`.

You can inject free inputs of the pipeline being run, but not intermediate or output datasets. Pass parameters through `runtime_params` instead. If a catalog entry with the same name exists, it is replaced for that run, and other runs are unaffected. Any [validator](../catalog-data/dataset_validation.md) declared for the entry is applied to the injected data, whatever its `on` modes. Raw data is validated when it is injected. A dataset instance is validated when it is loaded.

!!! note

    With `ParallelRunner`, injected values are read by worker processes, so they must be serialisable.

You can provide the following optional arguments in `KedroServiceSession.create()`:

- `session_id`: Identifier for the session; if not provided, a unique session ID will be generated automatically
- `project_path`: Path to the project root directory
- `env`: Environment for the `KedroContext`
- `conf_source`: Optional argument to specify the configuration source for the `KedroContext`
- `serving_mode`: A Boolean value, `False` by default. Set to `True` when the session will handle concurrent `run()` calls. It preloads all pipelines during `create()` and enables the runtime-parameter dataset type restriction for supported loaders.

The main differences in the `create()` method between `KedroSession` and `KedroServiceSession` are:

- `KedroServiceSession` does not have the `save_on_close` argument.
- `KedroServiceSession` does not have the `runtime_params` argument, as runtime parameters are provided in the `run()` method for each run, allowing you to update the `KedroContext` parameters for that specific run.

!!! warning

    `KedroServiceSession` creates a single hook manager when the session is created and reuses it, unchanged, for every subsequent `run()` call. If a Hook keeps state in instance attributes (for example, a metrics collector or timing accumulator), that state persists and can bleed across runs. Scope per-run data to values passed through hook arguments (such as `run_id` in `run_params`) instead, or reset the state explicitly at the start of each run, for example in `before_pipeline_run`.

## Customising the session class

The `SESSION_CLASS` setting in your project's `src/<project_name>/settings.py` controls which class `kedro run`, `kedro catalog`, and `%reload_kedro` instantiate. It defaults to `KedroSession`. Customising the session class lets you adapt session behaviour to your application's needs, such as supporting multiple runs or adding custom logging and metrics.

You can also use `KedroServiceSession` for single run CLI cases, for example, so a hook or plugin can rely on `session.run()` accepting `runtime_params` per call, set it directly:

```python
# src/<project_name>/settings.py
from kedro.framework.session import KedroServiceSession

SESSION_CLASS = KedroServiceSession
```

Any custom value must share `AbstractSession` as a common ancestor, so you can also subclass `KedroSession`, `KedroServiceSession`, or `AbstractSession` directly for custom behaviour:

```python
# src/<project_name>/settings.py
from my_project.sessions import MyServiceSession

SESSION_CLASS = MyServiceSession
```

```python
# src/<project_name>/settings.py
from kedro.framework.session import KedroServiceSession


class MyServiceSession(KedroServiceSession):
    def run(self, *args, **kwargs):
        # e.g. add custom logging or metrics around every run
        return super().run(*args, **kwargs)
```

## Use `LazyOmegaConfigLoader` with `KedroServiceSession`

`KedroServiceSession` loads configuration with the project's `CONFIG_LOADER_CLASS`. We strongly recommend using the experimental [`LazyOmegaConfigLoader`](../configure/caching_configuration.md) with `KedroServiceSession`. It matters most for concurrent runs, such as those of the [HTTP server](./serving.md). It's opt-in: `OmegaConfigLoader` remains the default. Other loaders work, but Kedro can't guarantee that concurrent runs don't interfere with each other.

### Set the loader in `settings.py`

```python
# src/<project_name>/settings.py
from kedro.config import LazyOmegaConfigLoader

CONFIG_LOADER_CLASS = LazyOmegaConfigLoader
CONFIG_LOADER_ARGS = {
    "base_env": "base",
    "default_run_env": "local",
}
```

Keep any other arguments that your project already sets in `CONFIG_LOADER_ARGS`: the lazy loader accepts the same arguments as `OmegaConfigLoader`. If you keep another loader, `KedroServiceSession.create(serving_mode=True)` logs a warning that recommends this change.

Your session code doesn't change: create and run the session as in [Create a `KedroServiceSession`](#create-a-kedroservicesession). The loader changes how and when the session reads and resolves configuration.

### What changes for your runs

|                                  | `LazyOmegaConfigLoader` (recommended)                                                                                                                                                      | Other loaders                                                                                      |
| -------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ | -------------------------------------------------------------------------------------------------- |
| `create()`                       | Reads, validates, and caches all configuration files, including those a run doesn't use. Configuration errors make `create()` fail.                                                        | Reads no configuration.                                                                            |
| Each `run()`                     | Resolves the cached configuration with the run's runtime parameters.                                                                                                                       | Creates a new loader, which reads the files again.                                                 |
| Concurrent runs                  | Resolve their configuration at the same time.                                                                                                                                              | Set up one at a time, from context creation to catalog creation. Nodes still run at the same time. |
| File changes                     | Ignored until you create a new session.                                                                                                                                                    | `OmegaConfigLoader` picks them up in the next run.                                                 |
| Credentials                      | Resolved when the session is created, then reused by every run; see [how to refresh cached configuration](../configure/how_to_cache_configuration.md#how-to-refresh-cached-configuration). | `OmegaConfigLoader` resolves them for each run.                                                    |
| Warning with `serving_mode=True` | None.                                                                                                                                                                                      | Recommends switching to `LazyOmegaConfigLoader`.                                                   |

With other loaders, Kedro tries to limit interference between concurrent runs, but can't guarantee isolation. A process-wide lock covers run setup, not the rest of the run. Configuration resolved elsewhere at the same time, for example by the HTTP server's `GET /snapshot` endpoint, can still leak runtime parameters between runs. Kedro also can't force loaders that don't subclass `OmegaConfigLoader` to reject dataset types selected through runtime parameters; see [dataset type security](./serving.md#dataset-type-security).

!!! warning "Concurrent runs are hard to isolate"

    OmegaConf keeps resolvers such as `runtime_params` in one registry for the whole Python process. If two runs resolve configuration at the same time, one run can use the other's runtime parameters. Kedro protects the configuration that it loads while setting up each run. It can't protect configuration that your code resolves while runs are in progress, for example in Hooks, in nodes, or with a config loader that you create yourself.

    For concurrent runs, use `LazyOmegaConfigLoader` and avoid customising how configuration is loaded. If your code must resolve configuration, make sure it's thread-safe. See [thread safety and resolver isolation](../configure/caching_configuration.md#thread-safety-and-resolver-isolation) for details.

## `bootstrap_project` and `configure_project`

![General overview diagram for KedroSession creation](../meta/images/kedro-session-creation.png)

```mermaid
graph LR
  subgraph Kedro_Startup_Flowchart
    A[bootstrap_project] -->|Read pyproject.toml| B
    A -->|Add project root to sys.path| B[configure_project]
    C[Initialise a session]
    B --> |Read settings.py| C
    B --> |Read pipeline_registry.py| C
  end
```

Both `bootstrap_project` and `configure_project` handle the setup of a Kedro project, but there are subtle differences: `bootstrap_project` is used for project mode, and `configure_project` is used for packaged mode.

Kedro's CLI runs the functions at startup as part of `kedro run` so in most cases you don't need to call these functions. If you want to [interact with a Kedro project programmatically in an interactive session such as Notebook](../integrations-and-plugins/notebooks_and_ipython/kedro_and_notebooks.md#reload_kedro-line-magic), use `%reload_kedro` line magic with Jupyter or IPython.

### `bootstrap_project`

This function uses `configure_project`, and also reads metadata from `pyproject.toml` and adds the project root to `sys.path` so the project can be imported as a Python package. It is typically used to work directly with the source code of a Kedro project.

### `configure_project`

This function reads `settings.py` and `pipeline_registry.py` and registers the configuration before Kedro's run starts. If you have a packaged Kedro project, run `configure_project` before executing your pipeline.

#### `ValueError`: package name not found

> ValueError: Package name not found. Make sure you have configured the project using `bootstrap_project`. This should happen automatically if you are using Kedro command line interface.

If you are using `multiprocessing`, you need to be careful about this. Depending on your Operating System, you may have [different default](https://docs.python.org/3/library/multiprocessing.html#contexts-and-start-methods). If the processes are `spawn`, Python will re-import all the modules in each process and thus you need to run `configure_project` again at the start of the new process. For example, this is how Kedro handles this in `ParallelRunner`:

```python
if multiprocessing.get_start_method() == "spawn" and package_name:
        _bootstrap_subprocess(package_name, logging_config)
```
