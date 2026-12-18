"""
Utilities for constructing an `LLMContext` inside a Kedro pipeline.

This module provides:

- A `tool()` builder for declaring tool constructors and their Kedro inputs.
- An `llm_context_node()` helper that creates a Kedro node which assembles:
  - an LLM instance,
  - prompt datasets,
  - dynamically built tool objects.

All datasets required by the context (LLM, prompts, tool inputs) are validated
and loaded by Kedro before the node runs. Tools are instantiated at execution
time and automatically assigned readable names based on the returned objects.
"""

import keyword
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any, NamedTuple, TypeVar

from .node import Node
from .preview_contract import PreviewPayload

T = TypeVar("T")


class _ToolConfig(NamedTuple):
    """Configuration for a tool builder.

    This stores:
    - the builder function (`func`) that constructs a tool object
    - the Kedro inputs (`inputs`) required by that builder
    - the mapping of builder argument names to those inputs (`arguments`).
      If it is not given, each input is passed as the argument named after
      the input without the `params:` prefix.
    """

    func: Callable[..., object]
    inputs: Sequence[str]
    arguments: dict[str, str] | None = None


def _tool_arguments(config: _ToolConfig) -> dict[str, str]:
    """Return the mapping of builder argument names to Kedro inputs."""
    if config.arguments is not None:
        return config.arguments
    return {inp.removeprefix("params:"): inp for inp in config.inputs}


def _is_argument_name(name: str) -> bool:
    return name.isidentifier() and not keyword.iskeyword(name)


def tool(func: Callable[..., T], *inputs: str, **named_inputs: str) -> _ToolConfig:
    """
    Create a `_ToolConfig` definition for a tool builder.

    Args:
        func: A callable that constructs and returns a tool object.
            Its name will *not* define the tool name; the name is derived from
            the returned object when the tool is instantiated.
        *inputs: Kedro dataset names (including params:* entries) required by `func`.
            Each one is passed to `func` as the keyword argument named after
            the input without the `params:` prefix, so `"params:max_matches"`
            is passed as `max_matches`.
        **named_inputs: Kedro dataset names keyed by the `func` argument they
            are passed to, for inputs whose name is not a valid argument name,
            such as `top_k="params:retrieval.top_k"` or `docs="rag.docs"`.

    Returns:
        A configuration object used by ``llm_context_node`` to construct tools
        at execution time

    Raises:
        ValueError: If an argument name is not valid, such as a positional
            input that still contains a dot once `params:` is removed, or a
            Python keyword such as `class`, or if two inputs are passed to the
            same argument.

    Example:
    ```python
    tool(build_lookup_docs, "docs", max_matches="params:retrieval.max_matches")
    ```
    """
    func_name = getattr(func, "__name__", repr(func))
    arguments: dict[str, str] = {}
    for inp in inputs:
        arg = inp.removeprefix("params:")
        if not _is_argument_name(arg):
            raise ValueError(
                f"Tool input '{inp}' of '{func_name}' is not a valid argument "
                f"name. Pass it as a keyword argument naming the builder "
                f"argument instead, for example "
                f"tool({func_name}, <argument>='{inp}')."
            )
        if arg in arguments and arguments[arg] != inp:
            raise ValueError(
                f"Tool inputs '{arguments[arg]}' and '{inp}' of '{func_name}' "
                f"are both passed to the argument '{arg}'."
            )
        arguments[arg] = inp
    for arg, inp in named_inputs.items():
        if not _is_argument_name(arg):
            raise ValueError(
                f"'{arg}' is not a valid argument name for tool input '{inp}' "
                f"of '{func_name}'."
            )
        if arg in arguments:
            raise ValueError(
                f"Tool inputs '{arguments[arg]}' and '{inp}' of '{func_name}' "
                f"are both passed to the argument '{arg}'."
            )
        arguments[arg] = inp
    return _ToolConfig(
        func=func, inputs=[*inputs, *named_inputs.values()], arguments=arguments
    )


@dataclass
class LLMContext:
    """
    Runtime context passed to an LLM execution step.

    Args:
        context_id: Logical identifier for the context (usually the node name).
        llm: The LLM or LLM wrapper loaded by Kedro.
        prompts: A mapping of prompt dataset names → prompt content.
        tools: A mapping of tool names to instantiated tool objects.
            Tool names are automatically derived from each built tool object.
    """

    context_id: str
    llm: object
    prompts: dict[str, Any] = field(default_factory=dict)
    tools: dict[str, object] = field(default_factory=dict)


def _get_tool_name(obj: object) -> str:
    """Return a human-friendly default name for a built tool object.

    Name resolution priority:
    1. `obj.__name__` (functions, classes)
    2. `obj.name` attribute
    3. concrete class name (`type(obj).__name__`)
    """
    if hasattr(obj, "__name__"):
        return str(obj.__name__)

    if hasattr(obj, "name"):
        return str(obj.name)

    return type(obj).__name__


def _normalize_outputs(outputs: str | list[str] | dict[str, str]) -> str:
    """Return a deterministic string representation of node outputs."""
    if isinstance(outputs, str):
        return outputs
    if isinstance(outputs, list):
        return "__".join(outputs)
    if isinstance(outputs, dict):
        # use values (dataset names), not function output keys
        return "__".join(outputs.values())
    return str(outputs)


