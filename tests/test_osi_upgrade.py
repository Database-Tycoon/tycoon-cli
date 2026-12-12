"""gh-535: upgrading an OSI v0.1.1 file to the Apache Ossie format."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import duckdb
import pytest
import yaml

from tycoon.scaffolding.osi_generator import OSI_VERSION, SENTINEL_LINE, validate_osi_yaml
from tycoon.scaffolding.osi_upgrade import (
    OsiUpgradeError,
    count_comment_lines,
    legacy_message,
    upgrade_osi_document,
    upgrade_osi_file,
)

_EXPR = {"dialects": [{"dialect": "ANSI_SQL", "expression": "SUM(mart_orders.total)"}]}

LEGACY = {
    "version": "0.1.1",
    "dialects": ["ANSI_SQL"],
    "vendors": ["OMNI"],
    "semantic_model": [
        {
            "name": "shop",
            "datasets": [
                {
                    "name": "mart_orders",
                    "source": "main.mart_orders",
                    "fields": [
                        {
                            "name": "total",
                            "expression": {"dialects": [{"dialect": "ANSI_SQL", "expression": "total"}]},
                            "custom_extensions": [{"vendor_name": "OMNI", "data": json.dumps({"format": "usd"})}],
                        }
                    ],
                },
                {"name": "dim_customer", "source": "main.dim_customer"},
            ],
            "metrics": [{"name": "revenue", "expression": _EXPR}],
            "relationships": [
                {
                    "name": "orders_to_customer",
                    "from": "mart_orders",
                    "to": "dim_customer",
                    "from_columns": ["customer_id"],
                    "to_columns": ["id"],
                }
            ],
        }
    ],
}


def _write(path: Path, body: dict, *, sentinel: bool = False, extra: str = "") -> Path:
    header = SENTINEL_LINE + "\n" if sentinel else ""
    path.write_text(header + extra + yaml.dump(body, sort_keys=False))
    return path


class TestUpgradeDocument:
    def test_lifts_the_model_and_keeps_metrics_and_relationships(self):
        doc = upgrade_osi_document(LEGACY)
        assert doc["version"] == OSI_VERSION
        assert "semantic_model" not in doc
        assert "dialects" not in doc and "vendors" not in doc
        assert doc["metrics"] == LEGACY["semantic_model"][0]["metrics"]
        assert doc["relationships"] == LEGACY["semantic_model"][0]["relationships"]

    def test_custom_extensions_become_nonportable_objects(self):
        field = upgrade_osi_document(LEGACY)["datasets"][0]["fields"][0]
        assert "custom_extensions" not in field
        assert field["nonportable_extensions"] == [{"vendor_name": "OMNI", "data": {"format": "usd"}}]

    def test_ai_context_is_kept_as_written(self):
        context = {"instructions": "Use for revenue.", "custom_extensions": "not an OSI extension", "data": [1]}
        body = {"version": "0.1.1", "semantic_model": [{"name": "a", "ai_context": context}]}
        doc = upgrade_osi_document(body)
        assert doc["ai_context"] == context

    def test_existing_nonportable_extensions_are_kept_as_written(self):
        extensions = [{"vendor_name": "X", "data": {"custom_extensions": "vendor data", "n": 1}}]
        body = {"version": "0.1.1", "semantic_model": [{"name": "a", "nonportable_extensions": extensions}]}
        doc = upgrade_osi_document(body)
        assert doc["nonportable_extensions"] == extensions

    def test_refuses_extension_keys_v011_does_not_allow(self):
        ext = {"vendor_name": "X", "data": "{}", "note": "kept by hand"}
        body = {"version": "0.1.1", "semantic_model": [{"name": "a", "custom_extensions": [ext]}]}
        with pytest.raises(OsiUpgradeError, match="note, which a v0.1.1 extension"):
            upgrade_osi_document(body)

    def test_refuses_root_keys_v011_does_not_allow(self):
        body = {"version": "0.1.1", "semantic_model": [{"name": "a"}], "metrics": [{"name": "m"}]}
        with pytest.raises(OsiUpgradeError, match="metrics at the top level"):
            upgrade_osi_document(body)

    def test_keeps_accepting_dialects_and_vendors(self):
        body = {"version": "0.1.1", "dialects": ["ANSI_SQL"], "vendors": ["OMNI"], "semantic_model": [{"name": "a"}]}
        doc = upgrade_osi_document(body)
        assert "dialects" not in doc and "vendors" not in doc

    @pytest.mark.parametrize("models", [[], [{"name": "a"}, {"name": "b"}]])
    def test_refuses_anything_but_one_model(self, models):
        with pytest.raises(OsiUpgradeError, match="exactly one"):
            upgrade_osi_document({"version": "0.1.1", "semantic_model": models})

    def test_refuses_extension_data_that_is_not_an_object(self):
        body = {
            "version": "0.1.1",
            "semantic_model": [{"name": "a", "custom_extensions": [{"vendor_name": "X", "data": "[1]"}]}],
        }
        with pytest.raises(OsiUpgradeError, match="JSON object"):
            upgrade_osi_document(body)

    def test_refuses_both_extension_lists_on_one_node(self):
        field = {
            "name": "total",
            "nonportable_extensions": [{"vendor_name": "A", "data": {}}],
            "custom_extensions": [{"vendor_name": "B", "data": "{}"}],
        }
        body = {"version": "0.1.1", "semantic_model": [{"name": "a", "fields": [field]}]}
        with pytest.raises(OsiUpgradeError, match="both custom_extensions and nonportable_extensions"):
            upgrade_osi_document(body)

    @pytest.mark.parametrize("value", [42, False, "OMNI", {"vendor_name": "X"}])
    def test_refuses_custom_extensions_that_are_not_a_list(self, value):
        body = {"version": "0.1.1", "semantic_model": [{"name": "a", "custom_extensions": value}]}
        with pytest.raises(OsiUpgradeError, match="must be a list"):
            upgrade_osi_document(body)

    def test_empty_custom_extensions_become_an_empty_list(self):
        body = {"version": "0.1.1", "semantic_model": [{"name": "a", "custom_extensions": None}]}
        assert upgrade_osi_document(body)["nonportable_extensions"] == []


class TestCommandHints:
    def test_legacy_message_names_the_file_it_checked(self, tmp_path):
        path = _write(tmp_path / "my osi.yaml", LEGACY)
        assert f"tycoon semantics upgrade --force --path '{path}'" in legacy_message(path)

    def test_legacy_message_for_a_sentineled_file_names_the_scaffold_target(self, tmp_path):
        path = _write(tmp_path / "osi.yaml", LEGACY, sentinel=True)
        assert f"tycoon semantics scaffold --out {path}" in legacy_message(path)


class TestCommentCount:
    def test_counts_inline_and_full_line_comments(self):
        assert count_comment_lines("# top\nname: shop  # owned by finance\n") == 2

    def test_ignores_a_hash_inside_scalars(self):
        text = 'a: "x # y"\nb: |\n  # a markdown heading\n  text\nc: x#y\n'
        assert count_comment_lines(text) == 0


class TestUpgradeFile:
    def test_upgraded_file_validates_and_the_original_is_backed_up(self, tmp_path):
        path = _write(tmp_path / "osi.yaml", LEGACY)
        original = path.read_text()
        result = upgrade_osi_file(path)
        assert result is not None and result.comments_dropped == 0
        assert validate_osi_yaml(path) == []
        assert (tmp_path / "osi.yaml.bak").read_text() == original

    def test_counts_inline_comments_and_keeps_non_ascii_text(self, tmp_path):
        path = tmp_path / "osi.yaml"
        path.write_text(
            "version: 0.1.1\n"
            "semantic_model:\n"
            "- name: shop  # owned by finance\n"
            '  description: "Café sales"\n'
            "  datasets:\n"
            "  - name: d\n"
            "    source: a.b.c\n",
            encoding="utf-8",
        )
        result = upgrade_osi_file(path)
        assert result is not None and result.comments_dropped == 1
        text = path.read_text(encoding="utf-8")
        assert "Café sales" in text
        assert "\\x" not in text

    def test_current_file_is_left_alone(self, tmp_path):
        path = _write(tmp_path / "osi.yaml", upgrade_osi_document(LEGACY))
        before = path.read_text()
        assert upgrade_osi_file(path) is None
        assert path.read_text() == before
        assert not (tmp_path / "osi.yaml.bak").exists()

    def test_failed_upgrade_writes_nothing(self, tmp_path):
        body = {"version": "0.1.1", "semantic_model": [{"name": "a"}, {"name": "b"}]}
        path = _write(tmp_path / "osi.yaml", body)
        before = path.read_text()
        with pytest.raises(OsiUpgradeError):
            upgrade_osi_file(path)
        assert path.read_text() == before
        assert not (tmp_path / "osi.yaml.bak").exists()

    def test_a_failed_write_leaves_the_original_whole_and_no_backup(self, tmp_path, monkeypatch):
        path = _write(tmp_path / "osi.yaml", LEGACY)
        before = path.read_text()

        def disk_full(src, dst):
            raise OSError(28, "No space left on device")

        monkeypatch.setattr("tycoon.scaffolding.osi_upgrade.os.replace", disk_full)
        with pytest.raises(OSError, match="No space"):
            upgrade_osi_file(path)
        assert path.read_text() == before
        assert sorted(p.name for p in tmp_path.iterdir()) == ["osi.yaml"]

    def test_a_failed_backup_leaves_no_partial_backup(self, tmp_path, monkeypatch):
        path = _write(tmp_path / "osi.yaml", LEGACY)
        before = path.read_text()

        def disk_full(source, handle):
            handle.write(b"partial")
            raise OSError(28, "No space left on device")

        monkeypatch.setattr("tycoon.scaffolding.osi_upgrade.shutil.copyfileobj", disk_full)
        with pytest.raises(OSError, match="No space"):
            upgrade_osi_file(path)
        assert path.read_text() == before
        assert sorted(p.name for p in tmp_path.iterdir()) == ["osi.yaml"]

    def test_the_backup_is_never_more_readable_than_the_original(self, tmp_path, monkeypatch):
        path = _write(tmp_path / "osi.yaml", LEGACY)
        path.chmod(0o600)
        modes = []
        real_copy = shutil.copyfileobj

        def copy_and_record(source, handle):
            modes.append(os.fstat(handle.fileno()).st_mode & 0o777)
            real_copy(source, handle)

        monkeypatch.setattr("tycoon.scaffolding.osi_upgrade.shutil.copyfileobj", copy_and_record)
        upgrade_osi_file(path)
        assert modes == [0o600]
        assert (tmp_path / "osi.yaml.bak").stat().st_mode & 0o777 == 0o600

    def test_a_backup_made_meanwhile_is_not_overwritten(self, tmp_path, monkeypatch):
        path = _write(tmp_path / "osi.yaml", LEGACY)
        before = path.read_text()
        real_dump = yaml.dump

        def another_upgrade_backs_up_first(*args, **kwargs):
            (tmp_path / "osi.yaml.bak").write_text("the other run's backup\n")
            return real_dump(*args, **kwargs)

        monkeypatch.setattr("tycoon.scaffolding.osi_upgrade.yaml.dump", another_upgrade_backs_up_first)
        with pytest.raises(OsiUpgradeError, match="already exists"):
            upgrade_osi_file(path)
        assert path.read_text() == before
        assert (tmp_path / "osi.yaml.bak").read_text() == "the other run's backup\n"

    def test_never_overwrites_an_existing_backup(self, tmp_path):
        path = _write(tmp_path / "osi.yaml", LEGACY)
        (tmp_path / "osi.yaml.bak").write_text("mine\n")
        before = path.read_text()
        with pytest.raises(OsiUpgradeError, match="already exists"):
            upgrade_osi_file(path)
        assert path.read_text() == before
        assert (tmp_path / "osi.yaml.bak").read_text() == "mine\n"


def _flat(output: str) -> str:
    return " ".join(output.split())


class TestCommands:
    @pytest.fixture
    def project(self, tmp_path, monkeypatch):
        from tycoon.config import TycoonConfig

        (tmp_path / "tycoon.yml").write_text("name: test\nsources: {}\n")
        monkeypatch.setattr("tycoon.commands.semantics.config", TycoonConfig(project_root=tmp_path))
        monkeypatch.setattr(duckdb, "connect", lambda *a, **k: pytest.fail("the upgrade must not open the warehouse"))
        return tmp_path

    def _run(self, cli_runner, *args: str):
        from tycoon.cli import app

        return cli_runner.invoke(app, ["semantics", *args])

    def test_doctor_names_the_upgrade_for_a_hand_owned_file(self, project, cli_runner):
        path = _write(project / "osi.yaml", LEGACY)
        result = self._run(cli_runner, "doctor", "--path", str(path))
        out = _flat(result.output)
        assert result.exit_code == 1
        assert "OSI 0.1.1 format" in out
        assert "tycoon semantics upgrade --force" in out
        assert "1 validation error" in out

    def test_doctor_names_the_scaffold_for_a_sentineled_file(self, project, cli_runner):
        path = _write(project / "osi.yaml", LEGACY, sentinel=True)
        result = self._run(cli_runner, "doctor", "--path", str(path))
        assert result.exit_code == 1
        assert "Run `tycoon semantics scaffold --out" in _flat(result.output)

    def test_tycoon_doctor_check_names_the_upgrade(self, project, monkeypatch):
        from tycoon.commands import semantics

        warnings: list[str] = []
        monkeypatch.setattr(semantics, "warn", warnings.append)
        path = _write(project / "osi.yaml", LEGACY)
        assert semantics.run_osi_check(path) == 1
        assert len(warnings) == 1
        assert "tycoon semantics upgrade --force" in warnings[0]

    def test_scaffold_leaves_a_hand_owned_file_alone_and_names_the_upgrade(self, project, cli_runner):
        path = _write(project / "osi.yaml", LEGACY)
        before = path.read_text()
        result = self._run(cli_runner, "scaffold", "--out", str(path))
        assert result.exit_code == 0, result.output
        assert "tycoon semantics upgrade --force" in _flat(result.output)
        assert path.read_text() == before
        assert not (project / "osi.yaml.bak").exists()

    def test_hints_name_a_custom_file(self, project, cli_runner):
        path = _write(project / "custom.yaml", LEGACY)
        scaffold = _flat(self._run(cli_runner, "scaffold", "--out", str(path)).output)
        assert "upgrade --force --path" in scaffold and "custom.yaml" in scaffold.split("--path", 1)[1]
        report = _flat(self._run(cli_runner, "upgrade", "--path", str(path)).output)
        assert "upgrade --force --path" in report and "custom.yaml" in report.split("--path", 1)[1]
        forced = _flat(self._run(cli_runner, "upgrade", "--path", str(path), "--force").output)
        assert "Next: tycoon semantics doctor --path" in forced

    def test_scaffold_skips_a_hand_owned_file_with_a_yaml_typo(self, project, cli_runner):
        path = project / "osi.yaml"
        path.write_text("version: 0.3.0.dev0\nname: [unclosed\n")
        result = self._run(cli_runner, "scaffold", "--out", str(path))
        out = _flat(result.output)
        assert result.exit_code == 0, result.output
        assert "sentinel line removed" in out
        assert "0.1.1" not in out
        assert path.read_text() == "version: 0.3.0.dev0\nname: [unclosed\n"

    def test_scaffold_force_regenerates_instead_of_upgrading(self, project, cli_runner, monkeypatch):
        from tycoon.scaffolding.osi_generator import ScaffoldResult

        calls: list[dict] = []

        def fake_scaffold(**kwargs):
            calls.append(kwargs)
            return ScaffoldResult(out_path=kwargs["out_path"])

        monkeypatch.setattr("tycoon.commands.semantics.scaffold_osi", fake_scaffold)
        path = _write(project / "osi.yaml", LEGACY)
        result = self._run(cli_runner, "scaffold", "--out", str(path), "--force")
        assert result.exit_code == 0, result.output
        assert len(calls) == 1 and calls[0]["force"] is True
        assert not (project / "osi.yaml.bak").exists()

    def test_upgrade_without_force_only_reports(self, project, cli_runner):
        path = _write(project / "osi.yaml", LEGACY, extra="# my note\n")
        before = path.read_text()
        result = self._run(cli_runner, "upgrade", "--path", str(path))
        out = _flat(result.output)
        assert result.exit_code == 0, result.output
        assert "drops 1 line(s) with YAML comments" in out
        assert "tycoon semantics upgrade --force" in out
        assert path.read_text() == before
        assert not (project / "osi.yaml.bak").exists()

    def test_upgrade_with_force_rewrites_and_backs_up(self, project, cli_runner):
        path = _write(project / "osi.yaml", LEGACY, extra="# my note\n")
        before = path.read_text()
        result = self._run(cli_runner, "upgrade", "--path", str(path), "--force")
        out = _flat(result.output)
        assert result.exit_code == 0, result.output
        assert "Upgraded" in out
        assert "dropped 1 line(s) with YAML comments" in out
        assert (project / "osi.yaml.bak").read_text() == before
        assert yaml.safe_load(path.read_text())["metrics"][0]["name"] == "revenue"
        assert validate_osi_yaml(path) == []

    def test_upgrade_leaves_a_sentineled_file_to_the_scaffold(self, project, cli_runner):
        path = _write(project / "osi.yaml", LEGACY, sentinel=True)
        before = path.read_text()
        result = self._run(cli_runner, "upgrade", "--path", str(path), "--force")
        assert result.exit_code == 0, result.output
        assert "tycoon semantics scaffold" in _flat(result.output)
        assert path.read_text() == before

    def test_upgrade_reports_a_refused_upgrade_and_keeps_the_file(self, project, cli_runner):
        path = _write(project / "osi.yaml", {"version": "0.1.1", "semantic_model": [{"name": "a"}, {"name": "b"}]})
        before = path.read_text()
        result = self._run(cli_runner, "upgrade", "--path", str(path), "--force")
        assert result.exit_code == 1
        assert "left unchanged" in _flat(result.output)
        assert path.read_text() == before

    def test_upgrade_reports_a_yaml_typo_without_blaming_the_format(self, project, cli_runner):
        path = project / "osi.yaml"
        path.write_text("name: [unclosed\n")
        result = self._run(cli_runner, "upgrade", "--path", str(path), "--force")
        out = _flat(result.output)
        assert result.exit_code == 1
        assert "Couldn't parse" in out
        assert "0.1.1" not in out


def test_cli_surface_keeps_a_hand_owned_file_until_upgrade_force(tmp_path: Path) -> None:
    """Exit codes and printed commands as a user's shell sees them, through the installed console script."""
    binary = shutil.which("tycoon")
    if not binary:
        pytest.skip("`tycoon` binary not on PATH. Run via `uv run pytest`.")
    (tmp_path / "tycoon.yml").write_text("name: test\nsources: {}\n")
    path = _write(tmp_path / "osi.yaml", LEGACY)
    original = path.read_text()

    def run(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [binary, "semantics", *args],
            cwd=tmp_path,
            env={**os.environ, "COLUMNS": "200"},
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )

    scaffold = run("scaffold", "--out", str(path))
    assert scaffold.returncode == 0, scaffold.stdout + scaffold.stderr
    assert "tycoon semantics upgrade --force" in _flat(scaffold.stdout)
    assert path.read_text() == original

    doctor = run("doctor", "--path", str(path))
    assert doctor.returncode == 1
    assert "tycoon semantics upgrade --force" in _flat(doctor.stdout)

    upgrade = run("upgrade", "--path", str(path), "--force")
    assert upgrade.returncode == 0, upgrade.stdout + upgrade.stderr
    assert (tmp_path / "osi.yaml.bak").read_text() == original
    assert run("doctor", "--path", str(path)).returncode == 0
