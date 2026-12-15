"""This module provides user-friendly functions for creating nodes as parts
of Kedro pipelines.
"""

from __future__ import annotations

import copy
import hashlib
import inspect
import logging
import re
import warnings
from collections import Counter
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from functools import cached_property, partial
from typing import TYPE_CHECKING, Any
from warnings import warn

from more_itertools import spy, unzip

from kedro.utils import KedroExperimentalWarning

from .transcoding import _strip_transcoding

if TYPE_CHECKING:
    from collections.abc import Callable, Generator, Iterable

    from kedro.pipeline.preview_contract import PreviewPayload


@dataclass
class GroupedNodes:
    """Represents a logical group of nodes, typically by namespace
    or a custom grouping. A group can also consist of a single node.
    This is used to support deployment—for example, by executing
    the entire group in a single container run.
    """

    name: str
    type: str  # "namespace" or "nodes"
    nodes: list[str] = field(default_factory=list)
    dependencies: list[str] = field(default_factory=list)


class Node:
    """``Node`` is an auxiliary class facilitating the operations required to
    run user-provided functions as part of Kedro pipelines.
    """

    def __init__(  # noqa: PLR0913, PLR0912
        self,
        func: Callable,
        inputs: str | list[str] | dict[str, str] | None,
        outputs: str | list[str] | dict[str, str] | None,
        *,
        name: str | None = None,
        tags: str | Iterable[str] | None = None,
        confirms: str | list[str] | None = None,
        namespace: str | None = None,
        preview_fn: Callable[..., PreviewPayload] | None = None,
    ):
        """Create a node in the pipeline by providing a function to be called
        along with variable names for inputs and/or outputs.

        Args:
            func: A function that corresponds to the node logic.
                The function should have at least one input or output.
            inputs: The name or the list of the names of variables used as
                inputs to the function. The number of names should match
                the number of arguments in the definition of the provided
                function. When dict[str, str] is provided, variable names
                will be mapped to function argument names.
                Prefix a name with ``**`` (for example ``"**params:model_params"``)
                to unpack the mapping it loads into keyword arguments of the
                function. Kedro checks the unpacked keys when the node runs.
                Unpacking is not supported when ``inputs`` is a dictionary.
            outputs: The name or the list of the names of variables used
                as outputs of the function. The number of names should match
                the number of outputs returned by the provided function.
                When dict[str, str] is provided, variable names will be mapped
                to the named outputs the function returns.
            name: Optional node name to be used when displaying the node in
                logs or any other visualisations. Valid node name must contain
                only letters, digits, hyphens, underscores and/or fullstops.
            tags: Optional set of tags to be applied to the node. Valid node tag must
                contain only letters, digits, hyphens, underscores and/or fullstops.
            confirms: Optional name or the list of the names of the datasets
                that should be confirmed. This will result in calling
                ``confirm()`` method of the corresponding dataset instance.
                Specified dataset names do not necessarily need to be present
                in the node ``inputs`` or ``outputs``.
            namespace: Optional node namespace.
            preview_fn: Optional preview function that returns one of the valid
                preview types (TextPreview, MermaidPreview, ImagePreview, or CustomPreview).
                This is an experimental feature.

        Raises:
            ValueError: Raised in the following cases:
                a) When the provided arguments do not conform to
                the format suggested by the type hint of the argument.
                b) When the node produces multiple outputs with the same name.
                c) When an input has the same name as an output.
                d) When the given node name violates the requirements:
                it must contain only letters, digits, hyphens, underscores
                and/or fullstops.
                e) When an input with the ``**`` unpacking prefix is used in
                dict-form inputs.
                f) When the name after the ``**`` prefix is empty, starts with
                whitespace or starts with ``*``.
                g) When an output or a confirmed dataset name starts with ``**``,
                which is only valid for inputs.

        """
        if not callable(func):
            raise ValueError(
                _node_error_message(
                    f"first argument must be a function, not '{type(func).__name__}'."
                )
            )

        if inputs and not isinstance(inputs, (list | dict | str)):
            raise ValueError(
                _node_error_message(
                    f"'inputs' type must be one of [String, List, Dict, None], "
                    f"not '{type(inputs).__name__}'."
                )
            )

        for _input in _to_list(inputs):
            if not isinstance(_input, str):
                raise ValueError(
                    _node_error_message(
                        f"names of variables used as inputs to the function "
                        f"must be of 'String' type, but {_input} from {inputs} "
                        f"is '{type(_input)}'."
                    )
                )
            if _is_unpacking(_input):
                if isinstance(inputs, dict):
                    raise ValueError(
                        _node_error_message(
                            "unpacking inputs with the '**' prefix are not "
                            "supported in dict-form inputs."
                        )
                    )
                unpacked_name = _strip_unpacking_prefix(_input)
                if (
                    not unpacked_name
                    or unpacked_name[0].isspace()
                    or unpacked_name.startswith("*")
                ):
                    raise ValueError(
                        f"Unpacking input '{_input}' must name a dataset directly "
                        f"after '{_UNPACKING_PREFIX}', without whitespace or "
                        "further '*' characters."
                    )
            _node_dataset_name_validation(_strip_unpacking_prefix(_input), namespace)

        if outputs and not isinstance(outputs, (list | dict | str)):
            raise ValueError(
                _node_error_message(
                    f"'outputs' type must be one of [String, List, Dict, None], "
                    f"not '{type(outputs).__name__}'."
                )
            )

        for _output in _to_list(outputs):
            if not isinstance(_output, str):
                raise ValueError(
                    _node_error_message(
                        f"names of variables used as outputs of the function "
                        f"must be of 'String' type, but {_output} from {outputs} "
                        f"is '{type(_output)}'."
                    )
                )
            if _is_unpacking(_output):
                raise ValueError(
                    _node_error_message(
                        f"output '{_output}' must not start with "
                        f"'{_UNPACKING_PREFIX}', which is only valid for inputs."
                    )
                )
            _node_dataset_name_validation(_output, namespace)

        if not inputs and not outputs:
            raise ValueError(
                _node_error_message("it must have some 'inputs' or 'outputs'.")
            )

        self._validate_inputs(func, inputs)

        self._func = func
        self._inputs = inputs
        # The type of _outputs is picked up as possibly being None, however the checks above prevent that
        # ever being the case. Mypy doesn't get that though, so it complains about the assignment of outputs to
        # _outputs with different types.
        self._outputs: str | list[str] | dict[str, str] = outputs  # type: ignore[assignment]
        if name and not re.match(r"[\w\.-]+$", name):
            raise ValueError(
                f"'{name}' is not a valid node name. It must contain only "
                f"letters, digits, hyphens, underscores and/or fullstops."
            )
        self._name = name
        self._namespace = namespace
        self._tags = set(_to_list(tags))
        for tag in self._tags:
            if not re.match(r"[\w\.-]+$", tag):
                raise ValueError(
                    f"'{tag}' is not a valid node tag. It must contain only "
                    f"letters, digits, hyphens, underscores and/or fullstops."
                )

        self._validate_unique_outputs()
        self._validate_inputs_dif_than_outputs()
        for confirmed in _to_list(confirms):
            if _is_unpacking(confirmed):
                raise ValueError(
                    _node_error_message(
                        f"confirmed dataset '{confirmed}' must not start with "
                        f"'{_UNPACKING_PREFIX}', which is only valid for inputs."
                    )
                )
        self._confirms = confirms

        if preview_fn:
            if not callable(preview_fn):
                raise ValueError(
                    _node_error_message(
                        f"preview_fn must be a function, not '{type(preview_fn).__name__}'."
                    )
                )
            if not getattr(Node, "__preview_fn_warned__", False):
                warn(
                    "The 'preview_fn' feature is experimental and may change in future versions.",
                    category=KedroExperimentalWarning,
                    stacklevel=2,
                )
                setattr(Node, "__preview_fn_warned__", True)

        self._preview_fn = preview_fn

    def _copy(self, **overwrite_params: Any) -> Node:
        """
        Helper function to copy the node, replacing some values.
        """
        params = {
            "func": self._func,
            "inputs": self._inputs,
            "outputs": self._outputs,
            "name": self._name,
            "namespace": self._namespace,
            "tags": self._tags,
            "confirms": self._confirms,
            "preview_fn": self._preview_fn,
        }
        params.update(overwrite_params)
        return Node(**params)  # type: ignore[arg-type]

    @property
    def _logger(self) -> logging.Logger:
        return logging.getLogger(__name__)

    @cached_property
    def _unique_key(self) -> tuple[Any, Any] | Any | tuple:
        def hashable(value: Any) -> tuple[Any, Any] | Any | tuple:
            if isinstance(value, dict):
                # we sort it because a node with inputs/outputs
                # {"arg1": "a", "arg2": "b"} is equivalent to
                # a node with inputs/outputs {"arg2": "b", "arg1": "a"}
                return tuple(sorted(value.items()))
            if isinstance(value, list):
                return tuple(value)
            return value

        return self.name, hashable(self._inputs), hashable(self._outputs)

    def __eq__(self, other: Any) -> bool:
        if not isinstance(other, Node):
            return NotImplemented
        return self._unique_key == other._unique_key

    def __lt__(self, other: Any) -> bool:
        if not isinstance(other, Node):
            return NotImplemented
        return self._unique_key < other._unique_key

    def __hash__(self) -> int:
        return hash(self._unique_key)

    def __str__(self) -> str:
        def _set_to_str(xset: set | list[str]) -> str:
            return f"[{';'.join(xset)}]"

        out_str = _set_to_str(self.outputs) if self._outputs else "None"
        # Keep the "**" prefix of unpacked inputs, so logs and errors show them
        in_names = (
            self.inputs if isinstance(self._inputs, dict) else _to_list(self._inputs)
        )
        in_str = _set_to_str(in_names) if self._inputs else "None"

        prefix = self._name + ": " if self._name else ""
        return prefix + f"{self._func_name}({in_str}) -> {out_str}"

    def __repr__(self) -> str:  # pragma: no cover
        return (
            f"Node({self._func_name}, {self._inputs!r}, {self._outputs!r}, "
            f"{self._name!r})"
        )

    def __call__(self, **kwargs: Any) -> dict[str, Any]:
        return self.run(inputs=kwargs)

    @property
    def _func_name(self) -> str:
        name = _get_readable_func_name(self._func)
        if isinstance(self._func, partial) and not hasattr(self._func, "__name__"):
            warn(
                f"The node producing outputs '{self.outputs}' is made from a 'partial' function. "
                f"Partial functions do not have a '__name__' attribute: consider using "
                f"'functools.update_wrapper' for better log messages."
            )
        return name

    @property
    def func(self) -> Callable:
        """Exposes the underlying function of the node.

        Returns:
           Return the underlying function of the node.
        """
        return self._func

    @func.setter
    def func(self, func: Callable) -> None:
        """Sets the underlying function of the node.
        Useful if user wants to decorate the function in a node's Hook implementation.

        Args:
            func: The new function for node's execution.
        """
        self._func = func

        del self.inputs  # clear cached inputs

    @property
    def tags(self) -> set[str]:
        """Return the tags assigned to the node.

        Returns:
            Return the set of all assigned tags to the node.

        """
        return set(self._tags)

    def tag(self, tags: str | Iterable[str]) -> Node:
        """Create a new ``Node`` which is an exact copy of the current one,
            but with more tags added to it.

        Args:
            tags: The tags to be added to the new node.

        Returns:
            A copy of the current ``Node`` object with the tags added.

        """
        return self._copy(tags=self.tags | set(_to_list(tags)))

    @property
    def name(self) -> str:
        """Node's name.

        Returns:
            Node's name if provided or the name of its function.
        """
        node_name = self._name or self._set_unique_name()
        if self.namespace:
            return f"{self.namespace}.{node_name}"
        return node_name

    def _set_unique_name(self) -> str:
        """Set a unique name for the node."""
        func_name = _get_readable_func_name(self._func)
        if isinstance(self._func, partial):
            base = f"partial({func_name})"  # Use the original callable's name
            key = f"{base}|{self.inputs}|{self.outputs}"
        else:
            base = func_name
            key = f"{self._func.__module__}.{func_name}|{self.inputs}|{self.outputs}"

        suffix = hashlib.sha256(key.encode()).hexdigest()[:8]
        return f"{base}__{suffix}"

    @property
    def short_name(self) -> str:
        """Node's name.

        Returns:
            Returns a short, user-friendly name that is not guaranteed to be unique.
            The namespace is stripped out of the node name.
        """
        if self._name:
            return self._name

        return self._func_name.replace("_", " ").title()

    @property
    def namespace(self) -> str | None:
        """Node's namespace.

        Returns:
            String representing node's namespace, typically from outer to inner scopes.
        """
        return self._namespace

    @cached_property
    def namespace_prefixes(self) -> list[str]:
        """Return all hierarchical prefixes of the node's namespace.

        Returns:
            A list of namespace prefixes, from shortest to longest.
            For example, a namespace 'a.b.c' would return ['a', 'a.b', 'a.b.c'].
            If the node has no namespace, returns an empty list.
        """
        return list(self._enumerate_namespaces())

    def _enumerate_namespaces(self) -> Generator[str]:
        parts = (self._namespace or "").split(".")
        prefix = ""
        for p in parts:
            prefix += p
            yield prefix
            prefix += "."

    @cached_property
    def inputs(self) -> list[str]:
        """Return node inputs as a list, in the order required to bind them properly to
        the node's function.

        Returns:
            Node input names as a list. Unpacked inputs are returned as plain
            dataset names, without the ``**`` prefix.

        """
        if isinstance(self._inputs, dict):
            return _dict_inputs_to_list(self._func, self._inputs)
        return [_strip_unpacking_prefix(name) for name in _to_list(self._inputs)]

    @property
    def outputs(self) -> list[str]:
        """Return node outputs as a list preserving the original order
            if possible.

        Returns:
            Node output names as a list.

        """
        return _to_list(self._outputs)

    @property
    def confirms(self) -> list[str]:
        """Return dataset names to confirm as a list.

        Returns:
            Dataset names to confirm as a list.
        """
        return _to_list(self._confirms)

    def preview(self) -> PreviewPayload | None:
        """Execute the preview function if available and validate its return type.

        Returns:
            A preview payload (one of TextPreview, MermaidPreview, ImagePreview,
                or CustomPreview) if preview_fn is set, None otherwise.

        Raises:
            ValueError: If the preview function does not return one of the valid
                preview types.

        Examples:
            ```python
            from kedro.pipeline.preview_contract import (
                MermaidPreview,
                ImagePreview,
            )

            # Define your preview methods


            # Example 1: Mermaid diagram
            def preview_pipeline_flow() -> MermaidPreview:
                steps = ["Load", "Validate", "Transform", "Save"]
                mermaid = "graph LR\\n"
                for i, step in enumerate(steps):
                    if i < len(steps) - 1:
                        mermaid += f"    {step} --> {steps[i + 1]}\\n"

                return MermaidPreview(content=mermaid)


            # Example 2: Image preview (URL or data URI)
            def preview_image() -> ImagePreview:
                return ImagePreview(
                    content="https://example.com/chart.png",
                    # or use data URI: "data:image/png;base64,iVBORw0KGgo..."
                )


            # Define your node which uses the preview_fn
            my_node = node(
                func=process_data,
                inputs="raw_data",
                outputs="processed_data",
                preview_fn=your_preview_function,
            )

            # Receive the preview payload
            payload = my_node.preview()

            # Serialize for frontend/API use:
            json_dict = payload.to_dict()  # Returns JSONObject
            ```
        """
        if not self._preview_fn:
            return None

        result = self._preview_fn()

        # Import the specific preview classes for isinstance check
        from kedro.pipeline.preview_contract import (
            CustomPreview,
            ImagePreview,
            MermaidPreview,
            TextPreview,
        )

        valid_types = (
            TextPreview,
            MermaidPreview,
            ImagePreview,
            CustomPreview,
        )

        if not isinstance(result, valid_types):
            raise ValueError(
                f"preview_fn must return one of the valid preview types "
                f"(TextPreview, MermaidPreview, ImagePreview, or CustomPreview), "
                f"but got '{type(result).__name__}' instead."
            )

        return result

    def run(self, inputs: dict[str, Any] | None = None) -> dict[str, Any]:
        """Run this node using the provided inputs and return its results
        in a dictionary.

        Args:
            inputs: Dictionary of inputs as specified at the creation of
                the node.

        Raises:
            ValueError: In the following cases:
                a) The node function inputs are incompatible with the node
                input definition.
                Example 1: node definition input is a list of 2
                DataFrames, whereas only 1 was provided or 2 different ones
                were provided.
                b) The node function outputs are incompatible with the node
                output definition.
                Example 1: node function definition is a dictionary,
                whereas function returns a list.
                Example 2: node definition output is a list of 5
                strings, whereas the function returns a list of 4 objects.
            TypeError: When an unpacked input does not load a mapping, or its
                keys duplicate other keyword arguments or do not match the
                function arguments.
            Exception: Any exception thrown during execution of the node.

        Returns:
            All produced node outputs are returned in a dictionary, where the
            keys are defined by the node outputs.

        """
        self._logger.info("Running node: %s", str(self), extra={"markup": False})

        outputs = None

        if not (inputs is None or isinstance(inputs, dict)):
            raise ValueError(
                f"Node.run() expects a dictionary or None, "
                f"but got {type(inputs)} instead"
            )

        try:
            inputs = {} if inputs is None else inputs
            if not self._inputs:
                outputs = self._run_with_no_inputs(inputs)
            elif isinstance(self._inputs, str):
                outputs = self._run_with_one_input(inputs, self._inputs)
            elif isinstance(self._inputs, list):
                outputs = self._run_with_list(inputs, self._inputs)
            elif isinstance(self._inputs, dict):
                outputs = self._run_with_dict(inputs, self._inputs)

            return self._outputs_to_dictionary(outputs)

        # purposely catch all exceptions
        except Exception as exc:
            self._logger.error(
                "Node %s failed with error: \n%s",
                str(self),
                str(exc),
                extra={"markup": False},
            )
            raise exc

    def _run_with_no_inputs(self, inputs: dict[str, Any]) -> Any:
        if inputs:
            raise ValueError(
                f"Node {self!s} expected no inputs, "
                f"but got the following {len(inputs)} input(s) instead: "
                f"{sorted(inputs.keys())}."
            )

        return self._func()

    def _run_with_one_input(self, inputs: dict[str, Any], node_input: str) -> Any:
        dataset = _strip_unpacking_prefix(node_input)
        if len(inputs) != 1 or dataset not in inputs:
            raise ValueError(
                f"Node {self!s} expected one input named '{dataset}', "
                f"but got the following {len(inputs)} input(s) instead: "
                f"{sorted(inputs.keys())}."
            )

        if _is_unpacking(node_input):
            return self._func(**self._unpacked_mapping(inputs, node_input))
        return self._func(inputs[node_input])

    def _unpacked_mapping(self, inputs: dict[str, Any], name: str) -> Mapping:
        dataset = _strip_unpacking_prefix(name)
        value = inputs[dataset]
        if not isinstance(value, Mapping):
            raise TypeError(
                f"Node {self!s} input '{dataset}' must be a mapping for unpacking, "
                f"got {type(value).__name__}"
            )
        return value

    def _run_with_list(self, inputs: dict[str, Any], node_inputs: list[str]) -> Any:
        # Node inputs and provided run inputs should completely overlap,
        # comparing by the dataset names (without any "**" unpacking prefix)
        dataset_names = [_strip_unpacking_prefix(name) for name in node_inputs]
        if set(dataset_names) != set(inputs.keys()):
            raise ValueError(
                f"Node {self!s} expected {len(dataset_names)} input(s) {dataset_names}, "
                f"but got the following {len(inputs)} input(s) instead: "
                f"{sorted(inputs.keys())}."
            )
        # Ensure the function gets the inputs in the correct order; a "**name"
        # entry is unpacked into keyword arguments, like Python's ** syntax
        args: list[Any] = []
        kwargs: dict[str, Any] = {}
        for item in node_inputs:
            if _is_unpacking(item):
                unpacked = self._unpacked_mapping(inputs, item)
                duplicates = kwargs.keys() & unpacked.keys()
                if duplicates:
                    raise TypeError(
                        f"Node {self!s} got multiple values for keyword argument(s): "
                        f"{sorted(duplicates, key=str)}"
                    )
                kwargs.update(unpacked)
            else:
                args.append(inputs[item])
        return self._func(*args, **kwargs)

    def _run_with_dict(
        self, inputs: dict[str, Any], node_inputs: dict[str, str]
    ) -> Any:
        # Node inputs and provided run inputs should completely overlap
        if set(node_inputs.values()) != set(inputs.keys()):
            raise ValueError(
                f"Node {self!s} expected {len(set(node_inputs.values()))} input(s) "
                f"{sorted(set(node_inputs.values()))}, "
                f"but got the following {len(inputs)} input(s) instead: "
                f"{sorted(inputs.keys())}."
            )
        kwargs = {arg: inputs[alias] for arg, alias in node_inputs.items()}
        return self._func(**kwargs)

    def _outputs_to_dictionary(self, outputs: Any) -> dict[str, Any]:
        def _from_dict() -> dict[str, Any]:
            result, iterator = outputs, None
            # generator functions are lazy and we need a peek into their first output
            if inspect.isgenerator(outputs):
                (result,), iterator = spy(outputs)

            # The type of _outputs is picked up as possibly not being a dict, but _from_dict is only called when
            # it is a dictionary and so the calls to .keys and .values will work even though Mypy doesn't pick that up.
            keys = list(self._outputs.keys())  # type: ignore[union-attr]
            names = list(self._outputs.values())  # type: ignore[union-attr]
            if not isinstance(result, dict):
                raise ValueError(
                    f"Failed to save outputs of node {self}.\n"
                    f"The node output is a dictionary, whereas the "
                    f"function output is {type(result)}."
                )
            if set(keys) != set(result.keys()):
                raise ValueError(
                    f"Failed to save outputs of node {self!s}.\n"
                    f"The node's output keys {set(result.keys())} "
                    f"do not match with the returned output's keys {set(keys)}."
                )
            if iterator:
                exploded = map(lambda x: tuple(x[k] for k in keys), iterator)  # type: ignore[index]
                result = unzip(exploded)
            else:
                # evaluate this eagerly so we can reuse variable name
                result = tuple(result[k] for k in keys)
            return dict(zip(names, result))

        def _from_list() -> dict:
            result, iterator = outputs, None
            # generator functions are lazy and we need a peek into their first output
            if inspect.isgenerator(outputs):
                (result,), iterator = spy(outputs)

            if not isinstance(result, (list | tuple)):
                raise ValueError(
                    f"Failed to save outputs of node {self!s}.\n"
                    f"The node definition contains a list of "
                    f"outputs {self._outputs}, whereas the node function "
                    f"returned a '{type(result).__name__}'."
                )
            if len(result) != len(self._outputs):
                raise ValueError(
                    f"Failed to save outputs of node {self!s}.\n"
                    f"The node function returned {len(result)} output(s), "
                    f"whereas the node definition contains {len(self._outputs)} "
                    f"output(s)."
                )

            if iterator:
                result = unzip(iterator)  # type: ignore[arg-type]
            return dict(zip(self._outputs, result))

        if self._outputs is None:
            if outputs is not None:
                node_name = self._name or self._func_name
                warnings.warn(
                    f"Node '{node_name}' returned a value of type "
                    f"'{type(outputs).__name__}', but the node is defined with outputs=None. "
                    "Kedro ignores return values for nodes without declared outputs. "
                    "If this return value is intentional, declare outputs in the node "
                    "definition to include it in the pipeline.",
                    UserWarning,
                )
            return {}
        if isinstance(self._outputs, str):
            return {self._outputs: outputs}
        if isinstance(self._outputs, dict):
            return _from_dict()
        return _from_list()

    def _validate_inputs(
        self, func: Callable, inputs: None | str | list[str] | dict[str, str]
    ) -> None:
        # inspect does not support built-in Python functions written in C.
        # Thus we only validate func if it is not built-in.
        if not inspect.isbuiltin(func):
            args, kwargs, has_unpacking = self._process_inputs_for_bind(inputs)
            signature = inspect.signature(func, follow_wrapped=False)
            try:
                # The keys an unpacking "**params:..." entry provides are only
                # known at run time, so only the other arguments can be bound
                if has_unpacking:
                    # An unpacked mapping may be empty, even if all named
                    # parameters are already bound. Validate its keys at run time.
                    signature.bind_partial(*args, **kwargs)
                else:
                    signature.bind(*args, **kwargs)
            except Exception as exc:
                func_args = inspect.signature(
                    func, follow_wrapped=False
                ).parameters.keys()
                func_name = _get_readable_func_name(func)

                raise TypeError(
                    f"Inputs of '{func_name}' function expected {list(func_args)}, "
                    f"but got {inputs}"
                ) from exc

    def _validate_unique_outputs(self) -> None:
        cnt = Counter(self.outputs)
        diff = {k for k in cnt if cnt[k] > 1}
        if diff:
            raise ValueError(
                f"Failed to create node {self} due to duplicate "
                f"output(s) {diff}.\nNode outputs must be unique."
            )

    def _validate_inputs_dif_than_outputs(self) -> None:
        common_in_out = set(map(_strip_transcoding, self.inputs)).intersection(
            set(map(_strip_transcoding, self.outputs))
        )
        if common_in_out:
            raise ValueError(
                f"Failed to create node {self}.\n"
                f"A node cannot have the same inputs and outputs even if they are transcoded: "
                f"{common_in_out}"
            )

    @staticmethod
    def _process_inputs_for_bind(
        inputs: str | list[str] | dict[str, str] | None,
    ) -> tuple[list[str], dict[str, str], bool]:
        # Safeguard that we do not mutate list inputs
        inputs = copy.copy(inputs)
        args: list[str] = []
        kwargs: dict[str, str] = {}
        has_unpacking = False
        if isinstance(inputs, str):
            if _is_unpacking(inputs):
                has_unpacking = True
            else:
                args = [inputs]
        elif isinstance(inputs, list):
            for name in inputs:
                if _is_unpacking(name):
                    has_unpacking = True
                else:
                    args.append(name)
        elif isinstance(inputs, dict):
            kwargs = inputs
        return args, kwargs, has_unpacking


