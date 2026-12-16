"""Tests for the Apache Ossie scaffold generator + validator."""

from __future__ import annotations

import os
import secrets
import subprocess
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import duckdb
import pytest
import yaml

from tycoon.deprecation import TycoonWarning
from tycoon.scaffolding.osi_generator import (
    GENERATED_DESCRIPTION,
    OSI_VERSION,
    SENTINEL_LINE,
    SENTINEL_PREFIX,
    osi_schema_path,
    scaffold_osi,
    validate_osi_yaml,
)


@pytest.fixture
def warehouse(tmp_path: Path) -> Path:
    """A DuckDB file with one mart, one dim, and a non-mart staging table."""
    db = tmp_path / "wh.duckdb"
    con = duckdb.connect(str(db))
    con.execute(
        "CREATE TABLE mart_orders ("
        "  id INTEGER, "
        "  customer_id INTEGER, "
        "  order_date DATE, "
        "  total_amount DECIMAL(18, 2), "
        "  is_paid BOOLEAN"
        ")"
    )
    con.execute(
        "CREATE TABLE dim_customer (  id INTEGER,   name VARCHAR,   signup_date DATE,   lifetime_value DECIMAL(18, 2))"
    )
    # Should be skipped — not a mart prefix.
    con.execute("CREATE TABLE staging_orders (id INTEGER)")
    con.close()
    return db


class TestScaffoldFromMart:
    def test_emits_dataset_per_mart_and_skips_non_marts(self, warehouse, tmp_path):
        out = tmp_path / "osi.yaml"
        result = scaffold_osi(
            warehouse_db=warehouse,
            out_path=out,
            project_name="demo",
        )
        assert sorted(result.datasets_emitted) == ["dim_customer", "mart_orders"]
        assert result.warnings == []
        assert out.exists()

    def test_first_line_is_sentinel(self, warehouse, tmp_path):
        out = tmp_path / "osi.yaml"
        scaffold_osi(warehouse_db=warehouse, out_path=out, project_name="demo")
        first_line = out.read_text().splitlines()[0]
        assert first_line.startswith(SENTINEL_PREFIX)

    def test_numeric_measure_columns_have_no_dimension_attribute(self, warehouse, tmp_path):
        """Conservative dial: DECIMAL → measure-eligible (no dimension key)."""
        out = tmp_path / "osi.yaml"
        scaffold_osi(warehouse_db=warehouse, out_path=out, project_name="demo")
        body = yaml.safe_load(out.read_text())
        mart = next(d for d in body["datasets"] if d["name"] == "mart_orders")
        total = next(f for f in mart["fields"] if f["name"] == "total_amount")
        assert "dimension" not in total

    def test_fk_named_columns_become_dimensions_even_when_numeric(self, warehouse, tmp_path):
        out = tmp_path / "osi.yaml"
        scaffold_osi(warehouse_db=warehouse, out_path=out, project_name="demo")
        body = yaml.safe_load(out.read_text())
        mart = next(d for d in body["datasets"] if d["name"] == "mart_orders")
        cust_id = next(f for f in mart["fields"] if f["name"] == "customer_id")
        # FK shape (column ends in `_id`) → dimension, despite INTEGER type.
        assert cust_id["dimension"] == {}
        # Bare `id` PK column → also dimension.
        id_field = next(f for f in mart["fields"] if f["name"] == "id")
        assert id_field["dimension"] == {}

    def test_date_columns_become_time_dimensions(self, warehouse, tmp_path):
        out = tmp_path / "osi.yaml"
        scaffold_osi(warehouse_db=warehouse, out_path=out, project_name="demo")
        body = yaml.safe_load(out.read_text())
        mart = next(d for d in body["datasets"] if d["name"] == "mart_orders")
        order_date = next(f for f in mart["fields"] if f["name"] == "order_date")
        assert order_date["dimension"] == {"is_time": True}

    def test_no_metrics_or_relationships_scaffolded(self, warehouse, tmp_path):
        """Conservative dial: empty lists, user fills them in."""
        out = tmp_path / "osi.yaml"
        scaffold_osi(warehouse_db=warehouse, out_path=out, project_name="demo")
        body = yaml.safe_load(out.read_text())
        assert body["metrics"] == []
        assert body["relationships"] == []

    def test_primary_key_inferred_from_id_column(self, warehouse, tmp_path):
        out = tmp_path / "osi.yaml"
        scaffold_osi(warehouse_db=warehouse, out_path=out, project_name="demo")
        body = yaml.safe_load(out.read_text())
        for ds in body["datasets"]:
            assert ds["primary_key"] == ["id"]

    def test_source_uses_database_schema_table(self, warehouse, tmp_path):
        out = tmp_path / "osi.yaml"
        scaffold_osi(warehouse_db=warehouse, out_path=out, project_name="demo")
        body = yaml.safe_load(out.read_text())
        sources = sorted(d["source"] for d in body["datasets"])
        # DuckDB names the file's catalog after the file stem (`wh.duckdb` → `wh`).
        assert sources == ["wh.main.dim_customer", "wh.main.mart_orders"]


