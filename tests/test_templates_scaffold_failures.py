"""A scaffolding step that fails names its cause and leaves the rest of the project in place (gh-595).

Every failure here is real: a directory, file or permission sits where a
scaffolding step needs to write, and DuckDB or the filesystem refuses.
"""

from __future__ import annotations

import os
from pathlib import Path

import duckdb
import pytest
import yaml

from tycoon.cli import app
from tycoon.scaffolding.templates import scaffold_from_template

# Wizard answers: dlt ingestion, local DuckDB, new inline dbt project, new Rill project.
BLANK_WIZARD_ANSWERS = "1\n1\n1\n1\n"


def _init(cli_runner, project: Path, monkeypatch, *args: str, answers: str | None = None) -> str:
    """Run `tycoon init --no-venv` in ``project`` and return its output with whitespace collapsed."""
    monkeypatch.chdir(project)
    result = cli_runner.invoke(app, ["init", "--no-venv", *args], input=answers)
    assert result.exit_code == 0, result.output
    return " ".join(result.output.split())


def _init_blank(cli_runner, project: Path, monkeypatch) -> str:
    return _init(cli_runner, project, monkeypatch, "--name", "proj", answers=BLANK_WIZARD_ANSWERS)


class TestSuccessfulScaffoldsStayQuiet:
    def test_blank_project(self, cli_runner, tmp_path, monkeypatch):
        assert "WARN" not in _init_blank(cli_runner, tmp_path, monkeypatch)

    @pytest.mark.parametrize("template", ["csv-import", "nyc-transit"])
    def test_template_project(self, cli_runner, tmp_path, monkeypatch, template):
        assert "WARN" not in _init(cli_runner, tmp_path, monkeypatch, "--template", template)


class TestBlankProjectFailures:
    def test_metadata_db_path_taken_by_a_directory(self, cli_runner, tmp_path, monkeypatch):
        (tmp_path / ".tycoon" / "metadata.duckdb").mkdir(parents=True)

        output = _init_blank(cli_runner, tmp_path, monkeypatch)

        assert "Could not create or open the metadata database" in output
        assert "Is a directory" in output
        assert "tycoon data observability scaffold" in output
        assert (tmp_path / "dbt_project" / "profiles.yml").exists()
        assert (tmp_path / "dbt_project" / "models" / "_tycoon" / "dim_runs.sql").exists()

    @pytest.mark.skipif(os.name != "posix" or os.geteuid() == 0, reason="needs a non-root POSIX user")
    def test_raw_db_directory_not_writable(self, cli_runner, tmp_path, monkeypatch):
        data_dir = tmp_path / "data"
        data_dir.mkdir()
        data_dir.chmod(0o555)
        try:
            output = _init_blank(cli_runner, tmp_path, monkeypatch)
        finally:
            data_dir.chmod(0o755)

        assert "Could not create the raw database" in output
        assert "Permission denied" in output
        assert not (data_dir / "raw.duckdb").exists()
        assert (tmp_path / "dbt_project" / "profiles.yml").exists()

    def test_tycoon_models_dir_taken_by_a_file(self, cli_runner, tmp_path, monkeypatch):
        models = tmp_path / "dbt_project" / "models"
        models.mkdir(parents=True)
        (models / "_tycoon").write_text("not a directory\n")

        output = _init_blank(cli_runner, tmp_path, monkeypatch)

        assert "Could not write the _tycoon staging models" in output
        assert "tycoon data observability scaffold" in output
        assert (tmp_path / "dbt_project" / "dbt_project.yml").exists()
        assert (tmp_path / "dbt_project" / "profiles.yml").exists()


