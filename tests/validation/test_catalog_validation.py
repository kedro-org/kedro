"""Integration tests for the DataCatalog validation funnel.

These tests exercise the catalog-native `validator:` key end-to-end: spec
capture from config, the single load/save validation funnel, enablement
controls, factory patterns, round-tripping and pickling.
"""

from __future__ import annotations

import logging
import pickle

import pandas as pd
import pandera.pandas as pa
import pytest

from kedro.io import AbstractDataset, DataCatalog, MemoryDataset
from kedro.io.core import DatasetError
from kedro.validation import (
    DataValidationError,
    ValidationConfigurationError,
)

_MODULE = "tests.validation.test_catalog_validation"

# Start of the line every `severity: warn` failure warning ends with, by mode.
_WARN_NOTE = {
    "load": "Passing the data through unchanged because severity is 'warn'",
    "save": "Saving the data unchanged because severity is 'warn'",
}


class CompaniesSchema(pa.DataFrameModel):
    id: int = pa.Field(unique=True)
    company_rating: float = pa.Field(ge=0)

    class Config:
        strict = False


class CoercingSchema(pa.DataFrameModel):
    id: int = pa.Field(ge=0)

    class Config:
        coerce = True


class CountingValidator:
    """Counts validate calls; pass-through."""

    def __init__(self):
        self.calls = 0

    def validate(self, data):
        self.calls += 1
        return data


class UppercasingValidator:
    """Transforming validator: uppercases the 'name' column."""

    def validate(self, data):
        data = data.copy()
        data["name"] = data["name"].str.upper()
        return data


class FalsyValidator:
    """Pass-through validator that is falsy, and counts how often it is built."""

    instances = 0

    def __init__(self):
        type(self).instances += 1

    def __bool__(self):
        return False

    def validate(self, data):
        return data


@pytest.fixture
def valid_df():
    return pd.DataFrame({"id": [1, 2, 3], "company_rating": [0.5, 2.0, 10.0]})


@pytest.fixture
def invalid_df():
    return pd.DataFrame({"id": [1, 1, 3], "company_rating": [-0.5, -1.2, 1.0]})


@pytest.fixture
def csv_path(tmp_path):
    return tmp_path / "companies.csv"


def make_catalog(csv_path, validator=f"{_MODULE}.CompaniesSchema", **kwargs):
    config = {
        "companies": {
            "type": "pandas.CSVDataset",
            "filepath": str(csv_path),
            "validator": validator,
        }
    }
    return DataCatalog.from_config(config, **kwargs)


class TestLoadValidation:
    def test_valid_load_passes(self, csv_path, valid_df):
        valid_df.to_csv(csv_path, index=False)
        catalog = make_catalog(csv_path)

        loaded = catalog.load("companies")
        pd.testing.assert_frame_equal(loaded, valid_df)

    def test_invalid_load_raises_with_dataset_name_and_mode(self, csv_path, invalid_df):
        invalid_df.to_csv(csv_path, index=False)
        catalog = make_catalog(csv_path)

        with pytest.raises(DataValidationError) as exc_info:
            catalog.load("companies")

        exc = exc_info.value
        assert exc.dataset_name == "companies"
        assert exc.mode == "load"
        assert exc.failures
        assert "Validation failed for dataset 'companies' on load" in str(exc)

    def test_unresolvable_validator_raises_config_error_on_load(
        self, csv_path, valid_df
    ):
        valid_df.to_csv(csv_path, index=False)
        catalog = make_catalog(csv_path, validator="definitely_not_installed_pkg.X")

        with pytest.raises(ValidationConfigurationError):
            catalog.load("companies")

    def test_invalid_spec_raises_at_catalog_construction(self, csv_path):
        with pytest.raises(ValidationConfigurationError, match="bogus_key"):
            make_catalog(
                csv_path,
                validator={"class": f"{_MODULE}.CompaniesSchema", "bogus_key": 1},
            )


