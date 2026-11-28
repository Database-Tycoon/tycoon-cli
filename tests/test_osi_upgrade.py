"""gh-535: upgrading an OSI v0.1.1 file to the Apache Ossie format."""

from __future__ import annotations

import json
from pathlib import Path

import duckdb
import pytest
import yaml

from tycoon.scaffolding.osi_generator import OSI_VERSION, SENTINEL_LINE, validate_osi_yaml
from tycoon.scaffolding.osi_upgrade import OsiUpgradeError, upgrade_osi_document, upgrade_osi_file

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


class TestUpgradeFile:
    def test_upgraded_file_validates(self, tmp_path):
        path = _write(tmp_path / "osi.yaml", LEGACY)
        result = upgrade_osi_file(path)
        assert result is not None and result.comments_dropped == 0
        assert validate_osi_yaml(path) == []

    def test_counts_dropped_comments_and_keeps_the_sentinel(self, tmp_path):
        path = _write(tmp_path / "osi.yaml", LEGACY, sentinel=True, extra="# my note\n")
        result = upgrade_osi_file(path)
        assert result is not None and result.comments_dropped == 1
        assert path.read_text().startswith(SENTINEL_LINE + "\n")

    def test_current_file_is_left_alone(self, tmp_path):
        path = _write(tmp_path / "osi.yaml", upgrade_osi_document(LEGACY))
        before = path.read_text()
        assert upgrade_osi_file(path) is None
        assert path.read_text() == before

    def test_failed_upgrade_writes_nothing(self, tmp_path):
        body = {"version": "0.1.1", "semantic_model": [{"name": "a"}, {"name": "b"}]}
        path = _write(tmp_path / "osi.yaml", body)
        before = path.read_text()
        with pytest.raises(OsiUpgradeError):
            upgrade_osi_file(path)
        assert path.read_text() == before


class TestCommands:
    @pytest.fixture
    def project(self, tmp_path, monkeypatch):
        from tycoon.config import TycoonConfig

        (tmp_path / "tycoon.yml").write_text("name: test\nsources: {}\n")
        monkeypatch.setattr("tycoon.commands.semantics.config", TycoonConfig(project_root=tmp_path))
        monkeypatch.setattr(duckdb, "connect", lambda *a, **k: pytest.fail("the upgrade must not open the warehouse"))
        return tmp_path

    def test_doctor_names_the_upgrade_instead_of_schema_errors(self, project, cli_runner):
        from tycoon.cli import app

        path = _write(project / "osi.yaml", LEGACY)
        result = cli_runner.invoke(app, ["semantics", "doctor", "--path", str(path)])
        out = " ".join(result.output.split())
        assert result.exit_code == 1
        assert "OSI 0.1.1 format" in out
        assert "tycoon semantics scaffold" in out
        assert "1 validation error" in out

    def test_scaffold_upgrades_a_hand_owned_file_in_place(self, project, cli_runner):
        from tycoon.cli import app

        path = _write(project / "osi.yaml", LEGACY)
        result = cli_runner.invoke(app, ["semantics", "scaffold", "--out", str(path)])
        assert result.exit_code == 0, result.output
        assert "Upgraded" in result.output
        doc = yaml.safe_load(path.read_text())
        assert doc["metrics"][0]["name"] == "revenue"
        assert validate_osi_yaml(path) == []

    def test_scaffold_reports_a_refused_upgrade_and_keeps_the_file(self, project, cli_runner):
        from tycoon.cli import app

        path = _write(project / "osi.yaml", {"version": "0.1.1", "semantic_model": [{"name": "a"}, {"name": "b"}]})
        before = path.read_text()
        result = cli_runner.invoke(app, ["semantics", "scaffold", "--out", str(path)])
        assert result.exit_code == 1
        assert "left unchanged" in " ".join(result.output.split())
        assert path.read_text() == before
