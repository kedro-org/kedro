"""Development dependency groups for current and older starter layouts."""

import tomllib

import pytest
import tomli_w

from kedro.templates.project.hooks import utils


@pytest.mark.parametrize("layout", ["legacy", "groups", "both"])
@pytest.mark.parametrize(
    "tools",
    [
        [],
        ["Linting"],
        ["Testing"],
        ["Documentation"],
        ["Logging"],
        ["Linting", "Testing"],
        ["PySpark"],
        ["Linting", "Testing", "Documentation"],
    ],
)
@pytest.mark.parametrize("example_pipeline", ["True", "False"])
def test_dev_dependencies_are_never_published_as_extras(
    tmp_path, monkeypatch, layout, tools, example_pipeline
):
    monkeypatch.setattr(utils, "current_dir", tmp_path)
    data = {
        "project": {"name": "demo", "optional-dependencies": {"other": ["requests"]}}
    }
    if layout in {"legacy", "both"}:
        data["project"]["optional-dependencies"]["dev"] = ["pytest", "ruff"]
    if layout in {"groups", "both"}:
        data["dependency-groups"] = {"dev": ["ruff"]}
    project = tmp_path / "pyproject.toml"
    project.write_text(tomli_w.dumps(data))
    requirements = tmp_path / "requirements.txt"
    requirements.write_text("")

    utils.setup_template_tools(
        str(tools), requirements, project, "demo", example_pipeline
    )

    result = tomllib.loads(project.read_text())
    extras = result["project"]["optional-dependencies"]
    assert extras == {"other": ["requests"]}
    if "Linting" in tools or "Testing" in tools:
        expected = {
            "legacy": ["pytest", "ruff"],
            "groups": ["ruff"],
            "both": ["ruff", "pytest"],  # existing group entries first, then old extra
        }[layout]
        assert result["dependency-groups"]["dev"] == expected
    else:
        assert "dependency-groups" not in result


def test_migration_removes_an_empty_extra_table_and_preserves_other_groups(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(utils, "current_dir", tmp_path)
    project = tmp_path / "pyproject.toml"
    project.write_text(
        '[project]\nname="demo"\n[project.optional-dependencies]\ndev=["pytest"]\n'
        '[dependency-groups]\ndev=["pytest"]\nbenchmark=["pytest-benchmark"]\n'
    )
    requirements = tmp_path / "requirements.txt"
    requirements.write_text("")
    utils.setup_template_tools("['Testing']", requirements, project, "demo", "True")
    result = tomllib.loads(project.read_text())
    assert "optional-dependencies" not in result["project"]
    assert result["dependency-groups"] == {
        "dev": ["pytest"],
        "benchmark": ["pytest-benchmark"],
    }


def test_pyproject_is_untouched_without_a_legacy_dev_extra(tmp_path, monkeypatch):
    monkeypatch.setattr(utils, "current_dir", tmp_path)
    project = tmp_path / "pyproject.toml"
    original = (
        "# keep this comment\n"
        '[project]\nname = "demo"\n\n'
        '[dependency-groups]\ndev = ["pytest"]\n'
    )
    project.write_text(original)

    utils._migrate_dev_extra(project)

    assert project.read_text() == original


def test_pyspark_selection_works_without_requirements_txt(tmp_path, monkeypatch):
    monkeypatch.setattr(utils, "current_dir", tmp_path)
    project = tmp_path / "pyproject.toml"
    project.write_text('[project]\nname = "demo"\n')
    missing_requirements = tmp_path / "requirements.txt"

    utils.setup_template_tools(
        "['PySpark']", missing_requirements, project, "demo", "False"
    )

    assert not missing_requirements.exists()


def test_pyspark_without_example_pipeline_prunes_pyproject_dependencies(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(utils, "current_dir", tmp_path)
    project = tmp_path / "pyproject.toml"
    project.write_text(
        tomli_w.dumps(
            {
                "project": {
                    "name": "demo",
                    "dependencies": [
                        "kedro~=1.0",
                        "kedro-datasets[pandas-csvdataset, spark-sparkdataset]>=9.1",
                        "scikit-learn~=1.9.1",
                        "seaborn~=0.12.1",
                        "kedro-viz>=6.7.0",
                    ],
                }
            }
        )
    )

    utils.setup_template_tools(
        "PySpark", tmp_path / "requirements.txt", project, "demo", "False"
    )

    assert tomllib.loads(project.read_text())["project"]["dependencies"] == [
        "kedro~=1.0",
        "kedro-datasets>=9.1",
        "kedro-viz>=6.7.0",
    ]
