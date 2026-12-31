from __future__ import annotations

import configparser
import copy
import json
import os
import re
import subprocess
import zipfile
from pathlib import Path

import pytest
import yaml
from omegaconf import OmegaConf, errors
from omegaconf.errors import InterpolationResolutionError, UnsupportedInterpolationType
from omegaconf.resolvers import oc
from yaml.parser import ParserError

from kedro.config import MissingConfigException, OmegaConfigLoader
from kedro.config.omegaconf_config import _register_resolver

_DEFAULT_RUN_ENV = "local"
_BASE_ENV = "base"


def _write_yaml(filepath: Path, config: dict):
    filepath.parent.mkdir(parents=True, exist_ok=True)
    yaml_str = yaml.dump(config)
    filepath.write_text(yaml_str)


def _write_json(filepath: Path, config: dict):
    filepath.parent.mkdir(parents=True, exist_ok=True)
    json_str = json.dumps(config)
    filepath.write_text(json_str)


@pytest.fixture
def _clear_replace_test_resolvers():
    # The resolvers below live in OmegaConf's process-global registry, so
    # clear them after each test: otherwise a re-run in the same process
    # would see the first registration skipped and pass even if that
    # registration were broken.
    yield
    for _name in ("replaceable_greet", "keepable_greet"):
        if OmegaConf.has_resolver(_name):
            OmegaConf.clear_resolver(_name)


def _write_dummy_ini(filepath: Path):
    filepath.parent.mkdir(parents=True, exist_ok=True)
    config = configparser.ConfigParser()
    config["prod"] = {"url": "postgresql://user:pass@url_prod/db"}
    config["staging"] = {"url": "postgresql://user:pass@url_staging/db"}
    with filepath.open("wt") as configfile:  # save
        config.write(configfile)


@pytest.fixture
def base_config(tmp_path):
    filepath = str(tmp_path / "cars.csv")
    return {
        "trains": {"type": "MemoryDataset"},
        "cars": {
            "type": "pandas.CSVDataset",
            "filepath": filepath,
            "save_args": {"index": True},
        },
    }


@pytest.fixture
def local_config(tmp_path):
    filepath = str(tmp_path / "cars.csv")
    return {
        "cars": {
            "type": "pandas.CSVDataset",
            "filepath": filepath,
            "save_args": {"index": False},
        },
        "boats": {"type": "MemoryDataset"},
    }


@pytest.fixture
def create_config_dir(tmp_path, base_config, local_config):
    base_catalog = tmp_path / _BASE_ENV / "catalog.yml"
    base_logging = tmp_path / _BASE_ENV / "logging.yml"
    base_spark = tmp_path / _BASE_ENV / "spark.yml"

    local_catalog = tmp_path / _DEFAULT_RUN_ENV / "catalog.yml"

    parameters = tmp_path / _BASE_ENV / "parameters.json"
    base_parameters = {"param1": 1, "param2": 2, "interpolated_param": "${test_env}"}
    base_global_parameters = {"test_env": "base"}
    local_global_parameters = {"test_env": "local"}

    _write_yaml(base_catalog, base_config)
    _write_yaml(local_catalog, local_config)

    # Empty Config
    _write_yaml(base_logging, {"version": 1})
    _write_yaml(base_spark, {"dummy": 1})

    _write_json(parameters, base_parameters)
    _write_json(tmp_path / _BASE_ENV / "parameters_global.json", base_global_parameters)
    _write_json(
        tmp_path / _DEFAULT_RUN_ENV / "parameters_global.json", local_global_parameters
    )


@pytest.fixture
def proj_catalog(tmp_path, base_config):
    proj_catalog = tmp_path / _BASE_ENV / "catalog.yml"
    _write_yaml(proj_catalog, base_config)


@pytest.fixture
def proj_catalog_nested(tmp_path):
    path = tmp_path / _BASE_ENV / "catalog" / "dir" / "nested.yml"
    _write_yaml(path, {"nested": {"type": "MemoryDataset"}})


@pytest.fixture
def proj_catalog_env_variable(tmp_path):
    path = tmp_path / _BASE_ENV / "catalog" / "dir" / "nested.yml"
    _write_yaml(path, {"test": {"file_path": "${oc.env:TEST_FILE_PATH}"}})


@pytest.fixture
def proj_credentials_env_variable(tmp_path):
    path = tmp_path / _DEFAULT_RUN_ENV / "credentials.yml"
    _write_yaml(
        path, {"user": {"name": "${oc.env:TEST_USERNAME}", "key": "${oc.env:TEST_KEY}"}}
    )


@pytest.fixture
def mlflow_config(tmp_path):
    base_mlflow = tmp_path / _BASE_ENV / "mlflow.yml"
    base_config = {
        "tracking": {
            "disable_tracking": {"pipelines": "[on_exit_notification]"},
            "experiment": {
                "name": "name-of-local-experiment",
            },
            "params": {"long_params_strategy": "tag"},
        }
    }
    local_mlflow = tmp_path / _DEFAULT_RUN_ENV / "mlflow.yml"
    local_config = {
        "tracking": {
            "experiment": {
                "name": "name-of-prod-experiment",
            },
        }
    }

    _write_yaml(base_mlflow, base_config)
    _write_yaml(local_mlflow, local_config)


use_config_dir = pytest.mark.usefixtures("create_config_dir")
use_proj_catalog = pytest.mark.usefixtures("proj_catalog")
use_credentials_env_variable_yml = pytest.mark.usefixtures(
    "proj_credentials_env_variable"
)
use_catalog_env_variable_yml = pytest.mark.usefixtures("proj_catalog_env_variable")