def _node_error_message(msg: str) -> str:
    return (
        f"Invalid Node definition: {msg}\n"
        f"Format should be: node(function, inputs, outputs)"
    )


_DOTTED_DATASET_NAME_WARNED = "__dotted_dataset_name_warned__"

_UNPACKING_PREFIX = "**"


def _is_unpacking(name: str) -> bool:
    """Return whether an input name asks for unpacking (for example "**params:foo")."""
    return name.startswith(_UNPACKING_PREFIX)


def _strip_unpacking_prefix(name: str) -> str:
    """Remove the "**" prefix of an unpacking input (for example
    "**params:foo"), leaving the name of the dataset it reads."""
    return name.removeprefix(_UNPACKING_PREFIX)


def _node_dataset_name_validation(name: str, namespace: str | None) -> None:
    """Validate the dataset name. The node inputs and outputs should not contain
    '.' characters. This is to ensure that the dot notation is reserved for Kedro's
    namespaces. If there's a namespace provided, the dataset name
    should match the top-level namespace.

    Args:
        name: The name of the dataset to be validated.
        namespace: The namespace of the node.

    Raises:
        ValueError: If the dataset name is invalid.
    """

    if "." in name and not name.startswith("params:"):
        name_namespace = ".".join(name.split(".")[:-1])
        if not namespace or not name_namespace.startswith(
            namespace.split(".")[0]
        ):  # match with top level namespace
            if not getattr(Node, _DOTTED_DATASET_NAME_WARNED, False):
                setattr(Node, _DOTTED_DATASET_NAME_WARNED, True)
                warnings.warn(
                    "One or more dataset names contain '.' characters, which is "
                    "not recommended as the dot notation is reserved for automatic "
                    "namespacing in Kedro. Consider using a different naming convention.",
                    UserWarning,
                    stacklevel=3,
                )