class TestSentinelGuard:
    def test_re_run_with_sentinel_overwrites(self, warehouse, tmp_path):
        out = tmp_path / "osi.yaml"
        scaffold_osi(warehouse_db=warehouse, out_path=out, project_name="demo")
        # Mutate the file (still sentineled) and re-run.
        body = out.read_text()
        out.write_text(body + "\n# user note\n")
        result = scaffold_osi(warehouse_db=warehouse, out_path=out, project_name="demo")
        assert result.skipped_due_to_sentinel is False
        # User comment is gone — file was regenerated.
        assert "# user note" not in out.read_text()

    def test_description_matches_what_a_re_run_does_to_hand_edits(self, warehouse, tmp_path):
        out = tmp_path / "osi.yaml"
        scaffold_osi(warehouse_db=warehouse, out_path=out, project_name="demo")
        body = yaml.safe_load(out.read_text())
        model = body
        assert model["description"] == GENERATED_DESCRIPTION
        # Follow the old advice: add a metric and keep the sentinel.
        model["metrics"] = [{"name": "revenue"}]
        out.write_text(out.read_text().splitlines()[0] + "\n" + yaml.dump(body, sort_keys=False))
        scaffold_osi(warehouse_db=warehouse, out_path=out, project_name="demo")
        assert yaml.safe_load(out.read_text())["metrics"] == []
        # So the description must send the reader to the sentinel, not promise to keep the edit.
        assert "Remove the first-line sentinel" in GENERATED_DESCRIPTION
        assert "preserve" not in GENERATED_DESCRIPTION

    def test_re_run_without_sentinel_skips(self, warehouse, tmp_path):
        out = tmp_path / "osi.yaml"
        scaffold_osi(warehouse_db=warehouse, out_path=out, project_name="demo")
        # Strip the sentinel.
        body_without_sentinel = "\n".join(out.read_text().splitlines()[1:])
        out.write_text(body_without_sentinel)
        result = scaffold_osi(warehouse_db=warehouse, out_path=out, project_name="demo")
        assert result.skipped_due_to_sentinel is True
        # Hand-edited content survives.
        assert SENTINEL_PREFIX not in out.read_text()

    def test_re_run_rewrites_a_sentineled_v011_file_in_the_new_format(self, warehouse, tmp_path):
        out = tmp_path / "osi.yaml"
        legacy = {
            "version": "0.1.1",
            "semantic_model": [
                {"name": "demo", "datasets": [{"name": "mart_orders", "source": "wh.main.mart_orders"}]}
            ],
        }
        out.write_text(SENTINEL_LINE + "\n" + yaml.dump(legacy, sort_keys=False))
        assert validate_osi_yaml(out) != []

        result = scaffold_osi(warehouse_db=warehouse, out_path=out, project_name="demo")

        assert result.skipped_due_to_sentinel is False
        assert out.read_text().startswith(SENTINEL_LINE + "\n")
        body = yaml.safe_load(out.read_text())
        assert "semantic_model" not in body
        assert body["version"] == OSI_VERSION
        assert validate_osi_yaml(out) == []

    def test_force_overwrites_unsentineled(self, warehouse, tmp_path):
        out = tmp_path / "osi.yaml"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text("hand-written content\n")
        result = scaffold_osi(
            warehouse_db=warehouse,
            out_path=out,
            project_name="demo",
            force=True,
        )
        assert result.skipped_due_to_sentinel is False
        assert "hand-written content" not in out.read_text()
        assert out.read_text().startswith(SENTINEL_PREFIX)


class TestValidation:
    def test_generated_yaml_is_schema_valid(self, warehouse, tmp_path):
        out = tmp_path / "osi.yaml"
        scaffold_osi(warehouse_db=warehouse, out_path=out, project_name="demo")
        errors = validate_osi_yaml(out)
        assert errors == [], errors

    def test_validator_rejects_missing_version(self, tmp_path):
        out = tmp_path / "broken.yaml"
        out.write_text(yaml.dump({"name": "x", "datasets": [{"name": "d", "source": "a.b.c"}]}))
        errors = validate_osi_yaml(out)
        assert any("version" in e for e in errors)

    def test_validator_rejects_wrong_version_string(self, tmp_path):
        out = tmp_path / "broken.yaml"
        out.write_text(
            yaml.dump(
                {
                    "version": "9.9.9",
                    "name": "x",
                    "datasets": [{"name": "d", "source": "a.b.c"}],
                }
            )
        )
        errors = validate_osi_yaml(out)
        assert any(OSI_VERSION in e for e in errors)

    def test_vendored_schema_is_present(self):
        assert osi_schema_path().exists()

    def test_validator_rejects_the_v011_wrapper(self, tmp_path):
        out = tmp_path / "old.yaml"
        model = {"name": "x", "datasets": [{"name": "d", "source": "a.b.c"}]}
        out.write_text(yaml.dump({"version": "0.1.1", "semantic_model": [model]}))
        errors = validate_osi_yaml(out)
        assert len(errors) == 1
        assert "OSI 0.1.1 format" in errors[0]

    def test_generated_document_puts_the_model_at_the_root(self, warehouse, tmp_path):
        out = tmp_path / "osi.yaml"
        scaffold_osi(warehouse_db=warehouse, out_path=out, project_name="demo")
        body = yaml.safe_load(out.read_text())
        assert body["version"] == OSI_VERSION == "0.3.0.dev0"
        assert body["name"] == "demo"
        assert "semantic_model" not in body