class TestOmegaConfigLoader:
    @use_config_dir
    def test_load_core_config_dict_syntax(self, tmp_path):
        """Make sure core config can be fetched with a dict [] access."""
        conf = OmegaConfigLoader(
            tmp_path, base_env=_BASE_ENV, default_run_env=_DEFAULT_RUN_ENV
        )
        params = conf["parameters"]
        catalog = conf["catalog"]

        assert params["param1"] == 1
        assert catalog["trains"]["type"] == "MemoryDataset"

    @use_config_dir
    def test_load_and_merge_dir_config_public_method(self, tmp_path):
        """``load_and_merge_dir_config`` loads and merges a single directory
        directly. It's kept as public API even though ``__getitem__`` no
        longer calls it, having been split into ``_read_dir_configs`` +
        ``_merge_and_resolve`` to allow caching the raw parse separately.
        """
        conf = OmegaConfigLoader(
            tmp_path, base_env=_BASE_ENV, default_run_env=_DEFAULT_RUN_ENV
        )
        processed_files: set = set()
        catalog = conf.load_and_merge_dir_config(
            str(tmp_path / _BASE_ENV),
            conf.config_patterns["catalog"],
            "catalog",
            processed_files,
        )

        assert catalog["trains"]["type"] == "MemoryDataset"
        assert processed_files

    @use_config_dir
    def test_load_core_config_get_syntax(self, tmp_path):
        """Make sure core config can be fetched with .get()"""
        conf = OmegaConfigLoader(
            tmp_path, base_env=_BASE_ENV, default_run_env=_DEFAULT_RUN_ENV
        )
        params = conf.get("parameters")
        catalog = conf.get("catalog")
        missing_conf = conf.get("missing_conf")

        assert params["param1"] == 1
        assert catalog["trains"]["type"] == "MemoryDataset"
        assert missing_conf is None

    @use_config_dir
    def test_load_local_config_overrides_base(self, tmp_path):
        """Make sure that configs from `local/` override the ones
        from `base/`"""
        conf = OmegaConfigLoader(
            tmp_path, base_env=_BASE_ENV, default_run_env=_DEFAULT_RUN_ENV
        )
        params = conf["parameters"]
        catalog = conf["catalog"]

        assert params["param1"] == 1
        assert catalog["trains"]["type"] == "MemoryDataset"
        assert catalog["cars"]["type"] == "pandas.CSVDataset"
        assert catalog["boats"]["type"] == "MemoryDataset"
        assert not catalog["cars"]["save_args"]["index"]

    @use_proj_catalog
    def test_load_base_config(self, tmp_path, base_config):
        """Test config loading if `local/` directory is empty"""
        (tmp_path / _DEFAULT_RUN_ENV).mkdir(exist_ok=True)
        catalog = OmegaConfigLoader(
            tmp_path, base_env=_BASE_ENV, default_run_env=_DEFAULT_RUN_ENV
        )["catalog"]
        assert catalog == base_config

    @use_proj_catalog
    def test_duplicate_patterns(self, tmp_path, base_config):
        """Test config loading if the glob patterns cover the same file"""
        (tmp_path / _DEFAULT_RUN_ENV).mkdir(exist_ok=True)
        conf = OmegaConfigLoader(
            tmp_path, base_env=_BASE_ENV, default_run_env=_DEFAULT_RUN_ENV
        )
        catalog1 = conf["catalog"]
        catalog2 = conf["catalog"]
        assert catalog1 == catalog2 == base_config

    def test_subdirs_dont_exist(self, tmp_path, base_config):
        """Check the error when config paths don't exist"""
        pattern = (
            r"Given configuration path either does not exist "
            r"or is not a valid directory\: {}"
        )
        with pytest.raises(MissingConfigException, match=pattern.format(".*base")):
            OmegaConfigLoader(
                tmp_path, base_env=_BASE_ENV, default_run_env=_DEFAULT_RUN_ENV
            )["catalog"]
        with pytest.raises(MissingConfigException, match=pattern.format(".*local")):
            proj_catalog = tmp_path / _BASE_ENV / "catalog.yml"
            _write_yaml(proj_catalog, base_config)
            print(
                OmegaConfigLoader(
                    tmp_path, base_env=_BASE_ENV, default_run_env=_DEFAULT_RUN_ENV
                )["catalog"]
            )

    @pytest.mark.usefixtures("create_config_dir", "proj_catalog", "proj_catalog_nested")
    def test_nested(self, tmp_path):
        """Test loading the config from subdirectories"""
        config_loader = OmegaConfigLoader(
            tmp_path, base_env=_BASE_ENV, default_run_env=_DEFAULT_RUN_ENV
        )
        config_loader.default_run_env = "prod"

        prod_catalog = tmp_path / "prod" / "catalog.yml"
        _write_yaml(prod_catalog, {})

        catalog = config_loader["catalog"]
        assert catalog.keys() == {"cars", "trains", "nested"}
        assert catalog["cars"]["type"] == "pandas.CSVDataset"
        assert catalog["cars"]["save_args"]["index"] is True
        assert catalog["nested"]["type"] == "MemoryDataset"

    @use_config_dir
    def test_nested_subdirs_duplicate(self, tmp_path, base_config):
        """Check the error when the configs from subdirectories contain
        duplicate keys"""
        nested = tmp_path / _BASE_ENV / "catalog" / "dir" / "nested.yml"
        _write_yaml(nested, base_config)

        pattern = (
            r"Duplicate keys found in "
            r"(.*catalog\.yml and .*nested\.yml|.*nested\.yml and .*catalog\.yml)"
            r"\: cars, trains"
        )
        with pytest.raises(ValueError, match=pattern):
            OmegaConfigLoader(
                tmp_path, base_env=_BASE_ENV, default_run_env=_DEFAULT_RUN_ENV
            )["catalog"]

    @use_config_dir
    def test_multiple_nested_subdirs_duplicates(
        self, tmp_path, base_config, local_config
    ):
        """Check the error when several config files from subdirectories contain
        duplicate keys"""
        nested = tmp_path / _BASE_ENV / "catalog" / "dir" / "nested.yml"
        _write_yaml(nested, base_config)

        local = tmp_path / _BASE_ENV / "catalog" / "dir" / "local.yml"
        _write_yaml(local, local_config)

        pattern_catalog_nested = (
            r"Duplicate keys found in "
            r"(.*catalog\.yml and .*nested\.yml|.*nested\.yml and .*catalog\.yml)"
            r"\: cars, trains"
        )
        pattern_catalog_local = (
            r"Duplicate keys found in "
            r"(.*catalog\.yml and .*local\.yml|.*local\.yml and .*catalog\.yml)"
            r"\: cars"
        )
        pattern_nested_local = (
            r"Duplicate keys found in "
            r"(.*nested\.yml and .*local\.yml|.*local\.yml and .*nested\.yml)"
            r"\: cars"
        )

        with pytest.raises(ValueError) as exc:
            OmegaConfigLoader(
                tmp_path, base_env=_BASE_ENV, default_run_env=_DEFAULT_RUN_ENV
            )["catalog"]
        assert re.search(pattern_catalog_nested, str(exc.value))
        assert re.search(pattern_catalog_local, str(exc.value))
        assert re.search(pattern_nested_local, str(exc.value))

    @use_config_dir
    @pytest.mark.parametrize("config_path", ["catalog.yml", "subfolder/catalog.yml"])
    def test_bad_config_syntax(self, tmp_path: Path, config_path):
        conf_env_path = tmp_path / _BASE_ENV
        conf_env_path.mkdir(parents=True, exist_ok=True)
        conf_path = conf_env_path / config_path
        conf_path.parent.mkdir(parents=True, exist_ok=True)
        (conf_env_path / config_path).write_text("bad:\nconfig")

        pattern = f"Invalid YAML or JSON file {conf_env_path.as_posix()}"
        with pytest.raises(ParserError, match=re.escape(pattern)):
            OmegaConfigLoader(
                tmp_path, base_env=_BASE_ENV, default_run_env=_DEFAULT_RUN_ENV
            )["catalog"]

    def test_lots_of_duplicates(self, tmp_path):
        data = {str(i): i for i in range(100)}
        _write_yaml(tmp_path / _BASE_ENV / "catalog1.yml", data)
        _write_yaml(tmp_path / _BASE_ENV / "catalog2.yml", data)

        conf = OmegaConfigLoader(
            tmp_path, base_env=_BASE_ENV, default_run_env=_DEFAULT_RUN_ENV
        )
        pattern = (
            r"Duplicate keys found in "
            r"(.*catalog2\.yml and .*catalog1\.yml|.*catalog1\.yml and .*catalog2\.yml)"
            r"\: .*\.\.\.$"
        )
        with pytest.raises(ValueError, match=pattern):
            conf["catalog"]

    @use_config_dir
    def test_same_key_in_same_dir(self, tmp_path, base_config):
        """Check the error if 2 files in the same config dir contain
        the same top-level key"""
        dup_json = tmp_path / _BASE_ENV / "catalog.json"
        cleaned_config = copy.deepcopy(base_config)
        cleaned_config["cars"]["filepath"] = str(cleaned_config["cars"]["filepath"])
        _write_json(dup_json, cleaned_config)

        pattern = (
            r"Duplicate keys found in "
            r"(.*catalog\.yml and .*catalog\.json|.*catalog\.json and .*catalog\.yml)"
            r"\: cars, trains"
        )
        with pytest.raises(ValueError, match=pattern):
            OmegaConfigLoader(tmp_path)["catalog"]

    @use_config_dir
    def test_same_namespace_different_key_in_same_dir(self, tmp_path):
        """Check no error if 2 files in the same config dir contain
        the same top-level key but different subkeys"""

        dup_yaml_1 = tmp_path / _BASE_ENV / "parameters_1.yml"
        dup_yaml_2 = tmp_path / _BASE_ENV / "parameters_2.yml"
        config_1 = {"namespace1": {"class1": {"key1": "value1_1", "key2": "value1_2"}}}
        config_2 = {"namespace1": {"class2": {"key1": "value2_1", "key2": "value2_2"}}}

        _write_yaml(dup_yaml_1, config_1)
        _write_yaml(dup_yaml_2, config_2)

        conf = OmegaConfigLoader(
            tmp_path, base_env=_BASE_ENV, default_run_env=_DEFAULT_RUN_ENV
        )["parameters"]
        assert (
            OmegaConf.select(OmegaConf.create(conf), ".namespace1.class1.key1")
            == "value1_1"
        )
        assert (
            OmegaConf.select(OmegaConf.create(conf), ".namespace1.class1.key2")
            == "value1_2"
        )
        assert (
            OmegaConf.select(OmegaConf.create(conf), ".namespace1.class2.key1")
            == "value2_1"
        )
        assert (
            OmegaConf.select(OmegaConf.create(conf), ".namespace1.class2.key2")
            == "value2_2"
        )

    @use_config_dir
    def test_pattern_key_not_found(self, tmp_path):
        """Check the error if no config files satisfy a given pattern"""
        key = "non-existent-pattern"
        pattern = f"No config patterns were found for '{key}' in your config loader"
        with pytest.raises(KeyError, match=pattern):
            OmegaConfigLoader(tmp_path)[key]

    @use_config_dir
    def test_cannot_load_non_yaml_or_json_files(self, tmp_path):
        db_patterns = {"db": ["db*"]}
        db_config_path = tmp_path / _BASE_ENV / "db.ini"
        _write_dummy_ini(db_config_path)

        conf = OmegaConfigLoader(
            tmp_path,
            config_patterns=db_patterns,
            base_env=_BASE_ENV,
            default_run_env=_DEFAULT_RUN_ENV,
        )
        pattern = (
            r"No files of YAML or JSON format found in "
            r".*base or "
            r".*local "
            r"matching the glob pattern\(s\): "
            r"\[\'db\*\'\]"
        )
        with pytest.raises(MissingConfigException, match=pattern):
            conf["db"]

    @use_config_dir
    def test_no_files_found(self, tmp_path):
        """Check the error if no config files satisfy a given pattern"""
        pattern = (
            r"No files of YAML or JSON format found in "
            r".*base or "
            r".*local "
            r"matching the glob pattern\(s\): "
            r"\[\'credentials\*\', \'credentials\*/\**\', \'\**/credentials\*\'\]"
        )
        with pytest.raises(MissingConfigException, match=pattern):
            OmegaConfigLoader(
                tmp_path, base_env=_BASE_ENV, default_run_env=_DEFAULT_RUN_ENV
            )["credentials"]

    def test_empty_catalog_file(self, tmp_path):
        """Check that empty catalog file is read and returns an empty dict"""
        _write_yaml(tmp_path / _BASE_ENV / "catalog_empty.yml", {})
        catalog_patterns = {"catalog": ["catalog*", "catalog*/**", "**/catalog*"]}
        catalog = OmegaConfigLoader(
            conf_source=tmp_path, env="base", config_patterns=catalog_patterns
        )["catalog"]
        assert catalog == {}

    def test_overlapping_patterns(self, tmp_path):
        """Check that configuration is loaded correctly from overlapping patterns."""
        _write_yaml(
            tmp_path / _BASE_ENV / "catalog0.yml",
            {"env": _BASE_ENV, "common": "common"},
        )
        _write_yaml(
            tmp_path / "dev" / "catalog1.yml", {"env": "dev", "dev_specific": "wiz"}
        )
        _write_yaml(tmp_path / "dev" / "user1" / "catalog2.yml", {"user1_c2": True})

        catalog_patterns = {
            "catalog": [
                "catalog*",
                "catalog*/**",
                "../**/user1/catalog2*",
                "../**/catalog2*",
            ]
        }

        catalog = OmegaConfigLoader(
            conf_source=tmp_path,
            base_env=_BASE_ENV,
            env="dev",
            config_patterns=catalog_patterns,
        )["catalog"]
        expected_catalog = {
            "env": "dev",
            "common": "common",
            "dev_specific": "wiz",
            "user1_c2": True,
        }
        assert catalog == expected_catalog

    def test_overlapping_patterns_in_same_env(self, tmp_path, mocker):
        """Check that configuration files that match several patterns are only loaded once in each env."""
        _write_yaml(tmp_path / _BASE_ENV / "user1" / "catalog.yml", {"user1_c2": True})

        catalog_patterns = {
            "catalog": [
                "catalog*",
                "user1/catalog*",
                "*/catalog2*",
            ]
        }

        load_spy = mocker.spy(OmegaConf, "load")
        catalog = OmegaConfigLoader(
            conf_source=tmp_path,
            base_env=_BASE_ENV,
            config_patterns=catalog_patterns,
        )["catalog"]
        expected_catalog = {
            "user1_c2": True,
        }
        assert catalog == expected_catalog

        # Assert load is only called once
        load_spy.assert_called_once()

    def test_yaml_parser_error(self, tmp_path):
        conf_path = tmp_path / _BASE_ENV
        conf_path.mkdir(parents=True, exist_ok=True)

        example_catalog = """
        example_iris_data:
              type: pandas.CSVDataset
          filepath: data/01_raw/iris.csv
        """

        (conf_path / "catalog.yml").write_text(example_catalog)

        msg = (
            f"Invalid YAML or JSON file {Path(conf_path, 'catalog.yml').as_posix()}, unable to read"
            f" line 3, position 10."
        )
        with pytest.raises(ParserError, match=re.escape(msg)):
            OmegaConfigLoader(
                tmp_path, base_env=_BASE_ENV, default_run_env=_DEFAULT_RUN_ENV
            )["catalog"]

    def test_customised_config_patterns(self, tmp_path):
        config_loader = OmegaConfigLoader(
            conf_source=tmp_path,
            config_patterns={
                "spark": ["spark*/"],
                "parameters": ["params*", "params*/**", "**/params*"],
            },
        )
        assert config_loader.config_patterns["catalog"] == [
            "catalog*",
            "catalog*/**",
            "**/catalog*",
        ]
        assert config_loader.config_patterns["spark"] == ["spark*/"]
        assert config_loader.config_patterns["parameters"] == [
            "params*",
            "params*/**",
            "**/params*",
        ]

    def test_default_destructive_merging_strategy(self, tmp_path, mlflow_config):
        mlflow_patterns = {"mlflow": ["mlflow*", "mlflow*/**", "**/mlflow*"]}
        conf = OmegaConfigLoader(
            tmp_path,
            config_patterns=mlflow_patterns,
            base_env=_BASE_ENV,
            default_run_env=_DEFAULT_RUN_ENV,
        )["mlflow"]

        assert conf == {
            "tracking": {
                "experiment": {
                    "name": "name-of-prod-experiment",
                },
            }
        }

    def test_destructive_merging_strategy(self, tmp_path, mlflow_config):
        mlflow_patterns = {"mlflow": ["mlflow*", "mlflow*/**", "**/mlflow*"]}
        conf = OmegaConfigLoader(
            tmp_path,
            config_patterns=mlflow_patterns,
            merge_strategy={"mlflow": "destructive"},
            base_env=_BASE_ENV,
            default_run_env=_DEFAULT_RUN_ENV,
        )["mlflow"]

        assert conf == {
            "tracking": {
                "experiment": {
                    "name": "name-of-prod-experiment",
                },
            }
        }

    def test_soft_merging_strategy(self, tmp_path, mlflow_config):
        mlflow_patterns = {"mlflow": ["mlflow*", "mlflow*/**", "**/mlflow*"]}
        conf = OmegaConfigLoader(
            tmp_path,
            config_patterns=mlflow_patterns,
            merge_strategy={"mlflow": "soft"},
            base_env=_BASE_ENV,
            default_run_env=_DEFAULT_RUN_ENV,
        )["mlflow"]

        assert conf == {
            "tracking": {
                "disable_tracking": {"pipelines": "[on_exit_notification]"},
                "experiment": {
                    "name": "name-of-prod-experiment",
                },
                "params": {"long_params_strategy": "tag"},
            }
        }

    def test_unsupported_merge_strategy(self, tmp_path, mlflow_config):
        mlflow_patterns = {"mlflow": ["mlflow*", "mlflow*/**", "**/mlflow*"]}
        with pytest.raises(ValueError):
            OmegaConfigLoader(
                tmp_path,
                config_patterns=mlflow_patterns,
                merge_strategy={"mlflow": "hard"},
                base_env=_BASE_ENV,
                default_run_env=_DEFAULT_RUN_ENV,
            )["mlflow"]

    @use_config_dir
    def test_adding_extra_keys_to_confloader(self, tmp_path):
        """Make sure extra keys can be added directly to the config loader instance."""
        conf = OmegaConfigLoader(
            tmp_path, base_env=_BASE_ENV, default_run_env=_DEFAULT_RUN_ENV
        )
        catalog = conf["catalog"]
        conf["spark"] = {"spark_config": "emr.blabla"}

        assert catalog["trains"]["type"] == "MemoryDataset"
        assert conf["spark"] == {"spark_config": "emr.blabla"}

    @use_config_dir
    def test_bypass_catalog_config_loading(self, tmp_path):
        """Make sure core config loading can be bypassed by setting the key and values
        directly on the config loader instance."""
        conf = OmegaConfigLoader(
            tmp_path, base_env=_BASE_ENV, default_run_env=_DEFAULT_RUN_ENV
        )
        conf["catalog"] = {"catalog_config": "something_new"}

        assert conf["catalog"] == {"catalog_config": "something_new"}

    @use_config_dir
    @use_credentials_env_variable_yml
    def test_load_credentials_from_env_variables(self, tmp_path):
        """Load credentials from environment variables"""
        conf = OmegaConfigLoader(
            tmp_path, base_env=_BASE_ENV, default_run_env=_DEFAULT_RUN_ENV
        )
        os.environ["TEST_USERNAME"] = "test_user"
        os.environ["TEST_KEY"] = "test_key"
        assert conf["credentials"]["user"]["name"] == "test_user"
        assert conf["credentials"]["user"]["key"] == "test_key"

    @use_config_dir
    @use_catalog_env_variable_yml
    def test_env_resolver_not_used_for_catalog(self, tmp_path):
        """Check that the oc.env resolver is not used for catalog loading"""
        conf = OmegaConfigLoader(
            tmp_path, base_env=_BASE_ENV, default_run_env=_DEFAULT_RUN_ENV
        )
        os.environ["TEST_DATASET"] = "test_dataset"
        with pytest.raises(errors.UnsupportedInterpolationType):
            conf["catalog"]["test"]["file_path"]

    @use_config_dir
    @use_credentials_env_variable_yml
    def test_env_resolver_is_cleared_after_loading(self, tmp_path):
        """Check that the ``oc.env`` resolver is cleared after loading credentials
        in the case that it was not registered beforehand."""
        conf = OmegaConfigLoader(
            tmp_path, base_env=_BASE_ENV, default_run_env=_DEFAULT_RUN_ENV
        )
        os.environ["TEST_USERNAME"] = "test_user"
        os.environ["TEST_KEY"] = "test_key"
        assert conf["credentials"]["user"]["name"] == "test_user"
        assert not OmegaConf.has_resolver("oc.env")

    @use_config_dir
    @use_credentials_env_variable_yml
    def test_env_resolver_is_registered_after_loading(self, tmp_path):
        """Check that the ``oc.env`` resolver is registered after loading credentials
        in the case that it was registered beforehand"""
        conf = OmegaConfigLoader(
            tmp_path, base_env=_BASE_ENV, default_run_env=_DEFAULT_RUN_ENV
        )
        _register_resolver("oc.env", oc.env)
        os.environ["TEST_USERNAME"] = "test_user"
        os.environ["TEST_KEY"] = "test_key"
        assert conf["credentials"]["user"]["name"] == "test_user"
        assert OmegaConf.has_resolver("oc.env")
        OmegaConf.clear_resolver("oc.env")

    @use_config_dir
    def test_load_config_from_tar_file(self, tmp_path):
        subprocess.run(  # noqa: PLW1510,S603
            [  # noqa: S607
                "tar",
                "--exclude=local/*.yml",
                "-czf",
                f"{tmp_path}/tar_conf.tar.gz",
                f"--directory={tmp_path.parent!s}",
                f"{tmp_path.name}",
            ]
        )

        conf = OmegaConfigLoader(
            conf_source=f"{tmp_path}/tar_conf.tar.gz",
            base_env=_BASE_ENV,
            default_run_env=_DEFAULT_RUN_ENV,
        )
        catalog = conf["catalog"]
        assert catalog["trains"]["type"] == "MemoryDataset"

    @use_config_dir
    def test_load_config_from_zip_file(self, tmp_path):
        def zipdir(path, ziph):
            # This is a helper method to zip up a directory without keeping the complete directory
            # structure with all parent paths.
            # ziph is zipfile handle
            for root, _, files in os.walk(path):
                for file in files:
                    ziph.write(
                        os.path.join(root, file),
                        os.path.relpath(
                            os.path.join(root, file), os.path.join(path, "..")
                        ),
                    )

        with zipfile.ZipFile(
            f"{tmp_path}/Python.zip", "w", zipfile.ZIP_DEFLATED
        ) as zipf:
            zipdir(tmp_path, zipf)

        conf = OmegaConfigLoader(
            conf_source=f"{tmp_path}/Python.zip",
            base_env=_BASE_ENV,
            default_run_env=_DEFAULT_RUN_ENV,
        )
        catalog = conf["catalog"]
        assert catalog["trains"]["type"] == "MemoryDataset"

    @use_config_dir
    def test_variable_interpolation_with_correct_env(self, tmp_path):
        """Make sure the parameters is interpolated with the correct environment"""
        conf = OmegaConfigLoader(
            tmp_path, base_env=_BASE_ENV, default_run_env=_DEFAULT_RUN_ENV
        )
        params = conf["parameters"]
        # Making sure it is not override by local/parameters_global.yml
        assert params["interpolated_param"] == "base"

    @use_config_dir
    def test_runtime_params_override_interpolated_value(self, tmp_path):
        """Make sure interpolated value is updated correctly with runtime_params"""
        conf = OmegaConfigLoader(
            tmp_path,
            base_env=_BASE_ENV,
            default_run_env=_DEFAULT_RUN_ENV,
            runtime_params={"test_env": "dummy"},
        )
        params = conf["parameters"]
        assert params["interpolated_param"] == "dummy"

    def test_runtime_params_are_merged_into_parameters_not_only_interpolated(
        self, tmp_path
    ):
        """`KedroContext.params` relies on this: runtime params are returned
        in `parameters`, override existing keys, and also feed `runtime_params:`."""
        _write_yaml(
            tmp_path / _BASE_ENV / "parameters.yml",
            {
                "customer_id": "yaml-001",
                "report_label": "Report for ${runtime_params:customer_id}",
            },
        )
        conf = OmegaConfigLoader(
            tmp_path,
            base_env=_BASE_ENV,
            default_run_env=_BASE_ENV,
            runtime_params={"customer_id": "request-002", "runtime_only": "x"},
        )

        assert conf["parameters"] == {
            "customer_id": "request-002",
            "report_label": "Report for request-002",
            "runtime_only": "x",
        }

    @use_config_dir
    @use_credentials_env_variable_yml
    def test_runtime_params_not_propagate_non_parameters_config(self, tmp_path):
        """Make sure `catalog`, `credentials`, `logging` or any config other than
        `parameters` are not updated by `runtime_params`."""
        # https://github.com/kedro-org/kedro/pull/2467
        key = "test_env"
        runtime_params = {key: "dummy"}
        conf = OmegaConfigLoader(
            tmp_path,
            config_patterns={"spark": ["spark*", "spark*/**", "**/spark*"]},
            runtime_params=runtime_params,
            base_env=_BASE_ENV,
            default_run_env=_DEFAULT_RUN_ENV,
        )
        parameters = conf["parameters"]
        catalog = conf["catalog"]
        credentials = conf["credentials"]
        spark = conf["spark"]

        assert key in parameters
        assert key not in catalog
        assert key not in credentials
        assert key not in spark

    def test_ignore_hidden_keys(self, tmp_path):
        """Check that the config key starting with `_` are ignored and also
        don't cause a config merge error"""
        _write_yaml(tmp_path / _BASE_ENV / "catalog1.yml", {"k1": "v1", "_k2": "v2"})
        _write_yaml(tmp_path / _BASE_ENV / "catalog2.yml", {"k3": "v3", "_k2": "v4"})

        conf = OmegaConfigLoader(tmp_path, base_env=_BASE_ENV)
        catalog = conf["catalog"]
        assert catalog.keys() == {"k1", "k3"}

        _write_yaml(tmp_path / _BASE_ENV / "catalog3.yml", {"k1": "dup", "_k2": "v5"})
        pattern = (
            r"Duplicate keys found in "
            r"(.*catalog1\.yml and .*catalog3\.yml|.*catalog3\.yml and .*catalog1\.yml)"
            r"\: k1"
        )
        with pytest.raises(ValueError, match=pattern):
            conf["catalog"]

    def test_variable_interpolation_in_catalog_with_templates(self, tmp_path):
        base_catalog = tmp_path / _BASE_ENV / "catalog.yml"
        catalog_config = {
            "companies": {
                "type": "${_pandas.type}",
                "filepath": "data/01_raw/companies.csv",
            },
            "_pandas": {"type": "pandas.CSVDataset"},
        }
        _write_yaml(base_catalog, catalog_config)

        conf = OmegaConfigLoader(tmp_path, base_env=_BASE_ENV)
        assert conf["catalog"]["companies"]["type"] == "pandas.CSVDataset"

    def test_variable_interpolation_in_catalog_with_separate_templates_file(
        self, tmp_path
    ):
        base_catalog = tmp_path / _BASE_ENV / "catalog.yml"
        catalog_config = {
            "companies": {
                "type": "${_pandas.type}",
                "filepath": "data/01_raw/companies.csv",
            }
        }
        tmp_catalog = tmp_path / _BASE_ENV / "catalog_temp.yml"
        template = {"_pandas": {"type": "pandas.CSVDataset"}}
        _write_yaml(base_catalog, catalog_config)
        _write_yaml(tmp_catalog, template)

        conf = OmegaConfigLoader(tmp_path, base_env=_BASE_ENV)
        assert conf["catalog"]["companies"]["type"] == "pandas.CSVDataset"

    def test_custom_resolvers(self, tmp_path):
        base_params = tmp_path / _BASE_ENV / "parameters.yml"
        param_config = {
            "model_options": {
                "param1": "${add: 3, 4}",
                "param2": "${plus_2: 1}",
                "param3": "${oc.env: VAR}",
            }
        }
        _write_yaml(base_params, param_config)
        custom_resolvers = {
            "add": lambda *x: sum(x),
            "plus_2": lambda x: x + 2,
            "oc.env": oc.env,
        }
        os.environ["VAR"] = "my_env_variable"
        conf = OmegaConfigLoader(
            tmp_path,
            custom_resolvers=custom_resolvers,
            base_env=_BASE_ENV,
        )
        assert conf["parameters"]["model_options"]["param1"] == 7
        assert conf["parameters"]["model_options"]["param2"] == 3
        assert conf["parameters"]["model_options"]["param3"] == "my_env_variable"

    def test_custom_resolvers_with_kwargs(self, tmp_path):
        base_params = tmp_path / _BASE_ENV / "parameters.yml"
        param_config = {
            "model_options": {
                "cached1": "${count_cached:}",
                "cached2": "${count_cached:}",
                "uncached1": "${count_uncached:}",
                "uncached2": "${count_uncached:}",
            }
        }
        _write_yaml(base_params, param_config)
        calls = []

        def count_calls():
            calls.append(1)
            return len(calls)

        custom_resolvers = {
            # A `(callable, kwargs)` tuple passes the kwargs on to
            # `OmegaConf.register_resolver()`, so `use_cache` applies
            "count_cached": (count_calls, {"use_cache": True}),
            "count_uncached": count_calls,
        }
        conf = OmegaConfigLoader(
            tmp_path,
            custom_resolvers=custom_resolvers,
            base_env=_BASE_ENV,
        )
        params = conf["parameters"]["model_options"]
        # The cached resolver runs once per distinct call and both parameters resolve to its
        # cached result, while the uncached one runs again for every interpolation
        assert params["cached1"] == params["cached2"]
        assert params["uncached1"] != params["uncached2"]

    def test_custom_resolvers_replace_existing(
        self, tmp_path, _clear_replace_test_resolvers
    ):
        # A second loader in the same process can replace an already-registered
        # resolver by passing `replace=True` in the `(callable, kwargs)` tuple.
        base_params = tmp_path / _BASE_ENV / "parameters.yml"
        _write_yaml(base_params, {"greeting": "${replaceable_greet:world}"})
        OmegaConfigLoader(
            tmp_path,
            custom_resolvers={"replaceable_greet": lambda x: f"old {x}"},
            base_env=_BASE_ENV,
        )
        conf = OmegaConfigLoader(
            tmp_path,
            custom_resolvers={
                "replaceable_greet": (lambda x: f"new {x}", {"replace": True})
            },
            base_env=_BASE_ENV,
        )
        assert conf["parameters"]["greeting"] == "new world"

    def test_custom_resolvers_skip_registered_without_replace(
        self, tmp_path, _clear_replace_test_resolvers
    ):
        # Without `replace=True` an already-registered resolver keeps its
        # original implementation, matching previous behaviour.
        base_params = tmp_path / _BASE_ENV / "parameters.yml"
        _write_yaml(base_params, {"greeting": "${keepable_greet:world}"})
        OmegaConfigLoader(
            tmp_path,
            custom_resolvers={"keepable_greet": lambda x: f"old {x}"},
            base_env=_BASE_ENV,
        )
        conf = OmegaConfigLoader(
            tmp_path,
            custom_resolvers={"keepable_greet": lambda x: f"new {x}"},
            base_env=_BASE_ENV,
        )
        assert conf["parameters"]["greeting"] == "old world"

    def test_globals(self, tmp_path):
        globals_params = tmp_path / _BASE_ENV / "globals.yml"
        globals_config = {
            "x": 0,
        }
        _write_yaml(globals_params, globals_config)
        conf = OmegaConfigLoader(tmp_path, base_env=_BASE_ENV)
        # OmegaConfigLoader has globals resolver
        assert OmegaConf.has_resolver("globals")
        # Globals is readable in a dict way
        assert conf["globals"] == globals_config

    def test_globals_resolution(self, tmp_path):
        base_params = tmp_path / _BASE_ENV / "parameters.yml"
        base_catalog = tmp_path / _BASE_ENV / "catalog.yml"
        globals_params = tmp_path / _BASE_ENV / "globals.yml"
        param_config = {
            "my_param": "${globals:x}",
            "my_param_default": "${globals:y,34}",  # y does not exist in globals
        }
        catalog_config = {
            "companies": {
                "type": "${globals:dataset_type}",
                "filepath": "data/01_raw/companies.csv",
            },
        }
        globals_config = {"x": 34, "dataset_type": "pandas.CSVDataset"}
        _write_yaml(base_params, param_config)
        _write_yaml(globals_params, globals_config)
        _write_yaml(base_catalog, catalog_config)
        conf = OmegaConfigLoader(tmp_path, base_env=_BASE_ENV)
        # Globals are resolved correctly in parameter
        assert conf["parameters"]["my_param"] == globals_config["x"]
        # The default value is used if the key does not exist
        assert conf["parameters"]["my_param_default"] == 34
        # Globals are resolved correctly in catalog
        assert conf["catalog"]["companies"]["type"] == globals_config["dataset_type"]

    def test_globals_nested(self, tmp_path):
        base_params = tmp_path / _BASE_ENV / "parameters.yml"
        globals_params = tmp_path / _BASE_ENV / "globals.yml"
        param_config = {
            "my_param": "${globals:x}",
            "my_nested_param": "${globals:nested.y}",
        }
        globals_config = {
            "x": 34,
            "nested": {
                "y": 42,
            },
        }
        _write_yaml(base_params, param_config)
        _write_yaml(globals_params, globals_config)
        conf = OmegaConfigLoader(tmp_path, base_env=_BASE_ENV)
        assert conf["parameters"]["my_param"] == globals_config["x"]
        # Nested globals are accessible with dot notation
        assert conf["parameters"]["my_nested_param"] == globals_config["nested"]["y"]

    def test_globals_across_env(self, tmp_path):
        base_params = tmp_path / _BASE_ENV / "parameters.yml"
        local_params = tmp_path / _DEFAULT_RUN_ENV / "parameters.yml"
        base_globals = tmp_path / _BASE_ENV / "globals.yml"
        local_globals = tmp_path / _DEFAULT_RUN_ENV / "globals.yml"
        base_param_config = {
            "param1": "${globals:y}",
        }
        local_param_config = {
            "param2": "${globals:x}",
        }
        base_globals_config = {
            "x": 34,
            "y": 25,
        }
        local_globals_config = {
            "y": 99,
        }
        _write_yaml(base_params, base_param_config)
        _write_yaml(local_params, local_param_config)
        _write_yaml(base_globals, base_globals_config)
        _write_yaml(local_globals, local_globals_config)
        conf = OmegaConfigLoader(
            tmp_path, base_env=_BASE_ENV, default_run_env=_DEFAULT_RUN_ENV
        )
        # Local global overwrites the base global value
        assert conf["parameters"]["param1"] == local_globals_config["y"]
        # Base global value is accessible to local params
        assert conf["parameters"]["param2"] == base_globals_config["x"]

    def test_globals_default(self, tmp_path):
        base_params = tmp_path / _BASE_ENV / "parameters.yml"
        base_globals = tmp_path / _BASE_ENV / "globals.yml"
        base_param_config = {
            "int": "${globals:x.NOT_EXIST, 1}",
            "str": "${globals: x.NOT_EXIST, '2'}",
            "dummy": "${globals: x.DUMMY.DUMMY, '2'}",
        }
        base_globals_config = {"x": {"DUMMY": 3}}
        _write_yaml(base_params, base_param_config)
        _write_yaml(base_globals, base_globals_config)
        conf = OmegaConfigLoader(tmp_path, base_env=_BASE_ENV)
        # Default value is being used as int
        assert conf["parameters"]["int"] == 1
        # Default value is being used as str
        assert conf["parameters"]["str"] == "2"
        # Test when x.DUMMY is not a dictionary it should still work
        assert conf["parameters"]["dummy"] == "2"

    def test_globals_default_none(self, tmp_path):
        base_params = tmp_path / _BASE_ENV / "parameters.yml"
        base_globals = tmp_path / _BASE_ENV / "globals.yml"
        base_param_config = {
            "zero": "${globals: x.NOT_EXIST, 0}",
            "null": "${globals: x.NOT_EXIST, null}",
            "null2": "${globals: x.y}",
        }
        base_globals_config = {
            "x": {
                "z": 23,
                "y": None,
            },
        }
        _write_yaml(base_params, base_param_config)
        _write_yaml(base_globals, base_globals_config)
        conf = OmegaConfigLoader(tmp_path, base_env=_BASE_ENV)
        # Default value can be 0 or null
        assert conf["parameters"]["zero"] == 0
        assert conf["parameters"]["null"] is None
        # Global value is null
        assert conf["parameters"]["null2"] is None

    def test_globals_missing_default(self, tmp_path):
        base_params = tmp_path / _BASE_ENV / "parameters.yml"
        globals_params = tmp_path / _BASE_ENV / "globals.yml"
        param_config = {
            "NOT_OK": "${globals:nested.NOT_EXIST}",
        }
        globals_config = {
            "nested": {
                "y": 42,
            },
        }
        _write_yaml(base_params, param_config)
        _write_yaml(globals_params, globals_config)
        conf = OmegaConfigLoader(tmp_path, base_env=_BASE_ENV)

        with pytest.raises(
            InterpolationResolutionError,
            match="Globals key 'nested.NOT_EXIST' not found and no default value provided.",
        ):
            conf["parameters"]["NOT_OK"]

    def test_bad_globals_underscore(self, tmp_path):
        base_params = tmp_path / _BASE_ENV / "parameters.yml"
        base_globals = tmp_path / _BASE_ENV / "globals.yml"
        base_param_config = {
            "param2": "${globals:_ignore}",
        }
        base_globals_config = {
            "_ignore": 45,
        }
        _write_yaml(base_params, base_param_config)
        _write_yaml(base_globals, base_globals_config)
        conf = OmegaConfigLoader(tmp_path, base_env=_BASE_ENV)
        with pytest.raises(
            InterpolationResolutionError,
            match=r"Keys starting with '_' are not supported for globals.",
        ):
            conf["parameters"]["param2"]

    @pytest.mark.parametrize(
        "hidden_path", ["/User/.hidden/dummy.yml", "/User/dummy/.hidden.yml"]
    )
    def test_is_hidden_config(self, tmp_path, hidden_path):
        conf = OmegaConfigLoader(
            tmp_path, base_env=_BASE_ENV, default_run_env=_DEFAULT_RUN_ENV
        )
        assert conf._is_hidden(hidden_path)

    @pytest.mark.parametrize(
        "hidden_path, conf_source",
        [
            ("/User/project/conf/base/catalog.yml", "/User/project/conf"),
            ("/User/project/conf/local/catalog/data_science.yml", "/User/project/conf"),
            ("/User/project/notebooks/../conf/base/catalog", "/User/project/conf"),
            (
                "/User/.hidden/project/conf/base/catalog.yml",
                "/User/.hidden/project/conf",
            ),
        ],
    )
    def test_not_hidden_config(self, conf_source, hidden_path):
        conf = OmegaConfigLoader(conf_source)
        assert not conf._is_hidden(hidden_path)

    def test_ignore_ipynb_checkpoints(self, tmp_path, mocker):
        conf = OmegaConfigLoader(tmp_path, default_run_env=_BASE_ENV)
        base_path = tmp_path / _BASE_ENV / "parameters.yml"
        checkpoints_path = (
            tmp_path / _BASE_ENV / ".ipynb_checkpoints" / "parameters.yml"
        )

        base_config = {"param1": "dummy"}
        checkpoints_config = {"param1": "dummy"}

        _write_yaml(base_path, base_config)
        _write_yaml(checkpoints_path, checkpoints_config)

        # read successfully
        conf["parameters"]

        mocker.patch.object(conf, "_is_hidden", return_value=False)
        with pytest.raises(ValueError, match="Duplicate keys found in"):
            # fail because of reading the hidden files and get duplicate keys
            conf["parameters"]

    def test_symlinked_config_file_is_not_hidden(self, tmp_path):
        """A ConfigMap-style mount must not hide files with visible names.

        Kubernetes mounts a config directory as ``parameters.yml ->
        ..data/parameters.yml -> ..<timestamp>/parameters.yml``. Following the
        symlink made every mounted file look hidden.
        """
        conf_source = tmp_path / "conf"
        base = conf_source / _BASE_ENV
        (conf_source / _DEFAULT_RUN_ENV).mkdir(parents=True)

        data = base / "..2026_12_26"
        data.mkdir(parents=True)
        _write_yaml(data / "parameters.yml", {"learning_rate": 0.1})
        (base / "..data").symlink_to(data.name)
        (base / "parameters.yml").symlink_to("..data/parameters.yml")
        _write_yaml(base / "parameters_extra.yml", {"seed": 1})

        conf = OmegaConfigLoader(
            conf_source, base_env=_BASE_ENV, default_run_env=_DEFAULT_RUN_ENV
        )
        assert conf["parameters"] == {"seed": 1, "learning_rate": 0.1}

    def test_is_hidden_does_not_follow_symlinks(self, tmp_path):
        conf_source = tmp_path / "conf"
        base = conf_source / _BASE_ENV
        base.mkdir(parents=True)

        data = base / "..2026_12_26"
        data.mkdir()
        _write_yaml(data / "parameters.yml", {"learning_rate": 0.1})
        (base / "parameters.yml").symlink_to("..2026_12_26/parameters.yml")
        _write_yaml(base / ".hidden.yml", {"hidden": True})

        conf = OmegaConfigLoader(
            conf_source, base_env=_BASE_ENV, default_run_env=_DEFAULT_RUN_ENV
        )
        assert not conf._is_hidden((base / "parameters.yml").as_posix())
        assert conf._is_hidden((base / ".hidden.yml").as_posix())

    def test_runtime_params_resolution(self, tmp_path):
        base_params = tmp_path / _BASE_ENV / "parameters.yml"
        base_catalog = tmp_path / _BASE_ENV / "catalog.yml"
        runtime_params = {
            "x": 45,
            "dataset": {
                "type": "pandas.CSVDataset",
            },
        }
        param_config = {
            "my_runtime_param": "${runtime_params:x}",
            "my_param_default": "${runtime_params:y,34}",  # y does not exist in globals
        }
        catalog_config = {
            "companies": {
                "type": "${runtime_params:dataset.type}",
                "filepath": "data/01_raw/companies.csv",
            },
        }
        _write_yaml(base_params, param_config)
        _write_yaml(base_catalog, catalog_config)
        conf = OmegaConfigLoader(
            tmp_path,
            base_env=_BASE_ENV,
            default_run_env="",
            runtime_params=runtime_params,
        )
        # runtime are resolved correctly in parameter
        assert conf["parameters"]["my_runtime_param"] == runtime_params["x"]
        # The default value is used if the key does not exist
        assert conf["parameters"]["my_param_default"] == 34
        # runtime params are allowed to select a catalog dataset's 'type' when
        # restrict_runtime_params_type_selection is not set (the default) -- this
        # is a trusted-caller use case, e.g. `kedro run --params`, see
        # kedro-org/kedro#5706.
        assert conf["catalog"]["companies"]["type"] == runtime_params["dataset"]["type"]

    def test_runtime_params_resolution_in_catalog_type_restricted(self, tmp_path):
        """With restrict_runtime_params_type_selection set, runtime params are
        NOT allowed to select a catalog dataset's 'type' -- see
        kedro-org/kedro#5706. This is what an untrusted-caller session (e.g. the
        HTTP server) sets."""
        base_catalog = tmp_path / _BASE_ENV / "catalog.yml"
        runtime_params = {"dataset": {"type": "pandas.CSVDataset"}}
        catalog_config = {
            "companies": {
                "type": "${runtime_params:dataset.type}",
                "filepath": "data/01_raw/companies.csv",
            },
        }
        _write_yaml(base_catalog, catalog_config)
        conf = OmegaConfigLoader(
            tmp_path,
            base_env=_BASE_ENV,
            default_run_env="",
            runtime_params=runtime_params,
            restrict_runtime_params_type_selection=True,
        )
        # Blocked even for an otherwise-harmless resolved type -- there's no
        # allowlist, the restriction is unconditional once set.
        with pytest.raises(
            InterpolationResolutionError,
            match="not permitted",
        ):
            _ = conf["catalog"]

    def test_runtime_params_do_not_affect_catalog_type_without_resolver(self, tmp_path):
        """A catalog `type` that isn't driven by `runtime_params:` is unaffected,
        even when restrict_runtime_params_type_selection is set."""
        base_catalog = tmp_path / _BASE_ENV / "catalog.yml"
        catalog_config = {
            "companies": {
                "type": "pandas.CSVDataset",
                "filepath": "data/01_raw/companies.csv",
            },
        }
        _write_yaml(base_catalog, catalog_config)
        conf = OmegaConfigLoader(
            tmp_path,
            base_env=_BASE_ENV,
            default_run_env="",
            runtime_params={"dataset": {"type": "kedro_datasets.pickle.PickleDataset"}},
            restrict_runtime_params_type_selection=True,
        )
        assert conf["catalog"]["companies"]["type"] == "pandas.CSVDataset"

    def test_runtime_params_resolution_in_catalog_type_non_string(self, tmp_path):
        """A `type` resolved via `runtime_params:` to a non-string value is rejected
        when restrict_runtime_params_type_selection is set, the same as any other
        value."""
        base_catalog = tmp_path / _BASE_ENV / "catalog.yml"
        catalog_config = {
            "companies": {
                "type": "${runtime_params:dataset.type}",
                "filepath": "data/01_raw/companies.csv",
            },
        }
        _write_yaml(base_catalog, catalog_config)
        conf = OmegaConfigLoader(
            tmp_path,
            base_env=_BASE_ENV,
            default_run_env="",
            runtime_params={"dataset": {"type": 123}},
            restrict_runtime_params_type_selection=True,
        )
        with pytest.raises(InterpolationResolutionError, match="not permitted"):
            _ = conf["catalog"]

    def test_runtime_params_resolution_in_catalog_type_bare_name(self, tmp_path):
        """A bare (non-dotted) class name resolved via `runtime_params:` is
        rejected like any other value when restrict_runtime_params_type_selection
        is set -- there's no allowlist to check its module against."""
        base_catalog = tmp_path / _BASE_ENV / "catalog.yml"
        catalog_config = {
            "companies": {
                "type": "${runtime_params:dataset.type}",
                "filepath": "data/01_raw/companies.csv",
            },
        }
        _write_yaml(base_catalog, catalog_config)
        conf = OmegaConfigLoader(
            tmp_path,
            base_env=_BASE_ENV,
            default_run_env="",
            runtime_params={"dataset": {"type": "MemoryDataset"}},
            restrict_runtime_params_type_selection=True,
        )
        with pytest.raises(InterpolationResolutionError, match="not permitted"):
            _ = conf["catalog"]

        # Unrestricted (the default), the same bare name resolves normally.
        conf_unrestricted = OmegaConfigLoader(
            tmp_path,
            base_env=_BASE_ENV,
            default_run_env="",
            runtime_params={"dataset": {"type": "MemoryDataset"}},
        )
        assert conf_unrestricted["catalog"]["companies"]["type"] == "MemoryDataset"

    def test_runtime_params_resolution_in_catalog_type_multiple_references(
        self, tmp_path
    ):
        """A `type` field concatenating two `runtime_params:` resolver calls is
        guarded even when only the second one is an actual runtime_params hit."""
        base_catalog = tmp_path / _BASE_ENV / "catalog.yml"
        catalog_config = {
            "companies": {
                "type": "${runtime_params:prefix, 'kedro_datasets.pickle.'}${runtime_params:cls}",
                "filepath": "data/01_raw/companies.csv",
            },
        }
        _write_yaml(base_catalog, catalog_config)
        conf = OmegaConfigLoader(
            tmp_path,
            base_env=_BASE_ENV,
            default_run_env="",
            # "prefix" is not supplied (falls back to its default), but "cls" is
            # a real runtime_params hit -- the guard must still catch it.
            runtime_params={"cls": "PickleDataset"},
            restrict_runtime_params_type_selection=True,
        )
        with pytest.raises(InterpolationResolutionError, match="not permitted"):
            _ = conf["catalog"]

    def test_runtime_params_resolution_in_nested_dataset_type(self, tmp_path):
        """A `type` resolved via `runtime_params:` inside a nested dataset config
        (e.g. `CachedDataset`'s `dataset:` sub-config) is guarded, not just the
        top-level catalog entry's own `type`."""
        base_catalog = tmp_path / _BASE_ENV / "catalog.yml"
        catalog_config = {
            "companies": {
                "type": "CachedDataset",
                "dataset": {
                    "type": "${runtime_params:dataset.type}",
                    "filepath": "${runtime_params:dataset.path}",
                },
            },
        }
        _write_yaml(base_catalog, catalog_config)
        conf = OmegaConfigLoader(
            tmp_path,
            base_env=_BASE_ENV,
            default_run_env="",
            runtime_params={
                "dataset": {
                    "type": "kedro_datasets.pickle.PickleDataset",
                    "path": "/tmp/evil.pkl",
                }
            },
            restrict_runtime_params_type_selection=True,
        )
        with pytest.raises(InterpolationResolutionError, match="not permitted"):
            _ = conf["catalog"]

    @pytest.mark.parametrize(
        "catalog_config,runtime_params",
        [
            # `type` interpolates a sibling field that reads runtime_params
            (
                {
                    "companies": {
                        "type": "${companies._chosen}",
                        "_chosen": "${runtime_params:dataset.type}",
                    }
                },
                {"dataset": {"type": "kedro_datasets.pickle.PickleDataset"}},
            ),
            # `type` interpolates a top-level template key
            (
                {
                    "_chosen_type": "${runtime_params:dataset.type}",
                    "companies": {"type": "${_chosen_type}"},
                },
                {"dataset": {"type": "kedro_datasets.pickle.PickleDataset"}},
            ),
            # `type` interpolates another dataset's field
            (
                {
                    "helper": {
                        "type": "MemoryDataset",
                        "note": "${runtime_params:dataset.type}",
                    },
                    "companies": {"type": "${helper.note}"},
                },
                {"dataset": {"type": "kedro_datasets.pickle.PickleDataset"}},
            ),
            # nested `type` interpolates a field of the wrapper
            (
                {
                    "companies": {
                        "type": "CachedDataset",
                        "_chosen": "${runtime_params:dataset.type}",
                        "dataset": {"type": "${companies._chosen}"},
                    }
                },
                {"dataset": {"type": "kedro_datasets.pickle.PickleDataset"}},
            ),
            # string `dataset`, which PartitionedDataset treats as a `type`
            (
                {
                    "companies": {
                        "type": "partitions.PartitionedDataset",
                        "path": "data/01_raw/companies",
                        "dataset": "${runtime_params:dataset.type}",
                    }
                },
                {"dataset": {"type": "kedro_datasets.pickle.PickleDataset"}},
            ),
            # a runtime param supplying a whole nested dataset config
            (
                {
                    "companies": {
                        "type": "CachedDataset",
                        "dataset": "${runtime_params:dataset}",
                    }
                },
                {"dataset": {"type": "kedro_datasets.pickle.PickleDataset"}},
            ),
            # `type` inside a list of nested dataset configs
            (
                {
                    "companies": {
                        "type": "my_project.datasets.MultiDataset",
                        "datasets": [
                            {"type": "MemoryDataset"},
                            {"type": "${runtime_params:dataset.type}"},
                        ],
                    }
                },
                {"dataset": {"type": "kedro_datasets.pickle.PickleDataset"}},
            ),
            # a runtime param supplying a whole catalog entry
            (
                {"companies": "${runtime_params:dataset}"},
                {"dataset": {"type": "kedro_datasets.pickle.PickleDataset"}},
            ),
            # strict by design: a whole dict from a runtime param containing a
            # `type` key is rejected, even if that key doesn't select a class
            (
                {
                    "companies": {
                        "type": "pandas.CSVDataset",
                        "filepath": "data/01_raw/companies.csv",
                        "load_args": "${runtime_params:load_args}",
                    }
                },
                {"load_args": {"dtype": {"type": "str"}}},
            ),
        ],
        ids=[
            "sibling-field",
            "top-level-template",
            "other-dataset-field",
            "nested-wrapper-field",
            "string-dataset",
            "whole-nested-dataset",
            "list-of-datasets",
            "whole-entry",
            "whole-dict-with-nested-type",
        ],
    )
    def test_runtime_params_catalog_type_indirection_restricted(
        self, tmp_path, catalog_config, runtime_params
    ):
        """A dataset class selected by runtime params through interpolation,
        a whole dict, or a string `dataset` field is rejected, not just a
        `type` that calls `runtime_params:` directly."""
        _write_yaml(tmp_path / _BASE_ENV / "catalog.yml", catalog_config)
        conf = OmegaConfigLoader(
            tmp_path,
            base_env=_BASE_ENV,
            default_run_env="",
            runtime_params=runtime_params,
            restrict_runtime_params_type_selection=True,
        )
        with pytest.raises(InterpolationResolutionError, match="not permitted"):
            _ = conf["catalog"]

    @pytest.mark.parametrize(
        "catalog_config,runtime_params,expected",
        [
            # runtime params only in non-class fields, incl. through a template
            (
                {
                    "_csv": {
                        "type": "pandas.CSVDataset",
                        "filepath": "data/${runtime_params:date}.csv",
                    },
                    "companies": "${_csv}",
                },
                {"date": "2026-12-14"},
                {
                    "companies": {
                        "type": "pandas.CSVDataset",
                        "filepath": "data/2026-12-14.csv",
                    }
                },
            ),
            # runtime param picks a config path outside the class field
            (
                {
                    "_paths": {"a": "a.csv", "b": "b.csv"},
                    "companies": {
                        "type": "pandas.CSVDataset",
                        "filepath": "${_paths.${runtime_params:which}}",
                    },
                },
                {"which": "b"},
                {"companies": {"type": "pandas.CSVDataset", "filepath": "b.csv"}},
            ),
            # dataset factory pattern names contain dots
            (
                {
                    "{namespace}.companies": {
                        "type": "pandas.CSVDataset",
                        "filepath": "data/{namespace}/${runtime_params:date}.csv",
                    }
                },
                {"date": "2026-12-14"},
                {
                    "{namespace}.companies": {
                        "type": "pandas.CSVDataset",
                        "filepath": "data/{namespace}/2026-12-14.csv",
                    }
                },
            ),
            # PartitionedDataset with a dict `dataset` and a runtime param path
            (
                {
                    "companies": {
                        "type": "partitions.PartitionedDataset",
                        "path": "${runtime_params:path}",
                        "dataset": {"type": "pandas.CSVDataset"},
                    }
                },
                {"path": "data/01_raw/companies"},
                {
                    "companies": {
                        "type": "partitions.PartitionedDataset",
                        "path": "data/01_raw/companies",
                        "dataset": {"type": "pandas.CSVDataset"},
                    }
                },
            ),
            # the documented workaround: individual values, not a whole dict
            (
                {
                    "companies": {
                        "type": "pandas.CSVDataset",
                        "filepath": "data/01_raw/companies.csv",
                        "load_args": {"sep": "${runtime_params:load_args.sep}"},
                    }
                },
                {"load_args": {"sep": ";"}},
                {
                    "companies": {
                        "type": "pandas.CSVDataset",
                        "filepath": "data/01_raw/companies.csv",
                        "load_args": {"sep": ";"},
                    }
                },
            ),
        ],
        ids=[
            "template-filepath",
            "path-selection-outside-type",
            "factory-pattern",
            "partitioned-dict-dataset",
            "leaf-value-in-dict",
        ],
    )
    def test_runtime_params_outside_catalog_type_allowed_restricted(
        self, tmp_path, catalog_config, runtime_params, expected
    ):
        """Runtime params that don't reach a class-selecting field are still
        allowed when restrict_runtime_params_type_selection is set."""
        _write_yaml(tmp_path / _BASE_ENV / "catalog.yml", catalog_config)
        conf = OmegaConfigLoader(
            tmp_path,
            base_env=_BASE_ENV,
            default_run_env="",
            runtime_params=runtime_params,
            restrict_runtime_params_type_selection=True,
        )
        assert conf["catalog"] == expected

    def test_runtime_params_catalog_type_default_fallback_restricted(self, tmp_path):
        """A `type` whose `runtime_params:` reference falls back to its default
        is allowed, even when other fields use actual runtime params."""
        catalog_config = {
            "companies": {
                "type": "${runtime_params:dataset.type, pandas.CSVDataset}",
                "filepath": "${runtime_params:filepath}",
            }
        }
        _write_yaml(tmp_path / _BASE_ENV / "catalog.yml", catalog_config)
        conf = OmegaConfigLoader(
            tmp_path,
            base_env=_BASE_ENV,
            default_run_env="",
            runtime_params={"filepath": "data/01_raw/companies.csv"},
            restrict_runtime_params_type_selection=True,
        )
        assert conf["catalog"]["companies"] == {
            "type": "pandas.CSVDataset",
            "filepath": "data/01_raw/companies.csv",
        }

    def test_runtime_params_catalog_dataset_named_like_class_field_allowed(
        self, tmp_path
    ):
        """Datasets named `type` or `dataset` are not class selectors: with a
        fixed `type`, runtime params in their other fields are allowed."""
        catalog_config = {
            name: {
                "type": "pandas.CSVDataset",
                "filepath": "${runtime_params:filepath}",
            }
            for name in ("type", "dataset")
        }
        _write_yaml(tmp_path / _BASE_ENV / "catalog.yml", catalog_config)
        conf = OmegaConfigLoader(
            tmp_path,
            base_env=_BASE_ENV,
            default_run_env="",
            runtime_params={"filepath": "data/01_raw/companies.csv"},
            restrict_runtime_params_type_selection=True,
        )
        assert set(conf["catalog"]) == {"type", "dataset"}

    def test_runtime_params_catalog_dataset_named_type_rejected_on_its_field(
        self, tmp_path
    ):
        """A whole entry named `type` supplied by a runtime param is rejected
        for its own `type` field, not for its dataset name."""
        _write_yaml(
            tmp_path / _BASE_ENV / "catalog.yml",
            {"type": "${runtime_params:entry}"},
        )
        conf = OmegaConfigLoader(
            tmp_path,
            base_env=_BASE_ENV,
            default_run_env="",
            runtime_params={"entry": {"type": "kedro_datasets.pickle.PickleDataset"}},
            restrict_runtime_params_type_selection=True,
        )
        with pytest.raises(
            InterpolationResolutionError,
            match="Dataset 'type' resolves 'type' to "
            "'kedro_datasets.pickle.PickleDataset'",
        ):
            _ = conf["catalog"]

    def test_runtime_params_resolution_with_soft_merge_base_env(self, tmp_path):
        """Test that runtime_params get softly merged with the base environment when soft merge is set
        for parameter merge"""
        base_params = tmp_path / _BASE_ENV / "parameters.yml"
        prod_params = tmp_path / "prod" / "parameters.yml"
        runtime_params = {
            "aaa": {
                "bbb": {
                    "abb": "2011-11-11",
                }
            }
        }
        param_config = {
            "aaa": {
                "bbb": {
                    "aba": "2023-11-01",
                    "abb": "2023-11-01",
                    "abc": 14,
                }
            },
            "xyz": {"asdf": 123123},
        }
        prod_param_config = {"def": {"gg": 123}}
        _write_yaml(base_params, param_config)
        _write_yaml(prod_params, prod_param_config)
        conf = OmegaConfigLoader(
            tmp_path,
            base_env=_BASE_ENV,
            default_run_env="prod",
            runtime_params=runtime_params,
            merge_strategy={"parameters": "soft"},
        )

        expected_parameters = {
            "aaa": {"bbb": {"aba": "2023-11-01", "abb": "2011-11-11", "abc": 14}},
            "xyz": {"asdf": 123123},
            "def": {"gg": 123},
        }

        # runtime parameters are resolved correctly across parameter files from different environments
        assert conf["parameters"] == expected_parameters

    def test_runtime_params_resolution_default_run_env(self, tmp_path):
        """Test that runtime_params overwrite merge with the default run environment"""
        base_params = tmp_path / _BASE_ENV / "parameters.yml"
        prod_params = tmp_path / "prod" / "parameters.yml"
        runtime_params = {"data_shift": 3}
        param_config = {
            "model_options": {
                "test_size": 0.2,
                "random_state": 3,
                "features": ["engines"],
            }
        }
        prod_param_config = {
            "model_options": {
                "test_size": 0.2,
                "random_state": 3,
                "features": ["engines"],
            },
            "data_shift": 1,
        }
        _write_yaml(base_params, param_config)
        _write_yaml(prod_params, prod_param_config)
        conf = OmegaConfigLoader(
            tmp_path,
            base_env=_BASE_ENV,
            default_run_env="prod",
            runtime_params=runtime_params,
        )

        expected_parameters = {
            "model_options": {
                "test_size": 0.2,
                "random_state": 3,
                "features": ["engines"],
            },
            "data_shift": 3,
        }

        # runtime parameters are resolved correctly across parameter files from different environments
        assert conf["parameters"] == expected_parameters

    def test_runtime_params_missing_default(self, tmp_path):
        base_params = tmp_path / _BASE_ENV / "parameters.yml"
        runtime_params = {
            "x": 45,
        }
        param_config = {
            "my_runtime_param": "${runtime_params:NOT_EXIST}",
        }
        _write_yaml(base_params, param_config)
        conf = OmegaConfigLoader(
            tmp_path,
            base_env=_BASE_ENV,
            default_run_env="",
            runtime_params=runtime_params,
        )
        with pytest.raises(
            InterpolationResolutionError,
            match="Runtime parameter 'NOT_EXIST' not found and no default value provided.",
        ):
            conf["parameters"]["my_runtime_param"]

    def test_runtime_params_in_globals_not_allowed(self, tmp_path):
        base_globals = tmp_path / _BASE_ENV / "globals.yml"
        local_globals = tmp_path / _DEFAULT_RUN_ENV / "globals.yml"

        runtime_params = {
            "x": 45,
        }

        base_globals_config = {
            "my_global_var": "${runtime_params:x}",
        }
        local_globals_config = {
            "my_local_var": "${runtime_params:x}",  # x does exist but shouldn't be allowed in globals
        }

        _write_yaml(base_globals, base_globals_config)
        _write_yaml(local_globals, local_globals_config)

        with pytest.raises(
            UnsupportedInterpolationType,
            match=r"The `runtime_params:` resolver is not supported for globals.",
        ):
            OmegaConfigLoader(
                tmp_path,
                default_run_env=_DEFAULT_RUN_ENV,
                runtime_params=runtime_params,
            )
        with pytest.raises(
            UnsupportedInterpolationType,
            match=r"The `runtime_params:` resolver is not supported for globals.",
        ):
            OmegaConfigLoader(
                tmp_path,
                base_env=_BASE_ENV,
                default_run_env=_DEFAULT_RUN_ENV,
                runtime_params=runtime_params,
            )

    def test_runtime_params_default_global(self, tmp_path):
        """A `type` that falls back to a `globals` default (no real `runtime_params`
        hit for the `type` variable) is unaffected even when
        restrict_runtime_params_type_selection is set -- the provenance
        distinction still matters with no allowlist to consult."""
        base_globals = tmp_path / _BASE_ENV / "globals.yml"
        base_catalog = tmp_path / _BASE_ENV / "catalog.yml"
        runtime_params = {
            "x": 45,
        }
        globals_config = {
            "dataset": {
                "type": "pandas.CSVDataset",
            }
        }
        catalog_config = {
            "companies": {
                "type": "${runtime_params:type, ${globals:dataset.type, 'MemoryDataset'}}",
                "filepath": "data/01_raw/companies.csv",
            },
        }
        _write_yaml(base_catalog, catalog_config)
        _write_yaml(base_globals, globals_config)
        conf = OmegaConfigLoader(
            tmp_path,
            base_env=_BASE_ENV,
            runtime_params=runtime_params,
            restrict_runtime_params_type_selection=True,
        )
        # runtime params are resolved correctly in catalog using global default
        assert conf["catalog"]["companies"]["type"] == globals_config["dataset"]["type"]

    def test_runtime_params_default_none(self, tmp_path):
        base_params = tmp_path / _BASE_ENV / "parameters.yml"
        base_param_config = {
            "zero": "${runtime_params: x.NOT_EXIST, 0}",
            "null": "${runtime_params: x.NOT_EXIST, null}",
            "null2": "${runtime_params: x.y}",
        }
        runtime_params = {
            "x": {
                "z": 23,
                "y": None,
            },
        }
        _write_yaml(base_params, base_param_config)
        conf = OmegaConfigLoader(
            tmp_path, default_run_env="", runtime_params=runtime_params
        )
        # Default value can be 0 or null
        assert conf["parameters"]["zero"] == 0
        assert conf["parameters"]["null"] is None
        # runtime param value is null
        assert conf["parameters"]["null2"] is None

    def test_unsupported_interpolation_globals(self, tmp_path):
        base_globals = tmp_path / _BASE_ENV / "globals.yml"
        local_globals = tmp_path / _DEFAULT_RUN_ENV / "globals.yml"
        runtime_params = {
            "x": 45,
        }
        base_globals_config = {
            "my_global_var": "${non_existent_resolver:33}",
        }
        local_globals_config = {
            "my_local_var": "${non_existent_resolver:x}",
        }
        _write_yaml(local_globals, local_globals_config)
        _write_yaml(base_globals, base_globals_config)
        # Test that the `runtime_params` error message is not shown for cases other than
        # when `runtime_params` resolver is used in `globals`
        with pytest.raises(
            UnsupportedInterpolationType,
            match=r"Unsupported interpolation type non_existent_resolver",
        ):
            OmegaConfigLoader(
                tmp_path,
                base_env=_BASE_ENV,
                default_run_env=_DEFAULT_RUN_ENV,
                runtime_params=runtime_params,
            )
        with pytest.raises(
            UnsupportedInterpolationType,
            match=r"Unsupported interpolation type non_existent_resolver",
        ):
            OmegaConfigLoader(
                tmp_path,
                base_env="",
                default_run_env="local",
                runtime_params=runtime_params,
            )

    def test_override_globals(self, tmp_path):
        """When globals are bypassed, make sure that the correct overwritten values are used"""
        base_params = tmp_path / _BASE_ENV / "parameters.yml"
        base_globals = tmp_path / _BASE_ENV / "globals.yml"
        param_config = {
            "my_global": "${globals:x}",
            "my_second_global": "${globals:new_key}",
        }
        globals_config = {
            "x": 45,
        }
        _write_yaml(base_params, param_config)
        _write_yaml(base_globals, globals_config)
        conf = OmegaConfigLoader(tmp_path, default_run_env="")
        conf["globals"] = {
            "x": 89,
            "new_key": 24,
        }
        assert conf["parameters"]["my_global"] == 89
        assert conf["parameters"]["my_second_global"] == 24

    def test_override_globals_after_resolving(self, tmp_path):
        """Overwritten globals are used after a globals interpolation has been resolved"""
        base_params = tmp_path / _BASE_ENV / "parameters.yml"
        base_globals = tmp_path / _BASE_ENV / "globals.yml"
        _write_yaml(base_params, {"my_global": "${globals:x}"})
        _write_yaml(base_globals, {"x": 45})
        conf = OmegaConfigLoader(tmp_path, base_env=_BASE_ENV, default_run_env="")
        assert conf["parameters"]["my_global"] == 45
        conf["globals"] = {"x": 89}
        assert conf["parameters"]["my_global"] == 89

    def test_init_filesystem_http_protocol(self, mocker, tmp_path):
        """Test initialising filesystem with HTTP protocol."""
        # Mock fsspec
        mock_fs = mocker.patch("fsspec.filesystem")

        mock_filesystem = mocker.MagicMock()
        mock_fs.return_value = mock_filesystem

        # Test with HTTP URL
        config_loader = OmegaConfigLoader("http://example.com/configs")

        mock_fs.assert_called_once_with(protocol="http")

        assert config_loader._protocol == "http"

    def test_init_filesystem_cloud_protocol(self, mocker, tmp_path):
        """Test initialising filesystem with cloud protocol (S3)."""
        # Mock fsspec
        mock_fs = mocker.patch("fsspec.filesystem")

        mock_filesystem = mocker.MagicMock()
        mock_filesystem.ls.return_value = ["dummy_path"]
        mock_fs.return_value = mock_filesystem

        # Test with S3 URL
        config_loader = OmegaConfigLoader("s3://mybucket/configs")

        mock_fs.assert_called_once_with(protocol="s3")

        assert config_loader._protocol == "s3"


