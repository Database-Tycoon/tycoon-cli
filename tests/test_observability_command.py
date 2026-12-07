"""`tycoon data observability scaffold` reads its project from the CLI context (gh-589)."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from tycoon.cli import app

_PROFILES = {
    "demo": {
        "target": "dev",
        "outputs": {"dev": {"type": "duckdb", "path": "../data/warehouse.duckdb"}},
    }
}


def _project(root: Path, *, schema_version: int | None = 2, with_dbt: bool = True) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    lines = [f"name: {root.name}"]
    if schema_version is not None:
        lines.append(f"schema_version: {schema_version}")
    lines.append("sources: {}")
    (root / "tycoon.yml").write_text("\n".join(lines) + "\n")
    if with_dbt:
        dbt = root / "dbt_project"
        dbt.mkdir()
        (dbt / "dbt_project.yml").write_text(yaml.dump({"name": "demo", "profile": "demo", "config-version": 2}))
        (dbt / "profiles.yml").write_text(yaml.dump(_PROFILES))
    return root


def _scaffold(cli_runner, *flags: str):
    return cli_runner.invoke(app, ["data", "observability", "scaffold", *flags])


class TestObservabilityScaffold:
    def test_scaffolds_models_and_attaches_metadata(self, cli_runner, tmp_path, monkeypatch):
        root = _project(tmp_path / "proj")
        monkeypatch.chdir(root)

        result = _scaffold(cli_runner)

        assert result.exit_code == 0, result.output
        assert (root / "dbt_project" / "models" / "_tycoon" / "dim_runs.sql").exists()
        profiles = yaml.safe_load((root / "dbt_project" / "profiles.yml").read_text())
        assert "tycoon_meta" in yaml.dump(profiles["demo"]["outputs"]["dev"])
        assert (root / ".tycoon" / "metadata.duckdb").exists()

    def test_works_from_a_subdirectory(self, cli_runner, tmp_path, monkeypatch):
        root = _project(tmp_path / "proj")
        sub = root / "dbt_project" / "models"
        sub.mkdir()
        monkeypatch.chdir(sub)

        result = _scaffold(cli_runner, "--no-attach")

        assert result.exit_code == 0, result.output
        assert (root / "dbt_project" / "models" / "_tycoon" / "dim_runs.sql").exists()

    def test_each_invocation_reads_the_project_it_runs_in(self, cli_runner, tmp_path, monkeypatch):
        first = _project(tmp_path / "first")
        second = _project(tmp_path / "second")

        monkeypatch.chdir(first)
        assert _scaffold(cli_runner, "--no-attach").exit_code == 0
        monkeypatch.chdir(second)
        assert _scaffold(cli_runner, "--no-models").exit_code == 0

        assert (first / "dbt_project" / "models" / "_tycoon").exists()
        assert not (second / "dbt_project" / "models" / "_tycoon").exists()
        assert (second / ".tycoon" / "metadata.duckdb").exists()
        assert not (first / ".tycoon" / "metadata.duckdb").exists()

    def test_rerun_leaves_the_attach_alone(self, cli_runner, tmp_path, monkeypatch):
        root = _project(tmp_path / "proj")
        monkeypatch.chdir(root)
        _scaffold(cli_runner)
        before = (root / "dbt_project" / "profiles.yml").read_text()

        result = _scaffold(cli_runner)

        assert result.exit_code == 0, result.output
        assert "nothing to do" in result.output
        assert (root / "dbt_project" / "profiles.yml").read_text() == before

    def test_both_skip_flags_do_nothing(self, cli_runner, tmp_path, monkeypatch):
        root = _project(tmp_path / "proj")
        monkeypatch.chdir(root)

        result = _scaffold(cli_runner, "--no-models", "--no-attach")

        assert result.exit_code == 0, result.output
        assert "nothing to do" in result.output
        assert not (root / "dbt_project" / "models").exists()

    def test_missing_dbt_project_is_an_error(self, cli_runner, tmp_path, monkeypatch):
        root = _project(tmp_path / "proj", with_dbt=False)
        monkeypatch.chdir(root)

        result = _scaffold(cli_runner)

        assert result.exit_code == 1
        assert "No dbt project" in result.output

    def test_no_tycoon_yml_is_an_error(self, cli_runner, tmp_path, monkeypatch):
        (tmp_path / "pyproject.toml").write_text('[project]\nname = "x"\n')
        monkeypatch.chdir(tmp_path)

        result = _scaffold(cli_runner)

        assert result.exit_code == 1
        assert "No tycoon.yml found" in result.output

    @pytest.mark.parametrize("schema_version", [None, 1])
    def test_older_shape_tycoon_yml_still_scaffolds(self, cli_runner, tmp_path, monkeypatch, schema_version):
        """A project created before `schema_version` existed keeps working."""
        root = _project(tmp_path / "old", schema_version=schema_version)
        monkeypatch.chdir(root)

        result = _scaffold(cli_runner)

        assert result.exit_code == 0, result.output
        assert (root / "dbt_project" / "models" / "_tycoon" / "dim_runs.sql").exists()
