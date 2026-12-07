import ast
import importlib.util
from pathlib import Path

import pytest
from IPython.core.error import UsageError
from IPython.utils._process_common import arg_split

import kedro.ipython
from kedro.framework.project import pipelines
from kedro.ipython import (
    _build_dependency_source_block,
    _build_module_symbol_table,
    _find_node,
    _format_node_inputs_text,
    _get_node_bound_arguments,
    _load_node,
    _normalise_reload_kedro_params,
    _prepare_function_body,
    _prepare_function_call,
    _prepare_imports,
    _prepare_node_inputs,
    _resolve_function_node,
    _resolve_project_path,
    _resolve_symbol_dependencies,
    _split_reload_kedro_params,
    load_ipython_extension,
    magic_load_node,
    reload_kedro,
)
from kedro.pipeline import node, pipeline

from .conftest import (
    dummy_function,
    dummy_function_using_decorated_helper,
    dummy_function_with_loop,
    dummy_multiline_import_function,
    dummy_nested_function,
)


class TestLoadKedroObjects:
    def test_ipython_load_entry_points(
        self,
        mocker,
        fake_metadata,
        caplog,
    ):
        mock_line_magic = mocker.MagicMock()
        mock_line_magic_name = "abc"
        mock_line_magic.__name__ = mock_line_magic_name
        mock_line_magic.__qualname__ = mock_line_magic_name  # Required by IPython

        mocker.patch("kedro.ipython.load_entry_points", return_value=[mock_line_magic])
        expected_message = f"Registered line magic '{mock_line_magic_name}'"

        reload_kedro(fake_metadata.project_path)

        log_messages = [record.getMessage() for record in caplog.records]
        assert expected_message in log_messages

    def test_ipython_lazy_load_pipeline(
        self,
        mocker,
    ):
        pipelines.configure("dummy_pipeline")  # Setup the pipelines

        my_pipelines = {"ds": pipeline([])}

        def my_register_pipeline():
            return my_pipelines

        mocker.patch.object(
            pipelines,
            "_get_pipelines_registry_callable",
            return_value=my_register_pipeline,
        )
        reload_kedro()

        assert pipelines._content == {}  # Check if it is lazy loaded
        pipelines._load_data()  # Trigger data load
        assert pipelines._content == my_pipelines

    def test_ipython_load_objects(
        self,
        mocker,
        ipython,
    ):
        mock_session_create = mocker.patch(
            "kedro.framework.session.KedroSession.create"
        )
        pipelines.configure("dummy_pipeline")  # Setup the pipelines

        my_pipelines = {"ds": pipeline([])}

        def my_register_pipeline():
            return my_pipelines

        mocker.patch.object(
            pipelines,
            "_get_pipelines_registry_callable",
            return_value=my_register_pipeline,
        )
        ipython_spy = mocker.spy(ipython, "push")

        reload_kedro()

        mock_session_create.assert_called_once_with(
            project_path=None,
            env=None,
            runtime_params=None,
            conf_source=None,
        )
        _, kwargs = ipython_spy.call_args_list[0]
        variables = kwargs["variables"]

        assert variables["context"] == mock_session_create().load_context()
        assert variables["catalog"] == mock_session_create().load_context().catalog
        assert variables["session"] == mock_session_create()
        assert variables["pipelines"] == my_pipelines

    def test_ipython_load_objects_with_args(self, mocker, fake_metadata, ipython):
        mock_session_create = mocker.patch(
            "kedro.framework.session.KedroSession.create"
        )
        pipelines.configure("dummy_pipeline")  # Setup the pipelines

        my_pipelines = {"ds": pipeline([])}

        def my_register_pipeline():
            return my_pipelines

        mocker.patch.object(
            pipelines,
            "_get_pipelines_registry_callable",
            return_value=my_register_pipeline,
        )
        ipython_spy = mocker.spy(ipython, "push")
        dummy_env = "env"
        dummy_dict = {"key": "value"}
        dummy_conf_source = "conf/"

        reload_kedro(
            fake_metadata.project_path, "env", {"key": "value"}, conf_source="conf/"
        )

        mock_session_create.assert_called_once_with(
            project_path=fake_metadata.project_path,
            env=dummy_env,
            runtime_params=dummy_dict,
            conf_source=dummy_conf_source,
        )
        _, kwargs = ipython_spy.call_args_list[0]
        variables = kwargs["variables"]

        assert variables["context"] == mock_session_create().load_context()
        assert variables["catalog"] == mock_session_create().load_context().catalog
        assert variables["session"] == mock_session_create()
        assert variables["pipelines"] == my_pipelines