class TestSaveValidation:
    def test_save_validates_before_write(self, csv_path, invalid_df):
        catalog = make_catalog(csv_path)

        with pytest.raises(DataValidationError) as exc_info:
            catalog.save("companies", invalid_df)

        assert exc_info.value.mode == "save"
        assert exc_info.value.dataset_name == "companies"
        assert not csv_path.exists()

    def test_valid_save_writes(self, csv_path, valid_df):
        catalog = make_catalog(csv_path)
        catalog.save("companies", valid_df)
        assert csv_path.exists()

    def test_transformed_data_flows_to_dataset_on_save(self, tmp_path):
        path = tmp_path / "named.csv"
        config = {
            "named": {
                "type": "pandas.CSVDataset",
                "filepath": str(path),
                "validator": f"{_MODULE}.UppercasingValidator",
            }
        }
        catalog = DataCatalog.from_config(config)
        catalog.save("named", pd.DataFrame({"name": ["alpha", "beta"]}))

        written = pd.read_csv(path)
        assert written["name"].tolist() == ["ALPHA", "BETA"]

    def test_transformed_data_returned_on_load(self, tmp_path):
        path = tmp_path / "named.csv"
        pd.DataFrame({"name": ["alpha"]}).to_csv(path, index=False)
        config = {
            "named": {
                "type": "pandas.CSVDataset",
                "filepath": str(path),
                "validator": {
                    "class": f"{_MODULE}.UppercasingValidator",
                    "on": ["load"],
                },
            }
        }
        catalog = DataCatalog.from_config(config)

        loaded = catalog.load("named")
        assert loaded["name"].tolist() == ["ALPHA"]


