import logging
import re
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed

import pytest
from omegaconf import OmegaConf
from omegaconf.errors import InterpolationResolutionError
from yaml.parser import ParserError

from kedro import __version__ as kedro_version
from kedro.config.abstract_config import AbstractConfigLoader
from kedro.config.lazy_omegaconf_config import LazyOmegaConfigLoader
from kedro.config.omegaconf_config import OmegaConfigLoader, _register_resolver
from kedro.framework.context.context import KedroContext
from kedro.framework.project import (
    LOGGING,
    ValidationError,
    _HasSharedParentClassValidator,
    _ProjectSettings,
)
from kedro.framework.session import KedroServiceSession
from kedro.framework.session import service_session as service_session_module
from kedro.framework.session.abstract_session import KedroSessionError
from kedro.framework.session.service_session import _inject_runtime_datasets
from kedro.pipeline import Pipeline, node
from kedro.runner import ThreadRunner
from kedro.utils import KedroExperimentalWarning
from tests.framework.session.conftest import _mock_imported_settings_paths, _write_yaml

_FAKE_PIPELINE_NAME = "fake_pipeline"


def _identity(x):
    return x


def _first(x, *_):
    return x


def _pipeline_with_inputs(*inputs):
    """A real pipeline whose free inputs are exactly `inputs`."""
    return Pipeline(
        [node(_identity, name, f"{name}_out", name=f"{name}_node") for name in inputs]
    )


def _patch_pipelines(mocker, pipeline):
    """Register `pipeline` as `_FAKE_PIPELINE_NAME` in the project pipelines."""
    mock_pipelines = mocker.patch("kedro.framework.session.service_session.pipelines")
    mock_pipelines.__getitem__.side_effect = {_FAKE_PIPELINE_NAME: pipeline}.__getitem__
    return mock_pipelines


@pytest.fixture
def fake_run_id(mocker):
    run_id = "fake_run_id"
    mocker.patch(
        "kedro.framework.session.service_session.generate_timestamp",
        return_value=run_id,
    )
    return run_id


class FakeException(Exception):
    """Fake exception class for testing purposes"""


class CustomConfigLoader(AbstractConfigLoader):
    """A loader that isn't an `OmegaConfigLoader`, for testing only."""