class TestEdgeCases:
    def test_empty_warehouse_emits_placeholder(self, tmp_path):
        empty_db = tmp_path / "empty.duckdb"
        con = duckdb.connect(str(empty_db))
        con.close()
        out = tmp_path / "osi.yaml"
        result = scaffold_osi(warehouse_db=empty_db, out_path=out, project_name="demo")
        assert any("No marts found" in w for w in result.warnings)
        # File still emitted, schema-valid (uses placeholder dataset).
        assert validate_osi_yaml(out) == []
        body = yaml.safe_load(out.read_text())
        assert body["datasets"][0]["name"] == "_placeholder"

    def test_nonexistent_warehouse_warns_no_file_written(self, tmp_path):
        out = tmp_path / "osi.yaml"
        result = scaffold_osi(
            warehouse_db=tmp_path / "nope.duckdb",
            out_path=out,
            project_name="demo",
        )
        assert any("Warehouse not found" in w for w in result.warnings)
        assert not out.exists()

    def test_version_constant_matches_schema(self):
        """Tycoon's vendored OSI version + schema must agree."""
        import json

        schema = json.loads(osi_schema_path().read_text())
        assert schema["properties"]["version"]["const"] == OSI_VERSION


# -- Layer-aware mart discovery (v0.1.7) ----------------------------------------


def _write_manifest(dbt_project_dir: Path, nodes: dict) -> None:
    """Drop a minimal target/manifest.json under ``dbt_project_dir``."""
    import json

    target = dbt_project_dir / "target"
    target.mkdir(parents=True, exist_ok=True)
    (target / "manifest.json").write_text(json.dumps({"nodes": nodes}))


class TestLayerAwareDiscovery:
    """As of v0.1.7, mart discovery prefers dbt manifest classification."""

    @pytest.fixture
    def warehouse_with_oddly_named_marts(self, tmp_path: Path) -> Path:
        """A warehouse where marts use unconventional names (no fct_/dim_/etc).

        These tables would be invisible to the v0.1.6 prefix matcher but
        visible to the v0.1.7 layer classifier because they live in
        ``models/marts/`` per the manifest.
        """
        db = tmp_path / "wh.duckdb"
        con = duckdb.connect(str(db))
        con.execute("CREATE TABLE orders_summary (  id INTEGER,   total DECIMAL(18, 2),   order_date DATE)")
        con.execute("CREATE TABLE customer_book (id INTEGER, name VARCHAR)")
        # Should still NOT appear — manifest classifies as staging.
        con.execute("CREATE TABLE stg_raw_orders (id INTEGER)")
        con.close()
        return db

    def test_manifest_picks_up_unconventionally_named_marts(
        self, warehouse_with_oddly_named_marts, tmp_path: Path
    ) -> None:
        dbt_dir = tmp_path / "dbt"
        _write_manifest(
            dbt_dir,
            {
                "model.p.orders_summary": {
                    "resource_type": "model",
                    "name": "orders_summary",
                    "schema": "main",
                    "original_file_path": "models/marts/orders_summary.sql",
                    "config": {"meta": {}},
                },
                "model.p.customer_book": {
                    "resource_type": "model",
                    "name": "customer_book",
                    "schema": "main",
                    "original_file_path": "models/marts/customer_book.sql",
                    "config": {"meta": {}},
                },
                "model.p.stg_raw_orders": {
                    "resource_type": "model",
                    "name": "stg_raw_orders",
                    "schema": "main",
                    "original_file_path": "models/staging/stg_raw_orders.sql",
                    "config": {"meta": {}},
                },
            },
        )
        out = tmp_path / "osi.yaml"
        result = scaffold_osi(
            warehouse_db=warehouse_with_oddly_named_marts,
            out_path=out,
            project_name="demo",
            dbt_project_dir=dbt_dir,
        )
        assert sorted(result.datasets_emitted) == ["customer_book", "orders_summary"]

    def test_meta_override_promotes_table_to_mart(self, tmp_path: Path) -> None:
        """A table in models/scratch/ tagged ``meta.tycoon_layer: mart`` is included."""
        db = tmp_path / "wh.duckdb"
        con = duckdb.connect(str(db))
        con.execute("CREATE TABLE oddball (id INTEGER, value DECIMAL(18, 2))")
        con.close()

        dbt_dir = tmp_path / "dbt"
        _write_manifest(
            dbt_dir,
            {
                "model.p.oddball": {
                    "resource_type": "model",
                    "name": "oddball",
                    "schema": "main",
                    "original_file_path": "models/scratch/oddball.sql",
                    "config": {"meta": {"tycoon_layer": "mart"}},
                },
            },
        )
        out = tmp_path / "osi.yaml"
        result = scaffold_osi(
            warehouse_db=db,
            out_path=out,
            project_name="demo",
            dbt_project_dir=dbt_dir,
        )
        assert result.datasets_emitted == ["oddball"]

    def test_missing_manifest_falls_back_to_prefix(self, warehouse, tmp_path: Path) -> None:
        """No manifest at the given path → warn + fall back to prefix matching."""
        dbt_dir = tmp_path / "dbt"  # no manifest written
        out = tmp_path / "osi.yaml"
        result = scaffold_osi(
            warehouse_db=warehouse,
            out_path=out,
            project_name="demo",
            dbt_project_dir=dbt_dir,
        )
        # Fixture's mart_orders + dim_customer get picked up via prefix.
        assert sorted(result.datasets_emitted) == ["dim_customer", "mart_orders"]
        assert any("No dbt manifest" in w for w in result.warnings)

    def test_no_dbt_project_dir_uses_prefix(self, warehouse, tmp_path: Path) -> None:
        """Caller passes None → existing v0.1.6 behaviour exactly."""
        out = tmp_path / "osi.yaml"
        result = scaffold_osi(
            warehouse_db=warehouse,
            out_path=out,
            project_name="demo",
            dbt_project_dir=None,
        )
        assert sorted(result.datasets_emitted) == ["dim_customer", "mart_orders"]
        # No manifest-related warnings when None is passed explicitly.
        assert not any("manifest" in w.lower() for w in result.warnings)

    def test_manifest_excludes_staging_even_with_mart_prefix(self, tmp_path: Path) -> None:
        """A table named ``fct_x`` living in ``models/staging/`` is NOT a mart."""
        db = tmp_path / "wh.duckdb"
        con = duckdb.connect(str(db))
        con.execute("CREATE TABLE fct_legacy (id INTEGER)")
        con.close()

        dbt_dir = tmp_path / "dbt"
        _write_manifest(
            dbt_dir,
            {
                "model.p.fct_legacy": {
                    "resource_type": "model",
                    "name": "fct_legacy",
                    "schema": "main",
                    "original_file_path": "models/staging/fct_legacy.sql",
                    "config": {"meta": {}},
                },
            },
        )
        out = tmp_path / "osi.yaml"
        result = scaffold_osi(
            warehouse_db=db,
            out_path=out,
            project_name="demo",
            dbt_project_dir=dbt_dir,
        )
        # Empty datasets — fct_legacy is staging per the manifest.
        assert result.datasets_emitted == []