class TestLoadIPythonExtension:
    def test_load_ipython_extension(self, ipython):
        ipython.run_line_magic("load_ext", "kedro.ipython")

    def test_load_extension_missing_dependency(self, mocker):
        mocker.patch("kedro.ipython.reload_kedro", side_effect=ImportError)
        mocker.patch(
            "kedro.ipython.find_kedro_project",
            return_value=mocker.Mock(),
        )
        mocker.patch("IPython.core.magic.register_line_magic")
        mocker.patch("IPython.core.magic_arguments.magic_arguments")
        mocker.patch("IPython.core.magic_arguments.argument")
        mock_ipython = mocker.patch("IPython.get_ipython")

        with pytest.raises(ImportError):
            load_ipython_extension(mocker.Mock())

        assert not mock_ipython().called
        assert not mock_ipython().push.called

    def test_load_extension_not_in_kedro_project(self, mocker, caplog):
        mocker.patch("kedro.ipython.find_kedro_project", return_value=None)
        mocker.patch("IPython.core.magic.register_line_magic")
        mocker.patch("IPython.core.magic_arguments.magic_arguments")
        mocker.patch("IPython.core.magic_arguments.argument")
        mock_ipython = mocker.patch("IPython.get_ipython")

        load_ipython_extension(mocker.Mock())

        assert not mock_ipython().called
        assert not mock_ipython().push.called

        log_messages = [record.getMessage() for record in caplog.records]
        expected_message = (
            "Kedro extension was registered but couldn't find a Kedro project. "
            "Make sure you run '%reload_kedro <project_root>'."
        )
        assert expected_message in log_messages

    def test_load_extension_register_line_magic(self, mocker, ipython):
        mocker.patch("kedro.ipython.find_kedro_project")
        mock_reload_kedro = mocker.patch("kedro.ipython.reload_kedro")
        load_ipython_extension(ipython)
        mock_reload_kedro.assert_called_once()

        # Calling the line magic to check if the line magic is available
        ipython.run_line_magic("reload_kedro", "")
        assert mock_reload_kedro.call_count == 2

    @pytest.mark.parametrize(
        "args",
        [
            "",
            ".",
            ". --env=base",
            "--env=base",
            "-e base",
            ". --env=base --params=key=val",
            "--conf-source=new_conf",
        ],
    )
    def test_line_magic_with_valid_arguments(self, mocker, args, ipython):
        mocker.patch("kedro.ipython.find_kedro_project")
        mocker.patch("kedro.ipython.reload_kedro")

        ipython.run_line_magic("reload_kedro", args)

    @pytest.mark.parametrize(
        (
            "args",
            "expected_path",
            "expected_env",
            "expected_runtime_params",
            "expected_conf_source",
        ),
        [
            ("--params foo='bar baz'", None, None, {"foo": "bar baz"}, None),
            ('--params foo="bar baz"', None, None, {"foo": "bar baz"}, None),
            ("--params 'foo=bar baz'", None, None, {"foo": "bar baz"}, None),
            ('--params "foo=bar baz"', None, None, {"foo": "bar baz"}, None),
            (
                "--params foo='bar baz',key2='hello world'",
                None,
                None,
                {"foo": "bar baz", "key2": "hello world"},
                None,
            ),
            (
                '--params k1=v1,k2="a b"',
                None,
                None,
                {"k1": "v1", "k2": "a b"},
                None,
            ),
            ("--params=foo='bar baz'", None, None, {"foo": "bar baz"}, None),
            (
                ". --env=base --params foo='bar baz' --conf-source=new_conf",
                ".",
                "base",
                {"foo": "bar baz"},
                "new_conf",
            ),
            (
                '. --env=base --params foo="bar baz" --conf-source=new_conf',
                ".",
                "base",
                {"foo": "bar baz"},
                "new_conf",
            ),
        ],
    )
    def test_line_magic_params_with_quoted_spaces(
        self,
        mocker,
        args,
        expected_path,
        expected_env,
        expected_runtime_params,
        expected_conf_source,
        ipython,
    ):
        mocker.patch("kedro.ipython.find_kedro_project")
        mock_reload_kedro = mocker.patch("kedro.ipython.reload_kedro")

        ipython.run_line_magic("reload_kedro", args)

        path, env, runtime_params, _, conf_source = mock_reload_kedro.call_args.args
        assert path == expected_path
        assert env == expected_env
        assert runtime_params == expected_runtime_params
        assert conf_source == expected_conf_source

    @pytest.mark.parametrize(
        ("args", "expected_runtime_params"),
        [
            ("--params foo='bar baz'", {"foo": "bar baz"}),
            ('--params foo="bar baz"', {"foo": "bar baz"}),
            ("--params 'foo=bar baz'", {"foo": "bar baz"}),
            ('--params "foo=bar baz"', {"foo": "bar baz"}),
            (
                "--params foo='bar baz',key2='hello world'",
                {"foo": "bar baz", "key2": "hello world"},
            ),
            ('--params first="a b",second="c d"', {"first": "a b", "second": "c d"}),
            ('--params k1=v1,k2="a b"', {"k1": "v1", "k2": "a b"}),
            ("""--params foo='he said "hi"'""", {"foo": 'he said "hi"'}),
            ("--params=foo='bar baz'", {"foo": "bar baz"}),
            (
                ". --env=base --params foo='bar baz' --conf-source=new_conf",
                {"foo": "bar baz"},
            ),
            (
                '. --env=base --params foo="bar baz" --conf-source=new_conf',
                {"foo": "bar baz"},
            ),
        ],
    )
    def test_normalise_reload_kedro_params_with_quoted_spaces(
        self, args, expected_runtime_params
    ):
        normalised_args = _normalise_reload_kedro_params(args)
        split_args = arg_split(normalised_args)
        params_value = split_args[split_args.index("--params") + 1]

        assert _split_reload_kedro_params(params_value) == expected_runtime_params

    def test_line_magic_with_invalid_arguments(self, mocker, ipython):
        mocker.patch("kedro.ipython.find_kedro_project")
        mocker.patch("kedro.ipython.reload_kedro")
        load_ipython_extension(ipython)

        with pytest.raises(
            UsageError, match=r"unrecognized arguments: --invalid_arg=dummy"
        ):
            ipython.run_line_magic("reload_kedro", "--invalid_arg=dummy")

    def test_ipython_kedro_extension_alias(self, mocker, ipython):
        mock_ipython_extension = mocker.patch(
            "kedro.ipython.load_ipython_extension", autospec=True
        )
        # Ensure that `kedro` is not loaded initially
        assert "kedro" not in ipython.extension_manager.loaded
        ipython.run_line_magic("load_ext", "kedro")
        mock_ipython_extension.assert_called_once_with(ipython)
        # Ensure that `kedro` extension has been loaded
        assert "kedro" in ipython.extension_manager.loaded