class TestKedroServiceSession:
    def test_create_emits_experimental_warning(self, fake_project, monkeypatch):
        monkeypatch.setattr(
            KedroServiceSession, "__kedro_experimental_warned__", False, raising=False
        )
        with pytest.warns(
            KedroExperimentalWarning, match="KedroServiceSession is experimental"
        ):
            KedroServiceSession.create(project_path=fake_project)

    @pytest.mark.parametrize("env", [None, "test_env"])
    def test_create_session(self, fake_project, env):
        session = KedroServiceSession.create(
            project_path=fake_project,
            env=env,
        )
        assert uuid.UUID(session.session_id, version=4)
        assert session._project_path == fake_project.resolve()
        assert session.env == env
        assert session._conf_source == str(fake_project / "conf")

    def test_create_with_custom_session_id(self, fake_project):
        session_id = "my_session"
        session = KedroServiceSession.create(
            project_path=fake_project,
            session_id=session_id,
        )
        assert session.session_id == session_id

    def test_load_context(self, fake_project):
        session = KedroServiceSession.create(project_path=fake_project)
        context = session.load_context()
        config_loader = session._get_config_loader()
        assert isinstance(context, KedroContext)
        assert isinstance(config_loader, OmegaConfigLoader)
        assert context.config_loader == config_loader

    def test_load_context_with_runtime_params(self, fake_project):
        session = KedroServiceSession.create(project_path=fake_project)
        runtime_params = {"param1": "value1"}
        context = session.load_context(runtime_params=runtime_params)
        assert context.config_loader.runtime_params == runtime_params

    def test_get_config_loader_trusted_runtime_params_by_default(self, fake_project):
        """Outside serving mode, the config loader is not restricted -- this is
        the behavior for trusted callers such as programmatic use of
        `KedroServiceSession`."""
        session = KedroServiceSession.create(project_path=fake_project)
        config_loader = session._get_config_loader()
        assert config_loader.restrict_runtime_params_type_selection is False

    def test_get_config_loader_untrusted_runtime_params(self, fake_project):
        """Serving mode -- what `http_server.py` enables for every `POST /run`
        request -- forces the config loader to restrict `runtime_params`-driven
        catalog `type` selection, regardless of `CONFIG_LOADER_ARGS`. See
        kedro-org/kedro#5706. Without a lazy loader, each run gets a new
        loader, so credentials resolve with that run's `runtime_params`."""
        _write_yaml(
            fake_project / "conf" / "base" / "credentials.yml",
            {"db": {"user": "${runtime_params:user, default}"}},
        )
        session = KedroServiceSession.create(
            project_path=fake_project, serving_mode=True
        )

        first = session._get_config_loader({"user": "first"})
        second = session._get_config_loader({"user": "second"})

        assert type(first) is OmegaConfigLoader
        assert first is not second
        assert first.restrict_runtime_params_type_selection is True
        assert first["credentials"] == {"db": {"user": "first"}}
        assert second["credentials"] == {"db": {"user": "second"}}

    @pytest.mark.usefixtures("mock_settings_config_loader_args")
    def test_get_config_loader_untrusted_overrides_config_loader_args(
        self, fake_project, mocker, caplog
    ):
        """Serving mode must force the restriction on even if a project's own
        `CONFIG_LOADER_ARGS` sets it to False -- an untrusted caller's
        classification must not be weakenable by project config -- and warn
        about the override."""
        mocker.patch(
            "kedro.framework.session.service_session.settings.CONFIG_LOADER_ARGS",
            {"restrict_runtime_params_type_selection": False},
        )
        with caplog.at_level(logging.WARNING):
            session = KedroServiceSession.create(
                project_path=fake_project, serving_mode=True
            )
        config_loader = session._get_config_loader()
        assert config_loader.restrict_runtime_params_type_selection is True
        assert "overrides `restrict_runtime_params_type_selection`" in caplog.text

    def test_load_context_with_envvar(self, fake_project, monkeypatch):
        monkeypatch.setenv("KEDRO_ENV", "my_fake_env")

        session = KedroServiceSession.create(fake_project)
        result = session.load_context()

        assert isinstance(result, KedroContext)
        assert result.__class__.__name__ == "KedroContext"
        assert result.env == "my_fake_env"

    def test_load_config_loader_with_envvar(self, fake_project, monkeypatch):
        monkeypatch.setenv("KEDRO_ENV", "my_fake_env")

        session = KedroServiceSession.create(fake_project)
        result = session._get_config_loader()

        assert isinstance(result, OmegaConfigLoader)
        assert result.__class__.__name__ == "OmegaConfigLoader"
        assert result.env == "my_fake_env"

    @pytest.mark.usefixtures("mock_settings_custom_context_class")
    def test_load_context_custom_context_class(self, fake_project):
        session = KedroServiceSession.create(fake_project)
        result = session.load_context()

        assert isinstance(result, KedroContext)
        assert result.__class__.__name__ == "MyContext"

    @pytest.mark.usefixtures("mock_settings_custom_config_loader_class")
    def test_load_config_loader_custom_config_loader_class(self, fake_project):
        session = KedroServiceSession.create(fake_project)
        result = session._get_config_loader()

        assert isinstance(result, AbstractConfigLoader)
        assert result.__class__.__name__ == "MyConfigLoader"

    @pytest.mark.usefixtures("mock_settings_config_loader_args")
    def test_load_config_loader_args(self, fake_project, mocker):
        session = KedroServiceSession.create(fake_project)
        result = session._get_config_loader()

        assert isinstance(result, OmegaConfigLoader)
        assert result.config_patterns["catalog"] == [
            "catalog*",
            "catalog*/**",
            "**/catalog*",
        ]
        assert result.config_patterns["spark"] == ["spark/*"]
        mocker.patch(
            "kedro.config.OmegaConfigLoader.__getitem__",
            return_value=["spark/*"],
        )
        assert result["spark"] == ["spark/*"]

    @pytest.mark.usefixtures("mock_settings_config_loader_args")
    def test_config_loader_args_no_env_overwrites_env(self, fake_project, mocker):
        session = KedroServiceSession.create(fake_project)
        result = session._get_config_loader()

        assert isinstance(result, OmegaConfigLoader)
        assert result.base_env == ""
        assert result.default_run_env == ""

    @pytest.mark.usefixtures("mock_settings_config_loader_args_env")
    def test_config_loader_args_overwrite_env(self, fake_project, mocker):
        session = KedroServiceSession.create(fake_project)
        result = session._get_config_loader()

        assert isinstance(result, OmegaConfigLoader)
        assert result.base_env == "something_new"
        assert result.default_run_env == ""

    def test_broken_config_loader(self, mock_settings_file_bad_config_loader_class):
        pattern = (
            "Invalid value 'tests.framework.session.conftest.BadConfigLoader' received "
            "for setting 'CONFIG_LOADER_CLASS'. "
            "It must be a subclass of 'kedro.config.abstract_config.AbstractConfigLoader'."
        )
        mock_settings = _ProjectSettings(
            settings_file=str(mock_settings_file_bad_config_loader_class)
        )
        with pytest.raises(ValidationError, match=re.escape(pattern)):
            assert mock_settings.CONFIG_LOADER_CLASS

    def test_logging_is_not_reconfigure(self, fake_project, caplog, mocker):
        caplog.set_level(logging.DEBUG, logger="kedro")

        mock_logging = mocker.patch.object(LOGGING, "configure")
        session = KedroServiceSession.create(fake_project)
        session.close()

        mock_logging.assert_not_called()

    @pytest.mark.usefixtures("mock_settings_context_class")
    @pytest.mark.parametrize(
        "pipeline_names, expected_scope",
        [
            (None, None),
            (["__default__"], None),
            ([_FAKE_PIPELINE_NAME], [_FAKE_PIPELINE_NAME]),
            (
                [_FAKE_PIPELINE_NAME, "other_pipeline"],
                [_FAKE_PIPELINE_NAME, "other_pipeline"],
            ),
            ([_FAKE_PIPELINE_NAME, "__default__"], None),
        ],
    )
    def test_run_sets_pipelines_to_validate(
        self,
        fake_project,
        mock_context_class,
        mock_runner,
        mocker,
        pipeline_names,
        expected_scope,
    ):
        """``KedroServiceSession.run`` scopes validation to the requested
        pipelines, mirroring ``KedroSession.run``. When ``__default__`` is
        among them, every registered pipeline is validated."""
        mocker.patch("kedro.framework.session.service_session._create_hook_manager")
        mocker.patch(
            "kedro.framework.session.service_session.pipelines",
            return_value={
                _FAKE_PIPELINE_NAME: mocker.Mock(),
                "__default__": mocker.Mock(),
            },
        )
        mock_context = mock_context_class.return_value
        mock_context._pipelines_to_validate = None

        with KedroServiceSession.create(
            project_path=fake_project, session_id="fake_id"
        ) as session:
            session.run(runner=mock_runner, pipeline_names=pipeline_names)

        assert mock_context._pipelines_to_validate == expected_scope

    @pytest.mark.usefixtures("mock_settings_context_class")
    @pytest.mark.parametrize(
        "pipeline_names, expected_requested",
        [
            (None, None),
            ([], None),
            ([_FAKE_PIPELINE_NAME], [_FAKE_PIPELINE_NAME]),
            (
                [_FAKE_PIPELINE_NAME, "other_pipeline"],
                [_FAKE_PIPELINE_NAME, "other_pipeline"],
            ),
        ],
    )
    def test_run_calls_set_requested(
        self,
        fake_project,
        mock_context_class,
        mock_runner,
        mocker,
        pipeline_names,
        expected_requested,
    ):
        """``KedroServiceSession.run`` calls ``pipelines.set_requested`` with the
        pipeline filter before the first dict access, so ``find_pipelines`` only
        imports the requested modules."""
        mocker.patch("kedro.framework.session.service_session._create_hook_manager")
        mock_pipelines = mocker.patch(
            "kedro.framework.session.service_session.pipelines"
        )

        with KedroServiceSession.create(
            project_path=fake_project, session_id="fake_id"
        ) as session:
            session.run(runner=mock_runner, pipeline_names=pipeline_names)

        mock_pipelines.set_requested.assert_called_once_with(expected_requested)

    @pytest.mark.usefixtures("mock_settings_context_class")
    def test_run_records_the_runner_name_of_a_real_instance(
        self, fake_project, mock_context_class, mocker
    ):
        """The runner is always an instance, and an instance has no `__name__`:
        reading one leaves the hooks with a repr carrying a memory address."""
        mock_hook = mocker.patch(
            "kedro.framework.session.service_session._create_hook_manager"
        ).return_value.hook
        mocker.patch(
            "kedro.framework.session.service_session.pipelines",
            return_value={"__default__": mocker.Mock()},
        )
        mocker.patch.object(ThreadRunner, "run", return_value={})

        with KedroServiceSession.create(
            project_path=fake_project, session_id="fake_id"
        ) as session:
            session.run(runner=ThreadRunner())

        run_params = mock_hook.before_pipeline_run.call_args.kwargs["run_params"]
        assert run_params["runner"] == "ThreadRunner"

    @pytest.mark.usefixtures("mock_settings_context_class")
    @pytest.mark.parametrize("fake_pipeline_name", [None, [_FAKE_PIPELINE_NAME]])
    def test_run(
        self,
        fake_project,
        fake_run_id,
        fake_pipeline_name,
        mock_context_class,
        mock_runner,
        mocker,
    ):
        """Test running the project via the session"""

        mock_hook = mocker.patch(
            "kedro.framework.session.service_session._create_hook_manager"
        ).return_value.hook
        mock_pipelines = mocker.patch(
            "kedro.framework.session.service_session.pipelines",
            return_value={
                _FAKE_PIPELINE_NAME: mocker.Mock(),
                "__default__": mocker.Mock(),
            },
        )
        mock_context = mock_context_class.return_value
        mock_catalog = mock_context._get_catalog.return_value
        mock_pipeline = (
            mock_pipelines.__getitem__().__radd__.return_value.filter.return_value
        )
        with KedroServiceSession.create(
            project_path=fake_project, session_id="fake_id"
        ) as session:
            session.run(runner=mock_runner, pipeline_names=fake_pipeline_name)

        record_data = {
            "session_id": "fake_id",
            "run_id": fake_run_id,
            "project_path": fake_project.as_posix(),
            "env": mock_context.env,
            "kedro_version": kedro_version,
            "tags": None,
            "from_nodes": None,
            "to_nodes": None,
            "node_names": None,
            "from_inputs": None,
            "to_outputs": None,
            "load_versions": None,
            "runtime_params": {},
            "runtime_datasets": [],
            "pipeline_names": fake_pipeline_name or ["__default__"],
            "namespaces": None,
            "runner": "SequentialRunner",
            "only_missing_outputs": False,
        }

        mock_hook.before_pipeline_run.assert_called_once_with(
            run_params=record_data, pipeline=mock_pipeline, catalog=mock_catalog
        )
        mock_runner.run.assert_called_once_with(
            mock_pipeline,
            mock_catalog,
            session._hook_manager,
            run_id=fake_run_id,
            only_missing_outputs=False,
        )
        mock_hook.after_pipeline_run.assert_called_once_with(
            run_params=record_data,
            run_result=mock_runner.run.return_value,
            pipeline=mock_pipeline,
            catalog=mock_catalog,
        )

    def test_run_logs_package_name_when_outside_project(
        self,
        tmp_path,
        mock_package_name,
        mock_context_class,
        mock_runner,
        caplog,
        monkeypatch,
        mocker,
    ):
        """Session run should log configured package name, not current directory."""
        from kedro.framework import project as kedro_project

        monkeypatch.setattr(kedro_project, "PACKAGE_NAME", mock_package_name)

        # Create a temporary directory outside of the project
        outside_dir = tmp_path / "outside"
        outside_dir.mkdir()
        pyproject_path = tmp_path / "pyproject.toml"
        if pyproject_path.exists():
            pyproject_path.unlink()

        # Change the current working directory to the outside directory
        monkeypatch.chdir(outside_dir)

        mocker.patch(
            "kedro.framework.session.service_session._create_hook_manager"
        ).return_value.hook
        mocker.patch(
            "kedro.framework.session.service_session.pipelines",
            return_value={
                _FAKE_PIPELINE_NAME: mocker.Mock(),
                "__default__": mocker.Mock(),
            },
        )
        with KedroServiceSession.create(
            project_path=tmp_path, session_id="fake_id"
        ) as session:
            session.run(runner=mock_runner)

        assert f"Kedro project {mock_package_name}" in caplog.text

    @pytest.mark.usefixtures("mock_settings_context_class")
    @pytest.mark.parametrize("fake_pipeline_name", [None, [_FAKE_PIPELINE_NAME]])
    @pytest.mark.parametrize("match_pattern", [True, False])
    def test_run_thread_runner(
        self,
        fake_project,
        fake_run_id,
        fake_pipeline_name,
        mock_context_class,
        mock_thread_runner,
        mocker,
        match_pattern,
    ):
        """Test running the project via the session"""

        mock_hook = mocker.patch(
            "kedro.framework.session.service_session._create_hook_manager"
        ).return_value.hook

        mock_node1 = mocker.Mock()
        mock_node1.name = "test_node_1"
        mock_node1.outputs = ["output1"]

        mock_node2 = mocker.Mock()
        mock_node2.name = "test_node_2"
        mock_node2.outputs = ["output2"]

        ds_mock = mocker.Mock()
        ds_mock.nodes = [mock_node1, mock_node2]
        ds_mock.datasets.return_value = ["ds_1", "ds_2"]

        filter_mock = mocker.Mock()
        filter_mock.__add__ = mocker.Mock(return_value=ds_mock)
        filter_mock.__radd__ = mocker.Mock(return_value=ds_mock)

        filter_mock.filter.return_value = ds_mock

        class _PipelinesDict(dict):
            def set_requested(self, _):
                pass

        mocker.patch(
            "kedro.framework.session.service_session.pipelines",
            _PipelinesDict(
                {_FAKE_PIPELINE_NAME: filter_mock, "__default__": filter_mock}
            ),
        )
        mocker.patch(
            "kedro.io.data_catalog.CatalogConfigResolver.match_dataset_pattern",
            return_value=match_pattern,
        )

        with KedroServiceSession.create(
            project_path=fake_project, session_id="fake_id"
        ) as session:
            session.run(runner=mock_thread_runner, pipeline_names=fake_pipeline_name)

        mock_context = mock_context_class.return_value
        record_data = {
            "session_id": "fake_id",
            "run_id": fake_run_id,
            "project_path": fake_project.as_posix(),
            "env": mock_context.env,
            "kedro_version": kedro_version,
            "tags": None,
            "from_nodes": None,
            "to_nodes": None,
            "node_names": None,
            "from_inputs": None,
            "to_outputs": None,
            "load_versions": None,
            "runtime_params": {},
            "runtime_datasets": [],
            "pipeline_names": fake_pipeline_name or ["__default__"],
            "namespaces": None,
            "runner": "ThreadRunner",
            "only_missing_outputs": False,
        }
        mock_catalog = mock_context._get_catalog.return_value
        mock_pipeline = filter_mock.filter().filter()

        mock_hook.before_pipeline_run.assert_called_once_with(
            run_params=record_data, pipeline=mock_pipeline, catalog=mock_catalog
        )
        mock_thread_runner.run.assert_called_once_with(
            mock_pipeline,
            mock_catalog,
            session._hook_manager,
            run_id=fake_run_id,
            only_missing_outputs=False,
        )
        mock_hook.after_pipeline_run.assert_called_once_with(
            run_params=record_data,
            run_result=mock_thread_runner.run.return_value,
            pipeline=mock_pipeline,
            catalog=mock_catalog,
        )

    @pytest.mark.usefixtures("mock_settings_context_class")
    def test_run_non_existent_pipeline(self, fake_project, mock_runner, mocker):
        pattern = (
            "Failed to find the pipeline named 'doesnotexist'. "
            "It needs to be generated and returned "
            "by the 'register_pipelines' function."
        )
        mocker.patch(
            "kedro_telemetry.plugin._check_for_telemetry_consent",
            return_value=False,
        )
        with pytest.raises(ValueError, match=re.escape(pattern)):
            with KedroServiceSession.create(project_path=fake_project) as session:
                session.run(runner=mock_runner, pipeline_names=["doesnotexist"])

    @pytest.mark.usefixtures("mock_settings_context_class")
    def test_run_non_existent_pipeline_with_suggestion(
        self, fake_project, mock_runner, mocker
    ):
        """When a non-existent pipeline name has close matches, error includes suggestions."""
        mocker.patch(
            "kedro_telemetry.plugin._check_for_telemetry_consent",
            return_value=False,
        )
        mocker.patch(
            "kedro.framework.session.service_session.get_close_matches",
            return_value=["__default__", "data_engineering"],
        )
        with pytest.raises(ValueError) as exc_info:
            with KedroServiceSession.create(project_path=fake_project) as session:
                session.run(runner=mock_runner, pipeline_names=["__defult__"])
        msg = str(exc_info.value)
        assert "Failed to find the pipeline named '__defult__'" in msg
        assert "Did you mean one of these instead?" in msg
        assert "__default__" in msg

    @pytest.mark.usefixtures("mock_settings_context_class")
    def test_run_nonexistent_pipeline_resets_filter_for_suggestions(
        self, fake_project, mock_context_class, mock_runner, mocker
    ):
        """set_requested(None) is called before keys() in the error path so that
        suggestions are drawn from all registered pipelines, not just the active filter."""
        mocker.patch("kedro.framework.session.service_session._create_hook_manager")
        mock_pipelines = mocker.patch(
            "kedro.framework.session.service_session.pipelines"
        )
        mock_pipelines.__getitem__.side_effect = KeyError("nonexistent")
        mock_pipelines.keys.return_value = ["__default__", "data_engineering"]

        with pytest.raises(ValueError):
            with KedroServiceSession.create(project_path=fake_project) as session:
                session.run(runner=mock_runner, pipeline_names=["nonexistent"])

        assert mock_pipelines.set_requested.call_args_list == [
            mocker.call(["nonexistent"]),
            mocker.call(None),
        ]
        mock_pipelines.keys.assert_called_once()

    @pytest.mark.usefixtures("mock_settings_context_class")
    @pytest.mark.parametrize("fake_pipeline_name", [None, [_FAKE_PIPELINE_NAME]])
    def test_run_exception(
        self,
        fake_project,
        fake_run_id,
        fake_pipeline_name,
        mock_context_class,
        mock_runner,
        mocker,
        caplog,
    ):
        """Test exception being raised during the run"""
        mock_hook = mocker.patch(
            "kedro.framework.session.service_session._create_hook_manager"
        ).return_value.hook
        mock_pipelines = mocker.patch(
            "kedro.framework.session.service_session.pipelines",
            return_value={
                _FAKE_PIPELINE_NAME: mocker.Mock(),
                "__default__": mocker.Mock(),
            },
        )
        mock_context = mock_context_class.return_value
        mock_catalog = mock_context._get_catalog.return_value
        error = FakeException("You shall not pass!")
        mock_runner.run.side_effect = error  # runner.run() raises an error
        mock_pipeline = (
            mock_pipelines.__getitem__().__radd__.return_value.filter.return_value
        )

        with pytest.raises(FakeException) as exc_info:
            session = KedroServiceSession.create(
                project_path=fake_project, session_id="fake_id"
            )
            session.run(runner=mock_runner, pipeline_names=fake_pipeline_name)

        record_data = {
            "session_id": "fake_id",
            "run_id": fake_run_id,
            "project_path": fake_project.as_posix(),
            "env": mock_context.env,
            "kedro_version": kedro_version,
            "tags": None,
            "from_nodes": None,
            "to_nodes": None,
            "node_names": None,
            "from_inputs": None,
            "to_outputs": None,
            "load_versions": None,
            "runtime_params": {},
            "runtime_datasets": [],
            "pipeline_names": fake_pipeline_name or ["__default__"],
            "namespaces": None,
            "runner": "SequentialRunner",
            "only_missing_outputs": False,
        }

        mock_hook.on_pipeline_error.assert_called_once_with(
            error=error,
            run_params=record_data,
            pipeline=mock_pipeline,
            catalog=mock_catalog,
        )

        mock_hook.after_pipeline_run.assert_not_called()
        msg = str(exc_info.value)
        assert "You shall not pass!" in msg
        assert isinstance(exc_info.value, FakeException)

    @pytest.mark.usefixtures("mock_settings_context_class")
    def test_session_raise_error_with_invalid_runner_instance(
        self, fake_project, mocker
    ):
        mocker.patch(
            "kedro.framework.session.service_session.pipelines",
            return_value={
                "__default__": mocker.Mock(),
            },
        )
        mock_runner_class = mocker.patch("kedro.runner.SequentialRunner")

        session = KedroServiceSession.create(
            project_path=fake_project, session_id="fake_id"
        )
        with pytest.raises(
            KedroSessionError,
            match="KedroServiceSession expect an instance of Runner instead of a class.",
        ):
            # Execute run with SequentialRunner class instead of SequentialRunner()
            session.run(runner=mock_runner_class)

    @pytest.mark.usefixtures("mock_settings_context_class")
    def test_multiple_runs(self, fake_project, mock_runner, mocker):
        """Test that running multiple times in the same session works and generates different run_ids."""
        mocker.patch(
            "kedro.framework.session.service_session.generate_timestamp",
            side_effect=["first_run", "second_run"],
        )
        mocker.patch(
            "kedro.framework.session.service_session._create_hook_manager"
        ).return_value.hook
        mocker.patch(
            "kedro.framework.session.service_session.pipelines",
            return_value={
                _FAKE_PIPELINE_NAME: mocker.Mock(),
                "__default__": mocker.Mock(),
            },
        )

        with KedroServiceSession.create(
            project_path=fake_project, session_id="fake_id"
        ) as session:
            session.run(
                runner=mock_runner,
                pipeline_names=[_FAKE_PIPELINE_NAME],
                runtime_params={"param1": "value1"},
            )
            first_run_id = (
                session._hook_manager.hook.before_pipeline_run.call_args.kwargs[
                    "run_params"
                ]["run_id"]
            )
            first_runtime_params = (
                session._hook_manager.hook.before_pipeline_run.call_args.kwargs[
                    "run_params"
                ]["runtime_params"]
            )
            first_session_id = (
                session._hook_manager.hook.before_pipeline_run.call_args.kwargs[
                    "run_params"
                ]["session_id"]
            )

            session.run(
                runner=mock_runner,
                pipeline_names=_FAKE_PIPELINE_NAME,
                runtime_params={"param2": "value2"},
            )
            second_run_id = (
                session._hook_manager.hook.before_pipeline_run.call_args.kwargs[
                    "run_params"
                ]["run_id"]
            )
            second_runtime_params = (
                session._hook_manager.hook.before_pipeline_run.call_args.kwargs[
                    "run_params"
                ]["runtime_params"]
            )
            second_session_id = (
                session._hook_manager.hook.before_pipeline_run.call_args.kwargs[
                    "run_params"
                ]["session_id"]
            )
        assert first_session_id == second_session_id
        assert first_run_id == "first_run"
        assert second_run_id == "second_run"
        assert first_runtime_params == {"param1": "value1"}
        assert second_runtime_params == {"param2": "value2"}

    @pytest.mark.usefixtures("mock_settings_context_class")
    def test_run_injects_runtime_datasets(
        self, fake_project, mock_context_class, mock_runner, mocker
    ):
        """`runtime_datasets` should be injected into the run's catalog via
        `catalog._inject`, and recorded (by name only) in the hook payload."""
        mock_hook = mocker.patch(
            "kedro.framework.session.service_session._create_hook_manager"
        ).return_value.hook
        _patch_pipelines(mocker, _pipeline_with_inputs("input_df"))
        mock_context = mock_context_class.return_value
        mock_catalog = mock_context._get_catalog.return_value
        mock_runner.__name__ = "SequentialRunner"

        with KedroServiceSession.create(
            project_path=fake_project, session_id="fake_id"
        ) as session:
            session.run(
                runner=mock_runner,
                pipeline_names=[_FAKE_PIPELINE_NAME],
                runtime_datasets={"input_df": "some_raw_value"},
            )

        mock_catalog._inject.assert_any_call("input_df", "some_raw_value")
        recorded_datasets = mock_hook.before_pipeline_run.call_args.kwargs[
            "run_params"
        ]["runtime_datasets"]
        assert recorded_datasets == ["input_df"]

    @pytest.mark.usefixtures("mock_settings_context_class")
    @pytest.mark.parametrize("runtime_datasets", [None, {}])
    def test_run_without_runtime_datasets_skips_injection(
        self, fake_project, mock_context_class, mock_runner, mocker, runtime_datasets
    ):
        """`runtime_datasets=None`/`{}` should be a no-op: no catalog writes, and
        an empty list recorded in the hook payload."""
        mock_hook = mocker.patch(
            "kedro.framework.session.service_session._create_hook_manager"
        ).return_value.hook
        mocker.patch(
            "kedro.framework.session.service_session.pipelines",
            return_value={
                _FAKE_PIPELINE_NAME: mocker.Mock(),
                "__default__": mocker.Mock(),
            },
        )
        mock_context = mock_context_class.return_value
        mock_catalog = mock_context._get_catalog.return_value
        mock_runner.__name__ = "SequentialRunner"

        with KedroServiceSession.create(
            project_path=fake_project, session_id="fake_id"
        ) as session:
            session.run(
                runner=mock_runner,
                pipeline_names=[_FAKE_PIPELINE_NAME],
                runtime_datasets=runtime_datasets,
            )

        mock_catalog.__setitem__.assert_not_called()
        mock_catalog._inject.assert_not_called()
        recorded_datasets = mock_hook.before_pipeline_run.call_args.kwargs[
            "run_params"
        ]["runtime_datasets"]
        assert recorded_datasets == []

    @pytest.mark.usefixtures("mock_settings_context_class")
    def test_multiple_runs_with_different_runtime_datasets(
        self, fake_project, mock_context_class, mock_runner, mocker
    ):
        """Each `run()` call injects only its own `runtime_datasets`, independent
        of any other run in the same session."""
        mocker.patch(
            "kedro.framework.session.service_session._create_hook_manager"
        ).return_value.hook
        _patch_pipelines(mocker, _pipeline_with_inputs("input_1", "input_2"))
        mock_context = mock_context_class.return_value
        mock_catalog = mock_context._get_catalog.return_value
        mock_runner.__name__ = "SequentialRunner"

        with KedroServiceSession.create(
            project_path=fake_project, session_id="fake_id"
        ) as session:
            session.run(
                runner=mock_runner,
                pipeline_names=[_FAKE_PIPELINE_NAME],
                runtime_datasets={"input_1": "value_1"},
            )
            first_runtime_datasets = (
                session._hook_manager.hook.before_pipeline_run.call_args.kwargs[
                    "run_params"
                ]["runtime_datasets"]
            )

            session.run(
                runner=mock_runner,
                pipeline_names=[_FAKE_PIPELINE_NAME],
                runtime_datasets={"input_2": "value_2"},
            )
            second_runtime_datasets = (
                session._hook_manager.hook.before_pipeline_run.call_args.kwargs[
                    "run_params"
                ]["runtime_datasets"]
            )

        assert first_runtime_datasets == ["input_1"]
        assert second_runtime_datasets == ["input_2"]
        mock_catalog._inject.assert_any_call("input_1", "value_1")
        mock_catalog._inject.assert_any_call("input_2", "value_2")

    def test_create_serving_mode_preloads_all_pipelines(self, fake_project, mocker):
        """create(serving_mode=True) calls set_requested(None) to clear any filter and
        then iterates the singleton so _load_data() is triggered before requests start."""
        mocker.patch("kedro.framework.session.service_session._create_hook_manager")
        mock_pipelines = mocker.patch(
            "kedro.framework.session.service_session.pipelines"
        )

        KedroServiceSession.create(
            project_path=fake_project, session_id="fake_id", serving_mode=True
        )

        mock_pipelines.set_requested.assert_called_once_with(None)
        mock_pipelines.__iter__.assert_called()

    @pytest.mark.parametrize(
        "config_loader_class, serving_mode, warns, warns_about_type_selection",
        [
            (LazyOmegaConfigLoader, True, False, False),
            (OmegaConfigLoader, True, True, False),
            (CustomConfigLoader, True, True, True),
            (OmegaConfigLoader, False, False, False),
        ],
    )
    def test_warns_when_serving_without_a_lazy_config_loader(
        self,
        fake_project,
        mocker,
        caplog,
        config_loader_class,
        serving_mode,
        warns,
        warns_about_type_selection,
    ):
        """Only sessions declared as serving concurrent runs warn: single runs,
        such as `kedro run`, don't need to."""

        class MockSettings(_ProjectSettings):
            _CONFIG_LOADER_CLASS = _HasSharedParentClassValidator(
                "CONFIG_LOADER_CLASS", default=lambda *_: config_loader_class
            )

        _mock_imported_settings_paths(mocker, MockSettings())
        mocker.patch("kedro.framework.session.service_session.pipelines")

        with caplog.at_level(logging.WARNING):
            KedroServiceSession.create(
                project_path=fake_project, serving_mode=serving_mode
            )

        messages = [
            record.getMessage()
            for record in caplog.records
            if "not `LazyOmegaConfigLoader`" in record.getMessage()
        ]
        assert len(messages) == int(warns)
        if warns:
            assert f"`{config_loader_class.__name__}`" in messages[0]
            assert ("reject dataset types" in messages[0]) is warns_about_type_selection

    def test_serving_mode_accepts_any_config_loader_class(self, fake_project, mocker):
        """Serving mode only passes the type-selection restriction to an
        `OmegaConfigLoader`, so a loader whose constructor doesn't accept it
        still works."""

        class StrictConfigLoader(AbstractConfigLoader):
            def __init__(
                self,
                conf_source,
                env=None,
                runtime_params=None,
                base_env=None,
                default_run_env=None,
            ):
                super().__init__(
                    conf_source=conf_source, env=env, runtime_params=runtime_params
                )

        class MockSettings(_ProjectSettings):
            _CONFIG_LOADER_CLASS = _HasSharedParentClassValidator(
                "CONFIG_LOADER_CLASS", default=lambda *_: StrictConfigLoader
            )

        _mock_imported_settings_paths(mocker, MockSettings())
        mocker.patch("kedro.framework.session.service_session.pipelines")

        session = KedroServiceSession.create(
            project_path=fake_project, serving_mode=True
        )

        assert isinstance(
            session._get_config_loader({"user": "first"}), StrictConfigLoader
        )

    @pytest.mark.usefixtures("mock_settings_custom_config_loader_class")
    def test_cli_mode_allows_non_omega_config_loader_class(self, fake_project):
        """The same custom loader that serving mode rejects must continue to
        work in ordinary CLI mode (serving_mode=False, the default) -- the
        restriction is serving-mode-only."""
        session = KedroServiceSession.create(project_path=fake_project)
        assert session._serving_mode is False
        assert session._get_config_loader().__class__.__name__ == "MyConfigLoader"

    @pytest.mark.usefixtures("mock_settings_context_class")
    def test_run_in_serving_mode_skips_set_requested(
        self, fake_project, mock_runner, mocker
    ):
        """run() must not call set_requested() when serving mode is active; all pipelines
        are already loaded and mutating the shared singleton would break concurrent requests."""
        mocker.patch("kedro.framework.session.service_session._create_hook_manager")
        mock_pipelines = mocker.patch(
            "kedro.framework.session.service_session.pipelines"
        )

        with KedroServiceSession.create(
            project_path=fake_project, session_id="fake_id", serving_mode=True
        ) as session:
            session.run(runner=mock_runner, pipeline_names=[_FAKE_PIPELINE_NAME])

        # set_requested must only have been called once — during preload in create(),
        # never during run().
        mock_pipelines.set_requested.assert_called_once_with(None)

    def test_serving_mode_flag_stays_false_when_preload_fails(
        self, fake_project, mocker
    ):
        """If pipeline preloading raises, _serving_mode must remain False so that
        subsequent run() calls still use set_requested() rather than operating
        against an empty pipeline registry."""
        mocker.patch("kedro.framework.session.service_session._create_hook_manager")
        mocker.patch("kedro.framework.session.service_session.pipelines")
        session = KedroServiceSession.create(project_path=fake_project)
        mocker.patch.object(
            session, "_preload_pipelines", side_effect=RuntimeError("broken pipelines")
        )

        with pytest.raises(RuntimeError, match="broken pipelines"):
            session._enable_serving_mode()

        assert session._serving_mode is False

    @pytest.mark.usefixtures("mock_settings_context_class")
    def test_serving_mode_concurrent_runs_do_not_raise(
        self, fake_project, mock_runner, mocker
    ):
        """Stress test: many threads calling run() concurrently on a serving_mode=True
        session must not raise. Pipelines are preloaded once during create() and never
        mutated per-request, so concurrent run() calls should only read shared state."""
        mocker.patch("kedro.framework.session.service_session._create_hook_manager")
        mocker.patch(
            "kedro.framework.session.service_session.pipelines",
            return_value={
                _FAKE_PIPELINE_NAME: mocker.Mock(),
                "__default__": mocker.Mock(),
            },
        )

        session = KedroServiceSession.create(
            project_path=fake_project, session_id="fake_id", serving_mode=True
        )

        num_threads = 20
        with ThreadPoolExecutor(max_workers=num_threads) as executor:
            futures = [
                executor.submit(
                    session.run,
                    runner=mock_runner,
                    pipeline_names=[_FAKE_PIPELINE_NAME],
                )
                for _ in range(num_threads)
            ]
            # future.result() re-raises any exception that occurred in the thread.
            results = [future.result() for future in as_completed(futures)]

        assert len(results) == num_threads