def test_scaffold_command_motherduck_open_failure_exits_cleanly(tmp_path: Path, monkeypatch, cli_runner) -> None:
    """A md: warehouse that cannot be opened is an error, not a "not found" path or a placeholder file."""
    from tycoon.cli import app
    from tycoon.config import TycoonConfig

    (tmp_path / "tycoon.yml").write_text("name: test\nsources: {}\ndatabase:\n  warehouse: 'md:x'\n")
    monkeypatch.setattr("tycoon.commands.semantics.config", TycoonConfig(project_root=tmp_path))
    monkeypatch.setenv("MOTHERDUCK_TOKEN", "invalid-token-for-test")

    def rejected(*_a, **_k):
        raise duckdb.Error("token rejected")

    monkeypatch.setattr(duckdb, "connect", rejected)

    result = cli_runner.invoke(app, ["semantics", "scaffold", "--out", str(tmp_path / "osi.yaml")])
    assert result.exit_code == 1
    assert "Could not open warehouse" in result.output
    assert not (tmp_path / "osi.yaml").exists()


def test_scaffold_command_md_without_token_exits_before_connecting(tmp_path: Path, monkeypatch, cli_runner) -> None:
    """With no token, DuckDB would open a browser sign-in, so the command must stop before connecting."""
    from tycoon.cli import app
    from tycoon.config import TycoonConfig

    monkeypatch.delenv("MOTHERDUCK_TOKEN", raising=False)
    monkeypatch.delenv("motherduck_token", raising=False)
    (tmp_path / "tycoon.yml").write_text("name: test\nsources: {}\ndatabase:\n  warehouse: 'md:analytics'\n")
    monkeypatch.setattr("tycoon.commands.semantics.config", TycoonConfig(project_root=tmp_path))
    calls: list[object] = []
    monkeypatch.setattr(duckdb, "connect", lambda *a, **k: calls.append(a))

    result = cli_runner.invoke(app, ["semantics", "scaffold", "--out", str(tmp_path / "osi.yaml")])
    assert result.exit_code == 1
    assert "No MotherDuck token for md:analytics: export MOTHERDUCK_TOKEN and run again." in " ".join(
        result.output.split()
    )
    assert calls == []
    assert not (tmp_path / "osi.yaml").exists()


class _FailingConnection:
    """Opens fine, then fails every query, as a MotherDuck connection can mid-introspection."""

    def execute(self, *_a, **_k):
        raise duckdb.IOException(
            "IO Error: lost md:db?motherduck_token=fake-secret-123 motherduck_token=fake-secret-123"
        )

    def close(self) -> None:
        pass