class TestProjectPathResolution:
    def test_only_path_specified(self):
        result = _resolve_project_path(path="/test")
        expected = Path("/test").resolve()
        assert result == expected

    def test_only_local_namespace_specified(self):
        class MockKedroContext:
            # A dummy stand-in for KedroContext sufficient for this test
            project_path = Path("/test").resolve()

        result = _resolve_project_path(local_namespace={"context": MockKedroContext()})
        expected = Path("/test").resolve()
        assert result == expected

    def test_no_path_no_local_namespace_specified(self, mocker):
        mocker.patch(
            "kedro.ipython.find_kedro_project", return_value=Path("/test").resolve()
        )
        result = _resolve_project_path()
        expected = Path("/test").resolve()
        assert result == expected

    def test_project_path_unresolvable(self, mocker):
        mocker.patch("kedro.ipython.find_kedro_project", return_value=None)
        result = _resolve_project_path()
        expected = None
        assert result == expected

    def test_project_path_unresolvable_warning(self, mocker, caplog, ipython):
        mocker.patch("kedro.ipython.find_kedro_project", return_value=None)
        ipython.run_line_magic("reload_ext", "kedro.ipython")
        log_messages = [record.getMessage() for record in caplog.records]
        expected_message = (
            "Kedro extension was registered but couldn't find a Kedro project. "
            "Make sure you run '%reload_kedro <project_root>'."
        )
        assert expected_message in log_messages

    def test_project_path_update(self, caplog):
        class MockKedroContext:
            # A dummy stand-in for KedroContext sufficient for this test
            project_path = Path("/test").resolve()

        local_namespace = {"context": MockKedroContext()}
        updated_path = Path("/updated_path").resolve()
        _resolve_project_path(path=updated_path, local_namespace=local_namespace)

        log_messages = [record.getMessage() for record in caplog.records]
        expected_message = f"Updating path to Kedro project: {updated_path}..."
        assert expected_message in log_messages


