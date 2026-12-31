"""Tests for `tycoon init` command and template scaffolding."""

from __future__ import annotations

from pathlib import Path
import re

import pytest
import yaml
from dbt.contracts.project import BANNED_PROJECT_NAMES, Project as DbtProject

from tycoon.cli import app
from tycoon.project import SCHEMA_VERSION, load_project
from tycoon.scaffolding.templates import _sanitize_dbt_name, list_templates, scaffold_blank_project

# `init` builds the project's own .venv as part of scaffolding (gh-262);
# fake that out here so these tests don't shell out to real uv.
pytestmark = pytest.mark.usefixtures("fake_venv")


class TestInitHelp:
    """Verify the init command is registered and has help text."""

    def test_init_help_exits_zero(self, cli_runner):
        result = cli_runner.invoke(app, ["init", "--help"])
        assert result.exit_code == 0
        assert "--template" in result.stdout
        assert "--name" in result.stdout
        assert "--list-templates" in result.stdout
        assert "--upgrade" in result.stdout

    def test_init_appears_in_top_level_help(self, cli_runner):
        result = cli_runner.invoke(app, ["--help"])
        assert "init" in result.stdout


class TestListTemplates:
    """Verify template listing works."""

    def test_list_templates_includes_nyc_transit(self):
        templates = list_templates()
        assert "nyc-transit" in templates

    def test_list_templates_via_cli(self, cli_runner):
        result = cli_runner.invoke(app, ["init", "--list-templates"])
        assert result.exit_code == 0
        assert "nyc-transit" in result.stdout


class TestSanitizeDbtName:
    @pytest.mark.parametrize(
        ("name", "expected"),
        [
            ("analytics", "analytics"),
            ("NYC Demo", "NYC_Demo"),
            ("rc-demo", "rc_demo"),
            ("rc.demo", "rc_demo"),
            ("123", "_123"),
            ("", "_"),
            ("!!!", "___"),
            ("{{ owner }}", "___owner___"),
            ("café", "café"),
            ("１２３demo", "_１２３demo"),
        ],
    )
    def test_identifier_normalization(self, name: str, expected: str) -> None:
        assert _sanitize_dbt_name(name) == expected

    @pytest.mark.parametrize("name", sorted(BANNED_PROJECT_NAMES | {"dbt", "dbt_duckdb"}))
    def test_reserved_names(self, name: str) -> None:
        sanitized = _sanitize_dbt_name(name)
        assert sanitized == f"_{name}"
        DbtProject.validate({"name": sanitized, "version": "1.0.0", "config-version": 2})


