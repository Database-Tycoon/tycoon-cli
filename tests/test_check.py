"""Tests for the `tycoon doctor` command."""

from __future__ import annotations

import os
import shutil
import subprocess
from datetime import UTC
from pathlib import Path

import pytest
import yaml

from tests.fixtures.tycoon_factory import make_tycoon_project
from tycoon.cli import app


class TestDoctorCommand:
    def test_doctor_runs_without_crash(self, cli_runner):
        """doctor should run and produce output (may exit 0 or 1 depending on env)."""
        result = cli_runner.invoke(app, ["doctor"])
        # It should produce output regardless of pass/fail
        assert len(result.stdout) > 0

    def test_doctor_help(self, cli_runner):
        """--help flag should be accepted."""
        result = cli_runner.invoke(app, ["doctor", "--help"])
        assert result.exit_code == 0


class TestMotherDuckAuth:
    """`tycoon doctor` accepts a MotherDuck token only where the commands do (#490).

    Doctor reads the project from the working directory when it starts, so each
    test runs the installed `tycoon` binary in a real project directory, with
    `HOME` pointed at a temporary directory and both token variables cleared.
    Doctor never connects to MotherDuck, so no test here reaches it.
    """

    @pytest.fixture
    def run_doctor(self, tmp_path: Path):
        binary = shutil.which("tycoon")
        if not binary:
            pytest.skip("`tycoon` binary not on PATH. Run via `uv run pytest`.")
        home = tmp_path / "home"
        home.mkdir()
        project = tmp_path / "project"
        project.mkdir()

        def run(warehouse: str = "md:analytics", **token_env: str) -> str:
            (project / "tycoon.yml").write_text(
                "name: cloud-demo\n"
                "stack:\n"
                "  warehouse: motherduck\n"
                "  transformation: none\n"
                "  bi: none\n"
                "database:\n"
                f"  warehouse: {warehouse}\n"
            )
            env = {k: v for k, v in os.environ.items() if k.lower() != "motherduck_token"}
            env.update(HOME=str(home), COLUMNS="400", **token_env)
            result = subprocess.run(
                [binary, "doctor"], cwd=project, env=env, capture_output=True, text=True, timeout=120, check=False
            )
            assert "Traceback" not in result.stdout + result.stderr
            return " ".join((result.stdout + result.stderr).split())

        run.home = home
        return run

    def cache_sign_in(self, home: Path, relative: str, content: str = "stored-token\n") -> None:
        path = home / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)

    @pytest.mark.parametrize("name", ["MOTHERDUCK_TOKEN", "motherduck_token"])
    def test_token_in_either_environment_variable(self, run_doctor, name):
        self.cache_sign_in(run_doctor.home, ".duckdb/motherduck_token")
        out = run_doctor(**{name: "env-token"})
        assert "MotherDuck auth: token (env)." in out
        assert "no token" not in out

    def test_token_in_the_connection_string(self, run_doctor):
        out = run_doctor(warehouse="md:analytics?motherduck_token=abc")
        assert "MotherDuck auth: token (connection string)." in out

    def test_blank_environment_variable_is_not_a_token(self, run_doctor):
        out = run_doctor(MOTHERDUCK_TOKEN="   ")
        assert "MotherDuck auth: not configured. Export MOTHERDUCK_TOKEN" in out

    def test_nothing_configured_points_at_the_token_not_the_browser(self, run_doctor):
        self.cache_sign_in(run_doctor.home, ".duckdb/motherduck_token", content="")
        out = run_doctor()
        assert "MotherDuck auth: not configured. Export MOTHERDUCK_TOKEN" in out
        assert "browser OAuth" not in out
        assert "ATTACH" not in out

    @pytest.mark.parametrize("cached", [".duckdb/motherduck_token", ".duckdb/stored_tokens"])
    def test_upgrade_cached_sign_in_alone_is_reported_as_not_enough(self, run_doctor, cached):
        # Before #490 doctor reported these files as "OAuth (cached session)",
        # and the docs since v0.1.2 sent MotherDuck users to sign in that way.
        self.cache_sign_in(run_doctor.home, cached)
        out = run_doctor()
        assert "OAuth (cached session)" not in out
        assert f"MotherDuck auth: no token. The sign-in cached at ~/{cached} is not enough" in out
        assert "Export MOTHERDUCK_TOKEN and run again." in out


