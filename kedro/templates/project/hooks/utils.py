import re
import shutil
from pathlib import Path

import tomli_w

import tomllib

current_dir = Path.cwd()

# Requirements for linting tools
lint_pyproject_requirements = ["tool.ruff", "tool.ruff.format", "tool.ruff.lint"]  # For pyproject.toml

# Requirements and configurations for testing tools and coverage reporting
test_pyproject_requirements = [  # For pyproject.toml
    "tool.pytest.ini_options",
    "tool.coverage.report",
]

# Configuration key for documentation dependencies
docs_pyproject_requirements = ["project.optional-dependencies.docs"]  # For pyproject.toml
# Configuration key for linting and testing dependencies
dev_pyproject_requirements = [
    "dependency-groups.dev",
    "project.optional-dependencies.dev",
]  # Current templates and older starter refs

# Packages only needed by the example pipelines
example_pipeline_packages = ("seaborn", "scikit-learn")
# Requirements for example pipelines, in the `requirements.txt` that third-party starters may ship
example_pipeline_requirements = "seaborn~=0.12.1\nscikit-learn~=1.0\n"


# Helper Functions
def _remove_from_file(file_path: Path, content_to_remove: str) -> None:
    """Remove specified content from the file.

    Args:
        file_path (Path): The path of the file from which to remove content.
        content_to_remove (str): The content to be removed from the file.
    """
    with open(file_path) as file:
        lines = file.readlines()

    # Split the content to remove into lines and remove trailing whitespaces/newlines
    content_to_remove_lines = [line.strip() for line in content_to_remove.split("\n")]

    # Keep lines that are not in content_to_remove
    lines = [line for line in lines if line.strip() not in content_to_remove_lines]

    with open(file_path, "w") as file:
        file.writelines(lines)


def _remove_nested_section(data: dict, nested_key: str) -> None:
    """Remove a nested section from a dictionary representing a TOML file.

    Args:
        data (dict): The dictionary from which to remove the section.
        nested_key (str): The dotted path key representing the nested section to remove.
    """
    keys = nested_key.split(".")
    current_data = data
    # Look for Parent section
    for key in keys[:-1]:  # Iterate over all but last element
        if key in current_data:
            current_data = current_data[key]
        else:
            return  # Parent section not found, nothing to remove

    # Remove the nested section and any empty parent sections
    current_data.pop(keys[-1], None)  # Remove last element otherwise return None
    for key in reversed(keys[:-1]):
        parent_section = data
        for key_part in keys[: keys.index(key)]:
            parent_section = parent_section[key_part]
        if not current_data:  # If the section is empty, remove it
            parent_section.pop(key, None)
            current_data = parent_section
        else:
            break  # If the section is not empty, stop removing


def _remove_from_toml(file_path: Path, sections_to_remove: list) -> None:
    """Remove specified sections from a TOML file.

    Args:
        file_path (Path): The path to the TOML file.
        sections_to_remove (list): A list of section keys to remove from the TOML file.
    """
    # Load the TOML file
    with open(file_path, "rb") as file:
        data = tomllib.load(file)

    # Remove the specified sections
    for section in sections_to_remove:
        _remove_nested_section(data, section)

    with open(file_path, "wb") as file:
        tomli_w.dump(data, file)


def _migrate_dev_extra(file_path: Path) -> None:
    """Move the legacy ``dev`` extra into the ``dev`` dependency group.

    Older starters declare development tools in
    ``[project.optional-dependencies].dev``. This moves those requirements into
    ``[dependency-groups].dev``, keeping existing group entries first and skipping
    duplicates. The file is only rewritten when the legacy extra is present, which
    drops comments, as ``tomli_w`` does elsewhere in this file.

    Args:
        file_path (Path): The path to the ``pyproject.toml`` file.
    """
    with open(file_path, "rb") as file:
        data = tomllib.load(file)
    legacy = data.get("project", {}).get("optional-dependencies", {}).get("dev")
    if legacy is None:
        return

    _remove_nested_section(data, "project.optional-dependencies.dev")
    dev = data.setdefault("dependency-groups", {}).setdefault("dev", [])
    for requirement in legacy:
        if requirement not in dev:
            dev.append(requirement)
    with open(file_path, "wb") as file:
        tomli_w.dump(data, file)


def _remove_example_pipeline_dependencies(file_path: Path) -> None:
    """Remove the example pipeline dependencies from ``[project].dependencies``.

    Drops ``seaborn`` and ``scikit-learn`` and removes the extras from
    ``kedro-datasets``, keeping its version specifier.

    Args:
        file_path (Path): The path to the ``pyproject.toml`` file.
    """
    with open(file_path, "rb") as file:
        data = tomllib.load(file)
    dependencies = data.get("project", {}).get("dependencies")
    if dependencies is None:
        return

    kept = []
    for requirement in dependencies:
        name = re.split(r"[\s\[<>=~!;@(]", requirement.strip(), maxsplit=1)[0]
        normalised = re.sub(r"[-_.]+", "-", name).lower()
        if normalised in example_pipeline_packages:
            continue
        if normalised == "kedro-datasets":
            requirement = re.sub(r"\[[^\]]*\]", "", requirement)
        kept.append(requirement)
    data["project"]["dependencies"] = kept
    with open(file_path, "wb") as file:
        tomli_w.dump(data, file)