class TestModeAndEnablementGating:
    def test_on_save_only_skips_load_validation(self, csv_path, invalid_df):
        invalid_df.to_csv(csv_path, index=False)
        catalog = make_catalog(
            csv_path,
            validator={"class": f"{_MODULE}.CompaniesSchema", "on": ["save"]},
        )

        loaded = catalog.load("companies")  # must not raise
        pd.testing.assert_frame_equal(loaded, invalid_df)

        with pytest.raises(DataValidationError):
            catalog.save("companies", invalid_df)

    def test_on_load_only_skips_save_validation(self, csv_path, invalid_df):
        catalog = make_catalog(
            csv_path,
            validator={"class": f"{_MODULE}.CompaniesSchema", "on": ["load"]},
        )

        catalog.save("companies", invalid_df)  # must not raise
        assert csv_path.exists()

        with pytest.raises(DataValidationError):
            catalog.load("companies")

    def test_per_dataset_enabled_false_skips_validation(self, csv_path, invalid_df):
        invalid_df.to_csv(csv_path, index=False)
        catalog = make_catalog(
            csv_path,
            validator={"class": f"{_MODULE}.CompaniesSchema", "enabled": False},
        )

        loaded = catalog.load("companies")
        pd.testing.assert_frame_equal(loaded, invalid_df)

    def test_severity_warn_logs_and_returns_original_data(
        self, csv_path, invalid_df, caplog
    ):
        invalid_df.to_csv(csv_path, index=False)
        catalog = make_catalog(
            csv_path,
            validator={"class": f"{_MODULE}.CompaniesSchema", "severity": "warn"},
        )

        with caplog.at_level(logging.WARNING, logger="kedro.io.data_catalog"):
            loaded = catalog.load("companies")

        pd.testing.assert_frame_equal(loaded, invalid_df)
        assert "Validation failed for dataset 'companies' on load" in caplog.text
        assert _WARN_NOTE["load"] in caplog.text

    def test_severity_warn_does_not_coerce_data_that_fails(self, caplog):
        # Coercion is applied to valid data only: a failed validation passes
        # the original data through, so the column keeps its string type.
        catalog = DataCatalog.from_config(
            {
                "ids": {
                    "type": "MemoryDataset",
                    "validator": {
                        "class": f"{_MODULE}.CoercingSchema",
                        "severity": "warn",
                    },
                }
            }
        )

        catalog.save("ids", pd.DataFrame({"id": ["1", "2"]}))
        assert pd.api.types.is_integer_dtype(catalog.load("ids")["id"])

        invalid = pd.DataFrame({"id": ["1", "-2"]})
        with caplog.at_level(logging.WARNING, logger="kedro.io.data_catalog"):
            catalog.save("ids", invalid)
            loaded = catalog.load("ids")

        pd.testing.assert_frame_equal(loaded, invalid)
        # The save warning says the data is saved unchanged, and the load
        # warning that it is passed through unchanged.
        assert caplog.text.count(_WARN_NOTE["save"]) == 1
        assert caplog.text.count(_WARN_NOTE["load"]) == 1

    def test_severity_warn_on_save_writes_and_logs(self, csv_path, invalid_df, caplog):
        catalog = make_catalog(
            csv_path,
            validator={"class": f"{_MODULE}.CompaniesSchema", "severity": "warn"},
        )

        with caplog.at_level(logging.WARNING, logger="kedro.io.data_catalog"):
            catalog.save("companies", invalid_df)

        # the invalid data reaches storage; the failure is only logged
        assert csv_path.exists()
        pd.testing.assert_frame_equal(pd.read_csv(csv_path), invalid_df)
        assert "Validation failed for dataset 'companies' on save" in caplog.text
        assert _WARN_NOTE["save"] in caplog.text

    def test_severity_warn_wraps_non_validation_errors(self, csv_path, caplog):
        # validator blows up with a KeyError (missing column) -> warn + raw data
        df = pd.DataFrame({"unrelated": [1]})
        df.to_csv(csv_path, index=False)
        catalog = make_catalog(
            csv_path,
            validator={
                "class": f"{_MODULE}.UppercasingValidator",
                "severity": "warn",
            },
        )

        with caplog.at_level(logging.WARNING, logger="kedro.io.data_catalog"):
            loaded = catalog.load("companies")

        pd.testing.assert_frame_equal(loaded, df)
        assert "Validation failed for dataset 'companies' on load" in caplog.text
        assert _WARN_NOTE["load"] in caplog.text

    def test_validation_enabled_false_short_circuits(self, csv_path, invalid_df):
        invalid_df.to_csv(csv_path, index=False)
        catalog = make_catalog(csv_path)
        catalog.validation_enabled = False

        loaded = catalog.load("companies")
        pd.testing.assert_frame_equal(loaded, invalid_df)

    def test_validation_enabled_constructor_arg(self):
        catalog = DataCatalog(validation_enabled=False)
        assert catalog.validation_enabled is False
        assert DataCatalog().validation_enabled is True

    def test_env_var_disables_validation(self, csv_path, invalid_df, monkeypatch):
        invalid_df.to_csv(csv_path, index=False)
        catalog = make_catalog(csv_path)
        assert catalog.validation_enabled is True

        monkeypatch.setenv("KEDRO_DATASET_VALIDATION", "0")
        loaded = catalog.load("companies")
        pd.testing.assert_frame_equal(loaded, invalid_df)

    def test_env_var_enables_validation_over_catalog_flag(
        self, csv_path, invalid_df, monkeypatch
    ):
        invalid_df.to_csv(csv_path, index=False)
        catalog = make_catalog(csv_path)
        catalog.validation_enabled = False

        monkeypatch.setenv("KEDRO_DATASET_VALIDATION", "1")
        with pytest.raises(DataValidationError):
            catalog.load("companies")

    def test_unrecognised_env_var_falls_back_to_catalog_flag(
        self, csv_path, invalid_df, monkeypatch
    ):
        invalid_df.to_csv(csv_path, index=False)
        catalog = make_catalog(csv_path)

        monkeypatch.setenv("KEDRO_DATASET_VALIDATION", "banana")
        with pytest.raises(DataValidationError):
            catalog.load("companies")


