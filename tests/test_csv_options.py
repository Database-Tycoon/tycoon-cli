"""CSV options, errors that name the file, and one table per file for filesystem sources (gh-812)."""

from __future__ import annotations

from pathlib import Path

import duckdb
import pytest
from pydantic import ValidationError

from tycoon.cli import app
from tycoon.core.errors import IngestionError
from tycoon.ingestion.csv_files import table_name_for
from tycoon.ingestion.runner import run_source
from tycoon.project import CsvOptions, ResourceConfig, SourceConfig


@pytest.fixture
def input_dir(tmp_path: Path) -> Path:
    directory = tmp_path / "input"
    directory.mkdir()
    return directory


def _flat(input_dir: Path, **config: object) -> SourceConfig:
    return SourceConfig(
        type="filesystem", schema="raw_files", config={"path": str(input_dir), "file_glob": "*.csv", **config}
    )


def _load(source: SourceConfig, tmp_path: Path) -> dict[str, list[tuple]]:
    """Run the source for real and return its tables' rows, without dlt's own columns."""
    raw = tmp_path / "raw.duckdb"
    run_source("gh812", source, raw_db_path=raw)
    with duckdb.connect(str(raw), read_only=True) as con:
        names = [
            row[0]
            for row in con.execute(
                "SELECT table_name FROM information_schema.tables WHERE table_schema = 'raw_files' "
                "AND NOT starts_with(table_name, '_dlt')"
            ).fetchall()
        ]
        return {
            name: con.execute(f'SELECT * EXCLUDE (_dlt_id, _dlt_load_id) FROM raw_files."{name}"').fetchall()
            for name in names
        }