class TestWarehouseDirectoryCheck:
    """`tycoon doctor` warns when the directory of the dbt target's DuckDB file is missing (#736).

    Doctor reads the project from the working directory when it starts, so each
    test runs the installed `tycoon` binary in a real project built by the shared
    factory, with a real `profiles.yml`. Nothing here reaches MotherDuck.
    """

    @pytest.fixture
    def run_doctor(self, tmp_path: Path):
        binary = shutil.which("tycoon")
        if not binary:
            pytest.skip("`tycoon` binary not on PATH. Run via `uv run pytest`.")
        home = tmp_path / "home"
        home.mkdir()
        root = make_tycoon_project(tmp_path / "project")
        shutil.rmtree(root / "data")
        (root / "dbt" / "dbt_project.yml").write_text(yaml.dump({"name": "fx", "profile": "fx", "version": "1"}))

        def run(path: str | None, adapter: str = "duckdb", profiles_yml: bytes | None = None) -> str:
            output: dict = {"type": adapter}
            if path is not None:
                output["path"] = path
            profiles = {"fx": {"target": "dev", "outputs": {"dev": output}}}
            (root / "dbt" / "profiles.yml").write_bytes(profiles_yml or yaml.dump(profiles).encode())
            env = {k: v for k, v in os.environ.items() if k.lower() not in {"motherduck_token", "dbt_profiles_dir"}}
            env.update(HOME=str(home), COLUMNS="400")
            result = subprocess.run(
                [binary, "doctor"], cwd=root, env=env, capture_output=True, text=True, timeout=120, check=False
            )
            assert "Traceback" not in result.stdout + result.stderr
            assert result.returncode == 0
            return " ".join((result.stdout + result.stderr).split())

        run.root = root
        return run

    def test_missing_directory_is_named_with_the_way_to_create_it(self, run_doctor):
        out = run_doctor("../data/fx.duckdb")
        data_dir = run_doctor.root / "data"
        assert "Warehouse directory:" in out
        assert str(data_dir) in out
        assert "does not exist" in out
        assert "`tycoon data transform run` creates it" in out
        assert "mkdir -p" in out
        assert not data_dir.exists()

    def test_existing_directory_is_quiet(self, run_doctor):
        (run_doctor.root / "data").mkdir()
        assert "Warehouse directory" not in run_doctor("../data/fx.duckdb")

    @pytest.mark.parametrize(
        "path", ["md:fx", "motherduck:fx", ":memory:", "s3://bucket/fx.duckdb", "{{ env_var('FX_DB') }}", None]
    )
    def test_targets_without_a_local_file_are_skipped(self, run_doctor, path):
        assert "Warehouse directory" not in run_doctor(path)

    @pytest.mark.parametrize(
        "profiles_yml",
        [
            b"fx: {target: dev, outputs: {dev: {type: duckdb, path: \xff}}}\n",
            b"fx: {target: [dev], outputs: {dev: {type: duckdb, path: ../x/a.db}}}\n",
            b"fx: {target: dev, outputs: {dev: {type: duckdb, path: '~nosuchuser/a.duckdb'}}}\n",
        ],
        ids=["non_utf8", "list_target", "unknown_user"],
    )
    def test_unreadable_or_odd_profile_never_breaks_doctor(self, run_doctor, profiles_yml):
        out = run_doctor("unused", profiles_yml=profiles_yml)
        assert "All checks complete." in out

    def test_non_duckdb_target_is_skipped(self, run_doctor):
        assert "Warehouse directory" not in run_doctor("../data/fx.duckdb", adapter="postgres")