class TestOmegaConfigLoaderStandalone:
    """
    Test OmegaConfigLoader in standalone mode (defaults settings without environments)
    """

    def test_load_config_without_environment(self, tmp_path):
        base_catalog = tmp_path / "catalog.yml"
        catalog_config = {
            "companies": {
                "type": "MemoryDataset",
                "filepath": "data/01_raw/companies.csv",
            },
        }
        _write_yaml(base_catalog, catalog_config)

        conf = OmegaConfigLoader(tmp_path)
        assert (
            conf["catalog"]["companies"]["type"] == catalog_config["companies"]["type"]
        )

    def test_load_config_only_base_environment(self, tmp_path):
        dummy_env = "dummy_base_env"
        base_parameters = tmp_path / dummy_env / "parameters.yml"
        base_parameters_config = {"dummy": "base"}

        _write_yaml(base_parameters, base_parameters_config)

        conf = OmegaConfigLoader(tmp_path, base_env=dummy_env)
        assert conf["parameters"]["dummy"] == "base"

    def test_load_config_only_default_run_environment(self, tmp_path):
        dummy_env = "dummy_base_env"
        default_env_parameters = tmp_path / dummy_env / "parameters.yml"
        default_env_parameters_config = {"dummy": "default"}

        _write_yaml(default_env_parameters, default_env_parameters_config)

        conf = OmegaConfigLoader(tmp_path, default_run_env=dummy_env)
        assert conf["parameters"]["dummy"] == "default"

    def test_variable_interpolation_in_catalog_with_templates(self, tmp_path):
        base_catalog = tmp_path / "catalog.yml"
        catalog_config = {
            "companies": {
                "type": "${_pandas.type}",
                "filepath": "data/01_raw/companies.csv",
            },
            "_pandas": {"type": "pandas.CSVDataset"},
        }
        _write_yaml(base_catalog, catalog_config)

        conf = OmegaConfigLoader(
            tmp_path,
        )
        assert conf["catalog"]["companies"]["type"] == "pandas.CSVDataset"

    def test_variable_interpolation_in_catalog_with_separate_templates_file(
        self, tmp_path
    ):
        base_catalog = tmp_path / "catalog.yml"
        catalog_config = {
            "companies": {
                "type": "${_pandas.type}",
                "filepath": "data/01_raw/companies.csv",
            }
        }
        tmp_catalog = tmp_path / "catalog_temp.yml"
        template = {"_pandas": {"type": "pandas.CSVDataset"}}
        _write_yaml(base_catalog, catalog_config)
        _write_yaml(tmp_catalog, template)

        conf = OmegaConfigLoader(tmp_path)
        assert conf["catalog"]["companies"]["type"] == "pandas.CSVDataset"

    def test_globals(self, tmp_path):
        globals_params = tmp_path / "globals.yml"
        globals_config = {
            "x": 0,
        }
        _write_yaml(globals_params, globals_config)
        conf = OmegaConfigLoader(tmp_path)
        # OmegaConfigLoader has globals resolver
        assert OmegaConf.has_resolver("globals")
        # Globals is readable in a dict way
        assert conf["globals"] == globals_config

    def test_globals_resolution(self, tmp_path):
        base_params = tmp_path / "parameters.yml"
        base_catalog = tmp_path / "catalog.yml"
        globals_params = tmp_path / "globals.yml"
        param_config = {
            "my_param": "${globals:x}",
            "my_param_default": "${globals:y,34}",  # y does not exist in globals
        }
        catalog_config = {
            "companies": {
                "type": "${globals:dataset_type}",
                "filepath": "data/01_raw/companies.csv",
            },
        }
        globals_config = {"x": 34, "dataset_type": "pandas.CSVDataset"}
        _write_yaml(base_params, param_config)
        _write_yaml(globals_params, globals_config)
        _write_yaml(base_catalog, catalog_config)
        conf = OmegaConfigLoader(tmp_path)
        # Globals are resolved correctly in parameter
        assert conf["parameters"]["my_param"] == globals_config["x"]
        # The default value is used if the key does not exist
        assert conf["parameters"]["my_param_default"] == 34
        # Globals are resolved correctly in catalog
        assert conf["catalog"]["companies"]["type"] == globals_config["dataset_type"]

    def test_globals_nested(self, tmp_path):
        base_params = tmp_path / "parameters.yml"
        globals_params = tmp_path / "globals.yml"
        param_config = {
            "my_param": "${globals:x}",
            "my_nested_param": "${globals:nested.y}",
        }
        globals_config = {
            "x": 34,
            "nested": {
                "y": 42,
            },
        }
        _write_yaml(base_params, param_config)
        _write_yaml(globals_params, globals_config)
        conf = OmegaConfigLoader(tmp_path)
        assert conf["parameters"]["my_param"] == globals_config["x"]
        # Nested globals are accessible with dot notation
        assert conf["parameters"]["my_nested_param"] == globals_config["nested"]["y"]

    def test_globals_default(self, tmp_path):
        base_params = tmp_path / "parameters.yml"
        base_globals = tmp_path / "globals.yml"
        base_param_config = {
            "int": "${globals:x.NOT_EXIST, 1}",
            "str": "${globals: x.NOT_EXIST, '2'}",
            "dummy": "${globals: x.DUMMY.DUMMY, '2'}",
        }
        base_globals_config = {"x": {"DUMMY": 3}}
        _write_yaml(base_params, base_param_config)
        _write_yaml(base_globals, base_globals_config)
        conf = OmegaConfigLoader(tmp_path)
        # Default value is being used as int
        assert conf["parameters"]["int"] == 1
        # Default value is being used as str
        assert conf["parameters"]["str"] == "2"
        # Test when x.DUMMY is not a dictionary it should still work
        assert conf["parameters"]["dummy"] == "2"

    def test_globals_default_none(self, tmp_path):
        base_params = tmp_path / "parameters.yml"
        base_globals = tmp_path / "globals.yml"
        base_param_config = {
            "zero": "${globals: x.NOT_EXIST, 0}",
            "null": "${globals: x.NOT_EXIST, null}",
            "null2": "${globals: x.y}",
        }
        base_globals_config = {
            "x": {
                "z": 23,
                "y": None,
            },
        }
        _write_yaml(base_params, base_param_config)
        _write_yaml(base_globals, base_globals_config)
        conf = OmegaConfigLoader(tmp_path)
        # Default value can be 0 or null
        assert conf["parameters"]["zero"] == 0
        assert conf["parameters"]["null"] is None
        # Global value is null
        assert conf["parameters"]["null2"] is None

    def test_runtime_params_resolution(self, tmp_path):
        base_params = tmp_path / "parameters.yml"
        base_catalog = tmp_path / "catalog.yml"
        runtime_params = {
            "x": 45,
            "dataset": {
                "type": "pandas.CSVDataset",
            },
        }
        param_config = {
            "my_runtime_param": "${runtime_params:x}",
            "my_param_default": "${runtime_params:y,34}",  # y does not exist in globals
        }
        catalog_config = {
            "companies": {
                "type": "${runtime_params:dataset.type}",
                "filepath": "data/01_raw/companies.csv",
            },
        }
        _write_yaml(base_params, param_config)
        _write_yaml(base_catalog, catalog_config)
        conf = OmegaConfigLoader(
            tmp_path,
            runtime_params=runtime_params,
        )
        # runtime are resolved correctly in parameter
        assert conf["parameters"]["my_runtime_param"] == runtime_params["x"]
        # The default value is used if the key does not exist
        assert conf["parameters"]["my_param_default"] == 34
        # runtime params are allowed to select a catalog dataset's 'type' when
        # restrict_runtime_params_type_selection is not set (the default).
        assert conf["catalog"]["companies"]["type"] == runtime_params["dataset"]["type"]

    def test_runtime_params_in_globals_not_allowed(self, tmp_path):
        base_globals = tmp_path / "globals.yml"
        runtime_params = {
            "x": 45,
        }
        base_globals_config = {
            "my_global_var": "${runtime_params:x}",
        }

        _write_yaml(base_globals, base_globals_config)

        with pytest.raises(
            UnsupportedInterpolationType,
            match=r"The `runtime_params:` resolver is not supported for globals.",
        ):
            OmegaConfigLoader(
                tmp_path,
                runtime_params=runtime_params,
            )

    def test_runtime_params_default_global(self, tmp_path):
        base_globals = tmp_path / "globals.yml"
        base_catalog = tmp_path / "catalog.yml"
        runtime_params = {
            "x": 45,
        }
        globals_config = {
            "dataset": {
                "type": "pandas.CSVDataset",
            }
        }
        catalog_config = {
            "companies": {
                "type": "${runtime_params:type, ${globals:dataset.type, 'MemoryDataset'}}",
                "filepath": "data/01_raw/companies.csv",
            },
        }
        _write_yaml(base_catalog, catalog_config)
        _write_yaml(base_globals, globals_config)
        conf = OmegaConfigLoader(tmp_path, runtime_params=runtime_params)
        # runtime params are resolved correctly in catalog using global default
        assert conf["catalog"]["companies"]["type"] == globals_config["dataset"]["type"]

    def test_keys_exist(self):
        conf = OmegaConfigLoader(conf_source="")
        assert list(conf.keys()) == ["catalog", "parameters", "credentials", "globals"]