class TestCsvOptions:
    def test_each_resource_reads_its_file_with_its_own_options(self, input_dir: Path, tmp_path: Path) -> None:
        (input_dir / "contacts.csv").write_text("Notes:\nexported today\nname,company\nAnn,Acme\n")
        (input_dir / "comments.csv").write_text('id,text\n1,"she said \\"hi\\", twice"\n')
        (input_dir / "cafes.csv").write_bytes("name;city\nCaf\u00e9;Paris\n".encode("latin-1"))
        (input_dir / "plain.csv").write_text("a,b\n1,2\n")

        def resource(name: str, **options: object) -> ResourceConfig:
            csv = CsvOptions(**options) if options else None
            return ResourceConfig(table_name=name, path=str(input_dir), file_glob=f"{name}.csv", csv=csv)

        source = SourceConfig(
            type="filesystem",
            schema="raw_files",
            resources=[
                resource("contacts", skiprows=2),
                resource("comments", escapechar="\\"),
                resource("cafes", delimiter=";", encoding="latin-1"),
                resource("plain"),
            ],
        )

        assert _load(source, tmp_path) == {
            "contacts": [("Ann", "Acme")],
            "comments": [(1, 'she said "hi", twice')],
            "cafes": [("Caf\u00e9", "Paris")],
            "plain": [(1, 2)],
        }

    def test_options_work_on_the_flat_config_shape(self, input_dir: Path, tmp_path: Path) -> None:
        (input_dir / "a.csv").write_text("skip me\nx\n1\n")

        assert _load(_flat(input_dir, csv={"skiprows": 1}), tmp_path) == {"gh812": [(1,)]}

    def test_a_misspelled_option_is_an_error_in_both_shapes(self, input_dir: Path, tmp_path: Path) -> None:
        (input_dir / "a.csv").write_text("x\n1\n")

        with pytest.raises(IngestionError, match="skiprow: Extra inputs are not permitted"):
            run_source("gh812", _flat(input_dir, csv={"skiprow": 1}), raw_db_path=tmp_path / "raw.duckdb")
        with pytest.raises(ValidationError, match="skiprow"):
            ResourceConfig.model_validate({"table_name": "a", "path": "data", "csv": {"skiprow": 1}})

    def test_an_option_outside_csv_warns_instead_of_being_ignored_silently(
        self, input_dir: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        (input_dir / "a.csv").write_text("x\n1\n")

        run_source("gh812", _flat(input_dir, skiprows=3), raw_db_path=tmp_path / "raw.duckdb")

        assert "Ignoring unknown filesystem config: skiprows." in " ".join(capsys.readouterr().out.split())


@pytest.mark.parametrize(
    ("content", "cause"),
    [
        (b"a,b\n1,2\n1,2,3\n", "Expected 2 fields in line 3, saw 3"),
        (b"", "No columns to parse from file"),
        (b"a,b\ncaf\xe9,2\n", "'utf-8' codec can't decode byte 0xe9"),
    ],
    ids=["extra-field", "empty", "wrong-encoding"],
)
def test_a_file_that_cannot_be_read_is_named(cli_runner, tmp_path: Path, monkeypatch, content: bytes, cause: str):
    (tmp_path / "tycoon.yml").write_text(
        "name: demo\nsources:\n  files:\n    type: filesystem\n    schema: raw_files\n"
        "    config:\n      path: input\n      file_glob: '**/*.csv'\n"
    )
    nested = tmp_path / "input" / "nested"
    nested.mkdir(parents=True)
    (tmp_path / "input" / "good.csv").write_text("a,b\n1,2\n")
    (nested / "broken.csv").write_bytes(content)
    monkeypatch.chdir(tmp_path)

    result = cli_runner.invoke(app, ["data", "sources", "run", "files"])

    output = " ".join(result.output.split())
    assert result.exit_code == 1
    assert "ERROR Could not read nested/broken.csv:" in output
    assert cause in output
    assert "good.csv" not in output


class TestTablePerFile:
    def test_each_file_loads_into_a_table_named_after_it(self, input_dir: Path, tmp_path: Path) -> None:
        (input_dir / "orders.csv").write_text("order_id\n1\n2\n")
        (input_dir / "SearchQueries.csv").write_text("q\ndbt\n")
        (input_dir / "[old] Company Follows.csv").write_text("name\nAcme\n")

        assert _load(_flat(input_dir, table_per_file=True), tmp_path) == {
            "orders": [(1,), (2,)],
            "search_queries": [("dbt",)],
            "old_company_follows": [("Acme",)],
        }

    @pytest.mark.parametrize(
        ("filename", "table"),
        [
            ("2026 sales.csv", "file_2026_sales"),
            ("a__b.csv", "a_b"),
            ("_draft.csv", "draft"),
            ("Order-Items.csv", "order_items"),
        ],
    )
    def test_names_stay_visible_to_the_staging_scaffold(self, filename: str, table: str) -> None:
        """`data analyze` skips tables with a leading or double underscore, as dlt's own."""
        assert table_name_for(Path(filename)) == table

    def test_two_files_with_the_same_table_name_are_an_error(self, input_dir: Path, tmp_path: Path) -> None:
        (input_dir / "order-items.csv").write_text("a\n1\n")
        (input_dir / "order_items.csv").write_text("a\n2\n")

        with pytest.raises(
            IngestionError, match="order-items.csv and order_items.csv would both load into .*'order_items'"
        ):
            run_source("gh812", _flat(input_dir, table_per_file=True), raw_db_path=tmp_path / "raw.duckdb")

    def test_no_matching_files_leaves_the_tables_alone(self, input_dir: Path, tmp_path: Path) -> None:
        source = _flat(input_dir, table_per_file=True)
        orders = input_dir / "orders.csv"
        orders.write_text("order_id\n1\n")
        assert _load(source, tmp_path) == {"orders": [(1,)]}
        orders.rename(input_dir / "orders.txt")

        assert _load(source, tmp_path) == {"orders": [(1,)]}

    def test_a_remote_path_is_rejected(self, tmp_path: Path) -> None:
        source = SourceConfig(
            type="filesystem",
            schema="raw_files",
            config={"bucket_url": "s3://bucket/data", "file_glob": "*.csv", "table_per_file": True},
        )
        with pytest.raises(IngestionError, match="needs a local `path`"):
            run_source("gh812", source, raw_db_path=tmp_path / "raw.duckdb")