class TestPythonVersionCheck:
    """`_check_python_version` enforces the supported interpreter range
    (>=3.12,<3.14), the blind spot that hid #55 until `transform run` failed."""

    def test_supported_version_passes(self, capsys):
        from tycoon.commands import doctor

        doctor._check_python_version((3, 13))
        out = capsys.readouterr().out
        assert "Python 3.13 is in the supported range" in out

    def test_lower_bound_inclusive(self, capsys):
        from tycoon.commands import doctor

        doctor._check_python_version((3, 12))
        out = capsys.readouterr().out
        assert "supported range" in out

    def test_too_old_errors(self, capsys):
        from tycoon.commands import doctor

        doctor._check_python_version((3, 11))
        captured = capsys.readouterr()
        assert "too old" in (captured.out + captured.err)

    def test_too_new_errors_with_dbt_context(self, capsys):
        from tycoon.commands import doctor

        doctor._check_python_version((3, 14))
        captured = capsys.readouterr()
        combined = captured.out + captured.err
        assert "too new" in combined
        # The remediation points at the managed-venv direction (#57).
        assert "tycoon setup --python 3.13" in " ".join(combined.split())

    def test_defaults_to_running_interpreter(self, capsys):
        """With no argument it inspects the live interpreter — and since the
        test suite runs on a supported interpreter, it should pass."""
        from tycoon.commands import doctor

        doctor._check_python_version()
        out = capsys.readouterr().out
        assert "supported range" in out