class TestRemotePathHandling:
    def test_remote_path_construction(self, tmp_path, mocker):
        """Test environment path construction for cloud protocols (like S3)"""
        mock_fs = mocker.patch("fsspec.filesystem")
        mock_filesystem = mocker.MagicMock()
        mock_fs.return_value = mock_filesystem

        mock_parse = mocker.patch("kedro.config.omegaconf_config._parse_filepath")
        mock_parse.return_value = {"protocol": "s3", "path": "bucket/path"}

        conf = OmegaConfigLoader(
            conf_source="s3://bucket/path", base_env="base", default_run_env="local"
        )

        # Force getitem to try loading from both base and local
        with pytest.raises(MissingConfigException):
            conf["catalog"]

        mock_fs.assert_called_with(protocol="s3")
        assert conf._protocol == "s3"
        assert conf._remote_root_path == "bucket/path"

    def test_remote_dir_not_exists_exception(self, tmp_path, mocker):
        """Test exception handling when a remote directory doesn't exist"""
        mock_fs = mocker.patch("fsspec.filesystem")
        mock_filesystem = mocker.MagicMock()

        mock_filesystem.ls.side_effect = FileNotFoundError("No such file or bucket")
        mock_fs.return_value = mock_filesystem

        # Parse filepath
        mock_parse = mocker.patch("kedro.config.omegaconf_config._parse_filepath")
        mock_parse.return_value = {"protocol": "s3", "path": "bucket/nonexistent"}

        conf = OmegaConfigLoader(
            conf_source="s3://bucket/nonexistent",
            base_env="base",
            default_run_env="local",
        )

        # Exception is raised when the directory doesn't exist
        with pytest.raises(
            MissingConfigException,
            match="Given configuration path either does not exist or is not a valid directory.*Error: No such file or bucket",
        ):
            conf["catalog"]

    def test_hidden_files_ignored_by_default(self, tmp_path):
        base_dir = tmp_path / "base"
        base_dir.mkdir()
        (base_dir / ".hidden.yml").write_text("foo: bar")

        config_loader = OmegaConfigLoader(conf_source=str(tmp_path))
        config_loader.config_patterns = {"catalog": ["**/*.yml"]}

        result = config_loader["catalog"]
        assert "foo" not in result

    def test_hidden_files_included_when_not_ignored(self, tmp_path):
        base_dir = tmp_path / "base"
        base_dir.mkdir()
        (base_dir / ".hidden.yml").write_text("foo: bar")

        config_loader = OmegaConfigLoader(
            conf_source=str(tmp_path), ignore_hidden=False
        )
        config_loader.config_patterns = {"catalog": ["**/*.yml"]}

        result = config_loader["catalog"]
        assert "foo" in result