@pytest.mark.usefixtures("mock_settings_lazy_config_loader_class")
class TestLazyConfigLoader:
    """With `LazyOmegaConfigLoader`, the session preloads one loader at creation
    and gives each run a copy of it."""

    @pytest.fixture(autouse=True)
    def project_pipelines(self, mocker):
        return mocker.patch("kedro.framework.session.service_session.pipelines")

    @pytest.fixture
    def conf(self, fake_project):
        conf = fake_project / "conf"
        _write_yaml(
            conf / "base" / "parameters.yml",
            {"model": {"name": "${runtime_params:model_name, default}"}},
        )
        _write_yaml(
            conf / "base" / "catalog.yml",
            {
                "cars": {
                    "type": "${runtime_params:dataset_type, pandas.CSVDataset}",
                    "filepath": "${runtime_params:filepath, cars.csv}",
                }
            },
        )
        return conf

    @pytest.mark.parametrize("serving_mode", [False, True])
    def test_create_preloads_one_shared_loader(
        self, fake_project, conf, mocker, serving_mode
    ):
        preload = mocker.spy(LazyOmegaConfigLoader, "preload")

        session = KedroServiceSession.create(
            project_path=fake_project, serving_mode=serving_mode
        )

        assert preload.call_count == 1
        assert isinstance(session._shared_config_loader, LazyOmegaConfigLoader)

    @pytest.mark.parametrize("serving_mode, restricted", [(False, False), (True, True)])
    def test_each_run_gets_its_own_loader_copy(
        self, fake_project, conf, serving_mode, restricted
    ):
        session = KedroServiceSession.create(
            project_path=fake_project, serving_mode=serving_mode
        )

        first = session.load_context(runtime_params={"model_name": "first"})
        second = session.load_context(runtime_params={"model_name": "second"})

        assert isinstance(first.config_loader, LazyOmegaConfigLoader)
        assert first.config_loader is not session._shared_config_loader
        assert first.config_loader["parameters"]["model"]["name"] == "first"
        assert second.config_loader["parameters"]["model"]["name"] == "second"
        assert first.config_loader.restrict_runtime_params_type_selection is restricted

    def test_files_changed_after_create_are_ignored(self, fake_project, conf):
        session = KedroServiceSession.create(project_path=fake_project)
        _write_yaml(conf / "base" / "parameters.yml", {"model": {"name": "changed"}})

        parameters = session.load_context().config_loader["parameters"]

        assert parameters["model"]["name"] == "default"

    def test_config_pattern_changes_stay_in_their_run(self, fake_project, conf):
        _write_yaml(conf / "base" / "spark.yml", {"executor": "2g"})
        session = KedroServiceSession.create(project_path=fake_project)

        run_loader = session.load_context().config_loader
        run_loader.config_patterns["spark"] = ["spark*"]

        assert run_loader["spark"] == {"executor": "2g"}
        assert "spark" not in session.load_context().config_loader.config_patterns

    def test_invalid_yaml_fails_create(self, fake_project, conf):
        (conf / "base" / "parameters.yml").write_text("model: [unclosed")

        with pytest.raises(ParserError, match="Invalid YAML"):
            KedroServiceSession.create(project_path=fake_project)

    def test_runs_do_not_take_the_config_loading_lock(
        self, fake_project, conf, mock_runner, mocker, project_pipelines
    ):
        project_pipelines.__getitem__.side_effect = {
            "__default__": _pipeline_with_inputs("cars")
        }.__getitem__
        lock = mocker.patch.object(service_session_module, "_CONFIG_LOADING_LOCK")
        session = KedroServiceSession.create(
            project_path=fake_project, serving_mode=True
        )

        session.run(runner=mock_runner, runtime_params={"model_name": "first"})

        lock.__enter__.assert_not_called()
        catalog = mock_runner.run.call_args.args[1]
        assert catalog.load("params:model") == {"name": "first"}

    def test_serving_mode_forces_type_selection_restriction(
        self, fake_project, conf, mocker, caplog
    ):
        mocker.patch(
            "kedro.framework.session.service_session.settings.CONFIG_LOADER_ARGS",
            {
                "base_env": "base",
                "default_run_env": "local",
                "restrict_runtime_params_type_selection": False,
            },
        )

        with caplog.at_level(logging.WARNING):
            session = KedroServiceSession.create(
                project_path=fake_project, serving_mode=True
            )

        assert session._get_config_loader().restrict_runtime_params_type_selection
        assert "overrides `restrict_runtime_params_type_selection`" in caplog.text
        assert "not supported in credentials" not in caplog.text

    def test_concurrent_serving_runs_resolve_their_own_runtime_params(
        self, fake_project, conf
    ):
        session = KedroServiceSession.create(
            project_path=fake_project, serving_mode=True
        )

        def resolve_catalog(i: int) -> bool:
            malicious = i % 3 == 0
            runtime_params = {"filepath": f"cars_{i}.csv"}
            if malicious:
                runtime_params["dataset_type"] = "pickle.PickleDataset"
            config_loader = session.load_context(runtime_params).config_loader
            try:
                catalog = config_loader["catalog"]
            except InterpolationResolutionError:
                return malicious
            return not malicious and catalog["cars"]["filepath"] == f"cars_{i}.csv"

        with ThreadPoolExecutor(max_workers=16) as executor:
            assert all(executor.map(resolve_catalog, range(120)))