class TestProjectVenvCheck:
    """`_check_project_venv` (gh-265) reports plainly whether this project
    has picked up its own `.venv` (gh-262+) and whether tycoon is actually
    running from it, a runtime filesystem fact, not a schema field."""

    def _patch_config(self, monkeypatch, tmp_path):
        from tycoon.commands import doctor
        from tycoon.config import TycoonConfig

        (tmp_path / "pyproject.toml").write_text('[project]\nname = "test"\n')
        cfg = TycoonConfig(project_root=tmp_path)
        monkeypatch.setattr(doctor, "config", cfg)
        return cfg

    def test_reports_success_when_running_from_project_venv(self, monkeypatch, tmp_path, capsys):
        import sys

        from tycoon.commands import doctor

        self._patch_config(monkeypatch, tmp_path)
        venv = tmp_path / ".venv"
        venv.mkdir()
        monkeypatch.setattr(sys, "prefix", str(venv.resolve()))

        doctor._check_project_venv()
        out = capsys.readouterr().out
        assert "using its own .venv" in out

    def test_warns_when_venv_exists_but_tycoon_not_running_from_it(self, monkeypatch, tmp_path, capsys):
        """Review must-fix: the old check was "`.venv` exists", not "tycoon
        is executing from this project's `.venv`" (the actual gh-265
        premise). A `.venv` with tycoon installed in it (just not the one
        currently running) used to report OK while tycoon kept running from
        the ambient interpreter, with no warning before the next
        catalog-source run failed "not installed" (gh-263)."""
        import sys

        from tycoon.commands import doctor

        self._patch_config(monkeypatch, tmp_path)
        venv = tmp_path / ".venv"
        (venv / "bin").mkdir(parents=True)
        (venv / "bin" / "tycoon").touch()
        # The running interpreter is NOT this project's `.venv`, a
        # different path entirely, same as the real ambient-interpreter case.
        monkeypatch.setattr(sys, "prefix", str((tmp_path / "somewhere-else").resolve()))
        # Rich wraps at the detected width, and the wrap point moves with
        # the tmp_path length, so even a short phrase like "running from"
        # can straddle a line break (it did, once pytest's numbered tmp
        # dir grew a digit). No post-hoc normalization survives both
        # mid-word and word-boundary wraps, so make the console wide
        # enough that nothing wraps: Rich re-reads COLUMNS per render.
        monkeypatch.setenv("COLUMNS", "500")

        doctor._check_project_venv()
        captured = capsys.readouterr()
        combined = captured.out + captured.err
        assert ".venv" in combined
        assert "running from" in combined
        assert "activate" in combined.lower()

    def test_windows_venv_with_tycoon_exe_is_not_called_tycoon_free(self, monkeypatch, tmp_path, capsys):
        """gh-392 review: a Windows .venv keeps tycoon at `Scripts/tycoon.exe`,
        not `bin/tycoon`. Only checking `bin/` told such a .venv it had no
        tycoon in it; it should get the activate/run advice instead."""
        import sys

        from tycoon.commands import doctor

        self._patch_config(monkeypatch, tmp_path)
        venv = tmp_path / ".venv"
        (venv / "Scripts").mkdir(parents=True)
        (venv / "Scripts" / "tycoon.exe").touch()
        (venv / "Scripts" / "python.exe").touch()
        (venv / "pyvenv.cfg").write_text("home = C:\\Python313\n")
        monkeypatch.setattr(sys, "prefix", str((tmp_path / "somewhere-else").resolve()))
        monkeypatch.setenv("COLUMNS", "500")

        doctor._check_project_venv()
        captured = capsys.readouterr()
        combined = " ".join((captured.out + captured.err).split())
        assert "no tycoon in it" not in combined
        assert "no tycoon installed in it" not in combined
        assert str(venv / "Scripts" / "tycoon.exe") in combined
        assert str(venv / "Scripts" / "activate") in combined

    def test_warns_when_venv_exists_but_empty_or_broken(self, monkeypatch, tmp_path, capsys):
        """gh-265 re-review: an empty `.venv` (a failed/partial setup, or
        `tycoon setup` leaving one beside an existing pyproject.toml,
        gh-262 review) has no `bin/tycoon` to activate or run, so the
        advice can't be "activate it". Points at rebuilding it instead."""
        import sys

        from tycoon.commands import doctor

        self._patch_config(monkeypatch, tmp_path)
        venv = tmp_path / ".venv"
        venv.mkdir()
        monkeypatch.setattr(sys, "prefix", str((tmp_path / "somewhere-else").resolve()))

        doctor._check_project_venv()
        captured = capsys.readouterr()
        combined = " ".join((captured.out + captured.err).split())
        assert "no tycoon installed in it" in combined
        assert "tycoon setup --force" in combined
        assert "activate" not in combined.lower()

    def _real_venv_without_tycoon(self, tmp_path):
        """A working venv built by the stdlib, the same shape uv leaves behind."""
        import subprocess
        import sys

        venv = tmp_path / ".venv"
        result = subprocess.run(
            [sys.executable, "-m", "venv", "--without-pip", str(venv)], capture_output=True, text=True
        )
        if result.returncode != 0:
            pytest.skip(f"could not build a venv here: {result.stderr.strip()}")
        return venv

    def test_healthy_venv_without_tycoon_is_the_shared_model(self, monkeypatch, tmp_path, capsys):
        """gh-392: a working .venv that just doesn't contain tycoon (tycoon
        installed as a uv tool, the pre-0.2.2 model) was reported "empty or
        broken" with `tycoon setup --force` as the fix, which re-resolves
        every dependency in the project. Built-in sources and dbt keep
        working from the tool install, but catalog sources don't: their
        requirements get `uv add`-ed into the .venv while tycoon imports them
        in-process from the tool env (gh-263), so the message must not say
        the setup "still works"."""
        import sys

        from tycoon.commands import doctor

        self._patch_config(monkeypatch, tmp_path)
        self._real_venv_without_tycoon(tmp_path)
        monkeypatch.setattr(sys, "prefix", str((tmp_path / "uv-tool-env").resolve()))
        monkeypatch.setenv("COLUMNS", "500")

        doctor._check_project_venv()
        captured = capsys.readouterr()
        combined = " ".join((captured.out + captured.err).split())
        assert "empty or broken" not in combined
        assert "setup --force" not in combined
        assert "still works" not in combined
        assert "Built-in sources and dbt keep working" in combined
        assert "catalog sources need tycoon in this .venv" in combined
        assert "uv add database-tycoon" in combined
        assert "pins" in combined

    def test_healthy_venv_without_pyproject_suggests_installing_into_it(self, monkeypatch, tmp_path, capsys):
        """A hand-made .venv with no pyproject.toml can't take `uv add`, and
        `uv sync` would remove whatever was installed into it by hand."""
        import sys

        from tycoon.commands import doctor
        from tycoon.config import TycoonConfig

        monkeypatch.setattr(doctor, "config", TycoonConfig(project_root=tmp_path))
        venv = self._real_venv_without_tycoon(tmp_path)
        monkeypatch.setattr(sys, "prefix", str((tmp_path / "uv-tool-env").resolve()))
        monkeypatch.setenv("COLUMNS", "500")

        doctor._check_project_venv()
        captured = capsys.readouterr()
        combined = " ".join((captured.out + captured.err).split())
        assert "empty or broken" not in combined
        assert f"uv pip install --python {venv} database-tycoon" in combined

    def _venv_on(self, tmp_path, cfg_line):
        """A venv whose interpreter is present and whose pyvenv.cfg holds ``cfg_line``."""
        venv = tmp_path / ".venv"
        (venv / "bin").mkdir(parents=True)
        (venv / "bin" / "python").touch()
        (venv / "pyvenv.cfg").write_text(f"home = /usr/bin\n{cfg_line}\n")
        return venv

    @pytest.mark.parametrize(
        ("cfg_line", "label"),
        [
            ("version_info = 3.11.13", "3.11"),
            ("version_info = 3.14.6", "3.14"),
            ("version = 3.11.9", "3.11"),
        ],
    )
    def test_venv_on_unsupported_python_points_at_setup(self, monkeypatch, tmp_path, capsys, cfg_line, label):
        """gh-524: `uv add database-tycoon` can't resolve in a .venv on 3.11
        or 3.14, so the advice has to be a rebuild on a supported Python. uv
        writes `version_info` to pyvenv.cfg, the stdlib venv writes `version`."""
        import sys

        from tycoon.commands import doctor

        self._patch_config(monkeypatch, tmp_path)
        venv = self._venv_on(tmp_path, cfg_line)
        monkeypatch.setattr(sys, "prefix", str((tmp_path / "uv-tool-env").resolve()))
        monkeypatch.setenv("COLUMNS", "500")

        doctor._check_project_venv()
        captured = capsys.readouterr()
        combined = " ".join((captured.out + captured.err).split())
        assert f"{venv} is on Python {label}, outside tycoon's supported range (>=3.12,<3.14)" in combined
        assert "tycoon setup --python 3.13 --force" in combined
        assert "uv add database-tycoon" not in combined
        assert "uv pip install" not in combined
        assert "empty or broken" not in combined

    @pytest.mark.parametrize("cfg_line", ["version_info = 3.12.0", "version_info = 3.13.4", "version_info = soon", ""])
    def test_venv_on_supported_or_unknown_python_keeps_the_install_advice(
        self, monkeypatch, tmp_path, capsys, cfg_line
    ):
        """A pyvenv.cfg that names a supported Python, or none doctor can read, changes nothing."""
        import sys

        from tycoon.commands import doctor

        self._patch_config(monkeypatch, tmp_path)
        self._venv_on(tmp_path, cfg_line)
        monkeypatch.setattr(sys, "prefix", str((tmp_path / "uv-tool-env").resolve()))
        monkeypatch.setenv("COLUMNS", "500")

        doctor._check_project_venv()
        captured = capsys.readouterr()
        combined = " ".join((captured.out + captured.err).split())
        assert "uv add database-tycoon" in combined
        assert "outside tycoon's supported range" not in combined
        assert "tycoon setup" not in combined

    @pytest.mark.parametrize("shape", ["plain_file", "dangling_symlink", "no_interpreter"])
    def test_unusable_venv_is_still_broken(self, monkeypatch, tmp_path, capsys, shape):
        """Only a .venv that can't run Python keeps the rebuild advice."""
        import sys

        from tycoon.commands import doctor

        self._patch_config(monkeypatch, tmp_path)
        venv = tmp_path / ".venv"
        if shape == "plain_file":
            venv.write_text("")
        elif shape == "dangling_symlink":
            venv = self._real_venv_without_tycoon(tmp_path)
            scripts_python = venv / "Scripts" / "python.exe"
            python = scripts_python if scripts_python.exists() else venv / "bin" / "python"
            python.unlink()
            python.symlink_to(tmp_path / "deleted-interpreter")
        else:
            venv.mkdir()
            (venv / "pyvenv.cfg").write_text("home = /nowhere\n")
        monkeypatch.setattr(sys, "prefix", str((tmp_path / "uv-tool-env").resolve()))
        monkeypatch.setenv("COLUMNS", "500")

        doctor._check_project_venv()
        captured = capsys.readouterr()
        combined = " ".join((captured.out + captured.err).split())
        assert "empty or broken" in combined
        assert "tycoon setup --force" in combined

    def test_warns_when_venv_missing(self, monkeypatch, tmp_path, capsys):
        from tycoon.commands import doctor

        self._patch_config(monkeypatch, tmp_path)

        doctor._check_project_venv()
        captured = capsys.readouterr()
        combined = " ".join((captured.out + captured.err).split())
        assert "doesn't have its own .venv yet" in combined
        assert "tycoon setup" in combined

    def test_doctor_cmd_skips_venv_check_outside_project(self, cli_runner, tmp_path, monkeypatch):
        """Should-fix: outside any project this used to warn 'run tycoon
        setup' right above a 'tycoon.yml not found, run tycoon init' panel.
        `setup` itself refuses without a tycoon.yml, so the first piece of
        advice was a dead end. Gated behind `config.has_project_file`, same
        as the stack checks below it."""
        monkeypatch.chdir(tmp_path)
        result = cli_runner.invoke(app, ["doctor"])

        assert "doesn't have its own .venv yet" not in (result.stdout + (result.stderr or ""))