class TestMotherDuckTarget:
    def test_introspection_failure_sets_redacted_error(self, tmp_path, monkeypatch):
        monkeypatch.setattr(duckdb, "connect", lambda *_a, **_k: _FailingConnection())
        out = tmp_path / "osi.yaml"
        result = scaffold_osi(warehouse_db="md:db", out_path=out, project_name="demo")
        assert result.error and "Could not read warehouse" in result.error
        assert "fake-secret-123" not in result.error
        assert not out.exists()

    def test_introspection_failure_on_local_file_sets_redacted_error(self, warehouse, tmp_path, monkeypatch):
        monkeypatch.setattr(duckdb, "connect", lambda *_a, **_k: _FailingConnection())
        out = tmp_path / "osi.yaml"
        result = scaffold_osi(warehouse_db=warehouse, out_path=out, project_name="demo")
        assert result.error and "Could not read warehouse" in result.error
        assert "fake-secret-123" not in result.error
        assert not out.exists()

    def test_open_failure_sets_error_and_writes_nothing(self, tmp_path, monkeypatch):
        def boom(*_a, **_k):
            raise duckdb.Error("bad md:db?motherduck_token=sekrit")

        monkeypatch.setattr(duckdb, "connect", boom)
        out = tmp_path / "osi.yaml"
        result = scaffold_osi(warehouse_db="md:db", out_path=out, project_name="demo")
        assert result.error and "Could not open warehouse" in result.error
        assert "sekrit" not in result.error
        assert not out.exists()

    def test_introspection_is_scoped_to_current_catalog(self, warehouse, tmp_path, monkeypatch):
        """Every connection also sees a second catalog, as an md: connection sees the whole account."""
        decoy = tmp_path / "decoy.duckdb"
        con = duckdb.connect(str(decoy))
        con.execute("CREATE TABLE mart_decoy (id INTEGER)")
        con.execute("CREATE TABLE mart_orders (id INTEGER, leaked_col VARCHAR)")
        con.close()

        real_connect = duckdb.connect

        def connect_with_decoy(*args, **kwargs):
            c = real_connect(*args, **kwargs)
            c.execute(f"ATTACH '{decoy}' AS decoy (READ_ONLY)")
            return c

        monkeypatch.setattr(duckdb, "connect", connect_with_decoy)
        out = tmp_path / "osi.yaml"
        result = scaffold_osi(warehouse_db=warehouse, out_path=out, project_name="demo")
        assert sorted(result.datasets_emitted) == ["dim_customer", "mart_orders"]
        assert "leaked_col" not in out.read_text()
        assert "decoy" not in out.read_text()

    def test_no_marts_warning_does_not_print_the_token(self, tmp_path, monkeypatch):
        real_connect = duckdb.connect
        monkeypatch.setattr(duckdb, "connect", lambda *_a, **_k: real_connect(":memory:"))
        out = tmp_path / "osi.yaml"
        result = scaffold_osi(warehouse_db="md:db?motherduck_token=sekrit", out_path=out, project_name="demo")
        assert any("No marts found" in w for w in result.warnings)
        assert "sekrit" not in "\n".join(result.warnings)
        assert "sekrit" not in out.read_text()

    @pytest.mark.parametrize("target", ["motherduck:analytics", "MD:analytics", "MotherDuck:analytics"])
    def test_other_motherduck_spellings_are_not_treated_as_local_paths(self, tmp_path, monkeypatch, target):
        calls: list[str] = []
        real_connect = duckdb.connect

        def fake_connect(arg, *a, **k):
            calls.append(arg)
            return real_connect(":memory:")

        monkeypatch.setattr(duckdb, "connect", fake_connect)
        result = scaffold_osi(warehouse_db=target, out_path=tmp_path / "osi.yaml", project_name="demo")
        assert calls == [target]
        assert not any("Warehouse not found" in w for w in result.warnings)

    def test_existing_unsentineled_file_is_kept_for_md(self, tmp_path):
        out = tmp_path / "osi.yaml"
        out.write_text("hand: edited\n")
        result = scaffold_osi(warehouse_db="md:db", out_path=out, project_name="demo")
        assert result.skipped_due_to_sentinel
        assert out.read_text() == "hand: edited\n"


@pytest.mark.e2e
@pytest.mark.skipif(not os.environ.get("MOTHERDUCK_TOKEN"), reason="MOTHERDUCK_TOKEN not set")
def test_scaffold_reads_only_the_named_motherduck_catalog(tmp_path: Path) -> None:
    suffix = secrets.token_hex(3)
    main_db = f"tycoon_e2e_scratch_c_{suffix}"
    decoy_db = f"tycoon_e2e_scratch_c_decoy_{suffix}"
    admin = duckdb.connect("md:")
    try:
        for name in (main_db, decoy_db):
            assert name.startswith("tycoon_e2e_scratch_")
            admin.execute(f"CREATE DATABASE {name}")
        admin.execute(f"CREATE SCHEMA {main_db}.marts")
        admin.execute(f"CREATE TABLE {main_db}.main.mart_orders (id INTEGER, placed DATE, amount DECIMAL(18,2))")
        admin.execute(f"CREATE TABLE {main_db}.marts.dim_customer (id INTEGER, name VARCHAR)")
        admin.execute(f"CREATE TABLE {decoy_db}.main.mart_decoy (id INTEGER)")
        out = tmp_path / "osi.yaml"
        result = scaffold_osi(warehouse_db=f"md:{main_db}", out_path=out, project_name="demo")
        assert result.error is None
        assert sorted(result.datasets_emitted) == ["dim_customer", "mart_orders"]
        sources = {d["source"] for d in yaml.safe_load(out.read_text())["datasets"]}
        assert sources == {f"{main_db}.main.mart_orders", f"{main_db}.marts.dim_customer"}
        assert validate_osi_yaml(out) == []
    finally:
        for name in (main_db, decoy_db):
            if name.startswith("tycoon_e2e_scratch_"):
                admin.execute(f"DROP DATABASE IF EXISTS {name}")
        admin.close()


