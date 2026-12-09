---
description: "Runs LLM evaluation experiments in Kedro pipelines with the experimental Langfuse and Opik datasets."
---

<!-- vale Kedro.headings = NO -->

<!-- vale Kedro.toowordy = NO -->

# How to evaluate LLM pipelines with Langfuse and Opik

<!-- vale Kedro.toowordy = YES -->

<!-- vale Kedro.headings = YES -->

[Langfuse](https://langfuse.com/) and [Opik](https://www.comet.com/docs/opik/) are open-source platforms for tracing, prompt management, and evaluation of LLM applications.
`kedro-datasets` includes experimental datasets for both, so you can declare evaluation items, judge prompts, and tracing clients in the Data Catalog and run experiments as a Kedro pipeline.

This page shows how to build an evaluation pipeline that runs an LLM task over a labelled dataset, scores each result, and publishes the experiment to Langfuse or Opik.
The examples come from the [`kedro-agentic-workflows`](https://github.com/kedro-org/kedro-academy/tree/main/kedro-agentic-workflows) project in Kedro Academy, which evaluates an insurance support intent classifier.

!!! warning

    The Langfuse and Opik datasets live in `kedro_datasets_experimental` and `llm_context_node` is an experimental Kedro API.
    Their interfaces may change between releases. See [experimental features](../about/experimental.md).

## Prerequisites

You will need the following:

- A Kedro project with a pipeline that calls an LLM. The examples build the LLM input with an [LLM context node](../build/llm_context_node.md).
- A Langfuse or Opik account, and its API keys.
- An OpenAI API key, for the LLM under test and the LLM judge.
- `kedro-datasets` 9.5.0 or later, with the extra for your platform:

=== "Langfuse"

    ```bash
    pip install "kedro-datasets[langfuse,langchain-chatopenaidataset]>=9.5.0"
    ```

=== "Opik"

    ```bash
    pip install "kedro-datasets[opik,langchain-chatopenaidataset]>=9.5.0"
    ```

## How the pieces fit together

An evaluation pipeline needs four catalog entries and three kinds of node.

| Catalog entry    | Dataset                                                  | Loads as                                                           |
| ---------------- | -------------------------------------------------------- | ------------------------------------------------------------------ |
| Evaluation items | `langfuse.EvaluationDataset` or `opik.EvaluationDataset` | A Langfuse `DatasetClient` or an `opik.Dataset`                    |
| Judge prompt     | `langfuse.PromptDataset` or `opik.PromptDataset`         | A LangChain `ChatPromptTemplate` (with `mode: langchain`)          |
| Judge LLM        | `langchain.ChatOpenAIDataset`                            | A LangChain `ChatOpenAI` model                                     |
| Tracing client   | `langfuse.TraceDataset` or `opik.TraceDataset`           | A Langfuse client or an `OpikTracer` callback, depending on `mode` |

The nodes do the following:

1. An LLM context node bundles the LLM and prompts under test into an `LLMContext`.
2. Factory nodes return the *task* (a function that runs your LLM on one item) and the *evaluators* (functions that score one result).
3. A final node passes the evaluation items, the task, and the evaluators to the platform's experiment runner.

Langfuse and Opik use different experiment runners and evaluator signatures, so each platform needs its own node functions.
The catalog entry names can stay the same, which lets you keep each platform's configuration in its own Kedro environment.

## Set up credentials

Add your keys to a credentials file. The project template's `.gitignore` already excludes files matching `conf/**/*credentials*`.

```yaml
# conf/base/credentials.yml
openai:
  api_key: "<openai-api-key>"  # replace with your value

langfuse_credentials:
  public_key: "<langfuse-public-key>"  # replace with your value
  secret_key: "<langfuse-secret-key>"  # replace with your value
  # host: "https://cloud.langfuse.com"  # optional, for self-hosted Langfuse

opik_credentials:
  api_key: "<opik-api-key>"  # replace with your value
  workspace: "<opik-workspace>"  # replace with your value
  project_name: "<opik-project-name>"  # replace with your value
```

!!! note

    This example keeps the credentials in `conf/base/` because the Langfuse and Opik configuration lives in separate environments.
    `kedro run --env opik` loads `conf/base/` and `conf/opik/`, but not `conf/local/`.
    See [configuration environments](../configure/configuration_basics.md) for how Kedro layers environments.

## Write the evaluation items

Store the labelled items in a local JSON or YAML file. The evaluation dataset uploads them to the platform when the pipeline runs.

Each item needs an `input`. Add an `expected_output` for the evaluators to score against, and optionally an `id` and a `metadata` dictionary.

```json
[
  {
    "id": "intent_001",
    "input": {
      "question": "How do I submit a claim for a car accident?"
    },
    "expected_output": {
      "intent": "general_question",
      "reason": "User is asking about the process for submitting a claim."
    }
  },
  {
    "id": "intent_002",
    "input": {
      "question": "My car was hit in the parking lot yesterday and the door is damaged."
    },
    "expected_output": {
      "intent": "claim_new",
      "reason": "User reports a new damage incident that should create a claim."
    }
  }
]
```

With `sync_policy: local`, the local file is the source of truth and every load syncs it to the platform.
The `id` controls whether an edited item updates its remote copy or adds a new one:

- **Langfuse** upserts items by `id`. Items without an `id` upload again on every run.
- **Opik** forwards UUID v7 values as IDs and strips any other `id`, such as `intent_001`, before upload. Kedro still uses those IDs to deduplicate the local file. If you edit an item without a UUID v7 `id`, Opik adds a new row and keeps the old one.

Use `sync_policy: remote` to treat the dataset on the platform as the source of truth. In that mode, Kedro does not read the local file.

## Configure the catalog

Write the judge prompt as a JSON list of chat messages. The placeholders become the input variables of the `ChatPromptTemplate`.

```json
[
  {
    "role": "system",
    "content": "You are an expert evaluator for an insurance customer support intent classification system. Score how well the model's explanation justifies the predicted intent, from 1 to 5. If the predicted intent is incorrect, the score must be 1."
  },
  {
    "role": "human",
    "content": "User Question:\n{question}\n\nPredicted Intent:\n{predicted_intent}\n\nModel Explanation:\n{predicted_reason}\n\nExpected Intent:\n{expected_intent}\n\nReference Explanation:\n{expected_reason}"
  }
]
```

Then add the evaluation entries to the catalog of each platform's environment.

=== "Langfuse"

    ```yaml
    # conf/langfuse/catalog_evaluation.yml
    intent_evaluation_data:
      type: kedro_datasets_experimental.langfuse.EvaluationDataset
      dataset_name: evaluations/intent_agent_evaluation
      filepath: data/intent_detection/evaluation/intent_evaluation.json
      sync_policy: local
      credentials: langfuse_credentials

    intent_judge_llm:
      type: langchain.ChatOpenAIDataset
      kwargs:
        model: "gpt-4o"
        temperature: 0.0
      credentials: openai

    intent_judge_prompt:
      type: kedro_datasets_experimental.langfuse.PromptDataset
      filepath: data/intent_detection/evaluation/prompts/intent_judge_llm_prompt.json
      prompt_name: "intent_llm_judge_evaluator_prompt"
      prompt_type: "chat"
      credentials: langfuse_credentials
      sync_policy: local
      mode: langchain

    langfuse_client:
      type: kedro_datasets_experimental.langfuse.TraceDataset
      credentials: langfuse_credentials
      mode: sdk  # returns a Langfuse client for manual tracing
    ```

=== "Opik"

    ```yaml
    # conf/opik/catalog_evaluation.yml
    intent_evaluation_data:
      type: kedro_datasets_experimental.opik.EvaluationDataset
      dataset_name: evaluations/intent_agent_evaluation
      filepath: data/intent_detection/evaluation/intent_evaluation.json
      sync_policy: local
      credentials: opik_credentials

    intent_judge_llm:
      type: langchain.ChatOpenAIDataset
      kwargs:
        model: "gpt-4o"
        temperature: 0.0
      credentials: openai

    intent_judge_prompt:
      type: kedro_datasets_experimental.opik.PromptDataset
      filepath: data/intent_detection/evaluation/prompts/intent_judge_llm_prompt.json
      prompt_name: "intent_llm_judge_evaluator_prompt"
      prompt_type: "chat"
      credentials: opik_credentials
      sync_policy: local
      mode: langchain

    opik_client:
      type: kedro_datasets_experimental.opik.TraceDataset
      credentials: opik_credentials
      mode: langchain  # returns an OpikTracer to pass as a LangChain callback
    ```

The pipeline also needs the LLM and prompt under test, `llm` and `intent_prompt` in these examples. Declare them as you would for any LLM context node.

Declare the LLM context node's output as a `MemoryDataset` with `copy_mode: assign`. By default, `MemoryDataset` deep-copies the data it stores, and the LLM client inside the `LLMContext` can't be deep-copied.

```yaml
# conf/base/catalog.yml
intent_detection_context:
  type: MemoryDataset
  copy_mode: assign
```

Add the two values that name each experiment to `conf/base/parameters.yml`:

```yaml
intent_prompt_version: 1
model_name: "gpt-4o"
```

## Write the evaluation nodes

The evaluators below score two things for each item:

- `intent_accuracy`: 1 if the predicted intent matches the expected intent, otherwise 0.
- `reason_quality`: a 1 to 5 score from an LLM judge on how well the model's reasoning justifies its prediction.

Replace `run_intent_agent` with the call to your own LLM or agent. It receives the `LLMContext` and one question, and returns a dictionary with `intent` and `reason` keys.

=== "Langfuse"

    Langfuse evaluators receive `input`, `output`, and `expected_output` as keyword arguments and return a `langfuse.Evaluation`.
    The task receives each dataset item as the keyword argument `item`.

    ```python
    # src/<package_name>/pipelines/intent_detection_evaluation/nodes.py
    from typing import Any, Callable

    from kedro.pipeline import LLMContext
    from langchain_core.prompts import ChatPromptTemplate
    from langchain_openai import ChatOpenAI
    from langfuse import Evaluation, Langfuse
    from pydantic import BaseModel, Field


    class JudgeScore(BaseModel):
        score: int = Field(description="Integer score between 1 and 5 inclusive.")


    def init_intent_accuracy_evaluator() -> Callable[..., Evaluation]:
        def intent_accuracy_evaluator(*, output, expected_output, **kwargs) -> Evaluation:
            predicted = output.get("intent", "")
            expected = expected_output.get("intent", "")
            return Evaluation(
                name="intent_accuracy",
                value=1 if predicted == expected else 0,
                comment=f"predicted={predicted}, expected={expected}",
            )

        return intent_accuracy_evaluator


    def init_reason_judge_evaluator(
        intent_judge_llm: ChatOpenAI,
        intent_judge_prompt: ChatPromptTemplate,
    ) -> Callable[..., Evaluation]:
        judge = intent_judge_llm.with_structured_output(JudgeScore)

        def reason_judge_evaluator(*, input, output, expected_output, **kwargs) -> Evaluation:
            messages = intent_judge_prompt.format_messages(
                question=input.get("question", ""),
                predicted_intent=output.get("intent", ""),
                predicted_reason=output.get("reason", ""),
                expected_intent=expected_output.get("intent", ""),
                expected_reason=expected_output.get("reason", ""),
            )
            result = judge.invoke(messages)
            return Evaluation(name="reason_quality", value=result.score)

        return reason_judge_evaluator


    def make_intent_detection_task(
        intent_detection_context: LLMContext,
        langfuse_client: Langfuse,
    ) -> Callable[..., dict[str, Any]]:
        def intent_agent_task(*, item, **kwargs) -> dict[str, Any]:
            question = item.input.get("question", "")
            with langfuse_client.start_as_current_observation(
                name="intent_detection_agent",
                as_type="generation",
                input={"question": question},
            ) as generation:
                output = run_intent_agent(intent_detection_context, question)
                generation.update(output=output)
            return output

        return intent_agent_task


    def run_experiment(
        intent_evaluation_data: Any,  # a Langfuse DatasetClient
        intent_agent_task: Callable,
        intent_accuracy_evaluator: Callable,
        reason_judge_evaluator: Callable,
        intent_prompt_version: int,
        model_name: str,
    ) -> None:
        intent_evaluation_data.run_experiment(
            name=f"intent_prompt_v{intent_prompt_version}_model_{model_name}",
            task=intent_agent_task,
            evaluators=[intent_accuracy_evaluator, reason_judge_evaluator],
            metadata={"prompt_version": intent_prompt_version, "model_name": model_name},
        )
    ```

=== "Opik"

    Opik evaluators receive `dataset_item` and `task_outputs` and return a `ScoreResult`.
    The task receives each dataset item as a dictionary. `opik.evaluation.evaluate()` runs the experiment.

    ```python
    # src/<package_name>/pipelines/intent_detection_evaluation_opik/nodes.py
    from typing import Any, Callable

    from kedro.pipeline import LLMContext
    from langchain_core.prompts import ChatPromptTemplate
    from langchain_openai import ChatOpenAI
    from opik import Dataset
    from opik.evaluation import evaluate
    from opik.evaluation.metrics.score_result import ScoreResult
    from pydantic import BaseModel, Field


    class JudgeScore(BaseModel):
        score: int = Field(description="Integer score between 1 and 5 inclusive.")


    def init_intent_accuracy_evaluator() -> Callable[..., ScoreResult]:
        def intent_accuracy_evaluator(dataset_item, task_outputs, **kwargs) -> ScoreResult:
            predicted = task_outputs.get("intent", "")
            expected = dataset_item.get("expected_output", {}).get("intent", "")
            return ScoreResult(
                name="intent_accuracy",
                value=1.0 if predicted == expected else 0.0,
                reason=f"predicted={predicted}, expected={expected}",
            )

        return intent_accuracy_evaluator


    def init_reason_judge_evaluator(
        intent_judge_llm: ChatOpenAI,
        intent_judge_prompt: ChatPromptTemplate,
    ) -> Callable[..., ScoreResult]:
        judge = intent_judge_llm.with_structured_output(JudgeScore)

        def reason_judge_evaluator(dataset_item, task_outputs, **kwargs) -> ScoreResult:
            input_ = dataset_item.get("input", {})
            expected_output = dataset_item.get("expected_output", {})
            messages = intent_judge_prompt.format_messages(
                question=input_.get("question", ""),
                predicted_intent=task_outputs.get("intent", ""),
                predicted_reason=task_outputs.get("reason", ""),
                expected_intent=expected_output.get("intent", ""),
                expected_reason=expected_output.get("reason", ""),
            )
            result = judge.invoke(messages)
            return ScoreResult(name="reason_quality", value=float(result.score))

        return reason_judge_evaluator


    def make_intent_detection_task(
        intent_detection_context: LLMContext,
        opik_client: Any,
    ) -> Callable[[dict[str, Any]], dict[str, Any]]:
        def intent_agent_task(dataset_item: dict[str, Any]) -> dict[str, Any]:
            question = dataset_item.get("input", {}).get("question", "")
            # Pass opik_client (an OpikTracer) as a LangChain callback to trace the call
            return run_intent_agent(
                intent_detection_context, question, callbacks=[opik_client]
            )

        return intent_agent_task


    def run_experiment(
        intent_evaluation_data: Dataset,
        intent_agent_task: Callable,
        intent_accuracy_evaluator: Callable,
        reason_judge_evaluator: Callable,
        intent_prompt_version: int,
        model_name: str,
    ) -> None:
        evaluate(
            dataset=intent_evaluation_data,
            task=intent_agent_task,
            scoring_functions=[intent_accuracy_evaluator, reason_judge_evaluator],
            experiment_name=f"intent_prompt_v{intent_prompt_version}_model_{model_name}",
            experiment_config={"prompt_version": intent_prompt_version, "model_name": model_name},
        )
    ```

The evaluators in the Kedro Academy example also catch judge failures, so one failed judge call does not stop the whole experiment.

## Create the pipeline

Wire the nodes into a pipeline. The Langfuse and Opik pipelines have the same shape. They differ in the tracing client's dataset name and the node module.

```python
# src/<package_name>/pipelines/intent_detection_evaluation/pipeline.py
from kedro.pipeline import Pipeline, llm_context_node, node, pipeline

from .nodes import (
    init_intent_accuracy_evaluator,
    init_reason_judge_evaluator,
    make_intent_detection_task,
    run_experiment,
)


def create_pipeline(**kwargs) -> Pipeline:
    return pipeline(
        [
            llm_context_node(
                name="intent_agent_context_node",
                outputs="intent_detection_context",
                llm="llm",
                prompts=["intent_prompt"],
            ),
            node(
                func=init_intent_accuracy_evaluator,
                inputs=None,
                outputs="intent_accuracy_evaluator",
                name="init_intent_accuracy_evaluator_node",
            ),
            node(
                func=init_reason_judge_evaluator,
                inputs=["intent_judge_llm", "intent_judge_prompt"],
                outputs="reason_judge_evaluator",
                name="init_reason_judge_evaluator_node",
            ),
            node(
                func=make_intent_detection_task,
                inputs=["intent_detection_context", "langfuse_client"],  # "opik_client" for Opik
                outputs="intent_agent_task",
                name="make_intent_detection_task_node",
            ),
            node(
                func=run_experiment,
                inputs=[
                    "intent_evaluation_data",
                    "intent_agent_task",
                    "intent_accuracy_evaluator",
                    "reason_judge_evaluator",
                    "params:intent_prompt_version",
                    "params:model_name",
                ],
                outputs=None,
                name="run_intent_experiment_node",
            ),
        ]
    )
```

If you register both pipelines in the same project, keep them out of the `__default__` pipeline. They declare the same dataset names, so Kedro can't combine them into one pipeline.

Leave them out by name rather than looking up the other pipelines with `pipelines["<name>"]`. When you run `kedro run --pipelines <name>`, `find_pipelines()` returns the requested pipeline and no others, so a lookup by any other name raises a `KeyError`.

```python
# src/<package_name>/pipeline_registry.py
from kedro.framework.project import find_pipelines
from kedro.pipeline import Pipeline

EVALUATION_PIPELINES = {"intent_detection_evaluation", "intent_detection_evaluation_opik"}


def register_pipelines() -> dict[str, Pipeline]:
    pipelines = find_pipelines()
    pipelines["__default__"] = sum(
        (p for name, p in pipelines.items() if name not in EVALUATION_PIPELINES),
        start=Pipeline([]),
    )
    return pipelines
```

## Run the evaluation

Run the pipeline in the environment that holds its platform's catalog:

=== "Langfuse"

    ```bash
    kedro run --pipelines intent_detection_evaluation --env langfuse --params intent_prompt_version=1,model_name=gpt-4o
    ```

=== "Opik"

    ```bash
    kedro run --pipelines intent_detection_evaluation_opik --env opik --params intent_prompt_version=1,model_name=gpt-4o
    ```

Each run publishes an experiment named after the parameters, such as `intent_prompt_v1_model_gpt-4o`.
Open the dataset in the Langfuse or Opik UI to see the scores and traces for each item, and to compare experiments.

`model_name` and `intent_prompt_version` label the experiment, but don't change what runs. To test another model or prompt version, change what the `llm` and `intent_prompt` entries load as well.
The Kedro Academy example does this with [runtime parameters](../configure/how_to_use_parameters_and_credentials.md), for example `model: ${runtime_params:model_name, gpt-4o}` in the `llm` entry.

!!! tip

    Set `default_run_env` in `settings.py` to make one platform the default, so `kedro run` uses it without `--env`.
    The Kedro Academy example sets `"default_run_env": "langfuse"` in `CONFIG_LOADER_ARGS`.

## Further reading

- [`kedro-agentic-workflows`](https://github.com/kedro-org/kedro-academy/tree/main/kedro-agentic-workflows): the full example, with agents, tracing, prompt versioning, and notebooks for both platforms.
- [LLM context nodes](../build/llm_context_node.md)
- [Langfuse experiments documentation](https://langfuse.com/docs/evaluation/experiments/experiments-via-sdk)
- [Opik evaluation documentation](https://www.comet.com/docs/opik/evaluation/advanced/evaluate_your_llm)
- `kedro-datasets` API reference: [`langfuse.EvaluationDataset`](https://docs.kedro.org/projects/kedro-datasets/en/stable/api/kedro_datasets_experimental/langfuse.EvaluationDataset/), [`langfuse.PromptDataset`](https://docs.kedro.org/projects/kedro-datasets/en/stable/api/kedro_datasets_experimental/langfuse.PromptDataset/), [`langfuse.TraceDataset`](https://docs.kedro.org/projects/kedro-datasets/en/stable/api/kedro_datasets_experimental/langfuse.TraceDataset/), [`opik.EvaluationDataset`](https://docs.kedro.org/projects/kedro-datasets/en/stable/api/kedro_datasets_experimental/opik.EvaluationDataset/), [`opik.PromptDataset`](https://docs.kedro.org/projects/kedro-datasets/en/stable/api/kedro_datasets_experimental/opik.PromptDataset/), and [`opik.TraceDataset`](https://docs.kedro.org/projects/kedro-datasets/en/stable/api/kedro_datasets_experimental/opik.TraceDataset/)