class TestDoctorObservabilityCheck:
    """`_check_observability` reports capture-hook health."""

    def _patch_config(self, monkeypatch, tmp_path):
        from tycoon.commands import doctor
        from tycoon.config import TycoonConfig

        (tmp_path / "pyproject.toml").write_text('[project]\nname = "test"\n')
        (tmp_path / "tycoon.yml").write_text("name: test\nsources: {}\n")
        cfg = TycoonConfig(project_root=tmp_path)
        monkeypatch.setattr(doctor, "config", cfg)
        return cfg

    def test_no_metadata_db_reports_hint(self, monkeypatch, tmp_path, capsys):
        from tycoon.commands import doctor

        self._patch_config(monkeypatch, tmp_path)
        doctor._check_observability()
        out = capsys.readouterr().out
        assert "metadata DB not yet created" in out

    def test_empty_metadata_db_reports_hint(self, monkeypatch, tmp_path, capsys):
        import duckdb

        from tycoon.commands import doctor
        from tycoon.observability import ensure_schema, metadata_db_path

        cfg = self._patch_config(monkeypatch, tmp_path)
        meta = metadata_db_path(cfg.root)
        ensure_schema(meta)
        duckdb.connect(str(meta)).close()  # ensure file exists after schema call

        doctor._check_observability()
        out = capsys.readouterr().out
        assert "no runs captured yet" in out

    def test_populated_metadata_db_reports_counts(self, monkeypatch, tmp_path, capsys):
        from datetime import datetime

        import duckdb

        from tycoon.commands import doctor
        from tycoon.observability import ensure_schema, metadata_db_path

        cfg = self._patch_config(monkeypatch, tmp_path)
        meta = metadata_db_path(cfg.root)
        ensure_schema(meta)

        now = datetime.now(tz=UTC)
        con = duckdb.connect(str(meta))
        try:
            con.execute(
                "INSERT INTO dlt_runs VALUES (?, ?, ?, ?, ?, ?)",
                ["s", "load-1", 0, now, "h", now],
            )
            con.execute(
                "INSERT INTO dbt_runs VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                ["inv-1", "build", now, 1.0, True, 1, 0, 0, 0, "1.9.0", "dev", now],
            )
        finally:
            con.close()

        doctor._check_observability()
        out = capsys.readouterr().out
        assert "1 dlt load(s)" in out
        assert "1 dbt run(s)" in out
        # Terminal wrapping may split the command hint across lines
        normalized = " ".join(out.split())
        assert "tycoon data history" in normalized