class TestSkipLoadAfterSave:
    def _counting_catalog(self, csv_path, skip_load_after_save):
        return make_catalog(
            csv_path,
            validator={
                "class": f"{_MODULE}.CountingValidator",
                "skip_load_after_save": skip_load_after_save,
            },
        )

    def test_save_then_load_validates_once(self, csv_path, valid_df):
        catalog = self._counting_catalog(csv_path, skip_load_after_save=True)

        catalog.save("companies", valid_df)
        validator = catalog._validators["companies"]
        assert validator.calls == 1

        catalog.load("companies")
        assert validator.calls == 1  # load validation skipped

    def test_release_resets_skip_bookkeeping(self, csv_path, valid_df):
        catalog = self._counting_catalog(csv_path, skip_load_after_save=True)

        catalog.save("companies", valid_df)
        catalog.release("companies")
        catalog.load("companies")

        assert catalog._validators["companies"].calls == 2

    def test_without_flag_load_validates_again(self, csv_path, valid_df):
        catalog = self._counting_catalog(csv_path, skip_load_after_save=False)

        catalog.save("companies", valid_df)
        catalog.load("companies")

        assert catalog._validators["companies"].calls == 2

    def test_non_dataset_error_write_failure_also_clears_the_mark(
        self, csv_path, valid_df, monkeypatch
    ):
        valid_df.to_csv(csv_path, index=False)
        catalog = self._counting_catalog(csv_path, skip_load_after_save=True)

        dataset = catalog["companies"]
        monkeypatch.setattr(
            dataset,
            "save",
            lambda data: (_ for _ in ()).throw(RuntimeError("connection reset")),
        )
        with pytest.raises(RuntimeError, match="connection reset"):
            catalog.save("companies", valid_df)

        assert "companies" not in catalog._save_validated
        catalog.load("companies")
        assert catalog._validators["companies"].calls == 2

    def test_failed_write_does_not_skip_next_load_validation(
        self, csv_path, valid_df, monkeypatch
    ):
        # the file on disk is one a later load will actually read
        valid_df.to_csv(csv_path, index=False)
        catalog = self._counting_catalog(csv_path, skip_load_after_save=True)

        dataset = catalog["companies"]
        monkeypatch.setattr(
            dataset,
            "save",
            lambda data: (_ for _ in ()).throw(DatasetError("disk full")),
        )
        with pytest.raises(DatasetError, match="disk full"):
            catalog.save("companies", valid_df)

        assert "companies" not in catalog._save_validated
        catalog.load("companies")
        # save validated once, then the load validated again because the
        # validated data never reached storage
        assert catalog._validators["companies"].calls == 2


class TestValidatorCaching:
    def test_validator_is_resolved_once_per_dataset(self, csv_path, valid_df):
        valid_df.to_csv(csv_path, index=False)
        FalsyValidator.instances = 0
        catalog = make_catalog(csv_path, validator=f"{_MODULE}.FalsyValidator")

        for _ in range(3):
            catalog.load("companies")

        # A validator is free to define __bool__; caching must not depend on it.
        assert FalsyValidator.instances == 1


class TestFromConfigValidationFlag:
    def test_validation_disabled_via_from_config(self, csv_path, invalid_df):
        invalid_df.to_csv(csv_path, index=False)
        catalog = make_catalog(csv_path, validation_enabled=False)

        loaded = catalog.load("companies")  # must not raise
        pd.testing.assert_frame_equal(loaded, invalid_df)


class TestValidatorSpecsProperty:
    def test_returns_parsed_specs_as_a_copy(self, csv_path):
        from kedro.validation import ValidatorSpec

        catalog = make_catalog(csv_path)
        specs = catalog.validator_specs

        assert isinstance(specs["companies"], ValidatorSpec)
        specs.clear()
        assert "companies" in catalog.validator_specs