class TestTemplateFailures:
    def test_metadata_db_path_taken_by_a_directory(self, cli_runner, tmp_path, monkeypatch):
        (tmp_path / ".tycoon" / "metadata.duckdb").mkdir(parents=True)

        output = _init(cli_runner, tmp_path, monkeypatch, "--template", "csv-import")

        assert output.count("Could not create or open the metadata database") == 1
        assert "Is a directory" in output
        assert (tmp_path / "dbt_project" / "dbt_project.yml").exists()

    def test_metadata_db_warning_prints_once_when_the_template_ships_no_dbt_project(
        self, cli_runner, tmp_path, monkeypatch
    ):
        (tmp_path / ".tycoon" / "metadata.duckdb").mkdir(parents=True)

        output = _init(cli_runner, tmp_path, monkeypatch, "--template", "nyc-transit")

        assert output.count("Could not create or open the metadata database") == 1
        assert (tmp_path / "dbt_project" / "dbt_project.yml").exists()

    def test_dbt_project_path_taken_by_a_file(self, cli_runner, tmp_path, monkeypatch):
        (tmp_path / "dbt_project").write_text("not a directory\n")

        output = _init(cli_runner, tmp_path, monkeypatch, "--template", "nyc-transit")

        assert "Could not scaffold the dbt project" in output
        assert "File exists" in output
        assert "tycoon register dbt --create" in output
        assert (tmp_path / "tycoon.yml").exists()
        assert (tmp_path / "rill" / "rill.yaml").exists()

    def test_partial_dbt_project_hint_names_the_file_to_remove(self, cli_runner, tmp_path, monkeypatch):
        (tmp_path / "dbt_project" / "profiles.yml").mkdir(parents=True)

        output = _init(cli_runner, tmp_path, monkeypatch, "--template", "nyc-transit")

        assert (tmp_path / "dbt_project" / "dbt_project.yml").exists()
        assert "Could not scaffold the dbt project" in output
        assert "then run `tycoon register dbt --create" in output
        # Rich folds the long tmp path at an arbitrary character, so match it with all whitespace removed.
        assert "/dbt_project/dbt_project.yml,thenrun" in "".join(output.split())

    def test_tycoon_models_dir_taken_by_a_file(self, cli_runner, tmp_path, monkeypatch):
        dbt_dir = tmp_path / "dbt_project"
        (dbt_dir / "models").mkdir(parents=True)
        (dbt_dir / "dbt_project.yml").write_text("name: mine\nprofile: mine\n")
        (dbt_dir / "models" / "_tycoon").write_text("not a directory\n")

        output = _init(cli_runner, tmp_path, monkeypatch, "--template", "csv-import")

        assert "Could not write the _tycoon staging models" in output
        assert (tmp_path / "tycoon.yml").exists()
        assert (dbt_dir / "dbt_project.yml").read_text() == "name: mine\nprofile: mine\n"

    def test_unreadable_tycoon_yml_skips_the_dbt_project(self, tmp_path, capsys):
        (tmp_path / "tycoon.yml").write_text("name: [unclosed\n")

        scaffold_from_template(tmp_path, "nyc-transit")

        output = " ".join(capsys.readouterr().out.split())
        assert "Could not read" in output
        assert "while parsing a flow sequence" in output
        assert "no dbt project was scaffolded" in output
        assert not (tmp_path / "dbt_project").exists()
        assert (tmp_path / "rill" / "rill.yaml").exists()

    @pytest.mark.parametrize(
        ("tycoon_yml", "bracketed_cause"),
        [
            pytest.param("x: [/data/raw] y\n", "x: [/data/raw] y", id="yaml-line-with-brackets"),
            pytest.param("name: 123\n", "[type=string_type", id="pydantic-type-detail"),
        ],
    )
    def test_bracketed_cause_is_printed_verbatim(self, tmp_path, capsys, tycoon_yml, bracketed_cause):
        (tmp_path / "tycoon.yml").write_text(tycoon_yml)

        scaffold_from_template(tmp_path, "nyc-transit")

        output = " ".join(capsys.readouterr().out.split())
        assert "Could not read" in output
        assert bracketed_cause in output


def test_register_dbt_create_in_an_older_project_keeps_its_metadata(cli_runner, tmp_path, monkeypatch):
    """A project from tycoon 0.1.x: no schema_version or stack block, and run history already recorded."""
    project = tmp_path / "proj"
    (project / "data").mkdir(parents=True)
    (project / "tycoon.yml").write_text(
        yaml.dump(
            {
                "name": "proj",
                "version": "0.1.0",
                "database": {"raw": "data/raw.duckdb", "warehouse": "data/warehouse.duckdb"},
                "sources": {},
            },
            sort_keys=False,
        )
    )
    metadata_db = project / ".tycoon" / "metadata.duckdb"
    metadata_db.parent.mkdir()
    with duckdb.connect(str(metadata_db)) as con:
        con.execute("CREATE TABLE earlier_runs AS SELECT 'run-1' AS run_id")

    monkeypatch.chdir(project)
    result = cli_runner.invoke(app, ["register", "dbt", "--create", str(project / "dbt_project")])

    assert result.exit_code == 0, result.output
    assert "WARN" not in result.output
    assert (project / "dbt_project" / "profiles.yml").exists()
    with duckdb.connect(str(metadata_db), read_only=True) as con:
        assert con.execute("SELECT run_id FROM earlier_runs").fetchall() == [("run-1",)]


@pytest.mark.skipif(os.name != "posix" or os.geteuid() == 0, reason="needs a non-root POSIX user")
def test_register_dbt_create_with_an_unwritable_raw_parent_warns(cli_runner, tmp_path, monkeypatch):
    project = tmp_path / "proj"
    locked = project / "locked"
    locked.mkdir(parents=True)
    (project / "tycoon.yml").write_text(
        yaml.dump(
            {
                "name": "proj",
                "database": {"raw": "locked/sub/raw.duckdb", "warehouse": "data/warehouse.duckdb"},
                "sources": {},
            },
            sort_keys=False,
        )
    )
    locked.chmod(0o555)
    try:
        monkeypatch.chdir(project)
        result = cli_runner.invoke(app, ["register", "dbt", "--create", str(project / "dbt_project")])
    finally:
        locked.chmod(0o755)

    output = " ".join(result.output.split())
    assert result.exit_code == 0, result.output
    assert "Could not create the raw database" in output
    assert "Permission denied" in output
    assert (project / "dbt_project" / "profiles.yml").exists()


def test_recovery_hint_quotes_a_path_with_a_space(cli_runner, tmp_path, monkeypatch):
    project = tmp_path / "My Projects"
    project.mkdir()
    (project / "dbt_project").write_text("not a directory\n")

    output = _init(cli_runner, project, monkeypatch, "--template", "nyc-transit")

    assert "tycoon register dbt --create '" in output
    assert "My Projects/dbt_project'" in output