class TestDoctorLayerCoverage:
    """`_check_layer_coverage` reports source -> staging-model coverage."""

    def _patch_config(self, monkeypatch, tmp_path, *, sources_yaml: str, transformation: str = "dbt"):
        import yaml

        from tycoon.commands import doctor
        from tycoon.config import TycoonConfig

        (tmp_path / "pyproject.toml").write_text('[project]\nname = "test"\n')
        body = {
            "name": "test",
            "stack": {"transformation": transformation},
            "sources": yaml.safe_load(sources_yaml) or {},
        }
        (tmp_path / "tycoon.yml").write_text(yaml.dump(body))
        cfg = TycoonConfig(project_root=tmp_path)
        monkeypatch.setattr(doctor, "config", cfg)
        return cfg

    def _write_manifest(self, dbt_dir, nodes, *, sources=None):
        import json

        target = dbt_dir / "target"
        target.mkdir(parents=True, exist_ok=True)
        payload = {"nodes": nodes}
        if sources is not None:
            payload["sources"] = sources
        (target / "manifest.json").write_text(json.dumps(payload))

    def test_silent_when_transformation_none(self, monkeypatch, tmp_path, capsys):
        from tycoon.commands import doctor

        self._patch_config(
            monkeypatch,
            tmp_path,
            sources_yaml="pokeapi:\n  type: rest_api\n  schema: raw_pokeapi\n  config: {}\n",
            transformation="none",
        )
        doctor._check_layer_coverage()
        out = capsys.readouterr().out
        assert out == ""  # nothing should be emitted

    def test_silent_when_no_sources(self, monkeypatch, tmp_path, capsys):
        from tycoon.commands import doctor

        self._patch_config(monkeypatch, tmp_path, sources_yaml="{}")
        doctor._check_layer_coverage()
        assert capsys.readouterr().out == ""

    def test_silent_when_no_manifest(self, monkeypatch, tmp_path, capsys):
        """Don't double-report — other rows already nudge toward dbt compile."""
        from tycoon.commands import doctor

        self._patch_config(
            monkeypatch,
            tmp_path,
            sources_yaml="pokeapi:\n  type: rest_api\n  schema: raw_pokeapi\n  config: {}\n",
        )
        doctor._check_layer_coverage()
        assert capsys.readouterr().out == ""

    def test_reports_success_when_every_source_has_staging(self, monkeypatch, tmp_path, capsys):
        from tycoon.commands import doctor

        cfg = self._patch_config(
            monkeypatch,
            tmp_path,
            sources_yaml="pokeapi:\n  type: rest_api\n  schema: raw_pokeapi\n  config: {}\n",
        )
        self._write_manifest(
            cfg.dbt_project_dir,
            {
                "model.p.stg_pokeapi__pokemon": {
                    "resource_type": "model",
                    "name": "stg_pokeapi__pokemon",
                    "schema": "main",
                    "original_file_path": "models/staging/stg_pokeapi__pokemon.sql",
                    "config": {"meta": {}},
                }
            },
        )
        doctor._check_layer_coverage()
        out = capsys.readouterr().out
        assert "every source" in out
        assert "1" in out

    def test_warns_when_source_has_no_staging(self, monkeypatch, tmp_path, capsys):
        from tycoon.commands import doctor

        cfg = self._patch_config(
            monkeypatch,
            tmp_path,
            sources_yaml=(
                "pokeapi:\n  type: rest_api\n  schema: raw_pokeapi\n  config: {}\n"
                "orphan:\n  type: rest_api\n  schema: raw_orphan\n  config: {}\n"
            ),
        )
        self._write_manifest(
            cfg.dbt_project_dir,
            {
                "model.p.stg_pokeapi__pokemon": {
                    "resource_type": "model",
                    "name": "stg_pokeapi__pokemon",
                    "schema": "main",
                    "original_file_path": "models/staging/stg_pokeapi__pokemon.sql",
                    "config": {"meta": {}},
                }
            },
        )
        doctor._check_layer_coverage()
        out = capsys.readouterr().out
        assert "orphan" in out
        assert "pokeapi" not in out.replace("stg_pokeapi", "")  # only the unsourced one

    def test_follows_manifest_source_dependencies_for_name_and_schema(self, monkeypatch, tmp_path, capsys):
        from tycoon.commands import doctor

        cfg = self._patch_config(
            monkeypatch,
            tmp_path,
            sources_yaml=(
                "files:\n  type: filesystem\n  schema: raw_files\n  config: {}\n"
                "stripe:\n  type: sql_database\n  schema: raw_stripe\n  config: {}\n"
            ),
        )
        self._write_manifest(
            cfg.dbt_project_dir,
            {
                "model.p.stg_widgets": {
                    "resource_type": "model",
                    "name": "stg_widgets",
                    "schema": "main",
                    "original_file_path": "models/staging/stg_widgets.sql",
                    "config": {"meta": {}},
                    "depends_on": {"nodes": ["source.p.files.files"]},
                },
                "model.p.stg_stripe__charges": {
                    "resource_type": "model",
                    "name": "stg_stripe__charges",
                    "schema": "main",
                    "original_file_path": "models/staging/stg_stripe__charges.sql",
                    "config": {"meta": {}},
                    "depends_on": {"nodes": ["source.p.raw_stripe.charges"]},
                },
            },
            sources={
                "source.p.files.files": {
                    "source_name": "files",
                    "name": "files",
                    "schema": "raw_files",
                },
                "source.p.raw_stripe.charges": {
                    "source_name": "raw_stripe",
                    "name": "charges",
                    "schema": "raw_stripe",
                },
            },
        )
        doctor._check_layer_coverage()
        out = capsys.readouterr().out
        assert "every source" in out
        assert "2" in out

    def test_warns_when_source_dependency_does_not_match_unrelated_source(self, monkeypatch, tmp_path, capsys):
        from tycoon.commands import doctor

        cfg = self._patch_config(
            monkeypatch,
            tmp_path,
            sources_yaml=(
                "files:\n  type: filesystem\n  schema: raw_files\n  config: {}\n"
                "widgets:\n  type: rest_api\n  schema: raw_widgets\n  config: {}\n"
            ),
        )
        self._write_manifest(
            cfg.dbt_project_dir,
            {
                "model.p.stg_widgets": {
                    "resource_type": "model",
                    "name": "stg_widgets",
                    "schema": "main",
                    "original_file_path": "models/staging/stg_widgets.sql",
                    "config": {"meta": {}},
                    "depends_on": {"nodes": ["source.p.files.files"]},
                },
            },
            sources={
                "source.p.files.files": {
                    "source_name": "files",
                    "name": "files",
                    "schema": "raw_files",
                },
            },
        )
        doctor._check_layer_coverage()
        out = capsys.readouterr().out
        assert "widgets" in out
        assert "files" not in out