def node(  # noqa: PLR0913
    func: Callable,
    inputs: str | list[str] | dict[str, str] | None,
    outputs: str | list[str] | dict[str, str] | None,
    *,
    name: str | None = None,
    tags: str | Iterable[str] | None = None,
    confirms: str | list[str] | None = None,
    namespace: str | None = None,
    preview_fn: Callable[..., PreviewPayload] | None = None,
) -> Node:
    """Create a node in the pipeline by providing a function to be called
    along with variable names for inputs and/or outputs.

    Args:
        func: A function that corresponds to the node logic. The function
            should have at least one input or output.
        inputs: The name or the list of the names of variables used as inputs
            to the function. The number of names should match the number of
            arguments in the definition of the provided function. When
            dict[str, str] is provided, variable names will be mapped to
            function argument names. Prefix a name with ``**`` (for example
            ``"**params:model_params"``) to unpack the mapping it loads into
            keyword arguments of the function. Kedro checks the unpacked keys
            when the node runs. Unpacking is not supported when ``inputs`` is
            a dictionary.
        outputs: The name or the list of the names of variables used as outputs
            to the function. The number of names should match the number of
            outputs returned by the provided function. When dict[str, str]
            is provided, variable names will be mapped to the named outputs the
            function returns.
        name: Optional node name to be used when displaying the node in logs or
            any other visualisations.
        tags: Optional set of tags to be applied to the node.
        confirms: Optional name or the list of the names of the datasets
            that should be confirmed. This will result in calling ``confirm()``
            method of the corresponding dataset instance. Specified dataset
            names do not necessarily need to be present in the node ``inputs``
            or ``outputs``.
        namespace: Optional node namespace.
        preview_fn: Optional preview function that returns one of the valid
            preview types (TextPreview, MermaidPreview, ImagePreview, or CustomPreview).
            This is an experimental feature.

    Returns:
        A Node object with mapped inputs, outputs and function.

    Example:
    ``` python
    import pandas as pd
    import numpy as np


    def clean_data(cars: pd.DataFrame, boats: pd.DataFrame) -> dict[str, pd.DataFrame]:
        return dict(cars_df=cars.dropna(), boats_df=boats.dropna())


    def halve_dataframe(data: pd.DataFrame) -> List[pd.DataFrame]:
        return np.array_split(data, 2)


    nodes = [
        node(
            clean_data,
            inputs=["cars2017", "boats2017"],
            outputs=dict(cars_df="clean_cars2017", boats_df="clean_boats2017"),
        ),
        node(halve_dataframe, "clean_cars2017", ["train_cars2017", "test_cars2017"]),
        node(
            halve_dataframe,
            dict(data="clean_boats2017"),
            ["train_boats2017", "test_boats2017"],
        ),
    ]
    ```
    """
    return Node(
        func,
        inputs,
        outputs,
        name=name,
        tags=tags,
        confirms=confirms,
        namespace=namespace,
        preview_fn=preview_fn,
    )


