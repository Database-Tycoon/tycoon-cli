"""`data transform run` creates tycoon's metadata store before dbt attaches it (#754).

Each test builds a real tmp project with the shared factory and a real
`profiles.yml` shaped like the csv-import template's, and runs the real command
in-process. dbt is a stub script that records, when it starts, whether the store
existed. The store is created again after dbt by capture, so nothing here
asserts on it after the command returns. Nothing in tycoon is patched.
"""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

import duckdb
import pytest
import yaml

from tests.fixtures.tycoon_factory import make_tycoon_project
from tycoon.cli import app
from tycoon.dbt_profiles import attached_duckdb_files

_META = "../.tycoon/metadata.duckdb"


def _project(tmp_path: Path, monkeypatch, *, attach: list | None = None, fresh: bool = True) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    for name in ("MOTHERDUCK_TOKEN", "motherduck_token", "DBT_PROFILES_DIR"):
        monkeypatch.delenv(name, raising=False)

    root = make_tycoon_project(tmp_path / "project")
    shutil.rmtree(root / "data")
    if fresh:
        (root / ".tycoon" / "metadata.duckdb").unlink()
    dbt_dir = root / "dbt"
    (dbt_dir / "dbt_project.yml").write_text(yaml.dump({"name": "fx", "profile": "fx", "version": "1"}))
    if attach is None:
        attach = [
            {"path": "../data/raw.duckdb", "alias": "raw", "read_only": True},
            {"path": _META, "alias": "tycoon_meta", "read_only": True},
        ]
    dev = {"type": "duckdb", "path": "../data/fx.duckdb", "attach": attach}
    (dbt_dir / "profiles.yml").write_text(yaml.dump({"fx": {"target": "dev", "outputs": {"dev": dev}}}))

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    store = root / ".tycoon" / "metadata.duckdb"
    dbt = bin_dir / "dbt"
    dbt.write_text(f'#!/bin/sh\nif [ -f "{store}" ]; then cp "{store}" "{root / "store_at_start"}"; fi\nexit 0\n')
    dbt.chmod(0o755)
    monkeypatch.setattr(sys, "executable", str(bin_dir / "python"))
    monkeypatch.chdir(root)
    return root


def _tables(db: Path) -> set[str]:
    con = duckdb.connect(str(db), read_only=True)
    try:
        return {row[0] for row in con.execute("SELECT table_name FROM information_schema.tables").fetchall()}
    finally:
        con.close()


def test_fresh_clone_gets_the_store_before_dbt_starts(cli_runner, tmp_path, monkeypatch):
    root = _project(tmp_path, monkeypatch)

    result = cli_runner.invoke(app, ["data", "transform", "run"])

    assert result.exit_code == 0, result.output
    at_start = root / "store_at_start"
    assert at_start.exists()
    assert {"dlt_runs", "dbt_runs"} <= _tables(at_start)
    assert not (root / "data" / "raw.duckdb").exists()
    assert "metadata store" in " ".join(result.output.split())


def test_existing_old_shape_store_is_left_alone(cli_runner, tmp_path, monkeypatch):
    root = _project(tmp_path, monkeypatch, fresh=False)
    store = root / ".tycoon" / "metadata.duckdb"
    store.unlink()
    con = duckdb.connect(str(store))
    con.execute("CREATE TABLE dlt_runs (load_id VARCHAR)")
    con.execute("INSERT INTO dlt_runs VALUES ('sentinel')")
    con.close()
    before = store.read_bytes()

    result = cli_runner.invoke(app, ["data", "transform", "run"])

    assert result.exit_code == 0, result.output
    at_start = root / "store_at_start"
    assert _tables(at_start) == {"dlt_runs"}
    con = duckdb.connect(str(at_start), read_only=True)
    try:
        assert con.execute("SELECT load_id FROM dlt_runs").fetchall() == [("sentinel",)]
    finally:
        con.close()
    assert at_start.read_bytes() == before
    assert "Created the metadata store" not in result.output


def test_profile_without_the_attach_creates_nothing(cli_runner, tmp_path, monkeypatch):
    root = _project(tmp_path, monkeypatch, attach=[{"path": "../data/raw.duckdb", "alias": "raw"}])

    result = cli_runner.invoke(app, ["data", "transform", "run"])

    assert result.exit_code == 0, result.output
    assert not (root / "store_at_start").exists()
    assert "Created the metadata store" not in result.output


def test_a_tycoon_meta_alias_pointing_elsewhere_creates_nothing(cli_runner, tmp_path, monkeypatch):
    root = _project(
        tmp_path,
        monkeypatch,
        attach=[{"path": "../data/other.duckdb", "alias": "tycoon_meta", "read_only": True}],
    )

    result = cli_runner.invoke(app, ["data", "transform", "run"])

    assert result.exit_code == 0, result.output
    assert not (root / "store_at_start").exists()
    assert not (root / "data" / "other.duckdb").exists()


def test_uncreatable_store_warns_and_dbt_still_runs(cli_runner, tmp_path, monkeypatch):
    root = _project(tmp_path, monkeypatch)
    shutil.rmtree(root / ".tycoon")
    (root / ".tycoon").write_text("a file where the directory should be")

    result = cli_runner.invoke(app, ["data", "transform", "run"])

    assert result.exit_code == 0, result.output
    assert "Could not create the metadata store" in " ".join(result.output.split())
    assert "Traceback" not in result.output


@pytest.mark.skipif(sys.platform == "win32", reason="directory modes are not enforced on Windows")
@pytest.mark.skipif(sys.platform != "win32" and os.geteuid() == 0, reason="root ignores directory modes")
def test_unwritable_store_directory_warns_and_dbt_still_runs(cli_runner, tmp_path, monkeypatch):
    root = _project(tmp_path, monkeypatch)
    tycoon_dir = root / ".tycoon"
    tycoon_dir.chmod(0o555)
    try:
        result = cli_runner.invoke(app, ["data", "transform", "run"])
    finally:
        tycoon_dir.chmod(0o755)

    assert result.exit_code == 0, result.output
    assert "Could not create the metadata store" in " ".join(result.output.split())
    assert "metadata.duckdb" in "".join(result.output.split())
    assert "Traceback" not in result.output


def test_attached_duckdb_files_reads_only_plain_local_duckdb_entries(tmp_path):
    dbt_dir = tmp_path / "dbt"
    absolute = tmp_path / "x" / "abs.duckdb"
    target = {
        "type": "duckdb",
        "path": "../data/own.duckdb",
        "attach": [
            {"path": "../data/rel.duckdb", "alias": "rel"},
            {"path": str(absolute)},
            {"path": "md:cloud"},
            {"path": "{{ env_var('RAW') }}"},
            {"path": "pg.db", "type": "sqlite"},
            {"path": "ok.duckdb", "type": "duckdb"},
            "bare.duckdb",
            42,
            {"alias": "no_path"},
        ],
    }

    assert attached_duckdb_files(target, dbt_dir) == [
        dbt_dir / "../data/rel.duckdb",
        absolute,
        dbt_dir / "ok.duckdb",
        dbt_dir / "bare.duckdb",
    ]


@pytest.mark.parametrize("attach", [None, "../data/a.duckdb", {"path": "a.duckdb"}])
def test_attached_duckdb_files_ignores_a_non_list_attach(tmp_path, attach):
    target = {"type": "duckdb", "path": "x.duckdb"}
    if attach is not None:
        target["attach"] = attach
    assert attached_duckdb_files(target, tmp_path) == []