class TestAutoScaffoldMotherDuck:
    def _project(self, tmp_path, monkeypatch, warehouse):
        from tycoon.config import TycoonConfig

        (tmp_path / "tycoon.yml").write_text(
            f"name: test\nsources: {{}}\ndatabase:\n  warehouse: '{warehouse}'\ntransform:\n  auto_osi_scaffold: true\n"
        )
        monkeypatch.setattr("tycoon.commands.transform.config", TycoonConfig(project_root=tmp_path))

    def test_md_without_token_skips_without_connecting(self, tmp_path, monkeypatch, capsys):
        from tycoon.commands.transform import _auto_osi_scaffold_safe

        monkeypatch.delenv("MOTHERDUCK_TOKEN", raising=False)
        monkeypatch.delenv("motherduck_token", raising=False)
        monkeypatch.setenv("HOME", str(tmp_path / "home"))
        self._project(tmp_path, monkeypatch, "md:x")
        calls: list[object] = []
        monkeypatch.setattr(duckdb, "connect", lambda *a, **k: calls.append(a))
        _auto_osi_scaffold_safe()
        assert calls == []
        out = " ".join(capsys.readouterr().out.split())
        assert "Export MOTHERDUCK_TOKEN" in out

    def test_stored_token_file_is_not_enough(self, tmp_path, monkeypatch, capsys):
        from tycoon.commands.transform import _auto_osi_scaffold_safe
        from tycoon.motherduck import has_motherduck_token

        monkeypatch.delenv("MOTHERDUCK_TOKEN", raising=False)
        monkeypatch.delenv("motherduck_token", raising=False)
        home = tmp_path / "home"
        (home / ".duckdb").mkdir(parents=True)
        (home / ".duckdb" / "motherduck_token").write_text("stored-token")
        monkeypatch.setenv("HOME", str(home))
        assert not has_motherduck_token("md:x")
        self._project(tmp_path, monkeypatch, "md:x")
        calls: list[object] = []
        monkeypatch.setattr(duckdb, "connect", lambda *a, **k: calls.append(a))
        _auto_osi_scaffold_safe()
        assert calls == []
        assert "Export MOTHERDUCK_TOKEN" in " ".join(capsys.readouterr().out.split())

    def test_empty_token_in_connection_string_is_not_enough(self, tmp_path, monkeypatch, capsys):
        from tycoon.commands.transform import _auto_osi_scaffold_safe

        monkeypatch.delenv("MOTHERDUCK_TOKEN", raising=False)
        monkeypatch.delenv("motherduck_token", raising=False)
        self._project(tmp_path, monkeypatch, "md:x?motherduck_token=")
        calls: list[object] = []
        monkeypatch.setattr(duckdb, "connect", lambda *a, **k: calls.append(a))
        _auto_osi_scaffold_safe()
        assert calls == []
        assert "Export MOTHERDUCK_TOKEN" in " ".join(capsys.readouterr().out.split())

    def test_open_failure_is_reported(self, tmp_path, monkeypatch):
        from tycoon.commands.transform import _auto_osi_scaffold_safe

        monkeypatch.setenv("MOTHERDUCK_TOKEN", "invalid-token-for-test")
        self._project(tmp_path, monkeypatch, "md:x")

        def fake_connect(*a, **k):
            raise duckdb.Error("token expired")

        monkeypatch.setattr(duckdb, "connect", fake_connect)
        with pytest.warns(TycoonWarning) as record:
            _auto_osi_scaffold_safe()
        message = " ".join(str(w.message) for w in record)
        assert "OSI auto-scaffold failed" in message
        assert "token expired" in message
        assert "invalid-token-for-test" not in message

    def test_md_with_token_attempts_the_scaffold(self, tmp_path, monkeypatch):
        from tycoon.commands.transform import _auto_osi_scaffold_safe

        monkeypatch.setenv("MOTHERDUCK_TOKEN", "invalid-token-for-test")
        self._project(tmp_path, monkeypatch, "md:x")
        calls: list[object] = []

        def fake_connect(*a, **k):
            calls.append(a)
            raise duckdb.Error("rejected")

        monkeypatch.setattr(duckdb, "connect", fake_connect)
        with pytest.warns(TycoonWarning, match="OSI auto-scaffold failed"):
            _auto_osi_scaffold_safe()
        assert calls
        assert not (tmp_path / "dbt_project" / "semantic" / "osi.yaml").exists()

    def test_local_warehouse_is_unaffected_by_the_token_check(self, tmp_path, monkeypatch):
        from tycoon.commands.transform import _auto_osi_scaffold_safe

        monkeypatch.delenv("MOTHERDUCK_TOKEN", raising=False)
        monkeypatch.delenv("motherduck_token", raising=False)
        self._project(tmp_path, monkeypatch, "data/wh.duckdb")
        (tmp_path / "data").mkdir()
        con = duckdb.connect(str(tmp_path / "data" / "wh.duckdb"))
        con.execute("CREATE TABLE mart_a (id INTEGER)")
        con.close()
        with pytest.warns(TycoonWarning, match="No dbt manifest"):
            _auto_osi_scaffold_safe()
        assert (tmp_path / "dbt_project" / "semantic" / "osi.yaml").exists()


_PYTHON = sys.executable


