"""`tycoon profiles list|show|doctor` read their project from the CLI context (gh-589)."""

from __future__ import annotations

from pathlib import Path

import yaml

from tycoon.cli import app


def _profiles(name: str = "demo", adapter: str = "duckdb", attach: list | None = None) -> dict:
    dev = {"type": adapter, "path": "../data/warehouse.duckdb", "password": "hunter2"}
    if attach is not None:
        dev["attach"] = attach
    return {name: {"target": "dev", "outputs": {"dev": dev}}}


def _project(
    root: Path,
    *,
    extra: str = "",
    schema_version: int | None = 2,
    adapter: str = "duckdb",
    profile: str = "demo",
    attach: list | None = None,
) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    head = f"name: {root.name}\n"
    if schema_version is not None:
        head += f"schema_version: {schema_version}\n"
    (root / "tycoon.yml").write_text(head + extra + "sources: {}\n")
    dbt = root / "dbt_project"
    dbt.mkdir()
    (dbt / "dbt_project.yml").write_text(yaml.dump({"name": profile, "profile": profile, "config-version": 2}))
    (dbt / "profiles.yml").write_text(yaml.dump(_profiles(profile, adapter, attach)))
    return root


def _flat(output: str) -> str:
    return " ".join(output.split())


class TestProfilesList:
    def test_lists_the_active_profile(self, cli_runner, tmp_path, monkeypatch):
        monkeypatch.chdir(_project(tmp_path / "proj"))

        result = cli_runner.invoke(app, ["profiles", "list"])

        assert result.exit_code == 0, result.output
        assert "demo" in result.output
        assert "duckdb" in result.output
        assert "Tycoon will use" in result.output

    def test_each_invocation_reads_the_project_it_runs_in(self, cli_runner, tmp_path, monkeypatch):
        a = _project(tmp_path / "a", profile="alpha")
        b = _project(tmp_path / "b", profile="beta")

        monkeypatch.chdir(a)
        first = cli_runner.invoke(app, ["profiles", "list"])
        monkeypatch.chdir(b)
        second = cli_runner.invoke(app, ["profiles", "list"])

        assert "Tycoon will use: alpha" in _flat(first.output)
        assert "Tycoon will use: beta" in _flat(second.output)

    def test_no_tycoon_yml_is_an_error(self, cli_runner, tmp_path, monkeypatch):
        (tmp_path / "pyproject.toml").write_text('[project]\nname = "x"\n')
        monkeypatch.chdir(tmp_path)

        result = cli_runner.invoke(app, ["profiles", "list"])

        assert result.exit_code == 1
        assert "No tycoon.yml found" in result.output


class TestProfilesShow:
    def test_redacts_secrets(self, cli_runner, tmp_path, monkeypatch):
        monkeypatch.chdir(_project(tmp_path / "proj"))

        result = cli_runner.invoke(app, ["profiles", "show"])

        assert result.exit_code == 0, result.output
        assert "Profile: demo" in result.output
        assert "hunter2" not in result.output

    def test_unknown_profile_is_an_error(self, cli_runner, tmp_path, monkeypatch):
        monkeypatch.chdir(_project(tmp_path / "proj"))

        result = cli_runner.invoke(app, ["profiles", "show", "nope"])

        assert result.exit_code == 1
        assert isinstance(result.exception, SystemExit)
        assert "doesn't exist" in _flat(result.output)


class TestProfilesDoctor:
    def test_passes_when_adapter_matches(self, cli_runner, tmp_path, monkeypatch):
        monkeypatch.chdir(_project(tmp_path / "proj"))

        result = cli_runner.invoke(app, ["profiles", "doctor"])

        assert result.exit_code == 0, result.output
        assert "Adapter matches stack.warehouse" in result.output

    def test_fails_on_adapter_mismatch(self, cli_runner, tmp_path, monkeypatch):
        monkeypatch.chdir(_project(tmp_path / "proj", adapter="snowflake"))

        result = cli_runner.invoke(app, ["profiles", "doctor"])

        assert result.exit_code == 1
        assert "Adapter mismatch" in result.output

    def test_local_target_reading_motherduck_matches_motherduck_stack(self, cli_runner, tmp_path, monkeypatch):
        """A dev target that writes a local file and attaches MotherDuck fits stack.warehouse: motherduck (#514)."""
        attach = [
            {"path": "md:marketing_dlt_prod", "alias": "dlt_source"},
            {"path": "md:_share/raw_estuary/abc", "alias": "raw_estuary"},
        ]
        extra = "stack:\n  warehouse: motherduck\n"
        monkeypatch.chdir(_project(tmp_path / "proj", extra=extra, attach=attach))

        result = cli_runner.invoke(app, ["profiles", "doctor"])

        assert result.exit_code == 0, result.output
        assert "Adapter mismatch" not in result.output
        assert "reads MotherDuck (2 attachments)" in _flat(result.output)

    def test_local_target_without_motherduck_fails_motherduck_stack(self, cli_runner, tmp_path, monkeypatch):
        attach = [{"path": "raw.duckdb", "alias": "raw"}]
        extra = "stack:\n  warehouse: motherduck\n"
        monkeypatch.chdir(_project(tmp_path / "proj", extra=extra, attach=attach))

        result = cli_runner.invoke(app, ["profiles", "doctor"])

        assert result.exit_code == 1
        assert "Adapter mismatch" in result.output

    def test_profile_flag_that_does_not_exist_fails(self, cli_runner, tmp_path, monkeypatch):
        monkeypatch.chdir(_project(tmp_path / "proj"))

        result = cli_runner.invoke(app, ["profiles", "doctor", "--profile", "ghost"])

        assert result.exit_code == 1
        assert isinstance(result.exception, SystemExit)
        assert "No profiles.yml resolved" in _flat(result.output)

    def test_older_shape_tycoon_yml_without_schema_version(self, cli_runner, tmp_path, monkeypatch):
        """A project created before `schema_version` existed still validates and resolves."""
        monkeypatch.chdir(_project(tmp_path / "old", schema_version=None))

        result = cli_runner.invoke(app, ["profiles", "doctor"])

        assert result.exit_code == 0, result.output
        assert "Active profile: demo" in result.output

    def test_top_level_doctor_still_runs_profile_checks(self, cli_runner, tmp_path, monkeypatch):
        """`tycoon doctor` calls run_profile_checks() with no config and relies on the fallback."""
        monkeypatch.chdir(_project(tmp_path / "proj"))

        result = cli_runner.invoke(app, ["doctor"])

        assert result.exit_code == 0, result.output
        assert "Active profile: demo" in result.output