class TestConfigLoadingLock:
    """Loaders other than `LazyOmegaConfigLoader` replace OmegaConf's
    process-global `runtime_params` resolver while resolving, so concurrent
    runs must load their configuration one at a time."""

    def test_concurrent_runs_load_configuration_one_at_a_time(
        self, fake_project, mock_runner, mocker, request
    ):
        first_resolving = threading.Event()
        second_waiting = threading.Event()

        def pause():
            if threading.current_thread().name == "first":
                first_resolving.set()
                # Without the lock, the second run would now replace the
                # `runtime_params` resolver used by the rest of this resolution.
                if not second_waiting.wait(timeout=10):
                    raise RuntimeError("The second run never reached the lock.")
            return "paused"

        _register_resolver("pause", pause, replace=True)
        request.addfinalizer(lambda: OmegaConf.clear_resolver("pause"))
        project_pipelines = mocker.patch(
            "kedro.framework.session.service_session.pipelines"
        )
        project_pipelines.__getitem__.side_effect = {
            "__default__": _pipeline_with_inputs("cars")
        }.__getitem__

        real_lock = service_session_module._CONFIG_LOADING_LOCK

        class SignallingLock:
            def __enter__(self):
                if threading.current_thread().name == "second":
                    second_waiting.set()
                return real_lock.__enter__()

            def __exit__(self, *exc_info):
                return real_lock.__exit__(*exc_info)

        mocker.patch.object(
            service_session_module, "_CONFIG_LOADING_LOCK", SignallingLock()
        )

        conf = fake_project / "conf"
        _write_yaml(conf / "base" / "catalog.yml", {"cars": {"type": "MemoryDataset"}})
        # Keys are resolved in order, so `b_label` is resolved after the pause.
        _write_yaml(
            conf / "base" / "parameters.yml",
            {"a_paused": "${pause:}", "b_label": "${runtime_params:label}"},
        )
        session = KedroServiceSession.create(
            project_path=fake_project, serving_mode=True
        )
        errors = []

        def run(label):
            try:
                session.run(
                    run_id=label, runner=mock_runner, runtime_params={"label": label}
                )
            except Exception as exc:
                errors.append(exc)

        first = threading.Thread(target=run, args=("first",), name="first")
        second = threading.Thread(target=run, args=("second",), name="second")
        first.start()
        assert first_resolving.wait(timeout=10), errors
        second.start()
        first.join()
        second.join()

        assert errors == []
        labels = {
            call.kwargs["run_id"]: call.args[1].load("params:b_label")
            for call in mock_runner.run.call_args_list
        }
        assert labels == {"first": "first", "second": "second"}


