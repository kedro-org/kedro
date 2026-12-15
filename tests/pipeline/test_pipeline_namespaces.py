import warnings

import pytest

from kedro.pipeline import Pipeline, node, pipeline
from tests.test_utils import identity


def branching(x):
    return x, x


def dummy(*args):
    return args[0]


def train(data, a, b):
    return data + a + b


def create_a_big_pipeline(N=30, M=20) -> Pipeline:
    layers = []
    prev = "input_0"
    for layer in range(M):
        fanout = [f"w{layer}_{i}" for i in range(N)]
        workers = [
            node(
                dummy, prev, o, name=f"worker_{layer}_{i}"
            )  # namespace intentionally None
            for i, o in enumerate(fanout)
        ]
        merge = node(dummy, fanout, f"input_{layer + 1}", name=f"merge_{layer}")
        layers.extend([*workers, merge])
        prev = f"input_{layer + 1}"
    return Pipeline(layers)


def test_pipeline_with_interrupted_namespace():
    # Create a pipeline with an interrupted namespace
    nodes = [
        node(identity, "A", "B", name="node1", namespace="ns1"),
        node(identity, "B", "C", name="node2"),  # No namespace interrupts the flow
        node(
            identity, "C", "D", name="node3", namespace="ns1.ns2"
        ),  # Namespace comes back
        node(identity, "D", "E", name="node4", namespace="ns1"),  # Namespace comes back
    ]

    # Capture warnings during pipeline creation
    with pytest.warns() as warns:
        Pipeline(nodes)

        assert len(warns) == 1
        assert (
            "Namespace 'ns1' is interrupted by nodes ['node2'] and thus invalid."
            in str(warns[0].message)
        )


def test_pipeline_with_namespace_interrupted_by_namespace_sharing_its_prefix():
    nodes = [
        node(identity, "A", "B", name="node1", namespace="ns1"),
        node(identity, "B", "C", name="node2", namespace="ns10"),
        node(identity, "C", "D", name="node3", namespace="ns1"),
    ]

    with pytest.warns(UserWarning) as warns:
        Pipeline(nodes)

    assert [str(w.message) for w in warns] == [
        "Namespace 'ns1' is interrupted by nodes ['ns10.node2'] and thus invalid."
    ]


def test_pipeline_with_continuous_namespace():
    # Create a pipeline with continuous namespace
    nodes = [
        node(identity, "A", "B", name="node1", namespace="ns1"),
        node(identity, "B", "C", name="node2", namespace="ns1"),
        node(identity, "C", "D", name="node3", namespace="ns1"),
    ]

    # No warning should be raised
    with warnings.catch_warnings():
        warnings.simplefilter("error")  # Convert warnings to exceptions
        Pipeline(nodes)


def test_big_pipeline():
    # Create a big pipeline with many layers of parallel paths

    # No warning should be raised
    with warnings.catch_warnings():
        warnings.simplefilter("error")  # Convert warnings to exceptions
        create_a_big_pipeline()


def test_pipeline_with_child_namespace():
    # Create a pipeline with child namespaces
    nodes = [
        node(identity, "A", "B", name="node1", namespace="ns1"),
        node(identity, "B", "C", name="node2", namespace="ns1.child"),
        node(identity, "C", "D", name="node3", namespace="ns1"),
    ]

    # No warning should be raised as child namespaces are allowed
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        Pipeline(nodes)


def test_pipeline_with_parallel_namespaces():
    # Create a pipeline with parallel branches having different namespaces
    nodes = [
        node(branching, "A", ["B", "C"], name="source", namespace="common"),
        node(identity, "B", "D", name="node1", namespace="ns1"),
        node(identity, "C", "E", name="node2", namespace="ns2"),
    ]

    # No warning should be raised for parallel namespaces
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        Pipeline(nodes)


def test_pipeline_with_complex_namespace_interruption():
    # Create a more complex pipeline with namespace interruption
    nodes = [
        node(identity, "A", "B", name="node1", namespace="ns1"),
        node(identity, "C", "D", name="node2", namespace="ns1.child.grandchild"),
        node(identity, "D", "E", name="node3", namespace="ns2"),  # Different namespace
        node(
            identity, "E", "F", name="node4", namespace="ns1.child"
        ),  # Back to original namespace
        node(
            identity, "F", "G", name="node5", namespace="ns1"
        ),  # Back to original namespace
    ]

    # Should warn about both interrupted namespaces
    with pytest.warns() as warns:
        Pipeline(nodes)

    # Check that both warning messages are present
    warn_msgs = [str(w.message) for w in warns]
    assert (
        "Namespace 'ns1' is interrupted by nodes ['ns2.node3'] and thus invalid."
        in warn_msgs
    )


class TestPipelineWithUnpackingInputs:
    @pytest.mark.parametrize(
        "kwargs, expected_inputs, expected_output",
        [
            (
                {"namespace": "ns", "inputs": {"data"}},
                ["data", "params:ns.options"],
                "ns.out",
            ),
            ({"parameters": {"options": "alt"}}, ["data", "params:alt"], "out"),
            ({"inputs": {"data": "other"}}, ["other", "params:options"], "out"),
        ],
    )
    def test_namespace_and_remapping_keep_the_unpacking_prefix(
        self, kwargs, expected_inputs, expected_output
    ):
        base = pipeline([node(train, ["data", "**params:options"], "out")])
        actual = pipeline(base, **kwargs).nodes[0]

        assert actual.inputs == expected_inputs
        assert actual.run(
            {expected_inputs[0]: 1, expected_inputs[1]: {"a": 2, "b": 3}}
        ) == {expected_output: 6}

    def test_namespace_with_parameter_remapping(self):
        base = pipeline([node(train, ["data", "**params:options"], "out")])
        actual = pipeline(
            base, namespace="ns", inputs={"data"}, parameters={"options": "other"}
        ).nodes[0]

        assert actual._inputs == ["data", "**params:other"]
        assert actual.run({"data": 1, "params:other": {"a": 2, "b": 3}}) == {
            "ns.out": 6
        }

    def test_all_parameters_are_not_namespaced(self):
        base = pipeline([node(lambda **kwargs: kwargs, "**parameters", "out")])
        actual = pipeline(base, namespace="ns").nodes[0]

        assert actual._inputs == "**parameters"
        assert actual.run({"parameters": {"a": 1}}) == {"ns.out": {"a": 1}}