def _dict_inputs_to_list(
    func: Callable[[Any], Any], inputs: dict[str, str]
) -> list[str]:
    """Convert a dict representation of the node inputs to a list, ensuring
    the appropriate order for binding them to the node's function.
    """
    sig = inspect.signature(func, follow_wrapped=False).bind(**inputs)
    return [*sig.args, *sig.kwargs.values()]


def _to_list(element: str | Iterable[str] | dict[str, str] | None) -> list[str]:
    """Make a list out of node inputs/outputs.

    Returns:
        list[str]: Node input/output names as a list to standardise.
    """

    if element is None:
        return []
    if isinstance(element, str):
        return [element]
    if isinstance(element, dict):
        return list(element.values())
    return list(element)


def _get_readable_func_name(func: Callable) -> str:
    """Get a user-friendly readable name of the function provided.

    The function's own ``__name__`` is used when it has one, including a
    ``functools.partial`` given a name with ``functools.update_wrapper``.
    A ``functools.partial`` without a ``__name__`` is unwrapped and the name of
    the function it wraps is used. A callable without a ``__name__``, such as an
    instance of a class with ``__call__``, falls back to the name of its class.

    Returns:
        str: readable name of the provided callable func.
    """
    name = getattr(func, "__name__", None)
    if isinstance(name, str):
        return name
    if isinstance(func, partial):
        return _get_readable_func_name(func.func)
    return type(func).__name__