class TestLoadNodeMagic:
    def test_load_node_magic(self, mocker, dummy_module_literal, dummy_pipelines):
        # Reimport `pipelines` from `kedro.framework.project` to ensure that
        # it was not removed by prior tests.
        from kedro.framework.project import pipelines

        # Mocking setup
        mock_jupyter_console = mocker.MagicMock()
        mocker.patch("ipylab.JupyterFrontEnd", mock_jupyter_console)
        mock_pipeline_values = dummy_pipelines.values()
        mocker.patch.object(pipelines, "values", return_value=mock_pipeline_values)

        node_to_load = "dummy_node"
        magic_load_node(node_to_load)

    def test_load_node(
        self,
        mocker,
        dummy_function_definition,
        dummy_pipelines,
    ):
        # wraps all the other functions
        mock_pipeline_values = dummy_pipelines.values()
        mocker.patch.object(pipelines, "values", return_value=mock_pipeline_values)

        node_inputs = """# Prepare necessary inputs for debugging
# All debugging inputs must be defined in your project catalog
dummy_input = catalog.load("dummy_input")
my_input = catalog.load("extra_input")"""

        node_imports = """import logging  # noqa
from logging import config  # noqa
import logging as dummy_logging  # noqa
import logging.config  # noqa Dummy import"""

        node_func_definition = dummy_function_definition
        node_func_call = "dummy_function(dummy_input, my_input)"

        expected_cells = [
            node_inputs,
            node_imports,
            node_func_definition,
            node_func_call,
        ]

        node_to_load = "dummy_node"
        cells_list = _load_node(node_to_load, pipelines)

        for cell, expected_cell in zip(cells_list, expected_cells):
            assert cell == expected_cell

    def test_load_node_executes_with_same_module_helper_dependency(
        self,
        mocker,
        dummy_pipelines_with_same_module_helper,
    ):
        mock_pipeline_values = dummy_pipelines_with_same_module_helper.values()
        mocker.patch.object(pipelines, "values", return_value=mock_pipeline_values)

        cells = _load_node("dummy_node_using_same_module_helper", pipelines)
        combined_cell = "\n\n".join(cells)

        class Catalog:
            @staticmethod
            def load(_name):
                return True

        namespace = {"catalog": Catalog()}
        exec(combined_cell, namespace)  # noqa: S102

    def test_prepare_function_body_preserves_same_module_helper_decorators(self):
        function_body = _prepare_function_body(dummy_function_using_decorated_helper)

        assert "@invert_result" in function_body

        namespace = {}
        exec(function_body, namespace)  # noqa: S102
        assert namespace["dummy_function_using_decorated_helper"](True) is False

    def test_find_node(self, dummy_pipelines, dummy_node):
        node_to_find = "dummy_node"
        result = _find_node(node_to_find, dummy_pipelines)
        assert result == dummy_node

    def test_node_not_found(self, dummy_pipelines):
        node_to_find = "not_a_node"
        dummy_registered_pipelines = dummy_pipelines
        with pytest.raises(ValueError) as excinfo:
            _find_node(node_to_find, dummy_registered_pipelines)

        assert (
            f"Node with name='{node_to_find}' not found in any pipelines. Remember to specify the node name, not the node function."
            in str(excinfo.value)
        )

    def test_prepare_imports(self, mocker):
        func_imports = """import logging  # noqa
from logging import config  # noqa
import logging as dummy_logging  # noqa
import logging.config  # noqa Dummy import"""

        result = _prepare_imports(dummy_function)
        assert result == func_imports

    def test_prepare_imports_multiline(self, mocker):
        func_imports = """from logging import (
INFO,
DEBUG,
WARN,
ERROR,
)"""

        result = _prepare_imports(dummy_multiline_import_function)
        assert result == func_imports

    @pytest.fixture(
        params=[
            # plain UTF-8, no cookie: fails on Windows code pages without the fix
            ("utf-8", "", "\u2192 \u4f60\u597d"),
            # a PEP 263 cookie must be followed
            ("latin-1", "# -*- coding: latin-1 -*-\n", "caf\xe9"),
        ],
        ids=["utf-8", "latin-1-cookie"],
    )
    def non_ascii_node(self, request, tmp_path):
        encoding, cookie, text = request.param
        source = (
            f"{cookie}"
            f"import logging  # {text}\n"
            "\n"
            "\n"
            "def non_ascii_node(value):\n"
            f'    return value + "{text}"\n'
        )
        module_file = tmp_path / "non_ascii_nodes.py"
        module_file.write_bytes(source.encode(encoding))
        spec = importlib.util.spec_from_file_location("non_ascii_nodes", module_file)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module.non_ascii_node, text

    def test_prepare_imports_reads_source_encoding(self, non_ascii_node):
        func, text = non_ascii_node
        assert _prepare_imports(func) == f"import logging  # {text}"

    def test_prepare_function_body_reads_source_encoding(self, non_ascii_node, caplog):
        func, text = non_ascii_node
        result = _prepare_function_body(func)
        assert f'return value + "{text}"' in result
        assert "Falling back" not in caplog.text

    def test_prepare_imports_func_not_found(self, mocker):
        mocker.patch("inspect.getsourcefile", return_value=None)

        with pytest.raises(FileNotFoundError) as excinfo:
            _prepare_imports(dummy_function)

        assert f"Could not find {dummy_function.__name__}" in str(excinfo.value)

    def test_prepare_node_inputs(
        self,
        dummy_node,
    ):
        expected = {"dummy_input": "dummy_input", "my_input": "extra_input"}

        node_bound_arguments = _get_node_bound_arguments(dummy_node)
        result = _prepare_node_inputs(node_bound_arguments)
        assert result == expected

    def test_prepare_node_inputs_when_input_is_empty(
        self,
        dummy_node_empty_input,
    ):
        expected = {"dummy_input": "", "my_input": ""}

        node_bound_arguments = _get_node_bound_arguments(dummy_node_empty_input)
        result = _prepare_node_inputs(node_bound_arguments)
        assert result == expected

    def test_prepare_node_inputs_with_dict_input(
        self,
        dummy_node_dict_input,
    ):
        expected = {"dummy_input": "dummy_input", "my_input": "extra_input"}

        node_bound_arguments = _get_node_bound_arguments(dummy_node_dict_input)
        result = _prepare_node_inputs(node_bound_arguments)
        assert result == expected

    def test_prepare_node_inputs_with_variable_length_args(
        self,
        dummy_node_with_variable_length,
    ):
        expected = {
            "dummy_input": "dummy_input",
            "my_input": "extra_input",
            "first": "first",
            "second": "second",
        }

        node_bound_arguments = _get_node_bound_arguments(
            dummy_node_with_variable_length
        )
        result = _prepare_node_inputs(node_bound_arguments)
        assert result == expected

    @staticmethod
    def _generate(a_node):
        bound = _get_node_bound_arguments(a_node)
        inputs_cell = _format_node_inputs_text(_prepare_node_inputs(bound))
        call = _prepare_function_call(a_node.func, bound)
        return inputs_cell, call

    def test_dict_inputs_bound_by_name_with_skipped_parameter(self):
        def train(data, config=None, seed=0):
            return data

        a_node = node(train, {"data": "raw", "seed": "params:seed"}, "out")
        inputs_cell, call = self._generate(a_node)

        assert 'data = catalog.load("raw")' in inputs_cell
        assert 'seed = catalog.load("params:seed")' in inputs_cell
        assert "config" not in inputs_cell
        assert call == "train(data, seed=seed)"

    def test_dict_inputs_with_keyword_only_argument(self):
        def report(data, *, title):
            return data

        a_node = node(report, {"data": "raw", "title": "params:title"}, "out")
        inputs_cell, call = self._generate(a_node)

        assert 'title = catalog.load("params:title")' in inputs_cell
        assert call == "report(data, title=title)"

    def test_dict_inputs_with_var_keyword_argument(self):
        def report(data, **kwargs):
            return data

        a_node = node(report, {"data": "raw", "title": "params:title"}, "out")
        inputs_cell, call = self._generate(a_node)

        assert 'title = catalog.load("params:title")' in inputs_cell
        assert call == "report(data, title=title)"

    def test_list_inputs_remain_positional(self):
        def train(data, config, seed=0):
            return data

        a_node = node(train, ["raw", "params:config", "params:seed"], "out")
        inputs_cell, call = self._generate(a_node)

        assert 'data = catalog.load("raw")' in inputs_cell
        assert 'config = catalog.load("params:config")' in inputs_cell
        assert 'seed = catalog.load("params:seed")' in inputs_cell
        assert call == "train(data, config, seed)"

    def test_list_inputs_with_var_positional_argument(self):
        def combine(first, *rest):
            return first

        a_node = node(combine, ["a", "b", "c"], "out")
        inputs_cell, call = self._generate(a_node)

        assert 'first = catalog.load("a")' in inputs_cell
        assert 'b = catalog.load("b")' in inputs_cell
        assert 'c = catalog.load("c")' in inputs_cell
        assert call == "combine(first, b, c)"

    def test_prepare_function_body(self, dummy_function_definition):
        result = _prepare_function_body(dummy_function)
        assert result == dummy_function_definition

    # NOTE: The tests below cover unlikely but realistic fallback/resilience
    # branches for AST extraction. They are intentionally explicit to guard
    # behavior under degraded environments and keep strict coverage stable.
    def test_prepare_function_body_fallback_when_source_file_missing(
        self, mocker, dummy_function_definition, caplog
    ):
        mocker.patch(
            "kedro.ipython.inspect.getsourcelines",
            return_value=(dummy_function_definition.splitlines(keepends=True), 1),
        )
        mocker.patch("kedro.ipython.inspect.getsourcefile", return_value=None)

        result = _prepare_function_body(dummy_function)

        assert result == dummy_function_definition
        assert (
            "Falling back to basic source extraction for 'dummy_function'"
            in caplog.text
        )

    def test_prepare_function_body_fallback_when_ast_parse_fails(
        self, mocker, dummy_function_definition, caplog
    ):
        mocker.patch("kedro.ipython.tokenize.open", side_effect=OSError("boom"))

        result = _prepare_function_body(dummy_function)

        assert result == dummy_function_definition
        assert (
            "AST dependency extraction failed (boom). "
            "Same-module dependencies may be missing." in caplog.text
        )

    def test_prepare_function_body_fallback_when_no_dependency_nodes(
        self, mocker, dummy_function_definition, caplog
    ):
        mocker.patch("kedro.ipython._resolve_symbol_dependencies", return_value=[])

        result = _prepare_function_body(dummy_function)

        assert result == dummy_function_definition
        assert "no dependency nodes were resolved from AST extraction." in caplog.text

    def test_prepare_function_body_fallback_when_render_fails(
        self, mocker, dummy_function_definition, caplog
    ):
        mocker.patch(
            "kedro.ipython._resolve_symbol_dependencies",
            return_value=[mocker.Mock(lineno=1)],
        )
        mocker.patch("kedro.ipython._build_dependency_source_block", return_value=None)

        result = _prepare_function_body(dummy_function)

        assert result == dummy_function_definition
        assert "could not render extracted AST nodes back to source." in caplog.text

    # NOTE: Helper-level edge cases below are primarily for defensive behavior
    # and branch coverage of the dependency graph utilities.
    def test_build_module_symbol_table_supports_assign_and_annassign(self):
        module_tree = ast.parse(
            "a = b = 10\n"
            "annotated: int = 3\n"
            "def helper():\n"
            "    return a + b + annotated\n"
        )

        symbol_table = _build_module_symbol_table(module_tree)

        assert {"a", "b", "annotated", "helper"} <= set(symbol_table)

    def test_resolve_function_node_raises_when_function_not_found(self):
        module_tree = ast.parse("def other():\n    return 1\n")

        with pytest.raises(ValueError, match="Unable to locate node function"):
            _resolve_function_node(module_tree, dummy_function)

    def test_resolve_symbol_dependencies_handles_cycles(self):
        module_tree = ast.parse("def a():\n    return b()\ndef b():\n    return a()\n")
        symbols = _build_module_symbol_table(module_tree)

        resolved_nodes = _resolve_symbol_dependencies(symbols, "a")
        resolved_names = {node.name for node in resolved_nodes if hasattr(node, "name")}

        assert resolved_names == {"a", "b"}

    def test_resolve_symbol_dependencies_handles_missing_root_symbol(self):
        module_tree = ast.parse("def a():\n    return 1\n")
        symbols = _build_module_symbol_table(module_tree)

        assert _resolve_symbol_dependencies(symbols, "missing") == []

    def test_build_dependency_source_block_returns_none_when_no_segments(self):
        node = ast.parse("x = 1").body[0]

        assert _build_dependency_source_block([node], "") is None

    def test_prepare_function_body_fallback_when_dependency_source_segment_errors(
        self, mocker, dummy_function_definition, caplog
    ):
        mocker.patch(
            "kedro.ipython.ast.get_source_segment",
            side_effect=IndexError("mismatched source metadata"),
        )

        result = _prepare_function_body(dummy_function)

        assert result == dummy_function_definition
        assert "could not render extracted AST nodes back to source." in caplog.text

    @pytest.mark.skip("lambda function is not supported yet.")
    def test_get_lambda_function_body(self, lambda_node):
        result = _prepare_function_body(lambda_node.func)
        assert result == "func=lambda x: x\n"

    def test_get_nested_function_body(self, dummy_nested_function_literal):
        result = _prepare_function_body(dummy_nested_function)
        assert result == dummy_nested_function_literal

    def test_get_function_with_loop_body(self, dummy_function_with_loop_literal):
        result = _prepare_function_body(dummy_function_with_loop)
        assert result == dummy_function_with_loop_literal

    def test_load_node_magic_with_valid_arguments(self, mocker, ipython):
        mocker.patch("kedro.ipython.find_kedro_project")
        mocker.patch("kedro.ipython._load_node")
        ipython.run_line_magic("load_node", "dummy_node")

    def test_load_node_with_invalid_arguments(self, mocker, ipython):
        mocker.patch("kedro.ipython.find_kedro_project")
        mocker.patch("kedro.ipython._load_node")
        load_ipython_extension(ipython)

        with pytest.raises(
            UsageError, match=r"unrecognized arguments: --invalid_arg=dummy_node"
        ):
            ipython.run_line_magic("load_node", "--invalid_arg=dummy_node")

    def test_load_node_with_jupyter(self, mocker, ipython):
        mocker.patch("kedro.ipython.find_kedro_project")
        mocker.patch("kedro.ipython._load_node", return_value=["cell1", "cell2"])
        mocker.patch("kedro.ipython._guess_run_environment", return_value="jupyter")
        spy = mocker.spy(kedro.ipython, "_create_cell_with_text")
        call = mocker.call

        load_ipython_extension(ipython)
        ipython.run_line_magic("load_node", "dummy_node")
        calls = [call("cell1\n\ncell2")]
        spy.assert_has_calls(calls)

    @pytest.mark.parametrize("run_env", ["ipython", "vscode"])
    def test_load_node_with_ipython(self, mocker, ipython, run_env):
        mocker.patch("kedro.ipython.find_kedro_project")
        mocker.patch("kedro.ipython._load_node", return_value=["cell1", "cell2"])
        mocker.patch("kedro.ipython._guess_run_environment", return_value=run_env)
        spy = mocker.spy(kedro.ipython, "_create_cell_with_text")

        load_ipython_extension(ipython)
        ipython.run_line_magic("load_node", "dummy_node")
        spy.assert_called_once()

    @pytest.mark.parametrize(
        "run_env, rich_installed",
        [
            ("databricks", True),
            ("databricks", False),
            ("colab", True),
            ("colab", False),
            ("dummy", True),
            ("dummy", False),
        ],
    )
    def test_load_node_with_other(self, mocker, ipython, run_env, rich_installed):
        mocker.patch("kedro.ipython.find_kedro_project")
        mocker.patch("kedro.ipython.RICH_INSTALLED", rich_installed)
        mocker.patch("kedro.ipython._load_node", return_value=["cell1", "cell2"])
        mocker.patch("kedro.ipython._guess_run_environment", return_value=run_env)
        spy = mocker.spy(kedro.ipython, "_print_cells")

        load_ipython_extension(ipython)
        ipython.run_line_magic("load_node", "dummy_node")
        spy.assert_called_once()