def _remove_dir(path: Path) -> None:
    """Remove a directory if it exists.

    Args:
        path (Path): The path of the directory to remove.
    """
    if path.exists():
        shutil.rmtree(str(path))


def _remove_file(path: Path) -> None:
    """Remove a file if it exists.

    Args:
        path (Path): The path of the file to remove.
    """
    if path.exists():
        path.unlink()


def _remove_pyspark_starter_files(python_package_name: str) -> None:
    """Clean up the unnecessary files in the starters template.

    Args:
        python_package_name (str): The name of the python package.
    """
    # Remove all .csv and .xlsx files from data/01_raw/
    raw_data_path = current_dir / "data/01_raw/"
    for file_path in raw_data_path.glob("*.*"):
        if file_path.suffix in [".csv", ".xlsx"]:
            file_path.unlink()

    # Empty the contents of conf/base/catalog.yml
    catalog_yml_path = current_dir / "conf/base/catalog.yml"
    if catalog_yml_path.exists():
        catalog_yml_path.write_text("")
    # Remove parameter files from conf/base
    conf_base_path = current_dir / "conf/base/"
    parameter_file_patterns = ["parameters_*.yml", "parameters/*.yml"]
    for pattern in parameter_file_patterns:
        for param_file in conf_base_path.glob(pattern):
            _remove_file(param_file)

    # Remove the pipelines subdirectories
    pipelines_to_remove = ["data_science", "data_processing", "reporting"]

    pipelines_path = current_dir / f"src/{python_package_name}/pipelines/"
    for pipeline_subdir in pipelines_to_remove:
        _remove_dir(pipelines_path / pipeline_subdir)

    # Remove all test files and subdirectories from tests/pipelines/
    test_pipeline_path = current_dir / "tests/pipelines/data_science/test_pipeline.py"
    _remove_file(test_pipeline_path)
    _remove_dir(current_dir / "tests/pipelines/data_science")


def _remove_extras_from_kedro_datasets(file_path: Path) -> None:
    """Remove all extras from kedro-datasets in the requirements file, while keeping the version.

    Args:
        file_path (Path): The path of the requirements file.
    """
    with open(file_path) as file:
        lines = file.readlines()

    for i, line in enumerate(lines):
        if "kedro-datasets[" in line:
            # Split the line at '[', and keep the part before it
            package = line.split("[", 1)[0]
            # Extract version
            version = line.split("]")[-1]
            lines[i] = package + version

    with open(file_path, "w") as file:
        file.writelines(lines)


def setup_template_tools(
    selected_tools_list: str,
    requirements_file_path: Path,
    pyproject_file_path: Path,
    python_package_name: str,
    example_pipeline: str,
) -> None:
    """Set up the templates according to the choice of tools.

    Args:
        selected_tools_list (str): A string contains the selected tools.
        requirements_file_path (Path): The path of a `requirements.txt` that a third-party
            starter may ship. Only edited if it exists.
        pyproject_file_path (Path): The path of the `pyproject.toml` in the template
        python_package_name (str): The name of the python package.
        example_pipeline (str): 'True' if example pipeline was selected
    """

    _migrate_dev_extra(pyproject_file_path)

    if "Linting" not in selected_tools_list and "Testing" not in selected_tools_list:
        _remove_from_toml(pyproject_file_path, dev_pyproject_requirements)

    if "Linting" not in selected_tools_list:
        _remove_from_toml(pyproject_file_path, lint_pyproject_requirements)

    if "Testing" not in selected_tools_list:
        _remove_from_toml(pyproject_file_path, test_pyproject_requirements)
        _remove_dir(current_dir / "tests")

    if "Logging" not in selected_tools_list:
        _remove_file(current_dir / "conf/logging.yml")

    if "Documentation" not in selected_tools_list:
        _remove_from_toml(pyproject_file_path, docs_pyproject_requirements)
        _remove_dir(current_dir / "docs")

    if "Data Structure" not in selected_tools_list and example_pipeline != "True":
        _remove_dir(current_dir / "data")

    if "PySpark" in selected_tools_list and example_pipeline != "True":
        _remove_pyspark_starter_files(python_package_name)
        _remove_example_pipeline_dependencies(pyproject_file_path)
        # Third-party starters may still ship a requirements.txt; the project template does not
        if requirements_file_path.exists():
            # Remove requirements used by example pipelines
            _remove_from_file(requirements_file_path, example_pipeline_requirements)
            _remove_extras_from_kedro_datasets(requirements_file_path)