@contextmanager
def _held_for_writing(db: Path) -> Iterator[None]:
    """Hold ``db`` open for writing from a second process, as a DuckDB shell or a notebook would."""
    holder = subprocess.Popen(
        [
            _PYTHON,
            "-c",
            f"import duckdb, time; c = duckdb.connect({str(db)!r}); print('held', flush=True); time.sleep(60)",
        ],
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert holder.stdout is not None and holder.stdout.readline().strip() == "held"
        yield
    finally:
        holder.kill()
        holder.wait()


def _squash(text: str) -> str:
    """``text`` without whitespace, so a match survives Rich wrapping a long path mid-word."""
    return "".join(text.split())


class TestUnreadableWarehouseKeepsOsiYaml:
    """A project with a generated osi.yaml from an earlier run keeps it when the warehouse can't be read (#707)."""

    @pytest.fixture
    def project(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
        from tests.fixtures.tycoon_factory import make_tycoon_project

        root = make_tycoon_project(tmp_path / "project", with_manifest=False, with_metadata=False)
        monkeypatch.chdir(root)
        return root

    def _scaffold(self, cli_runner):
        from tycoon.cli import app

        return cli_runner.invoke(app, ["semantics", "scaffold"])

    def _osi_yaml(self, project: Path) -> Path:
        return project / "dbt" / "semantic" / "osi.yaml"

    def _good_osi_yaml(self, project: Path, cli_runner) -> bytes:
        result = self._scaffold(cli_runner)
        assert result.exit_code == 0, result.output
        good = self._osi_yaml(project).read_bytes()
        assert b"name: fct_revenue" in good
        return good

    def test_warehouse_held_by_another_process(self, project, cli_runner):
        good = self._good_osi_yaml(project, cli_runner)
        warehouse = project / "data" / "fx.duckdb"

        with _held_for_writing(warehouse):
            result = self._scaffold(cli_runner)

        assert result.exit_code == 1
        stderr = _squash(result.stderr)
        assert _squash(f"Could not open warehouse {warehouse} (IOException:") in stderr
        assert "lock" in stderr
        assert _squash(f"{self._osi_yaml(project)} was left as it was.") in stderr
        assert self._osi_yaml(project).read_bytes() == good

    def test_corrupt_warehouse(self, project, cli_runner):
        good = self._good_osi_yaml(project, cli_runner)
        warehouse = project / "data" / "fx.duckdb"
        warehouse.write_bytes(b"not a duckdb database" * 512)

        result = self._scaffold(cli_runner)

        assert result.exit_code == 1
        assert "Couldnotopenwarehouse" in _squash(result.stderr)
        assert self._osi_yaml(project).read_bytes() == good

    def test_auto_scaffold_after_transform_run_warns_and_keeps_dbt_exit_code(
        self, project, cli_runner, tmp_path, monkeypatch
    ):
        from tycoon.cli import app

        good = self._good_osi_yaml(project, cli_runner)
        tycoon_yml = project / "tycoon.yml"
        tycoon_yml.write_text(tycoon_yml.read_text() + "\ntransform:\n  auto_osi_scaffold: true\n")
        (project / "dbt" / "dbt_project.yml").write_text("name: fx_dbt\nprofile: fx\nversion: '1'\n")
        (project / "dbt" / "profiles.yml").write_text(
            "fx:\n  target: dev\n  outputs:\n    dev:\n      type: duckdb\n      path: ../data/fx.duckdb\n"
        )
        # dbt is an external tool: a stub stands in for it. transform prefers the dbt next to the running Python.
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        (bin_dir / "dbt").write_text("#!/bin/sh\nexit 0\n")
        (bin_dir / "dbt").chmod(0o755)
        monkeypatch.setattr(sys, "executable", str(bin_dir / "python"))
        warehouse = project / "data" / "fx.duckdb"

        with _held_for_writing(warehouse):
            result = cli_runner.invoke(app, ["data", "transform", "run"])

        assert result.exit_code == 0, result.output
        stderr = _squash(result.stderr)
        assert _squash(f"WARN OSI auto-scaffold failed: Could not open warehouse {warehouse} (IOException:") in stderr
        assert _squash(f"{self._osi_yaml(project)} was left as it was.") in stderr
        assert self._osi_yaml(project).read_bytes() == good


class TestRegeneratingAnExistingOsiYaml:
    """How a rewrite treats an osi.yaml the user set up as a symlink or made read-only."""

    @pytest.fixture
    def project(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
        from tests.fixtures.tycoon_factory import make_tycoon_project

        root = make_tycoon_project(tmp_path / "project", with_manifest=False, with_metadata=False)
        monkeypatch.chdir(root)
        return root

    def _scaffold(self, cli_runner):
        from tycoon.cli import app

        return cli_runner.invoke(app, ["semantics", "scaffold"])

    def test_symlinked_osi_yaml_is_written_through_and_stays_a_link(self, project, cli_runner, tmp_path):
        shared = tmp_path / "shared" / "osi.yaml"
        shared.parent.mkdir()
        shared.write_text(SENTINEL_LINE + "\nstale: true\n")
        link = project / "dbt" / "semantic" / "osi.yaml"
        link.parent.mkdir(parents=True)
        link.symlink_to(shared)

        result = self._scaffold(cli_runner)

        assert result.exit_code == 0, result.output
        assert link.is_symlink()
        assert "name: fct_revenue" in shared.read_text()

    @pytest.mark.skipif(hasattr(os, "geteuid") and os.geteuid() == 0, reason="root can write a read-only file")
    def test_read_only_osi_yaml_fails_and_is_left_as_it_was(self, project, cli_runner):
        osi_yaml = project / "dbt" / "semantic" / "osi.yaml"
        osi_yaml.parent.mkdir(parents=True)
        osi_yaml.write_text(SENTINEL_LINE + "\nkept: true\n")
        osi_yaml.chmod(0o444)

        result = self._scaffold(cli_runner)

        assert isinstance(result.exception, PermissionError)
        assert osi_yaml.read_text() == SENTINEL_LINE + "\nkept: true\n"
        assert osi_yaml.stat().st_mode & 0o777 == 0o444
        osi_yaml.chmod(0o644)


class TestDbtDescriptions:
    """Model and column descriptions from the dbt manifest reach osi.yaml."""

    @pytest.fixture
    def orders_warehouse(self, tmp_path: Path) -> Path:
        db = tmp_path / "wh.duckdb"
        con = duckdb.connect(str(db))
        con.execute("CREATE SCHEMA mart")
        con.execute("CREATE TABLE mart.mart__orders (id INTEGER, status VARCHAR, total DECIMAL(18, 2))")
        con.close()
        return db

    @staticmethod
    def _orders_node(**overrides) -> dict:
        node = {
            "resource_type": "model",
            "name": "mart__orders",
            "schema": "mart",
            "original_file_path": "models/marts/mart__orders.sql",
            "config": {"meta": {}},
            "description": "One row per order.",
            "columns": {
                "id": {"name": "id", "description": "Order identifier."},
                "status": {"name": "status", "description": ""},
                "total": {"name": "total"},
            },
        }
        node.update(overrides)
        return {"model.p.mart__orders": node}

    def _scaffold(self, warehouse: Path, tmp_path: Path, nodes: dict | None) -> tuple[Path, dict]:
        dbt_dir = tmp_path / "dbt"
        if nodes is not None:
            _write_manifest(dbt_dir, nodes)
        out = tmp_path / "osi.yaml"
        result = scaffold_osi(warehouse_db=warehouse, out_path=out, project_name="demo", dbt_project_dir=dbt_dir)
        assert result.error is None
        return out, yaml.safe_load(out.read_text())

    def test_model_and_column_descriptions_are_carried_over(self, orders_warehouse, tmp_path) -> None:
        out, doc = self._scaffold(orders_warehouse, tmp_path, self._orders_node())

        dataset = doc["datasets"][0]
        fields = {f["name"]: f for f in dataset["fields"]}
        assert dataset["description"] == "One row per order."
        assert fields["id"]["description"] == "Order identifier."
        assert "description" not in fields["status"]
        assert "description" not in fields["total"]
        assert validate_osi_yaml(out) == []

    def test_empty_model_description_adds_no_key(self, orders_warehouse, tmp_path) -> None:
        _, doc = self._scaffold(orders_warehouse, tmp_path, self._orders_node(description="  ", columns={}))

        assert "description" not in doc["datasets"][0]

    def test_no_manifest_output_matches_a_run_without_descriptions(self, orders_warehouse, tmp_path) -> None:
        _, with_missing_manifest = self._scaffold(orders_warehouse, tmp_path, None)
        plain_out = tmp_path / "plain.yaml"
        scaffold_osi(warehouse_db=orders_warehouse, out_path=plain_out, project_name="demo")

        assert with_missing_manifest == yaml.safe_load(plain_out.read_text())

    def test_unexpected_manifest_shapes_are_ignored(self, orders_warehouse, tmp_path) -> None:
        nodes = self._orders_node(description=["not", "text"], columns=["id"])
        _, doc = self._scaffold(orders_warehouse, tmp_path, nodes)

        assert "description" not in doc["datasets"][0]
        assert all("description" not in f for f in doc["datasets"][0]["fields"])

    def test_column_names_match_case_insensitively(self, tmp_path: Path) -> None:
        db = tmp_path / "wh.duckdb"
        con = duckdb.connect(str(db))
        con.execute("CREATE SCHEMA mart")
        con.execute('CREATE TABLE mart.mart__orders ("OrderID" INTEGER, status VARCHAR)')
        con.close()
        nodes = self._orders_node(columns={"orderid": {"name": "orderid", "description": "Order identifier."}})

        _, doc = self._scaffold(db, tmp_path, nodes)

        fields = {f["name"]: f for f in doc["datasets"][0]["fields"]}
        assert fields["OrderID"]["description"] == "Order identifier."

    def test_manifest_without_descriptions_leaves_the_file_byte_identical(self, orders_warehouse, tmp_path) -> None:
        undocumented = self._orders_node(description="", columns={"id": {"name": "id"}})
        out, _ = self._scaffold(orders_warehouse, tmp_path, undocumented)

        # The same manifest with no description keys at all.
        stripped = self._orders_node()
        for node in stripped.values():
            node.pop("description")
            node["columns"] = {}
        _write_manifest(tmp_path / "dbt", stripped)
        baseline_plain = tmp_path / "baseline_plain.yaml"
        scaffold_osi(
            warehouse_db=orders_warehouse,
            out_path=baseline_plain,
            project_name="demo",
            dbt_project_dir=tmp_path / "dbt",
        )

        assert out.read_bytes() == baseline_plain.read_bytes()
        assert "description:" not in out.read_text().split("datasets:", 1)[1]