class TestFormatNodeInputsText:
    def test_format_node_inputs_text_empty_input(self):
        # Test with empty input_params_dict
        input_params_dict = {}
        expected_output = None
        assert _format_node_inputs_text(input_params_dict) == expected_output

    def test_format_node_inputs_text_single_input(self):
        # Test with a single input
        input_params_dict = {"input1": "dataset1"}
        expected_output = (
            "# Prepare necessary inputs for debugging\n"
            "# All debugging inputs must be defined in your project catalog\n"
            'input1 = catalog.load("dataset1")'
        )
        assert _format_node_inputs_text(input_params_dict) == expected_output

    def test_format_node_inputs_text_multiple_inputs(self):
        # Test with multiple inputs
        input_params_dict = {
            "input1": "dataset1",
            "input2": "dataset2",
            "input3": "dataset3",
        }
        expected_output = (
            "# Prepare necessary inputs for debugging\n"
            "# All debugging inputs must be defined in your project catalog\n"
            'input1 = catalog.load("dataset1")\n'
            'input2 = catalog.load("dataset2")\n'
            'input3 = catalog.load("dataset3")'
        )
        assert _format_node_inputs_text(input_params_dict) == expected_output

    def test_format_node_inputs_text_no_catalog_load(self):
        # Test with no catalog.load() statements if input_params_dict is None
        assert _format_node_inputs_text(None) is None