class TestRuntimeDatasets:
    """`run()` only accepts free inputs of the pipeline being run, and never
    parameters, so injection cannot bypass validation or overwrite outputs.
    Validation of injected data itself is tested with `DataCatalog._inject`."""

    @pytest.fixture
    def run_with(self, fake_project, mock_context_class, mock_runner, mocker):
        mocker.patch("kedro.framework.session.service_session._create_hook_manager")
        mock_runner.__name__ = "SequentialRunner"
        pipeline = Pipeline(
            [
                node(_first, ["raw", "params:cfg"], "clean", name="clean_node"),
                node(_identity, "clean", "scored", name="score_node"),
            ]
        )
        _patch_pipelines(mocker, pipeline)
        mock_catalog = mock_context_class.return_value._get_catalog.return_value

        def _run(runtime_datasets, **kwargs):
            with KedroServiceSession.create(
                project_path=fake_project, session_id="fake_id"
            ) as session:
                session.run(
                    runner=mock_runner,
                    pipeline_names=[_FAKE_PIPELINE_NAME],
                    runtime_datasets=runtime_datasets,
                    **kwargs,
                )
            return mock_catalog

        return _run

    @pytest.mark.usefixtures("mock_settings_context_class")
    @pytest.mark.parametrize(
        "name, match",
        [
            ("params:cfg", "Cannot inject parameters"),
            ("parameters", "Cannot inject parameters"),
            ("clean", "Only free inputs"),
            ("scored", "Only free inputs"),
            ("unknown", "Only free inputs"),
        ],
    )
    def test_rejects_invalid_names(self, run_with, name, match):
        with pytest.raises(KedroSessionError, match=match):
            run_with({name: [1]})

    @pytest.mark.usefixtures("mock_settings_context_class")
    @pytest.mark.parametrize(
        "name, run_kwargs",
        [("raw", {}), ("clean", {"from_nodes": ["score_node"]})],
    )
    def test_accepts_free_inputs_of_filtered_pipeline(self, run_with, name, run_kwargs):
        catalog = run_with({name: [1]}, **run_kwargs)

        catalog._inject.assert_called_once_with(name, [1])

    def test_rejects_catalog_without_inject(self, mocker):
        """Custom catalogs without `_inject` cannot keep validators, so
        injection fails loudly instead of falling back to `__setitem__`."""
        catalog = mocker.MagicMock(spec=["__setitem__"])

        with pytest.raises(KedroSessionError, match="does not implement `_inject"):
            _inject_runtime_datasets(catalog, {"new_data": [1]})

        catalog.__setitem__.assert_not_called()