class TestSpecLifecycle:
    def test_replacement_clears_spec(self, csv_path, valid_df, invalid_df):
        valid_df.to_csv(csv_path, index=False)
        catalog = make_catalog(csv_path)
        assert "companies" in catalog._validator_specs

        catalog["companies"] = invalid_df  # replace with MemoryDataset

        assert "companies" not in catalog._validator_specs
        assert "companies" not in catalog.validators
        loaded = catalog.load("companies")  # must not validate
        pd.testing.assert_frame_equal(loaded, invalid_df)

    def test_factory_pattern_entry_validates_after_materialisation(
        self, tmp_path, invalid_df
    ):
        invalid_df.to_csv(tmp_path / "companies_data.csv", index=False)
        config = {
            "{name}_data": {
                "type": "pandas.CSVDataset",
                "filepath": f"{tmp_path}/{{name}}_data.csv",
                "validator": f"{_MODULE}.CompaniesSchema",
            }
        }
        catalog = DataCatalog.from_config(config)

        with pytest.raises(DataValidationError) as exc_info:
            catalog.load("companies_data")

        assert exc_info.value.dataset_name == "companies_data"
        assert "companies_data" in catalog._validator_specs

    def test_repr_contains_real_dataset_class_no_wrapper(self, csv_path, valid_df):
        valid_df.to_csv(csv_path, index=False)
        catalog = make_catalog(csv_path)
        catalog.load("companies")  # materialize + resolve validator

        rendered = repr(catalog)
        assert "CSVDataset" in rendered
        assert "Validating" not in rendered
        assert type(catalog.get("companies")).__name__ == "CSVDataset"

    def test_validators_property_exposes_plain_config(self, csv_path):
        catalog = make_catalog(
            csv_path,
            validator={"class": f"{_MODULE}.CompaniesSchema", "on": ["save"]},
        )
        assert catalog.validators == {
            "companies": {"class": f"{_MODULE}.CompaniesSchema", "on": ["save"]}
        }

        shorthand_catalog = make_catalog(csv_path)
        assert shorthand_catalog.validators == {
            "companies": f"{_MODULE}.CompaniesSchema"
        }


class TestConfigRoundTrip:
    def test_to_config_reinjects_validator_shorthand(self, csv_path):
        catalog = make_catalog(csv_path)
        config, _, _, _ = catalog.to_config()
        assert config["companies"]["validator"] == f"{_MODULE}.CompaniesSchema"

    def test_to_config_reinjects_validator_long_form(self, csv_path):
        catalog = make_catalog(
            csv_path,
            validator={"class": f"{_MODULE}.CompaniesSchema", "severity": "warn"},
        )
        config, _, _, _ = catalog.to_config()
        assert config["companies"]["validator"] == {
            "class": f"{_MODULE}.CompaniesSchema",
            "severity": "warn",
        }

    def test_to_config_reinjects_for_materialized_dataset(self, csv_path, valid_df):
        valid_df.to_csv(csv_path, index=False)
        catalog = make_catalog(csv_path)
        catalog.load("companies")  # materialize

        config, _, _, _ = catalog.to_config()
        assert config["companies"]["validator"] == f"{_MODULE}.CompaniesSchema"

    def test_round_trip_recaptures_spec(self, csv_path, invalid_df):
        invalid_df.to_csv(csv_path, index=False)
        catalog = make_catalog(csv_path)

        rebuilt = DataCatalog.from_config(*catalog.to_config()[:2])
        assert rebuilt.validators == catalog.validators
        with pytest.raises(DataValidationError):
            rebuilt.load("companies")


class TestFromConfigDefensiveStripping:
    def test_abstract_dataset_from_config_warns_and_strips(self, csv_path, caplog):
        config = {
            "type": "pandas.CSVDataset",
            "filepath": str(csv_path),
            "validator": f"{_MODULE}.CompaniesSchema",
        }
        with caplog.at_level(logging.WARNING, logger="kedro.io.core"):
            dataset = AbstractDataset.from_config("companies", config)

        assert type(dataset).__name__ == "CSVDataset"
        assert "'validator' attribute removed" in caplog.text


class TestPickling:
    def test_pickle_round_trip_keeps_specs_drops_caches(self, csv_path, valid_df):
        valid_df.to_csv(csv_path, index=False)
        catalog = make_catalog(csv_path)
        catalog.load("companies")  # populate _validators cache
        assert catalog._validators

        restored = pickle.loads(pickle.dumps(catalog))  # noqa: S301

        assert restored._validator_specs == catalog._validator_specs
        assert restored._validators == {}
        assert restored._save_validated == set()

        # the restored catalog still validates
        invalid = pd.DataFrame({"id": [1, 1], "company_rating": [-1.0, 2.0]})
        with pytest.raises(DataValidationError):
            restored.save("companies", invalid)


def _raise_bare_validation_error(data):
    raise DataValidationError("business rule failed")


def _raise_value_error(data):
    """Module-level validator callable that raises a plain exception."""
    raise ValueError("plain failure from a custom validator")