class LLMContextNode(Node):
    """
    A Kedro Node that constructs an `LLMContext` at execution time.

    This node assembles a runtime context consisting of:

    - an LLM instance loaded by Kedro,
    - one or more prompt datasets,
    - optionally, dynamically constructed tool objects.

    All required datasets (LLM, prompts, tool inputs) are validated and loaded
    by Kedro before execution. Tools are instantiated during node execution
    and assigned readable names derived from the returned tool objects.

    Example:
    ```python
    LLMContextNode(
        name="response_agent_context_node",
        outputs="response_generation_context",
        llm="llm",
        prompts=["tool_prompt", "response_prompt"],
        tools=[
            tool(build_get_user_claims, "db_engine"),
            tool(build_lookup_docs, "docs", "params:docs_matches"),
            tool(build_create_claim, "db_engine"),
        ],
    )
    ```
    """

    def __init__(  # noqa: PLR0913
        self,
        *,
        outputs: str,
        llm: str,
        prompts: list[str],
        tools: list[_ToolConfig] | None = None,
        name: str | None = None,
        tags: str | Iterable[str] | None = None,
        confirms: str | list[str] | None = None,
        namespace: str | None = None,
        preview_fn: Callable[..., PreviewPayload] | None = None,
    ):
        """Create an LLMContextNode.

        Args:
            outputs: Name of the output dataset that will receive the `LLMContext`.
            llm: Name of the Kedro dataset containing the LLM instance.
            prompts: List of dataset names containing prompt content.
            tools: Optional list of tool configurations created via `tool(...)`.
            name: Optional node name; also used as the logical context identifier.
            tags: Optional set of tags to be applied to the node.
            confirms: Optional name or the list of the names of the datasets
                that should be confirmed.
            namespace: Optional node namespace.
            preview_fn: Optional preview function that returns one of the valid
                preview types (TextPreview, MermaidPreview, ImagePreview, or CustomPreview).
                This is an experimental feature.
        """
        inputs = {"llm": llm}

        # Add prompts as validated inputs
        for p in prompts:
            inputs[p] = p

        # Add tool inputs (datasets + params)
        for t in tools or []:
            for inp in _tool_arguments(t).values():
                inputs[inp] = inp

        def construct_context(llm: object, **kwargs: dict[str, Any]) -> LLMContext:
            """Node execution function.

            Collects prompt values, instantiates tools using their declared
            inputs, and returns an `LLMContext`.
            """
            # Collect prompts
            prompts_dict = {p: kwargs[p] for p in prompts}

            # Build tools
            built_tools = {}
            for t in tools or []:
                tool_inputs = {
                    arg: kwargs[inp] for arg, inp in _tool_arguments(t).items()
                }
                built_tool = t.func(**tool_inputs)
                built_tools[_get_tool_name(built_tool)] = built_tool

            return LLMContext(
                context_id=name or f"llm_context_node__{_normalize_outputs(outputs)}",
                llm=llm,
                prompts=prompts_dict,
                tools=built_tools,
            )

        # call the Node constructor with required arguments
        super().__init__(
            func=construct_context,
            inputs=inputs,
            outputs=outputs,
            name=name,
            tags=tags,
            confirms=confirms,
            namespace=namespace,
            preview_fn=preview_fn,
        )


def llm_context_node(  # noqa: PLR0913
    *,
    outputs: str,
    llm: str,
    prompts: list[str],
    tools: list[_ToolConfig] | None = None,
    name: str | None = None,
    tags: str | Iterable[str] | None = None,
    confirms: str | list[str] | None = None,
    namespace: str | None = None,
    preview_fn: Callable[..., PreviewPayload] | None = None,
) -> Node:
    """
    Create a Kedro node that builds an `LLMContext` at runtime.

    This is a convenience wrapper around `LLMContextNode` that mirrors
    the standard functional node construction style used in Kedro pipelines.

    Args:
        outputs: Name of the output dataset that will receive the `LLMContext`.
        llm: Name of the Kedro dataset containing the LLM instance.
        prompts: List of dataset names containing prompt content.
        tools: Optional list of tool configurations created via `tool(...)`.
            Each tool declares the Kedro inputs required to construct it.
        name: Optional node name; also used as the logical context identifier.
        tags: Optional set of tags to be applied to the node.
        confirms: Optional name or the list of the names of the datasets
            that should be confirmed.
        namespace: Optional node namespace.
        preview_fn: Optional preview function that returns one of the valid
            preview types (TextPreview, MermaidPreview, ImagePreview, or CustomPreview).
            This is an experimental feature.

    Returns:
        A Kedro Node that loads all declared datasets, instantiates tools,
        collects prompt values, and returns an `LLMContext`.

    Example:
    ```python
    llm_context_node(
        name="response_agent_context_node",
        outputs="response_generation_context",
        llm="llm",
        prompts=["tool_prompt", "response_prompt"],
        tools=[
            tool(build_get_user_claims, "db_engine"),
            tool(build_lookup_docs, "docs", "params:docs_matches"),
            tool(build_create_claim, "db_engine"),
        ],
    )
    ```
    """
    return LLMContextNode(
        outputs=outputs,
        llm=llm,
        prompts=prompts,
        tools=tools,
        name=name,
        tags=tags,
        confirms=confirms,
        namespace=namespace,
        preview_fn=preview_fn,
    )