class TestBlankScaffold:
    """Verify blank project scaffolding."""

    def test_creates_tycoon_yml(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        scaffold_blank_project(tmp_path, "test-project")

        yml_path = tmp_path / "tycoon.yml"
        assert yml_path.exists()

        data = yaml.safe_load(yml_path.read_text())
        assert data["name"] == "test-project"
        assert "database" in data
        assert data["database"]["raw"] == "data/raw.duckdb"
        assert data["database"]["warehouse"] == "data/warehouse.duckdb"
        assert data["sources"] == {}

    def test_creates_data_directory(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        scaffold_blank_project(tmp_path, "test-project")
        assert (tmp_path / "data").is_dir()

    def test_creates_dbt_project(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        scaffold_blank_project(tmp_path, "test-project")

        dbt_dir = tmp_path / "dbt_project"
        assert dbt_dir.is_dir()
        assert (dbt_dir / "dbt_project.yml").exists()
        assert (dbt_dir / "profiles.yml").exists()

    @pytest.mark.parametrize(
        ("name", "dbt_name"),
        [("NYC Demo", "NYC_Demo"), ("123", "_123"), ("rc.demo", "rc_demo")],
    )
    def test_dbt_name_is_valid_without_renaming_tycoon_project(self, tmp_path, monkeypatch, name, dbt_name):
        monkeypatch.chdir(tmp_path)
        scaffold_blank_project(tmp_path, name)

        project = load_project(tmp_path)
        assert project is not None
        assert project.name == name
        dbt_dir = tmp_path / project.dbt_project_dir
        dbt_project = yaml.safe_load((dbt_dir / "dbt_project.yml").read_text())
        DbtProject.validate(dbt_project)
        assert dbt_project["name"] == dbt_name
        assert re.fullmatch(r"[^\d\W]\w*", dbt_project["name"])
        assert dbt_project["profile"] == dbt_name
        profiles = yaml.safe_load((dbt_dir / "profiles.yml").read_text())
        assert dbt_name in profiles

    def test_creates_gitignore(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        scaffold_blank_project(tmp_path, "test-project")
        assert (tmp_path / ".gitignore").exists()

    def test_gitignore_excludes_metadata_duckdb(self, tmp_path, monkeypatch):
        """Regression: observability metadata DB must not get committed."""
        monkeypatch.chdir(tmp_path)
        scaffold_blank_project(tmp_path, "test-project")
        content = (tmp_path / ".gitignore").read_text()
        assert ".tycoon/metadata.duckdb" in content

    def test_gitignore_does_not_exclude_managed_dbt_profile(self, tmp_path, monkeypatch):
        """gh-259 review must-fix: `**/profiles.yml` (any dbt profile could
        hold real credentials) used to also exclude the one profiles.yml
        tycoon itself writes for the managed inline dbt project, which holds
        relative DuckDB paths only, no secrets. Before gh-259 moved dbt
        inline, that project lived outside the tycoon repo so the rule never
        touched it; after, a fresh clone's `tycoon data transform run` fails
        with dbt's "Could not find profile" since the file tycoon.yml's
        story promises ("one clone, one git init, ready to go") was never
        actually committed. Verified against real git, not just the
        .gitignore text, since gitignore negation ordering is easy to get
        subtly wrong."""
        import subprocess

        monkeypatch.chdir(tmp_path)
        scaffold_blank_project(tmp_path, "test-project")
        subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)

        # Exit 1 means "not ignored" (trackable); exit 0 means "ignored".
        result = subprocess.run(
            ["git", "check-ignore", "dbt_project/profiles.yml"],
            cwd=tmp_path,
            capture_output=True,
            text=True,
        )
        assert result.returncode == 1, (
            f"dbt_project/profiles.yml is gitignored (stdout: {result.stdout!r}), "
            "so a fresh clone can't run `tycoon data transform`"
        )

        # A profiles.yml anywhere else (a registered, non-inline dbt
        # project) must still be protected by the blanket rule.
        other = tmp_path / "some_other_dbt_project"
        other.mkdir()
        (other / "profiles.yml").write_text("secret: stuff\n")
        result = subprocess.run(
            ["git", "check-ignore", "some_other_dbt_project/profiles.yml"],
            cwd=tmp_path,
            capture_output=True,
            text=True,
        )
        assert result.returncode == 0

    def _init_with_detected_inline_dbt(self, cli_runner, tmp_path, monkeypatch) -> Path:
        """Run the real wizard in a repo that already has an inline dbt project
        whose profiles.yml holds a password, and choose "Use detected project".

        The project sits in its own subdirectory of `tmp_path`: the wizard also
        scans siblings of the project root for dbt projects, and `tmp_path` is
        shared with other tests.
        """
        import subprocess

        proj = tmp_path / "proj"
        dbt = proj / "dbt_project"
        dbt.mkdir(parents=True)
        (dbt / "dbt_project.yml").write_text("name: sn\nprofile: sn\nconfig-version: 2\n")
        (dbt / "profiles.yml").write_text(
            "sn:\n  target: dev\n  outputs:\n    dev:\n      type: snowflake\n"
            "      account: acme\n      user: me\n      password: hunter2-real\n"
        )
        subprocess.run(["git", "init", "-q"], cwd=proj, check=True)
        monkeypatch.chdir(proj)

        # ingestion=skip, warehouse=local DuckDB, dbt=detected project, rill=skip
        result = cli_runner.invoke(app, ["init", "--name", "sn"], input="3\n1\n1\n3\n")
        assert result.exit_code == 0, f"init failed: {result.stdout}"
        return proj

    def test_gitignore_keeps_ignoring_a_detected_unmanaged_dbt_profile(self, cli_runner, tmp_path, monkeypatch):
        """gh-259 review, blocking: the `!dbt_project/profiles.yml` negation
        was written into every .gitignore, so a detected inline dbt project
        that tycoon did not create, with real credentials in its
        profiles.yml, would be committed by `git add -A`. The negation is
        only safe for the profile tycoon itself wrote. Verified against real
        git: `git add -A` must not stage the file."""
        import subprocess

        proj = self._init_with_detected_inline_dbt(cli_runner, tmp_path, monkeypatch)

        stack = yaml.safe_load((proj / "tycoon.yml").read_text())["stack"]
        assert stack["transformation_managed"] is False
        assert "!dbt_project/profiles.yml" not in (proj / ".gitignore").read_text()

        # Exit 0 means "ignored"; with -q a negated match would exit 1.
        ignored = subprocess.run(["git", "check-ignore", "-q", "dbt_project/profiles.yml"], cwd=proj)
        assert ignored.returncode == 0, "the detected profiles.yml is not ignored"

        subprocess.run(["git", "add", "-A"], cwd=proj, check=True)
        staged = subprocess.run(
            ["git", "diff", "--cached", "--name-only"], cwd=proj, capture_output=True, text=True, check=True
        ).stdout.split()
        assert "dbt_project/profiles.yml" not in staged
        assert "tycoon.yml" in staged  # the add really ran

    def test_gitignore_negation_only_covers_the_default_inline_location(self, tmp_path, monkeypatch):
        """Counterpart to the detected case: even a dbt project tycoon does
        scaffold stays ignored when it lands somewhere other than
        `dbt_project/`, because the negation names that one path only."""
        from tycoon.project import StackConfig, TransformationTool

        monkeypatch.chdir(tmp_path)
        elsewhere = tmp_path / "analytics"
        scaffold_blank_project(
            tmp_path,
            "test-project",
            stack=StackConfig(transformation=TransformationTool.dbt, transformation_managed=True),
            existing_dbt_path=str(elsewhere),
        )
        assert (elsewhere / "profiles.yml").exists()
        assert "!dbt_project/profiles.yml" not in (tmp_path / ".gitignore").read_text()

    def test_gitignore_negation_written_when_target_is_a_symlink(self, tmp_path, monkeypatch):
        """The scaffolded-inline check compares resolved paths. Given a
        symlinked `target`, comparing an unresolved `target / "dbt_project"`
        with a resolved one left the profile tycoon wrote ignored."""
        real = tmp_path / "real"
        real.mkdir()
        link = tmp_path / "link"
        link.symlink_to(real, target_is_directory=True)
        monkeypatch.chdir(link)

        scaffold_blank_project(link, "test-project")

        assert (real / "dbt_project" / "profiles.yml").exists()
        assert "!dbt_project/profiles.yml" in (real / ".gitignore").read_text()

    def test_existing_gitignore_keeps_user_lines_and_gains_missing_rules(self, tmp_path, monkeypatch):
        """gh-494: a repo that already has a .gitignore (for example one
        written by an older tycoon, with `**/profiles.yml` and no exception)
        keeps its own lines and gets only the missing rules. The
        user's blanket `**/profiles.yml` is not undercut by a negation."""
        monkeypatch.chdir(tmp_path)
        original = ".env\n**/profiles.yml\n"
        (tmp_path / ".gitignore").write_text(original)

        scaffold_blank_project(tmp_path, "test-project")

        content = (tmp_path / ".gitignore").read_text()
        assert (tmp_path / "dbt_project" / "profiles.yml").exists()
        assert content.startswith(original)
        added = [line for line in content[len(original) :].splitlines() if line and not line.startswith("#")]
        assert added == [".dlt/secrets.toml", "data/parquet/", "rill/tmp/"]
        assert "!dbt_project/profiles.yml" not in content

    def test_scaffolded_yml_loads_with_load_project(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        scaffold_blank_project(tmp_path, "test-project")

        project = load_project(tmp_path)
        assert project is not None
        assert project.name == "test-project"
        assert project.database.raw == "data/raw.duckdb"

    def test_scaffold_with_explicit_warehouse_path_keeps_raw_distinct(self, tmp_path, monkeypatch):
        """Regression for #11: when the wizard returns a local DuckDB path,
        raw must NOT equal warehouse — dbt-duckdb would reject the double-attach."""
        from tycoon.project import StackConfig

        monkeypatch.chdir(tmp_path)
        scaffold_blank_project(
            tmp_path,
            "test-project",
            stack=StackConfig(),
            existing_warehouse_path="data/warehouse.duckdb",
        )

        data = yaml.safe_load((tmp_path / "tycoon.yml").read_text())
        assert data["database"]["warehouse"] == "data/warehouse.duckdb"
        assert data["database"]["raw"] == "data/raw.duckdb"
        assert data["database"]["raw"] != data["database"]["warehouse"]

    def test_blank_scaffold_via_cli(self, cli_runner, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        # Per-component wizard: ingestion=dlt, warehouse=local, dbt=create, rill=create
        result = cli_runner.invoke(
            app,
            ["init", "--name", "my-project"],
            input="1\n1\n1\n1\n",
        )
        assert result.exit_code == 0, f"init failed: {result.stdout}"
        assert (tmp_path / "tycoon.yml").exists()


class TestTemplateScaffold:
    """Verify template-based scaffolding."""

    def test_template_scaffold_creates_tycoon_yml(self, cli_runner, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        result = cli_runner.invoke(app, ["init", "--template", "nyc-transit"])
        assert result.exit_code == 0

        yml_path = tmp_path / "tycoon.yml"
        assert yml_path.exists()

        data = yaml.safe_load(yml_path.read_text())
        assert data["name"] == "nyc-transit-demo"
        assert "sources" in data
        assert "nyc-dot" in data["sources"]

    def test_template_scaffold_loads_with_load_project(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        from tycoon.scaffolding.templates import scaffold_from_template

        scaffold_from_template(tmp_path, "nyc-transit")
        project = load_project(tmp_path)
        assert project is not None
        assert project.name == "nyc-transit-demo"
        assert "nyc-dot" in project.sources

    def test_template_creates_data_dir(self, cli_runner, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        cli_runner.invoke(app, ["init", "--template", "nyc-transit"])
        assert (tmp_path / "data").is_dir()

    def test_template_scaffold_preserves_template_formatting(self, tmp_path, monkeypatch):
        """Stamping schema_version must not flatten the template's layout (#185)."""
        monkeypatch.chdir(tmp_path)
        from tycoon.scaffolding.templates import get_template_path, scaffold_from_template

        template_text = (get_template_path("nyc-transit") / "tycoon.yml").read_text()
        scaffold_from_template(tmp_path, "nyc-transit")
        scaffolded = (tmp_path / "tycoon.yml").read_text()

        # ruamel may re-indent sequence items, so compare stripped lines —
        # the point is that no content, comment, or blank separator is lost.
        scaffolded_lines = [line.strip() for line in scaffolded.splitlines()]
        for line in template_text.splitlines():
            assert line.strip() in scaffolded_lines

        assert scaffolded.count("\n\n") >= template_text.count("\n\n")

        data = yaml.safe_load(scaffolded)
        assert data["schema_version"] == SCHEMA_VERSION
        assert data["version"] == "0.1.0"
        assert "metadata" in data

    def test_template_scaffold_honours_name_flag(self, cli_runner, tmp_path, monkeypatch):
        """--name overrides the template's name in tycoon.yml (#441)."""
        monkeypatch.chdir(tmp_path)
        result = cli_runner.invoke(app, ["init", "--template", "csv-import", "--name", "rc-demo", "--no-venv"])
        assert result.exit_code == 0
        data = yaml.safe_load((tmp_path / "tycoon.yml").read_text())
        assert data["name"] == "rc-demo"

    def test_template_rename_keeps_rest_of_file(self, tmp_path, monkeypatch):
        """Renaming changes the name line only; comments and layout survive (#441)."""
        monkeypatch.chdir(tmp_path)
        from tycoon.scaffolding.templates import scaffold_from_template

        other = tmp_path / "other"
        other.mkdir()
        scaffold_from_template(other, "nyc-transit")
        scaffold_from_template(tmp_path, "nyc-transit", project_name="my-nyc")

        renamed = (tmp_path / "tycoon.yml").read_text().splitlines()
        original = (other / "tycoon.yml").read_text().splitlines()
        assert renamed[0] == "name: my-nyc"
        assert renamed[1:] == original[1:]

    @pytest.mark.parametrize(
        ("name", "dbt_name"),
        [
            ("yes", "yes"),
            ("no", "no"),
            ("on", "on"),
            ("off", "off"),
            ("123", "_123"),
            ("null", "null"),
            ("#x", "_x"),
            ("a: b", "a__b"),
            ("{{ owner }}", "___owner___"),
            ("NYC Demo", "NYC_Demo"),
            ("rc.demo", "rc_demo"),
            ("rc-demo", "rc_demo"),
            (" ", "_"),
            ("!!!", "___"),
            ("../outside", "___outside"),
            ("a\n\x00b", "a__b"),
            ("café", "café"),
            ("東京", "東京"),
            ("e\u0301", "e_"),
            ("🙂", "_"),
            ("１２３demo", "_１２３demo"),
            ("١٢٣demo", "_١٢٣demo"),
            ("²demo", "²demo"),
            ("dbt", "_dbt"),
            ("dbt_duckdb", "_dbt_duckdb"),
            pytest.param("a" * 4096, "a" * 4096, id="long-name"),
            ("ref", "_ref"),
            ("config", "_config"),
        ],
    )
    def test_template_name_written_literally(self, cli_runner, tmp_path, monkeypatch, name, dbt_name):
        """A --name YAML or the template engine would reinterpret loads back unchanged."""
        monkeypatch.chdir(tmp_path)
        result = cli_runner.invoke(
            app,
            ["init", "--template", "github-analytics", "--name", name, "--no-venv"]
            + ["--param", "owner=octocat", "--param", "repo=hello"],
        )
        assert result.exit_code == 0, result.stdout
        project = load_project(tmp_path)
        assert project is not None
        assert project.name == name
        dbt_dir = tmp_path / project.dbt_project_dir
        dbt_project = yaml.safe_load((dbt_dir / "dbt_project.yml").read_text())
        DbtProject.validate(dbt_project)
        assert dbt_project["name"] == dbt_name
        assert re.fullmatch(r"[^\d\W]\w*", dbt_project["name"])
        assert dbt_project["profile"] == dbt_name
        profiles = yaml.safe_load((dbt_dir / "profiles.yml").read_text())
        assert dbt_name in profiles

    def test_template_empty_name_keeps_template_name(self, cli_runner, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        result = cli_runner.invoke(app, ["init", "--template", "csv-import", "--name", "", "--no-venv"])
        assert result.exit_code == 0
        data = yaml.safe_load((tmp_path / "tycoon.yml").read_text())
        assert data["name"] == "csv-import"

    @pytest.mark.parametrize("name_args", [[], ["--name", ""]], ids=["no-name", "empty-name"])
    def test_template_messages_name_template_not_directory(self, cli_runner, tmp_path, monkeypatch, name_args):
        """Without --name, init reports the template's name, which tycoon.yml holds (#676)."""
        project = tmp_path / "foo"
        project.mkdir()
        monkeypatch.chdir(project)
        result = cli_runner.invoke(app, ["init", "--template", "csv-import", "--no-venv", *name_args])
        assert result.exit_code == 0, result.stdout
        out = " ".join(result.stdout.split())
        assert "Initializing tycoon project: csv-import" in out
        assert "Project 'csv-import' initialized from template 'csv-import'!" in out
        assert "'foo'" not in out

    def test_template_messages_use_name_flag(self, cli_runner, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        result = cli_runner.invoke(app, ["init", "--template", "csv-import", "--name", "rc-demo", "--no-venv"])
        assert result.exit_code == 0, result.stdout
        assert "Project 'rc-demo' initialized from template 'csv-import'!" in " ".join(result.stdout.split())

    def test_unknown_template_still_fails_cleanly(self, cli_runner, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        result = cli_runner.invoke(app, ["init", "--template", "no-such-template", "--no-venv"])
        assert result.exit_code == 1
        assert "Template 'no-such-template' not found" in " ".join(result.output.split())
        assert not (tmp_path / "tycoon.yml").exists()

    def test_changed_dbt_name_is_reported(self, cli_runner, tmp_path, monkeypatch):
        """init says when the dbt project name differs from the Tycoon name (#676)."""
        monkeypatch.chdir(tmp_path)
        result = cli_runner.invoke(app, ["init", "--template", "nyc-transit", "--name", "NYC Demo", "--no-venv"])
        assert result.exit_code == 0, result.stdout
        out = " ".join(result.stdout.split())
        assert "Using 'NYC_Demo' as the dbt project name" in out
        assert "Your Tycoon project name stays 'NYC Demo'." in out

    def test_template_shipped_dbt_project_keeps_its_name(self, cli_runner, tmp_path, monkeypatch):
        """A template's own dbt_project.yml is copied as is: --name does not
        rename it and no dbt name message is printed, as confirmed in #676."""
        monkeypatch.chdir(tmp_path)
        result = cli_runner.invoke(app, ["init", "--template", "csv-import", "--name", "rc-demo", "--no-venv"])
        assert result.exit_code == 0, result.stdout
        assert yaml.safe_load((tmp_path / "tycoon.yml").read_text())["name"] == "rc-demo"
        dbt = yaml.safe_load((tmp_path / "dbt_project" / "dbt_project.yml").read_text())
        assert dbt["name"] == "csv_import"
        profiles = yaml.safe_load((tmp_path / "dbt_project" / "profiles.yml").read_text())
        assert dbt["profile"] == "csv_import"
        assert "csv_import" in profiles
        out = " ".join(result.stdout.split())
        assert "as the dbt project name" not in out

    def test_valid_dbt_name_is_not_reported(self, cli_runner, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        result = cli_runner.invoke(app, ["init", "--template", "nyc-transit", "--name", "nyc_demo", "--no-venv"])
        assert result.exit_code == 0, result.stdout
        out = " ".join(result.stdout.split())
        assert "as the dbt project name" not in out


class TestSetProjectName:
    """``set_project_name`` edits tycoon.yml in place (#441)."""

    def test_missing_file_is_a_no_op(self, tmp_path):
        from tycoon.project import set_project_name

        set_project_name(tmp_path, "x")
        assert not (tmp_path / "tycoon.yml").exists()

    def test_non_mapping_file_left_untouched(self, tmp_path):
        from tycoon.project import set_project_name

        (tmp_path / "tycoon.yml").write_text("- a\n- b\n")
        set_project_name(tmp_path, "x")
        assert (tmp_path / "tycoon.yml").read_text() == "- a\n- b\n"

    def test_plain_name_stays_unquoted(self, tmp_path):
        from tycoon.project import set_project_name

        (tmp_path / "tycoon.yml").write_text("# header\nname: old  # inline\nversion: 0.1.0\n")
        set_project_name(tmp_path, "rc-demo")
        lines = (tmp_path / "tycoon.yml").read_text().splitlines()
        # ruamel may shift an inline comment's column; the comment itself stays.
        assert lines[0] == "# header"
        assert lines[1].split() == ["name:", "rc-demo", "#", "inline"]
        assert lines[2] == "version: 0.1.0"


class TestInitRefusesOverwrite:
    """Verify init refuses to overwrite existing tycoon.yml."""

    def test_refuses_when_tycoon_yml_exists(self, cli_runner, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        (tmp_path / "tycoon.yml").write_text("name: existing\n")

        result = cli_runner.invoke(app, ["init"])
        assert result.exit_code == 1
        assert "already exists" in result.stdout

    def test_refuses_with_template_when_tycoon_yml_exists(self, cli_runner, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        (tmp_path / "tycoon.yml").write_text("name: existing\n")

        result = cli_runner.invoke(app, ["init", "--template", "nyc-transit"])
        assert result.exit_code == 1


class TestInvalidTemplate:
    """Verify error handling for bad template names."""

    def test_invalid_template_name(self, cli_runner, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        result = cli_runner.invoke(app, ["init", "--template", "nonexistent"])
        assert result.exit_code == 1
        assert "not found" in result.stdout.lower() or "not found" in (result.stderr or "").lower()


class TestTemplateParameterization:
    """v0.1.3: templates declare parameters in template.yml and init
    substitutes them into tycoon.yml + other text files."""

    def test_load_parameters_returns_empty_for_template_without_metadata(self):
        """nyc-transit has no template.yml → loader returns []."""
        from tycoon.scaffolding.templates import load_template_parameters

        assert load_template_parameters("nyc-transit") == []

    def test_load_parameters_normalizes_github_analytics_entries(self):
        from tycoon.scaffolding.templates import load_template_parameters

        params = load_template_parameters("github-analytics")
        names = [p["name"] for p in params]
        assert names == ["owner", "repo"]
        for p in params:
            assert p["required"] is True
            assert p["description"]
            assert p["example"]

    def test_load_parameters_weather_station_has_four_params(self):
        from tycoon.scaffolding.templates import load_template_parameters

        names = [p["name"] for p in load_template_parameters("weather-station")]
        assert names == ["station_id", "office", "gridX", "gridY"]

    def test_substitute_params_replaces_braces(self):
        from tycoon.scaffolding.templates import _substitute_params

        out = _substitute_params(
            "hello {{ name }} and {{name}} plus {{  name  }}",
            {"name": "world"},
        )
        assert out == "hello world and world plus world"

    def test_substitute_params_leaves_unknown_placeholders_alone(self):
        from tycoon.scaffolding.templates import _substitute_params

        out = _substitute_params("{{ known }} vs {{ unknown }}", {"known": "yes"})
        assert out == "yes vs {{ unknown }}"

    def test_scaffold_with_params_substitutes_in_tycoon_yml(self, cli_runner, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        result = cli_runner.invoke(
            app,
            [
                "init",
                "--template",
                "github-analytics",
                "--param",
                "owner=acme",
                "--param",
                "repo=widgets",
            ],
        )
        assert result.exit_code == 0, result.stdout

        content = (tmp_path / "tycoon.yml").read_text()
        assert "acme" in content
        assert "widgets" in content
        assert "{{" not in content and "}}" not in content

    def test_template_yml_not_copied_to_target(self, cli_runner, tmp_path, monkeypatch):
        """template.yml is build metadata — must not land in the user's project."""
        monkeypatch.chdir(tmp_path)
        cli_runner.invoke(
            app,
            [
                "init",
                "--template",
                "github-analytics",
                "--param",
                "owner=a",
                "--param",
                "repo=b",
            ],
        )
        assert not (tmp_path / "template.yml").exists()

    def test_missing_required_param_errors_out_in_noninteractive(self, cli_runner, tmp_path, monkeypatch):
        """When no --param is supplied and stdin is empty (CliRunner default),
        typer.prompt fails. We just need it to not silently succeed."""
        monkeypatch.chdir(tmp_path)
        result = cli_runner.invoke(app, ["init", "--template", "github-analytics"])
        assert result.exit_code != 0

    def test_param_malformed_is_rejected(self, cli_runner, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        result = cli_runner.invoke(
            app,
            ["init", "--template", "github-analytics", "--param", "malformed"],
        )
        assert result.exit_code != 0

    def test_unknown_param_is_warned_but_not_fatal(self, cli_runner, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        result = cli_runner.invoke(
            app,
            [
                "init",
                "--template",
                "github-analytics",
                "--param",
                "owner=a",
                "--param",
                "repo=b",
                "--param",
                "bogus=xyz",
            ],
        )
        assert result.exit_code == 0
        # The unknown-param warning goes to stdout via the console helper
        assert "bogus" in result.stdout.lower() or "unknown parameter" in result.stdout.lower()


class TestUpgrade:
    """tycoon init --upgrade migrates tycoon.yml to the current schema version."""

    def test_upgrade_no_tycoon_yml_exits_nonzero(self, cli_runner, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        result = cli_runner.invoke(app, ["init", "--upgrade"])
        assert result.exit_code != 0

    def test_upgrade_migrates_outdated_yml(self, cli_runner, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        (tmp_path / "tycoon.yml").write_text("name: old-project\nversion: 1.0.0\n")

        result = cli_runner.invoke(app, ["init", "--upgrade"])

        assert result.exit_code == 0
        p = load_project(tmp_path)
        assert p is not None
        assert p.schema_version == SCHEMA_VERSION

    def test_upgrade_already_current_reports_up_to_date(self, cli_runner, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        (tmp_path / "tycoon.yml").write_text(
            f"name: current\nschema_version: {SCHEMA_VERSION}\n"
            "metadata:\n  backend: duckdb_file\n  path: .tycoon/metadata.duckdb\n"
        )

        result = cli_runner.invoke(app, ["init", "--upgrade"])

        assert result.exit_code == 0
        assert "up to date" in result.stdout

    def test_upgrade_adds_missing_secret_rules(self, cli_runner, tmp_path, monkeypatch):
        """gh-494: `init --upgrade` on an existing project closes the gap too."""
        monkeypatch.chdir(tmp_path)
        (tmp_path / "tycoon.yml").write_text("name: old-project\nversion: 1.0.0\n")
        (tmp_path / ".gitignore").write_text("node_modules/\n")

        result = cli_runner.invoke(app, ["init", "--upgrade"])

        assert result.exit_code == 0
        lines = (tmp_path / ".gitignore").read_text().splitlines()
        assert lines[0] == "node_modules/"
        assert {".env", ".dlt/secrets.toml", "**/profiles.yml"} <= set(lines)
        assert "!dbt_project/profiles.yml" not in lines

    def test_upgrade_future_schema_version_exits_nonzero_cleanly(self, cli_runner, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        (tmp_path / "tycoon.yml").write_text(f"name: future\nschema_version: {SCHEMA_VERSION + 1}\n")

        result = cli_runner.invoke(app, ["init", "--upgrade"])

        assert result.exit_code != 0
        assert "newer than this tycoon supports" in result.output


class TestPromptDbt:
    """gh-259: `tycoon init`'s "create new dbt project" now defaults inline,
    matching `_prompt_rill`'s existing shape, instead of a sibling repo."""

    def test_create_new_defaults_to_inline_path(self, tmp_path, monkeypatch):
        from tycoon.commands.init import DetectionResults, _prompt_dbt
        from tycoon.project import TransformationTool

        target = tmp_path / "myproj"
        target.mkdir()

        prompts = iter(["1"])  # "Create new inline at ..." is the only non-skip option
        monkeypatch.setattr("typer.prompt", lambda *a, **k: next(prompts))

        tool, managed, path = _prompt_dbt(target, "myproj", DetectionResults())

        assert tool is TransformationTool.dbt
        assert managed is True
        assert path == str(target / "dbt_project")

    def test_create_new_option_label_says_inline_not_sibling(self, tmp_path, monkeypatch, capsys):
        from tycoon.commands.init import DetectionResults, _prompt_dbt

        target = tmp_path / "myproj"
        target.mkdir()

        prompts = iter(["1"])
        monkeypatch.setattr("typer.prompt", lambda *a, **k: next(prompts))

        _prompt_dbt(target, "myproj", DetectionResults())

        out = capsys.readouterr().out
        assert "inline" in out.lower()
        assert "sibling" not in out.lower()

    def test_register_existing_local_path_within_bounds_accepted(self, tmp_path, monkeypatch):
        from tycoon.commands.init import DetectionResults, _prompt_dbt
        from tycoon.project import TransformationTool

        target = tmp_path / "myproj"
        target.mkdir()
        existing = tmp_path / "myproj-dbt"  # sibling, still a valid *registered* location
        existing.mkdir()

        prompts = iter(["2", str(existing)])  # "Register existing project..."
        monkeypatch.setattr("typer.prompt", lambda *a, **k: next(prompts))

        tool, managed, path = _prompt_dbt(target, "myproj", DetectionResults())

        assert tool is TransformationTool.dbt
        assert managed is False
        assert path == str(existing)

    def test_register_existing_path_outside_boundary_rejected(self, tmp_path, monkeypatch, capsys):
        from tycoon.commands.init import DetectionResults, _prompt_dbt
        from tycoon.project import TransformationTool

        target = tmp_path / "myproj"
        target.mkdir()
        # Not created: the containment check runs before .exists(), and
        # creating it would land outside tmp_path in pytest's shared
        # basetemp (gh-259 review nit).
        outside = tmp_path.parent / "definitely-outside"

        prompts = iter(["2", str(outside)])
        monkeypatch.setattr("typer.prompt", lambda *a, **k: next(prompts))

        tool, managed, path = _prompt_dbt(target, "myproj", DetectionResults())

        assert tool is TransformationTool.none
        assert path is None
        # Rich wraps console output to the detected terminal width, which
        # differs between a local run and CI -- normalize whitespace so the
        # match doesn't depend on where a line break happened to land.
        out = " ".join(capsys.readouterr().out.split())
        assert "outside the project's parent" in out

    def test_create_new_not_offered_when_it_collides_with_detected(self, tmp_path, monkeypatch, capsys):
        """gh-259 review must-fix: a dbt project already detected at exactly
        `target/dbt_project` used to show "Use detected project at
        .../dbt_project (inline)" and "Create new inline at .../dbt_project"
        as two separate menu options for the same path. Picking the second
        called scaffold_blank_project, which found dbt_already_exists and
        scaffolded nothing, yet still returned managed=True for a project
        tycoon never created, so tycoon.yml recorded transformation_managed:
        true for someone else's existing dbt project. "Create new" must not
        be offered at all when it would duplicate a detected path."""
        from tycoon.commands.init import DetectedItem, DetectionResults, _prompt_dbt
        from tycoon.project import TransformationTool

        target = tmp_path / "myproj"
        target.mkdir()
        detected = DetectionResults(dbt=[DetectedItem(path=target / "dbt_project", kind="inline")])

        prompts = iter(["1"])  # the detected project is now the only non-register, non-skip option
        monkeypatch.setattr("typer.prompt", lambda *a, **k: next(prompts))

        tool, managed, path = _prompt_dbt(target, "myproj", detected)

        assert tool is TransformationTool.dbt
        assert managed is False  # registered/detected, not freshly scaffolded
        assert path == str(target / "dbt_project")

        # Avoid matching the full tmp_path-based path, or a substring that
        # could fall inside it: Rich hard-wraps a long path to the detected
        # terminal width, which differs in CI, and can split a word like
        # "dbt_project" across the break (gh-259 review CI failure).
        # Normalize whitespace too, in case the wrap falls between these
        # words instead.
        out = " ".join(capsys.readouterr().out.split())
        assert out.count("Use detected project") == 1  # listed once, not twice
        assert "Create new" not in out

    def test_create_new_still_offered_without_a_colliding_detection(self, tmp_path, monkeypatch, capsys):
        """Sanity check alongside the collision test: a detected project at
        a *different* path doesn't suppress "Create new"."""
        from tycoon.commands.init import DetectedItem, DetectionResults, _prompt_dbt
        from tycoon.project import TransformationTool

        target = tmp_path / "myproj"
        target.mkdir()
        detected = DetectionResults(dbt=[DetectedItem(path=target.parent / "myproj-dbt", kind="sibling")])

        prompts = iter(["2"])  # 1 = detected sibling, 2 = create new inline
        monkeypatch.setattr("typer.prompt", lambda *a, **k: next(prompts))

        tool, managed, path = _prompt_dbt(target, "myproj", detected)

        assert tool is TransformationTool.dbt
        assert managed is True
        assert path == str(target / "dbt_project")
        assert "Create new" in capsys.readouterr().out


class TestPromptRill:
    """`_prompt_rill` shares `_prompt_dbt`'s shape (and its gh-259 review
    fixes): inline "create new" default, the same create-new/detected
    collision guard, and the shared register-existing sub-flow."""

    def test_create_new_defaults_to_inline_path(self, tmp_path, monkeypatch):
        from tycoon.commands.init import DetectionResults, _prompt_rill
        from tycoon.project import BITool

        target = tmp_path / "myproj"
        target.mkdir()

        prompts = iter(["1"])
        monkeypatch.setattr("typer.prompt", lambda *a, **k: next(prompts))

        tool, managed, path = _prompt_rill(target, "myproj", DetectionResults())

        assert tool is BITool.rill
        assert managed is True
        assert path == str(target / "rill")

    def test_create_new_not_offered_when_it_collides_with_detected(self, tmp_path, monkeypatch, capsys):
        """Same gh-259 review must-fix as _prompt_dbt's equivalent test."""
        from tycoon.commands.init import DetectedItem, DetectionResults, _prompt_rill
        from tycoon.project import BITool

        target = tmp_path / "myproj"
        target.mkdir()
        detected = DetectionResults(rill=[DetectedItem(path=target / "rill", kind="inline")])

        prompts = iter(["1"])
        monkeypatch.setattr("typer.prompt", lambda *a, **k: next(prompts))

        tool, managed, path = _prompt_rill(target, "myproj", detected)

        assert tool is BITool.rill
        assert managed is False
        assert path == str(target / "rill")
        # Match a short, stable phrase rather than the full tmp_path-based
        # path or a substring that could fall inside it (e.g. "rill"):
        # Rich hard-wraps a long path to the detected terminal width, which
        # differs in CI, and can split a word across the break (gh-259
        # review CI failure). Normalize whitespace too, in case the wrap
        # falls between these words instead.
        out = " ".join(capsys.readouterr().out.split())
        assert out.count("Use detected project") == 1  # listed once, not twice
        assert "Create new" not in out

    def test_register_existing_clone_default_lands_beside_not_inline(self, tmp_path, monkeypatch):
        """gh-259 review should-fix: `_prompt_rill`'s clone default changed
        from inline (`target/rill`) to sibling (via the shared
        `_prompt_register_project`, same as dbt) when this PR moved
        "create new" inline, a real behavior change for Rill that the PR
        didn't name and nothing pinned. Justified (a cloned URL brings its
        own `.git`, same nested-repo concern `_prompt_register_project`
        documents for dbt), but needs a test."""
        from tycoon.commands.init import DetectionResults, _prompt_rill
        from tycoon.project import BITool

        target = tmp_path / "myproj"
        target.mkdir()

        cloned = []
        monkeypatch.setattr(
            "tycoon.commands.init._clone_repo",
            lambda url, dest: (cloned.append((url, dest)), True)[1],
        )

        prompts = iter(["2", "https://github.com/example/rill-project.git"])
        monkeypatch.setattr("typer.prompt", lambda *a, **k: next(prompts))
        monkeypatch.setattr("typer.confirm", lambda *a, **k: True)  # accept the default destination

        tool, managed, path = _prompt_rill(target, "myproj", DetectionResults())

        expected = tmp_path / "myproj-rill"
        assert tool is BITool.rill
        assert managed is False
        assert path == str(expected)
        assert expected.parent == target.parent  # sibling, not inline
        assert not expected.is_relative_to(target)


class TestPromptRegisterProjectContainment:
    """gh-259: the register-existing sub-flow (shared by dbt and Rill) now
    rejects a path outside the project's parent directory at prompt time,
    instead of only failing the first time a command tries to use it."""

    def test_clone_destination_outside_boundary_rejected(self, tmp_path, monkeypatch, capsys):
        from tycoon.commands.init import _prompt_register_project

        target = tmp_path / "myproj"
        target.mkdir()
        outside = tmp_path.parent / "way-outside"

        # URL branch: decline the default clone destination, type an out-of-bounds one.
        prompts = iter(["https://github.com/example/dbt-project.git", str(outside)])
        monkeypatch.setattr("typer.prompt", lambda *a, **k: next(prompts))
        monkeypatch.setattr("typer.confirm", lambda *a, **k: False)

        result = _prompt_register_project("dbt", target, "myproj")

        assert result is None
        # Rich hard-wraps long tmp_path-based paths mid-word, so drop all
        # whitespace from both sides before matching a message with a path in it.
        out = "".join(capsys.readouterr().out.split())
        assert "".join(f"outside the project's parent directory {tmp_path}".split()) in out
        # Wizard-specific remediation (gh-259 review): the shared function's
        # message only states the fact, this caller appends what to do. The
        # wizard never re-prompts, so it must not tell the user to "enter a
        # path", and no tycoon.yml exists yet to "point" anywhere.
        assert "Treatingthiscomponentasskipped" in out
        # Nothing was cloned, so the fix is to clone it later, not to "move" it.
        assert "".join(f"clone it under {tmp_path}".split()) in out
        assert "Movetheproject" not in out
        assert "`tycoonregisterdbt`" in out
        for runtime_only in ("Enterapath", "pointtycoon.yml", "sharedtycoon.yml", "securityboundary"):
            assert runtime_only not in out

    def test_local_path_rejection_at_top_level_root_names_the_project_directory(self, tmp_path, monkeypatch, capsys):
        """gh-259 review: for an `/app`-style root the boundary is the project
        itself, but the rejection used to call it "the project's parent
        directory /Users"-style, pointing the user at the wrong place. The
        wizard line must name the project directory instead."""
        import tycoon.commands.init as init_mod
        from tycoon.commands.init import _prompt_register_project

        target = tmp_path / "app"
        target.mkdir()
        outside = tmp_path / "elsewhere"
        # Simulate a top-level root: containment_boundary returns the root itself.
        monkeypatch.setattr(init_mod, "containment_boundary", lambda root: root.resolve())
        monkeypatch.setattr("tycoon.config.containment_boundary", lambda root: root.resolve())

        prompts = iter([str(outside)])
        monkeypatch.setattr("typer.prompt", lambda *a, **k: next(prompts))

        result = _prompt_register_project("dbt", target, "myproj")

        assert result is None
        out = "".join(capsys.readouterr().out.split())
        assert "".join(f"outside the project directory {target.resolve()}".split()) in out
        assert "parentdirectory" not in out
        assert "".join(f"Move the project under {target.resolve()}".split()) in out

    def test_clone_destination_defaults_beside_the_project_not_inside_it(self, tmp_path, monkeypatch):
        """A cloned URL brings its own .git; defaulting inside `target` would
        nest one git repo inside another. Must default beside it instead,
        even though "create new" (no .git of its own) now defaults inline."""
        from tycoon.commands.init import _prompt_register_project

        target = tmp_path / "myproj"
        target.mkdir()

        cloned = []
        monkeypatch.setattr(
            "tycoon.commands.init._clone_repo",
            lambda url, dest: (cloned.append((url, dest)), True)[1],
        )

        prompts = iter(["https://github.com/example/dbt-project.git"])
        monkeypatch.setattr("typer.prompt", lambda *a, **k: next(prompts))
        monkeypatch.setattr("typer.confirm", lambda *a, **k: True)  # accept the default destination

        result = _prompt_register_project("dbt", target, "myproj")

        expected = tmp_path / "myproj-dbt"
        assert result == str(expected)
        assert cloned == [("https://github.com/example/dbt-project.git", expected)]
        assert expected.parent == target.parent  # sibling, not nested inside target
        assert not expected.is_relative_to(target)

    def test_clone_default_uses_project_name_not_directory_name(self, tmp_path, monkeypatch):
        """gh-259 review: the old code built the default from `target.name`
        (the directory tycoon was run in), not the project's actual name.
        `tycoon init --name analytics` run from a directory called `repo`
        offered `repo-dbt` here, while `tycoon register dbt <url>` in that
        same project (which uses tycoon.yml's `name`) offered
        `analytics-dbt` -- two different defaults for the same project."""
        from tycoon.commands.init import _prompt_register_project

        target = tmp_path / "repo"
        target.mkdir()

        cloned = []
        monkeypatch.setattr(
            "tycoon.commands.init._clone_repo",
            lambda url, dest: (cloned.append((url, dest)), True)[1],
        )

        prompts = iter(["https://github.com/example/dbt-project.git"])
        monkeypatch.setattr("typer.prompt", lambda *a, **k: next(prompts))
        monkeypatch.setattr("typer.confirm", lambda *a, **k: True)

        result = _prompt_register_project("dbt", target, "analytics")

        expected = tmp_path / "analytics-dbt"
        assert result == str(expected)

    def test_clone_default_skipped_for_top_level_project_root(self, tmp_path, monkeypatch):
        """gh-259 review: for a top-level root (/app, /workspace),
        resolve_contained_path falls back to root-scoped containment, so a
        "beside the project" default always lands outside it and is
        guaranteed to be rejected. No default should be offered there;
        prompt outright instead. Simulated by pointing containment_boundary
        (the same helper resolve_contained_path uses) at `target` itself,
        exactly what it returns for a real top-level root, rather than
        trying to construct one on the real filesystem."""
        import tycoon.commands.init as init_mod
        from tycoon.commands.init import _prompt_register_project

        target = tmp_path / "workspace"
        target.mkdir()
        monkeypatch.setattr(init_mod, "containment_boundary", lambda root: root.resolve())
        monkeypatch.setattr("tycoon.config.containment_boundary", lambda root: root.resolve())

        dest = tmp_path / "workspace" / "dbt_registered"
        dest.mkdir()

        cloned = []
        monkeypatch.setattr(
            "tycoon.commands.init._clone_repo",
            lambda url, d: (cloned.append((url, d)), True)[1],
        )

        prompts = iter(["https://github.com/example/dbt-project.git", str(dest)])
        monkeypatch.setattr("typer.prompt", lambda *a, **k: next(prompts))
        # No default is offered in the top-level case, so there's nothing
        # to confirm; typer.confirm must not be called here.
        monkeypatch.setattr(
            "typer.confirm", lambda *a, **k: (_ for _ in ()).throw(AssertionError("no default to confirm"))
        )

        result = _prompt_register_project("dbt", target, "analytics")

        assert result == str(dest)
        assert cloned == [("https://github.com/example/dbt-project.git", dest)]


class TestInitBuildsVenv:
    """gh-262: `tycoon init` builds the project's own `.venv` by default,
    instead of requiring a separate, manual `tycoon setup` call.

    Each test `chdir`s into its own subdirectory of `tmp_path`, not
    `tmp_path` itself: the wizard's dbt/Rill prompts scan *siblings* of the
    project root for an existing dbt project (any directory containing a
    `dbt_project.yml`, regardless of name), and `tmp_path` is shared as a
    parent across every test in the session. Landing straight in `tmp_path`
    leaks into, and picks up leaks from, unrelated tests (confirmed: this
    file's own `test_blank_scaffold_via_cli` leaves exactly such a sibling
    behind). A dedicated subdirectory keeps each test's project root's
    parent empty and private.
    """

    def _project_dir(self, tmp_path: Path, monkeypatch, name: str = "project") -> Path:
        project = tmp_path / name
        project.mkdir()
        monkeypatch.chdir(project)
        return project

    def test_venv_build_invoked_after_blank_scaffold(self, cli_runner, tmp_path, monkeypatch):
        project = self._project_dir(tmp_path, monkeypatch)
        calls = []
        monkeypatch.setattr(
            "tycoon.commands.init.create_venv",
            lambda target, *a, **k: calls.append(target) or _ok_venv(target),
        )

        result = cli_runner.invoke(app, ["init", "--name", "gh262-project"], input="3\n1\n3\n3\n")

        assert result.exit_code == 0, result.stdout
        assert calls == [project]
        # "Building the project's own environment..." always prints before
        # create_venv runs, success or not, so only "Created .venv" actually
        # distinguishes the success path.
        assert "Created .venv" in result.stdout

    def test_venv_build_invoked_after_template_scaffold(self, cli_runner, tmp_path, monkeypatch):
        project = self._project_dir(tmp_path, monkeypatch)
        calls = []
        monkeypatch.setattr(
            "tycoon.commands.init.create_venv",
            lambda target, *a, **k: calls.append(target) or _ok_venv(target),
        )

        result = cli_runner.invoke(app, ["init", "--template", "nyc-transit"])

        assert result.exit_code == 0, result.stdout
        assert calls == [project]

    def test_no_venv_flag_skips_venv_build_entirely(self, cli_runner, tmp_path, monkeypatch):
        from unittest.mock import MagicMock

        project = self._project_dir(tmp_path, monkeypatch)
        fake_find_uv = MagicMock()
        fake_create_venv = MagicMock()
        monkeypatch.setattr("tycoon.commands.init.find_uv", fake_find_uv)
        monkeypatch.setattr("tycoon.commands.init.create_venv", fake_create_venv)

        result = cli_runner.invoke(app, ["init", "--name", "gh262-project", "--no-venv"], input="3\n1\n3\n3\n")

        assert result.exit_code == 0, result.stdout
        assert (project / "tycoon.yml").exists()
        # --no-venv skips the whole thing, not just the install: neither the
        # presence check nor the build itself should run.
        fake_find_uv.assert_not_called()
        fake_create_venv.assert_not_called()

    def test_env_var_override_skips_venv_build(self, cli_runner, tmp_path, monkeypatch):
        """TYCOON_INIT_NO_VENV, the subprocess-e2e test escape hatch, has
        the same effect as --no-venv without needing the flag."""
        self._project_dir(tmp_path, monkeypatch)
        monkeypatch.setenv("TYCOON_INIT_NO_VENV", "1")
        calls = []
        monkeypatch.setattr("tycoon.commands.init.create_venv", lambda *a, **k: calls.append(1))

        result = cli_runner.invoke(app, ["init", "--name", "gh262-project"], input="3\n1\n3\n3\n")

        assert result.exit_code == 0, result.stdout
        assert calls == []

    def test_uv_missing_fails_before_any_scaffolding(self, cli_runner, tmp_path, monkeypatch):
        project = self._project_dir(tmp_path, monkeypatch)
        monkeypatch.setattr("tycoon.commands.init.find_uv", lambda: None)

        result = cli_runner.invoke(app, ["init", "--name", "gh262-project"], input="3\n1\n3\n3\n")

        assert result.exit_code != 0
        assert "uv is not installed" in result.output
        assert not (project / "tycoon.yml").exists()

    def test_venv_build_failure_does_not_fail_init(self, cli_runner, tmp_path, monkeypatch):
        """The scaffold already succeeded by the time the venv build runs;
        a build failure is reported, not fatal to `init` as a whole."""
        from tycoon import venv as venv_mod

        project = self._project_dir(tmp_path, monkeypatch)
        monkeypatch.setattr(
            "tycoon.commands.init.create_venv",
            lambda *a, **k: venv_mod.VenvResult(ok=False, message="uv venv failed: disk full"),
        )

        result = cli_runner.invoke(app, ["init", "--name", "gh262-project"], input="3\n1\n3\n3\n")

        assert result.exit_code == 0, result.stdout
        assert (project / "tycoon.yml").exists()
        # Rich wraps console output to the detected terminal width, which
        # can split a long message mid-phrase; normalize before matching.
        out = " ".join(result.stdout.split())
        assert "uv venv failed: disk full" in out
        assert "tycoon setup" in out

    @pytest.mark.parametrize("marker", ["pyproject.toml", ".python-version", ".venv"])
    def test_skips_venv_build_when_directory_already_has_one(self, cli_runner, tmp_path, monkeypatch, marker):
        """Regression: `init` used to call `create_venv` unconditionally,
        which rewrote `.python-version`, seeded a `pyproject.toml`, and
        synced into whatever `.venv` was already there, on a directory that
        already had its own, unrelated Python project set up, and reported
        success (gh-266 review)."""
        from unittest.mock import MagicMock

        project = self._project_dir(tmp_path, monkeypatch)
        existing = project / marker
        if marker == ".venv":
            existing.mkdir()
        else:
            existing.write_text("existing\n")

        fake_create_venv = MagicMock()
        monkeypatch.setattr("tycoon.commands.init.create_venv", fake_create_venv)

        result = cli_runner.invoke(app, ["init", "--name", "gh262-project"], input="3\n1\n3\n3\n")

        assert result.exit_code == 0, result.stdout
        assert (project / "tycoon.yml").exists()
        fake_create_venv.assert_not_called()
        out = " ".join(result.stdout.split())
        assert marker in out
        assert "tycoon setup" in out
        # The pre-existing file/dir is untouched, not rewritten.
        if marker != ".venv":
            assert existing.read_text() == "existing\n"


def _ok_venv(target):
    from tycoon import venv as venv_mod

    return venv_mod.VenvResult(ok=True, message="Created .venv", venv_path=target / ".venv")


class TestEnsureGitignoreSecretRules:
    """gh-494: tycoon's secret rules reach an existing .gitignore."""

    RULES = [".env", ".dlt/secrets.toml", "**/profiles.yml"]

    def test_no_file_gets_the_rules(self, tmp_path):
        from tycoon.scaffolding.templates import ensure_gitignore_secret_rules

        assert ensure_gitignore_secret_rules(tmp_path) == self.RULES
        lines = (tmp_path / ".gitignore").read_text().splitlines()
        assert lines[0].startswith("# Added by tycoon")
        assert lines[1:] == self.RULES

    def test_file_missing_rules_gets_them_under_a_marker(self, tmp_path):
        from tycoon.scaffolding.templates import ensure_gitignore_secret_rules

        (tmp_path / ".gitignore").write_text("dist/\n.env")  # no trailing newline

        assert ensure_gitignore_secret_rules(tmp_path) == [".dlt/secrets.toml", "**/profiles.yml"]
        assert (tmp_path / ".gitignore").read_text() == (
            "dist/\n.env\n\n# Added by tycoon: keep secrets out of commits\n.dlt/secrets.toml\n**/profiles.yml\n"
        )

    def test_file_with_all_rules_is_unchanged(self, tmp_path):
        from tycoon.scaffolding.templates import ensure_gitignore_secret_rules

        original = "  .env  \n.dlt/secrets.toml\n**/profiles.yml\n"
        (tmp_path / ".gitignore").write_text(original)

        assert ensure_gitignore_secret_rules(tmp_path, track_dbt_profile=True) == []
        assert (tmp_path / ".gitignore").read_text() == original

    def test_second_run_adds_nothing(self, tmp_path):
        from tycoon.scaffolding.templates import ensure_gitignore_secret_rules

        (tmp_path / ".gitignore").write_text("dist/\n")
        ensure_gitignore_secret_rules(tmp_path, track_dbt_profile=True)
        after_first = (tmp_path / ".gitignore").read_text()

        assert ensure_gitignore_secret_rules(tmp_path, track_dbt_profile=True) == []
        assert (tmp_path / ".gitignore").read_text() == after_first

    def test_scaffolded_dbt_profile_stays_trackable_and_secrets_ignored(self, tmp_path, monkeypatch):
        """Init in an existing repo with an unrelated .gitignore: secrets are
        ignored per real git, and the profile tycoon wrote stays trackable."""
        import shutil
        import subprocess

        if shutil.which("git") is None:
            pytest.skip("git not installed")
        monkeypatch.chdir(tmp_path)
        (tmp_path / ".gitignore").write_text("node_modules/\n")
        subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)

        scaffold_blank_project(tmp_path, "test-project")

        def ignored(path: str) -> bool:
            return subprocess.run(["git", "check-ignore", "-q", path], cwd=tmp_path, check=False).returncode == 0

        assert ignored(".env")
        assert ignored(".dlt/secrets.toml")
        assert ignored("elsewhere/profiles.yml")
        assert not ignored("dbt_project/profiles.yml")


class TestGitignoreCoversUserData:
    """gh-809: a plain `git add .` doesn't stage raw data or copies of it."""

    DATA_FILES = [
        "data/input/customers.csv",
        "data/input/2026/january.csv",
        "data/parquet/raw_files/customers.parquet",
        "data/parquet/_tycoon/dbt_runs.parquet",
        "rill/tmp/default/duckdb/main.db",
    ]

    @staticmethod
    def _staged(project) -> str:
        import shutil
        import subprocess

        if shutil.which("git") is None:
            pytest.skip("git not installed")
        subprocess.run(["git", "init", "-q"], cwd=project, check=True)
        return subprocess.run(["git", "add", "-n", "."], cwd=project, check=True, capture_output=True, text=True).stdout

    def _write_data_files(self, project) -> None:
        for name in self.DATA_FILES:
            path = project / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("private\n")

    def test_new_project_stages_only_the_sample(self, cli_runner, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        result = cli_runner.invoke(app, ["init", "--template", "csv-import", "--no-venv"])
        assert result.exit_code == 0, result.output
        self._write_data_files(tmp_path)

        staged = self._staged(tmp_path)

        assert [name for name in self.DATA_FILES if name in staged] == []
        assert "data/input/widgets.csv" in staged
        assert "rill/rill.yaml" in staged

    def test_upgrade_adds_the_generated_data_rules_but_not_data_input(self, cli_runner, tmp_path, monkeypatch):
        """A project from an older tycoon may commit data/input on purpose."""
        monkeypatch.chdir(tmp_path)
        (tmp_path / "tycoon.yml").write_text("name: demo\n")
        (tmp_path / ".gitignore").write_text(".env\n.dlt/secrets.toml\n**/profiles.yml\nrill/tmp/\n")
        self._write_data_files(tmp_path)

        first = cli_runner.invoke(app, ["init", "--upgrade"])
        after_first = (tmp_path / ".gitignore").read_text()
        second = cli_runner.invoke(app, ["init", "--upgrade"])

        assert first.exit_code == second.exit_code == 0
        assert "Added data/parquet/ to .gitignore." in " ".join(first.output.split())
        assert after_first.count("rill/tmp/") == 1
        assert (tmp_path / ".gitignore").read_text() == after_first
        staged = self._staged(tmp_path)
        assert "data/input/customers.csv" in staged
        assert "data/parquet" not in staged
        assert "rill/tmp" not in staged

    def test_existing_exceptions_under_a_data_folder_keep_working(self, cli_runner, tmp_path, monkeypatch):
        """Git can't re-include a file under an ignored folder, so appending
        `data/parquet/` would undo the user's own exception."""
        monkeypatch.chdir(tmp_path)
        (tmp_path / "tycoon.yml").write_text("name: demo\n")
        (tmp_path / ".gitignore").write_text("data/parquet/*\n!/data/parquet/reference.parquet\n")
        self._write_data_files(tmp_path)
        (tmp_path / "data" / "parquet" / "reference.parquet").write_text("public\n")

        result = cli_runner.invoke(app, ["init", "--upgrade"])

        assert result.exit_code == 0, result.output
        staged = self._staged(tmp_path)
        assert "data/parquet/reference.parquet" in staged
        assert "data/parquet/raw_files" not in staged
        assert "rill/tmp" not in staged