class TestGenericExceptionWrapping:
    def test_error_severity_wraps_plain_exceptions(self, tmp_path):
        import pandas as pd

        filepath = tmp_path / "cars.csv"
        pd.DataFrame({"a": [1]}).to_csv(filepath, index=False)
        catalog = DataCatalog.from_config(
            {
                "cars": {
                    "type": "pandas.CSVDataset",
                    "filepath": str(filepath),
                    "validator": f"{_MODULE}._raise_value_error",
                }
            }
        )
        with pytest.raises(DataValidationError, match="cars") as exc_info:
            catalog.load("cars")
        assert isinstance(exc_info.value.__cause__, ValueError)


class TestValidatorAttribution:
    def test_bare_validation_error_gets_validator_path(self, csv_path, valid_df):
        valid_df.to_csv(csv_path, index=False)
        catalog = make_catalog(
            csv_path, validator=f"{_MODULE}._raise_bare_validation_error"
        )

        with pytest.raises(DataValidationError) as exc_info:
            catalog.load("companies")

        assert exc_info.value.validator == f"{_MODULE}._raise_bare_validation_error"
        assert "(validator:" in str(exc_info.value)


class TestInject:
    """`_inject` keeps the validator declared for the replaced entry (explicitly
    or via a factory pattern) and applies it whatever its `on` modes."""

    @pytest.mark.parametrize(
        "validator",
        [
            f"{_MODULE}.CompaniesSchema",
            {"class": f"{_MODULE}.CompaniesSchema", "on": ["save"]},
        ],
    )
    def test_validates_raw_data_at_injection(self, csv_path, invalid_df, validator):
        catalog = make_catalog(csv_path, validator=validator)

        with pytest.raises(DataValidationError):
            catalog._inject("companies", invalid_df)

    def test_validates_factory_pattern_entry_at_injection(self, tmp_path, invalid_df):
        catalog = DataCatalog.from_config(
            {
                "{name}_data": {
                    "type": "pandas.CSVDataset",
                    "filepath": f"{tmp_path}/{{name}}_data.csv",
                    "validator": f"{_MODULE}.CompaniesSchema",
                }
            }
        )

        with pytest.raises(DataValidationError):
            catalog._inject("companies_data", invalid_df)

    def test_save_only_validator_runs_on_load_of_injected_dataset(
        self, csv_path, invalid_df
    ):
        catalog = make_catalog(
            csv_path, validator={"class": f"{_MODULE}.CompaniesSchema", "on": ["save"]}
        )

        catalog._inject("companies", MemoryDataset(invalid_df))

        with pytest.raises(DataValidationError):
            catalog.load("companies")

    def test_injected_dataset_keeps_save_validation(self, csv_path, invalid_df):
        catalog = make_catalog(
            csv_path, validator={"class": f"{_MODULE}.CompaniesSchema", "on": ["save"]}
        )

        catalog._inject("companies", MemoryDataset())

        assert catalog.validator_specs["companies"].on == ("load", "save")
        with pytest.raises(DataValidationError):
            catalog.save("companies", invalid_df)

    def test_explicit_entry_ignores_matching_pattern_validator(
        self, tmp_path, invalid_df
    ):
        """An explicit entry without a validator is not validated on inject,
        just as on a normal load, even if a validated pattern matches its name."""
        catalog = DataCatalog.from_config(
            {
                "companies_data": {
                    "type": "pandas.CSVDataset",
                    "filepath": f"{tmp_path}/plain.csv",
                },
                "{name}_data": {
                    "type": "pandas.CSVDataset",
                    "filepath": f"{tmp_path}/{{name}}_data.csv",
                    "validator": f"{_MODULE}.CompaniesSchema",
                },
            }
        )

        catalog._inject("companies_data", invalid_df)  # must not raise

        assert "companies_data" not in catalog.validator_specs
        pd.testing.assert_frame_equal(catalog.load("companies_data"), invalid_df)

    def test_raw_data_is_not_validated_again_on_load(self, csv_path, valid_df):
        catalog = make_catalog(csv_path, validator=f"{_MODULE}.CountingValidator")

        catalog._inject("companies", valid_df)
        catalog.load("companies")
        catalog.load("companies")

        assert catalog._validators["companies"].calls == 1

    @pytest.mark.parametrize(
        "action",
        [
            lambda catalog, df: catalog.save("companies", df),
            lambda catalog, _: catalog.release("companies"),
            lambda catalog, df: catalog._inject("companies", MemoryDataset(df)),
        ],
        ids=["save", "release", "replace"],
    )
    def test_load_validates_again_after_injected_data_changes(
        self, csv_path, valid_df, action
    ):
        catalog = make_catalog(csv_path, validator=f"{_MODULE}.CountingValidator")
        catalog._inject("companies", valid_df)
        assert "companies" in catalog._inject_validated

        action(catalog, valid_df)

        assert "companies" not in catalog._inject_validated

    def test_validation_does_not_rewrite_registered_spec(self, csv_path, mocker):
        catalog = make_catalog(
            csv_path,
            validator={"class": f"{_MODULE}.CountingValidator", "on": ["save"]},
        )
        specs_during_validation = []
        mocker.patch.object(
            CountingValidator,
            "validate",
            autospec=True,
            side_effect=lambda _, data: specs_during_validation.append(
                catalog.validator_specs["companies"].on
            )
            or data,
        )

        catalog._inject("companies", pd.DataFrame({"id": [1]}))

        assert specs_during_validation == [("save",)]

    def test_keeps_spec_and_stores_validated_data(self, csv_path):
        catalog = make_catalog(
            csv_path,
            validator={"class": f"{_MODULE}.UppercasingValidator", "on": ["save"]},
        )

        catalog._inject("companies", pd.DataFrame({"name": ["acme"]}))

        assert "companies" in catalog.validators
        assert catalog.load("companies")["name"].tolist() == ["ACME"]

    def test_severity_warn_keeps_injected_data(self, csv_path, invalid_df, caplog):
        catalog = make_catalog(
            csv_path,
            validator={"class": f"{_MODULE}.CompaniesSchema", "severity": "warn"},
        )

        with caplog.at_level(logging.WARNING):
            catalog._inject("companies", invalid_df)

        pd.testing.assert_frame_equal(catalog.load("companies"), invalid_df)
        assert "companies" in caplog.text

    def test_env_var_disables_validation(self, csv_path, invalid_df, monkeypatch):
        monkeypatch.setenv("KEDRO_DATASET_VALIDATION", "0")
        catalog = make_catalog(csv_path)

        catalog._inject("companies", invalid_df)  # must not raise

        pd.testing.assert_frame_equal(catalog.load("companies"), invalid_df)

    def test_failed_validation_keeps_previous_entry(self, csv_path, invalid_df):
        catalog = make_catalog(
            csv_path, validator={"class": f"{_MODULE}.CompaniesSchema", "on": ["save"]}
        )
        previous = catalog.get("companies")

        with pytest.raises(DataValidationError):
            catalog._inject("companies", invalid_df)

        assert catalog.get("companies") is previous
        assert catalog.validator_specs["companies"].on == ("save",)

    def test_raw_data_injected_while_disabled_is_validated_on_load(
        self, csv_path, invalid_df, monkeypatch
    ):
        catalog = make_catalog(
            csv_path, validator={"class": f"{_MODULE}.CompaniesSchema", "on": ["save"]}
        )
        monkeypatch.setenv("KEDRO_DATASET_VALIDATION", "0")
        catalog._inject("companies", invalid_df)  # must not raise

        monkeypatch.setenv("KEDRO_DATASET_VALIDATION", "1")
        with pytest.raises(DataValidationError):
            catalog.load("companies")

    def test_catch_all_pattern_lookup_has_no_side_effects(self, tmp_path, caplog):
        catalog = DataCatalog.from_config(
            {"{default}": {"type": "pickle.PickleDataset", "filepath": "{default}.pkl"}}
        )

        catalog._inject("some_input", [1])

        assert "override the default dataset creation" not in caplog.text
        assert catalog.load("some_input") == [1]

    @pytest.mark.parametrize("name", ["new_data", ""])
    def test_new_entry_has_no_validator(self, name):
        catalog = DataCatalog()

        catalog._inject(name, [-1])

        assert catalog.validator_specs == {}
        assert catalog.load(name) == [-1]
