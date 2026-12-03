"""Ingestion module import and decorator tests.

These tests verify that pipeline modules can be imported and that dlt
decorators are properly applied. They do NOT call any external APIs.
"""

from __future__ import annotations

import importlib
from pathlib import Path

import pytest


class TestNYCDotPipeline:
    def test_module_imports(self):
        mod = importlib.import_module("tycoon.ingestion.nyc_dot_pipeline")
        assert mod is not None

    def test_has_run_pipeline(self):
        from tycoon.ingestion import nyc_dot_pipeline

        assert hasattr(nyc_dot_pipeline, "run_pipeline")
        assert callable(nyc_dot_pipeline.run_pipeline)

    def test_has_dlt_source(self):
        from tycoon.ingestion import nyc_dot_pipeline

        # The source function should exist (name matches the @dlt.source decorator)
        assert hasattr(nyc_dot_pipeline, "nyc_dot_source")

    def test_has_dlt_resources(self):
        from tycoon.ingestion import nyc_dot_pipeline

        for name in ("traffic_speeds_nbe", "bus_lanes", "traffic_volume_counts"):
            assert hasattr(nyc_dot_pipeline, name), f"Missing resource: {name}"


class TestMTAPipeline:
    def test_module_imports(self):
        mod = importlib.import_module("tycoon.ingestion.mta_pipeline")
        assert mod is not None

    def test_has_run_pipeline(self):
        from tycoon.ingestion import mta_pipeline

        assert hasattr(mta_pipeline, "run_pipeline")
        assert callable(mta_pipeline.run_pipeline)

    def test_has_dlt_source(self):
        from tycoon.ingestion import mta_pipeline

        assert hasattr(mta_pipeline, "mta_source")

    def test_has_dlt_resources(self):
        from tycoon.ingestion import mta_pipeline

        for name in ("gtfs_routes", "gtfs_stops"):
            assert hasattr(mta_pipeline, name), f"Missing resource: {name}"


class TestMTABusSpeedsPipeline:
    def test_module_imports(self):
        mod = importlib.import_module("tycoon.ingestion.mta_bus_speeds_pipeline")
        assert mod is not None

    def test_has_run_pipeline(self):
        from tycoon.ingestion import mta_bus_speeds_pipeline

        assert hasattr(mta_bus_speeds_pipeline, "run_pipeline")
        assert callable(mta_bus_speeds_pipeline.run_pipeline)

    def test_has_dlt_source(self):
        from tycoon.ingestion import mta_bus_speeds_pipeline

        assert hasattr(mta_bus_speeds_pipeline, "mta_bus_speeds_source")

    def test_has_dlt_source_with_datasets(self):
        from tycoon.ingestion import mta_bus_speeds_pipeline

        # Resources are created dynamically inside the source generator,
        # not as module-level attributes. Verify the datasets dict instead.
        assert hasattr(mta_bus_speeds_pipeline, "MTA_BUS_SPEEDS_DATASETS")
        datasets = mta_bus_speeds_pipeline.MTA_BUS_SPEEDS_DATASETS
        assert "2023-2024" in datasets
        assert "2025" in datasets


class TestBuildRestApiSource:
    """Regression tests for issue #32: rest_api source build broke because
    `tycoon data sources add rest_api` writes a flat config to tycoon.yml,
    but dlt's `rest_api_source` requires the wrapped RESTAPIConfig shape."""

    def test_normalize_wraps_flat_base_url_under_client(self):
        from tycoon.ingestion.runner import _normalize_rest_api_config

        out = _normalize_rest_api_config(
            {
                "base_url": "https://pokeapi.co/api/v2/",
                "resources": "pokemon,berry,type",
            }
        )
        assert out["client"] == {"base_url": "https://pokeapi.co/api/v2/"}
        assert "base_url" not in out
        assert out["resources"] == ["pokemon", "berry", "type"]

    def test_normalize_passes_through_already_wrapped_config(self):
        """Hand-authored / pre-wrapped shapes shouldn't be re-wrapped."""
        from tycoon.ingestion.runner import _normalize_rest_api_config

        already_wrapped = {
            "client": {"base_url": "https://api.example.com", "auth": {"token": "x"}},
            "resources": [{"name": "users", "endpoint": "users"}],
        }
        out = _normalize_rest_api_config(already_wrapped)
        assert out["client"]["base_url"] == "https://api.example.com"
        assert out["client"]["auth"] == {"token": "x"}
        # resources list passed through unchanged
        assert out["resources"] == [{"name": "users", "endpoint": "users"}]

    def test_normalize_handles_list_resources(self):
        """Resources arriving as a list (hand-authored) stay a list."""
        from tycoon.ingestion.runner import _normalize_rest_api_config

        out = _normalize_rest_api_config({"base_url": "https://x", "resources": ["a", "b"]})
        assert out["resources"] == ["a", "b"]

    def test_normalize_drops_empty_resource_entries(self):
        """`resources: 'a,,b, ,'` shouldn't produce empty strings."""
        from tycoon.ingestion.runner import _normalize_rest_api_config

        out = _normalize_rest_api_config({"base_url": "https://x", "resources": "a,,b, ,"})
        assert out["resources"] == ["a", "b"]

    def test_build_rest_api_source_constructs_dlt_source(self):
        """End-to-end: the flat config that tycoon.yml stores produces a
        valid dlt source. Before the fix, dlt's validator raised
        `Path '.': missing required fields {'client'}`."""
        from tycoon.ingestion.runner import _build_rest_api_source
        from tycoon.project import SourceConfig

        sc = SourceConfig(
            type="rest_api",
            schema="raw_pokeapi",
            config={
                "base_url": "https://pokeapi.co/api/v2/",
                "resources": "pokemon,berry,type",
            },
        )
        source = _build_rest_api_source(sc)
        resource_names = {r.name for r in source.resources.values()}
        assert {"pokemon", "berry", "type"}.issubset(resource_names)


class TestBuildFilesystemSource:
    """Unit tests for _build_filesystem_source glob-based dispatch."""

    def _make_source_config(self, tmp_path, file_glob: str) -> SourceConfig:
        """Seed one file the glob matches, since a local glob that matches
        nothing builds no resource at all (gh-240)."""
        from tycoon.project import SourceConfig

        (tmp_path / file_glob.replace("**/", "").replace("*", "sample")).write_text("")
        return SourceConfig(
            type="filesystem",
            schema="raw_files",
            config={"path": str(tmp_path), "file_glob": file_glob},
        )

    def test_csv_glob_returns_dlt_source(self, tmp_path):
        """CSV glob should pipe through read_csv, producing a transformer resource.

        gh-223: the flat shape now goes through _build_filesystem_resource
        with a placeholder name (renamed again by run_source() after the
        tycoon source's own name), so the resource name is the placeholder,
        not dlt's default "read_csv" — only is_transformer distinguishes
        the dispatch here.
        """
        from tycoon.ingestion.runner import _build_filesystem_source

        source_config = self._make_source_config(tmp_path, "*.csv")
        result = _build_filesystem_source(source_config)
        assert result is not None
        assert result.is_transformer is True

    def test_parquet_glob_returns_dlt_source(self, tmp_path):
        """Parquet glob should pipe through read_parquet, producing a transformer resource."""
        from tycoon.ingestion.runner import _build_filesystem_source

        source_config = self._make_source_config(tmp_path, "*.parquet")
        result = _build_filesystem_source(source_config)
        assert result is not None
        assert result.is_transformer is True

    def test_jsonl_glob_returns_dlt_source(self, tmp_path):
        """JSONL glob should pipe through read_jsonl, producing a transformer resource."""
        from tycoon.ingestion.runner import _build_filesystem_source

        source_config = self._make_source_config(tmp_path, "*.jsonl")
        result = _build_filesystem_source(source_config)
        assert result is not None
        assert result.is_transformer is True

    def test_unknown_glob_returns_raw_filesystem_source(self, tmp_path, capsys):
        """An unrecognised glob should fall back to the raw filesystem
        resource, with a warning that it isn't parsed into rows (gh-228).
        Plain `.json` (not `.jsonl`) is deliberately still unrecognized:
        a single JSON document isn't the newline-delimited shape
        read_jsonl() expects.
        """
        from tycoon.ingestion.runner import _build_filesystem_source

        source_config = self._make_source_config(tmp_path, "**/*.json")
        result = _build_filesystem_source(source_config)
        assert result is not None
        assert "isn't a recognized format" in capsys.readouterr().out.lower()
        # Raw filesystem source is not a transformer
        assert result.is_transformer is False

    def test_resources_list_returns_one_named_resource_per_entry(self, tmp_path):
        """gh-224/gh-225: a multi-resource source builds one resource per
        entry, each renamed to its own table_name, not the shared source name."""
        from tycoon.ingestion.runner import _build_filesystem_source
        from tycoon.project import ResourceConfig, SourceConfig

        games_dir = tmp_path / "input"
        sensors_dir = tmp_path / "sensors" / "day1"
        games_dir.mkdir()
        sensors_dir.mkdir(parents=True)
        (games_dir / "games.csv").write_text("id\n1\n")
        (sensors_dir / "readings.parquet").write_text("")

        source_config = SourceConfig(
            type="filesystem",
            schema="raw_arcade",
            resources=[
                ResourceConfig(table_name="arcade_games", path=str(games_dir), file_glob="games.csv"),
                ResourceConfig(table_name="sensor_readings", path=str(tmp_path / "sensors"), file_glob="**/*.parquet"),
            ],
        )
        result = _build_filesystem_source(source_config)
        assert isinstance(result, list)
        assert len(result) == 2
        assert result[0].name == "arcade_games"
        assert result[1].name == "sensor_readings"


class TestFilesystemConfigValidation:
    """gh-223: filesystem sources fail loudly on missing config instead of
    silently defaulting, and warn (without failing) on a local glob that
    matches nothing."""

    def test_missing_path_raises_instead_of_defaulting_to_cwd(self):
        """Previously: cfg.get("bucket_url", cfg.get("path", ".")) silently
        scanned the current working directory when neither key was set."""
        from tycoon.ingestion.runner import IngestionError, _build_filesystem_source
        from tycoon.project import SourceConfig

        source_config = SourceConfig(type="filesystem", schema="raw_files", config={"file_glob": "*.csv"})
        with pytest.raises(IngestionError, match="path"):
            _build_filesystem_source(source_config)

    def test_resource_missing_path_raises(self):
        from tycoon.ingestion.runner import IngestionError, _build_filesystem_source
        from tycoon.project import ResourceConfig, SourceConfig

        source_config = SourceConfig(
            type="filesystem",
            schema="raw_arcade",
            resources=[ResourceConfig(table_name="games", path="", file_glob="games.csv")],
        )
        with pytest.raises(IngestionError, match="games"):
            _build_filesystem_source(source_config)

    def test_local_glob_with_no_matches_warns_and_skips(self, tmp_path, capsys):
        """A typo'd glob shouldn't look identical to a genuinely empty source,
        and must not build a resource whose empty "replace" load would
        truncate an existing table (gh-240)."""
        from tycoon.ingestion.runner import _build_filesystem_source
        from tycoon.project import SourceConfig

        empty_dir = tmp_path / "input"
        empty_dir.mkdir()

        source_config = SourceConfig(
            type="filesystem",
            schema="raw_files",
            config={"path": str(empty_dir), "file_glob": "*.csv"},
        )
        result = _build_filesystem_source(source_config)  # must not raise
        assert result is None
        assert "no files matched" in capsys.readouterr().out.lower()

    def test_local_glob_with_matches_does_not_warn(self, tmp_path, capsys):
        from tycoon.ingestion.runner import _build_filesystem_source
        from tycoon.project import SourceConfig

        input_dir = tmp_path / "input"
        input_dir.mkdir()
        (input_dir / "data.csv").write_text("id\n1\n")

        source_config = SourceConfig(
            type="filesystem",
            schema="raw_files",
            config={"path": str(input_dir), "file_glob": "*.csv"},
        )
        _build_filesystem_source(source_config)
        assert "no files matched" not in capsys.readouterr().out.lower()

    def test_remote_bucket_url_skips_the_local_glob_check(self, capsys):
        """S3/GCS/Azure aren't supported yet (see the parent tracking issue's
        deferred scope) — the local-glob check must not misfire on them."""
        from tycoon.ingestion.runner import _build_filesystem_source
        from tycoon.project import SourceConfig

        source_config = SourceConfig(
            type="filesystem",
            schema="raw_files",
            config={"path": "s3://some-bucket/data", "file_glob": "*.csv"},
        )
        result = _build_filesystem_source(source_config)  # must not raise or warn
        assert result is not None
        assert "no files matched" not in capsys.readouterr().out.lower()


class TestRunSourceDispatch:
    """Regression: native source types (filesystem, rest_api, sql_database)
    must take precedence over the catalog dispatch.

    Catalog dispatch requires ``~/.tycoon/sources/<type>/`` to exist
    (populated by ``dlt init``). On a fresh machine or CI runner that
    directory doesn't exist, so catalog-path dispatch raises
    ``IngestionError("...not installed")`` before the native builder
    can take over. These types ship with dlt core — they don't need
    the catalog install step.
    """

    def test_filesystem_in_native_builders(self):
        """`filesystem` must be in _NATIVE_BUILDERS so catalog is bypassed."""
        from tycoon.ingestion.runner import _NATIVE_BUILDERS

        assert "filesystem" in _NATIVE_BUILDERS

    def test_rest_api_in_native_builders(self):
        from tycoon.ingestion.runner import _NATIVE_BUILDERS

        assert "rest_api" in _NATIVE_BUILDERS

    def test_sql_database_in_native_builders(self):
        from tycoon.ingestion.runner import _NATIVE_BUILDERS

        assert "sql_database" in _NATIVE_BUILDERS

    def test_native_types_also_in_catalog(self):
        """Sanity: native types are ALSO in the catalog (for browsing).
        The dispatch precedence — not the catalog registration — is what
        matters for correctness."""
        from tycoon.ingestion.catalog import CATALOG

        for native in ("rest_api", "filesystem"):
            assert native in CATALOG, f"{native} should still appear in the catalog for browsing"


class TestRunCatalogProjectLocalSourcesDir:
    """`_run_catalog` resolves a project-local sources dir once the project
    has its own `.venv` (gh-263), instead of always reading/writing
    `~/.tycoon/sources/`."""

    def test_uses_project_local_dir_when_venv_exists(self, tmp_path, monkeypatch, sys_path_copy):
        import sys
        import types

        import tycoon.config as cfg_mod
        from tycoon.config import TycoonConfig
        from tycoon.ingestion import runner
        from tycoon.project import SourceConfig

        (tmp_path / ".venv").mkdir()
        monkeypatch.setattr(cfg_mod, "config", TycoonConfig(project_root=tmp_path))

        expected_dir = tmp_path / ".tycoon" / "sources"
        monkeypatch.setattr(
            runner,
            "is_source_installed",
            lambda source_type, sources_dir: sources_dir == expected_dir,
        )
        monkeypatch.setattr(runner, "get_run_module_path", lambda source_type: "fake_gh263_pkg._run")

        fake_pipeline = object()
        fake_load_info = types.SimpleNamespace(raise_on_failed_jobs=lambda: None)
        fake_mod = types.ModuleType("fake_gh263_pkg._run")
        fake_mod.run_pipeline = lambda *a, **k: (fake_pipeline, fake_load_info)
        monkeypatch.setitem(sys.modules, "fake_gh263_pkg._run", fake_mod)

        source_config = SourceConfig(type="github", schema="raw_github", config={})
        pipeline, load_info = runner._run_catalog("github", "gh", source_config, tmp_path / "raw.duckdb")

        assert pipeline is fake_pipeline
        assert load_info is fake_load_info
        assert str(expected_dir) in sys.path

    def test_falls_back_to_global_dir_without_venv(self, tmp_path, monkeypatch, sys_path_copy):
        import sys
        import types

        import tycoon.config as cfg_mod
        from tycoon.config import TycoonConfig
        from tycoon.ingestion import runner
        from tycoon.ingestion.source_manager import SOURCES_DIR
        from tycoon.project import SourceConfig

        monkeypatch.setattr(cfg_mod, "config", TycoonConfig(project_root=tmp_path))

        monkeypatch.setattr(
            runner,
            "is_source_installed",
            lambda source_type, sources_dir: sources_dir == SOURCES_DIR,
        )
        monkeypatch.setattr(runner, "get_run_module_path", lambda source_type: "fake_gh263_global_pkg._run")

        fake_pipeline = object()
        fake_load_info = types.SimpleNamespace(raise_on_failed_jobs=lambda: None)
        fake_mod = types.ModuleType("fake_gh263_global_pkg._run")
        fake_mod.run_pipeline = lambda *a, **k: (fake_pipeline, fake_load_info)
        monkeypatch.setitem(sys.modules, "fake_gh263_global_pkg._run", fake_mod)

        source_config = SourceConfig(type="github", schema="raw_github", config={})
        pipeline, load_info = runner._run_catalog("github", "gh", source_config, tmp_path / "raw.duckdb")

        assert pipeline is fake_pipeline
        assert str(SOURCES_DIR) in sys.path

    def test_real_import_from_project_local_dir(self, tmp_path, monkeypatch, sys_path_copy):
        """Unmocked: installs a real shim on disk via `install_source` and
        lets `_run_catalog`'s own `sys.path.insert` + `importlib.import_module`
        find and run it, rather than stubbing `sys.modules` directly. Every
        other test in this class patches `is_source_installed` and
        `get_run_module_path` and injects a fake module, so the actual
        resolved-directory import path was never exercised for real
        (gh-263 review)."""
        import sys

        import tycoon.config as cfg_mod
        from tycoon.config import TycoonConfig
        from tycoon.ingestion import runner
        from tycoon.ingestion.source_manager import install_source
        from tycoon.project import SourceConfig

        (tmp_path / ".venv").mkdir()
        monkeypatch.setattr(cfg_mod, "config", TycoonConfig(project_root=tmp_path))

        sources_dir = tmp_path / ".tycoon" / "sources"
        assert install_source("rest_api", sources_dir) is True
        # install_source writes the real production shim, which would hit
        # the network when run_pipeline() builds a live rest_api_source.
        # Overwrite it with a stub so this test stays fast and offline while
        # still exercising the real sys.path insert + importlib resolution
        # against the file install_source actually wrote to disk.
        (sources_dir / "rest_api" / "_run.py").write_text(
            "def run_pipeline(name, source_config, raw_db_path, max_records=None):\n"
            "    class _FakeLoadInfo:\n"
            "        def raise_on_failed_jobs(self):\n"
            "            pass\n"
            "    return ('real-pipeline', _FakeLoadInfo())\n"
        )

        source_config = SourceConfig(type="rest_api", schema="raw_api", config={})
        try:
            pipeline, _load_info = runner._run_catalog("rest_api", "api", source_config, tmp_path / "raw.duckdb")
            assert pipeline == "real-pipeline"
            assert str(sources_dir) in sys.path
        finally:
            # "rest_api._run" is the real module name the production code
            # resolves to, not a test-local fake name. Drop it from the
            # import cache so later tests re-resolve from their own sources
            # dir instead of reusing this test's stub.
            sys.modules.pop("rest_api._run", None)
            sys.modules.pop("rest_api", None)

    def test_warns_when_no_project_venv(self, tmp_path, monkeypatch, sys_path_copy, capsys):
        """gh-265: nudge toward gh-262's project-local model right before
        falling back to the shared source-code location."""
        import sys
        import types

        import tycoon.config as cfg_mod
        from tycoon.config import TycoonConfig
        from tycoon.ingestion import runner
        from tycoon.project import SourceConfig

        monkeypatch.setattr(cfg_mod, "config", TycoonConfig(project_root=tmp_path))
        monkeypatch.setattr(runner, "is_source_installed", lambda *a, **k: True)
        monkeypatch.setattr(runner, "get_run_module_path", lambda source_type: "fake_gh265_pkg._run")

        fake_load_info = types.SimpleNamespace(raise_on_failed_jobs=lambda: None)
        fake_mod = types.ModuleType("fake_gh265_pkg._run")
        fake_mod.run_pipeline = lambda *a, **k: (object(), fake_load_info)
        monkeypatch.setitem(sys.modules, "fake_gh265_pkg._run", fake_mod)

        source_config = SourceConfig(type="github", schema="raw_github", config={})
        runner._run_catalog("github", "gh", source_config, tmp_path / "raw.duckdb")

        captured = capsys.readouterr()
        combined = " ".join((captured.out + captured.err).split())
        assert "doesn't have its own .venv yet" in combined
        assert "tycoon setup" in combined

    def test_no_warning_when_project_venv_exists(self, tmp_path, monkeypatch, sys_path_copy, capsys):
        import sys
        import types

        import tycoon.config as cfg_mod
        from tycoon.config import TycoonConfig
        from tycoon.ingestion import runner
        from tycoon.project import SourceConfig

        (tmp_path / ".venv").mkdir()
        monkeypatch.setattr(cfg_mod, "config", TycoonConfig(project_root=tmp_path))
        monkeypatch.setattr(runner, "is_source_installed", lambda *a, **k: True)
        monkeypatch.setattr(runner, "get_run_module_path", lambda source_type: "fake_gh265b_pkg._run")

        fake_load_info = types.SimpleNamespace(raise_on_failed_jobs=lambda: None)
        fake_mod = types.ModuleType("fake_gh265b_pkg._run")
        fake_mod.run_pipeline = lambda *a, **k: (object(), fake_load_info)
        monkeypatch.setitem(sys.modules, "fake_gh265b_pkg._run", fake_mod)

        source_config = SourceConfig(type="github", schema="raw_github", config={})
        runner._run_catalog("github", "gh", source_config, tmp_path / "raw.duckdb")

        captured = capsys.readouterr()
        assert "doesn't have its own .venv yet" not in (captured.out + captured.err)

    def test_installed_globally_but_not_project_local_points_at_migrate(self, tmp_path, monkeypatch, sys_path_copy):
        """The must-fix: a source installed before the project had its own
        `.venv` stops resolving once `resolve_sources_dir` switches to the
        project-local directory. The error must say where it actually is and
        give a real command to recover, not just "not installed" (gh-263
        review)."""
        import tycoon.config as cfg_mod
        from tycoon.config import TycoonConfig
        from tycoon.ingestion import runner
        from tycoon.ingestion.runner import IngestionError
        from tycoon.ingestion.source_manager import install_source
        from tycoon.project import SourceConfig

        (tmp_path / ".venv").mkdir()
        monkeypatch.setattr(cfg_mod, "config", TycoonConfig(project_root=tmp_path))

        global_dir = tmp_path / "global-sources"
        monkeypatch.setattr(runner, "SOURCES_DIR", global_dir)
        assert install_source("rest_api", global_dir) is True

        source_config = SourceConfig(type="rest_api", schema="raw_api", config={})

        with pytest.raises(IngestionError) as exc_info:
            runner._run_catalog("rest_api", "api", source_config, tmp_path / "raw.duckdb")

        message = str(exc_info.value)
        assert "installed globally" in message
        assert str(global_dir) in message
        assert "tycoon data sources migrate rest_api" in message


class TestUnexpandedEnvVarCheck:
    """Regression test for Stephen's review on gh-224 / PR #230: a resource's
    own path/file_glob can carry an unexpanded ${VAR} just like the flat
    config shape, and it needs the same diagnostic — otherwise a typo'd or
    unset env var silently loads zero rows with no error anywhere."""

    def test_flat_config_value_detected(self):
        from tycoon.ingestion.runner import _check_unexpanded_env_vars
        from tycoon.project import SourceConfig

        source_config = SourceConfig(
            type="rest_api",
            schema="raw_api",
            config={"base_url": "${API_BASE_URL}"},
        )
        assert _check_unexpanded_env_vars(source_config) == [("base_url", "${API_BASE_URL}")]

    def test_resource_path_and_glob_detected(self):
        from tycoon.ingestion.runner import _check_unexpanded_env_vars
        from tycoon.project import ResourceConfig, SourceConfig

        source_config = SourceConfig(
            type="filesystem",
            schema="raw_files",
            resources=[
                ResourceConfig(table_name="widgets", path="${DATA_DIR}/widgets", file_glob="*.csv"),
                ResourceConfig(table_name="gadgets", path="/tmp/gadgets", file_glob="${GADGET_GLOB}"),
            ],
        )
        bad_pairs = _check_unexpanded_env_vars(source_config)
        assert ("resources[0].path", "${DATA_DIR}") in bad_pairs
        assert ("resources[1].file_glob", "${GADGET_GLOB}") in bad_pairs

    def test_no_bad_pairs_when_fully_expanded(self):
        from tycoon.ingestion.runner import _check_unexpanded_env_vars
        from tycoon.project import ResourceConfig, SourceConfig

        source_config = SourceConfig(
            type="filesystem",
            schema="raw_files",
            resources=[ResourceConfig(table_name="widgets", path="/data/widgets", file_glob="*.csv")],
        )
        assert _check_unexpanded_env_vars(source_config) == []

    def test_run_source_warns_for_unexpanded_var_on_native_dispatch(self, tmp_path, capsys):
        """End-to-end: before this fix, only the catalog dispatch path
        (_run_catalog) called _check_unexpanded_env_vars, so a native
        builder (filesystem, rest_api, sql_database) never warned about an
        unexpanded ${VAR} at all, flat config included. Uses the flat shape
        here since it's what this layer's filesystem builder reads; a
        resources-shaped source runs through the same warning call.

        The bad var is scoped to a bounded glob (*.csv under a
        nonexistent literal directory), not "**/*", so a miss resolves to
        zero matches instead of walking the whole working tree.
        """
        import shutil
        from pathlib import Path

        from tycoon.ingestion.runner import run_source
        from tycoon.project import SourceConfig

        raw_db_path = tmp_path / "raw.duckdb"
        pipeline_name = "test_gh224_unexpanded_env_var"
        try:
            source_config = SourceConfig(
                type="filesystem",
                schema="raw_test",
                config={"path": "${UNSET_TYCOON_TEST_VAR}", "file_glob": "*.csv"},
            )
            run_source(pipeline_name, source_config, raw_db_path=raw_db_path)

            out = capsys.readouterr().out.lower()
            assert "config key 'path'" in out
            assert "${unset_tycoon_test_var}" in out
        finally:
            shutil.rmtree(Path.home() / ".dlt" / "pipelines" / pipeline_name, ignore_errors=True)


class TestFilesystemResourceNaming:
    """Regression test for issue #222: two filesystem sources sharing a
    schema, each pointed at a different file, used to collide into one
    table because dlt's read_csv() transformer always names its resource
    "read_csv" regardless of which tycoon source built it. run_source()
    now renames the resource after the tycoon source's own name."""

    def test_two_filesystem_sources_land_in_separate_tables(self, tmp_path):
        import shutil
        from pathlib import Path

        import duckdb

        from tycoon.ingestion.runner import run_source
        from tycoon.project import SourceConfig

        input_dir = tmp_path / "input"
        input_dir.mkdir()
        (input_dir / "a.csv").write_text("id,value\n1,foo\n2,bar\n")
        (input_dir / "b.csv").write_text("id,value\n1,baz\n")

        raw_db_path = tmp_path / "raw.duckdb"
        pipeline_names = ["test_gh222_source_a", "test_gh222_source_b"]

        try:
            for name, glob in zip(pipeline_names, ["a.csv", "b.csv"]):
                source_config = SourceConfig(
                    type="filesystem",
                    schema="raw_test",
                    config={"path": str(input_dir), "file_glob": glob},
                )
                run_source(name, source_config, raw_db_path=raw_db_path)

            con = duckdb.connect(str(raw_db_path), read_only=True)
            tables = {
                row[0]
                for row in con.sql(
                    "select table_name from information_schema.tables where table_schema = 'raw_test'"
                ).fetchall()
            }
            con.close()

            assert "test_gh222_source_a" in tables
            assert "test_gh222_source_b" in tables
        finally:
            for name in pipeline_names:
                shutil.rmtree(Path.home() / ".dlt" / "pipelines" / name, ignore_errors=True)


class TestLegacyFilesystemTableWarning:
    """Regression test for Stephen's review on #229: existing projects on
    the old flat config shape silently start writing to a new table name
    after the gh-222 fix, while their dbt models keep selecting the old,
    now-frozen table. Since that can't be fixed automatically (the old
    table is data, not something safe to drop unprompted), run_source()
    warns whenever the legacy table is still present."""

    def test_warns_when_legacy_table_present(self, tmp_path, capsys):
        import shutil
        from pathlib import Path

        import duckdb

        from tycoon.ingestion.runner import run_source
        from tycoon.project import SourceConfig

        input_dir = tmp_path / "input"
        input_dir.mkdir()
        (input_dir / "widgets.csv").write_text("id,value\n1,foo\n")

        raw_db_path = tmp_path / "raw.duckdb"

        # Simulate a project that ingested before the gh-222 fix: the
        # pre-fix generic table already exists in the target schema.
        con = duckdb.connect(str(raw_db_path))
        con.execute("CREATE SCHEMA raw_test")
        con.execute("CREATE TABLE raw_test.read_csv (id INTEGER, value VARCHAR)")
        con.execute("INSERT INTO raw_test.read_csv VALUES (1, 'stale')")
        con.close()

        pipeline_name = "test_gh222_legacy_warning"
        try:
            source_config = SourceConfig(
                type="filesystem",
                schema="raw_test",
                config={"path": str(input_dir), "file_glob": "widgets.csv"},
            )
            run_source(pipeline_name, source_config, raw_db_path=raw_db_path)

            out = capsys.readouterr().out.lower()
            assert "raw_test.read_csv" in out
            assert pipeline_name.lower() in out
        finally:
            shutil.rmtree(Path.home() / ".dlt" / "pipelines" / pipeline_name, ignore_errors=True)

    def test_no_warning_when_no_legacy_table(self, tmp_path, capsys):
        import shutil
        from pathlib import Path

        from tycoon.ingestion.runner import run_source
        from tycoon.project import SourceConfig

        input_dir = tmp_path / "input"
        input_dir.mkdir()
        (input_dir / "widgets.csv").write_text("id,value\n1,foo\n")

        raw_db_path = tmp_path / "raw.duckdb"
        pipeline_name = "test_gh222_no_legacy_warning"
        try:
            source_config = SourceConfig(
                type="filesystem",
                schema="raw_test",
                config={"path": str(input_dir), "file_glob": "widgets.csv"},
            )
            run_source(pipeline_name, source_config, raw_db_path=raw_db_path)

            out = capsys.readouterr().out.lower()
            assert "still exists from before" not in out
        finally:
            shutil.rmtree(Path.home() / ".dlt" / "pipelines" / pipeline_name, ignore_errors=True)


class TestMultiResourceFilesystemSource:
    """Regression test for issue #225: a single source with multiple
    resources runs as one pipeline and lands each resource in its own
    table, using each resource's own table_name."""

    def test_two_resources_one_source_land_in_separate_tables(self, tmp_path):
        import shutil
        from pathlib import Path

        import duckdb

        from tycoon.ingestion.runner import run_source
        from tycoon.project import ResourceConfig, SourceConfig

        input_dir = tmp_path / "input"
        input_dir.mkdir()
        (input_dir / "games.csv").write_text("id,value\n1,foo\n2,bar\n")
        (input_dir / "players.csv").write_text("id,value\n1,baz\n")

        raw_db_path = tmp_path / "raw.duckdb"
        pipeline_name = "test_gh225_arcade"

        try:
            source_config = SourceConfig(
                type="filesystem",
                schema="raw_test",
                resources=[
                    ResourceConfig(table_name="test_gh225_games", path=str(input_dir), file_glob="games.csv"),
                    ResourceConfig(table_name="test_gh225_players", path=str(input_dir), file_glob="players.csv"),
                ],
            )
            run_source(pipeline_name, source_config, raw_db_path=raw_db_path)

            con = duckdb.connect(str(raw_db_path), read_only=True)
            tables = {
                row[0]
                for row in con.sql(
                    "select table_name from information_schema.tables where table_schema = 'raw_test'"
                ).fetchall()
            }
            games_rows = con.execute('SELECT count(*) FROM raw_test."test_gh225_games"').fetchone()
            players_rows = con.execute('SELECT count(*) FROM raw_test."test_gh225_players"').fetchone()
            con.close()

            assert "test_gh225_games" in tables
            assert "test_gh225_players" in tables
            assert games_rows is not None and games_rows[0] == 2
            assert players_rows is not None and players_rows[0] == 1
        finally:
            shutil.rmtree(Path.home() / ".dlt" / "pipelines" / pipeline_name, ignore_errors=True)


# ---------------------------------------------------------------------------
# dlt write_disposition contract — replace / append / merge
# ---------------------------------------------------------------------------


class TestWriteDispositionContract:
    """Lock in the row-level contract of dlt's three write modes against
    DuckDB. These tests use small in-process resources (no network) so
    a regression in either dlt or duckdb-destination wiring shows up
    immediately, not only when running the live e2e suite.

    The modes:

    - replace : second load wipes the table and writes only the new rows.
    - append  : second load adds rows on top of the first; primary key
                duplication is allowed.
    - merge   : second load upserts on the declared primary key; second
                batch's values win for matching keys, novel keys land.
    """

    def _run_two_loads(
        self,
        tmp_path,
        *,
        write_disposition: str,
        primary_key: str | None = None,
    ) -> list[tuple]:
        """Load two batches with the given disposition; return the final
        (id, name) rows ordered by id."""
        import dlt

        first = [{"id": 1, "name": "a"}, {"id": 2, "name": "b"}]
        second = [{"id": 2, "name": "B-updated"}, {"id": 3, "name": "c"}]

        kwargs: dict = {"name": "items", "write_disposition": write_disposition}
        if primary_key is not None:
            kwargs["primary_key"] = primary_key

        @dlt.resource(**kwargs)
        def items_first():
            yield from first

        @dlt.resource(**kwargs)
        def items_second():
            yield from second

        db_path = tmp_path / "raw.duckdb"
        pipeline = dlt.pipeline(
            pipeline_name="write_mode_test",
            destination=dlt.destinations.duckdb(str(db_path)),
            dataset_name="raw_test",
            pipelines_dir=str(tmp_path / "_dlt"),
        )
        pipeline.run(items_first())
        pipeline.run(items_second())

        import duckdb

        con = duckdb.connect(str(db_path), read_only=True)
        try:
            return sorted(
                con.execute("SELECT id, name FROM raw_test.items").fetchall(),
                key=lambda r: (r[0], r[1]),
            )
        finally:
            con.close()

    def test_replace_keeps_only_second_batch(self, tmp_path):
        rows = self._run_two_loads(tmp_path, write_disposition="replace")
        assert rows == [(2, "B-updated"), (3, "c")], rows

    def test_append_keeps_both_batches(self, tmp_path):
        rows = self._run_two_loads(tmp_path, write_disposition="append")
        # 2 + 2 = 4 rows total. Two rows have id=2 (one from each batch);
        # we sort by (id, name) so the order is deterministic.
        assert rows == [(1, "a"), (2, "B-updated"), (2, "b"), (3, "c")], rows

    def test_merge_upserts_on_primary_key(self, tmp_path):
        rows = self._run_two_loads(tmp_path, write_disposition="merge", primary_key="id")
        # id=1 carries from batch 1; id=2 wins from batch 2; id=3 added.
        assert rows == [(1, "a"), (2, "B-updated"), (3, "c")], rows


class TestGoogleSheetsShim:
    """The Google Sheets ``_run.py`` shim (#52) is downloaded on demand, so it
    can't be imported normally. We exec the exact shim string that ships in
    ``_SHIMS`` against a mocked ``dlt`` + ``google_sheets`` to verify it
    translates tycoon's flat config into ``google_spreadsheet`` kwargs.
    """

    def _exec_shim(self, monkeypatch, *, config, max_records=None, creds_file=None):
        """Run the shim with fake ``dlt``/``google_sheets`` modules injected.

        Returns the kwargs the shim passed to ``google_spreadsheet`` plus the
        fake source object (so callers can assert ``add_limit`` behaviour).
        """
        import sys
        import types

        captured: dict = {}

        class _FakeSource:
            def __init__(self):
                self.limit = None

            def add_limit(self, n):
                self.limit = n
                return self

        fake_source = _FakeSource()

        def google_spreadsheet(**kwargs):
            captured["kwargs"] = kwargs
            return fake_source

        fake_gs = types.ModuleType("google_sheets")
        fake_gs.google_spreadsheet = google_spreadsheet

        class _FakePipeline:
            def run(self, source):
                captured["ran"] = source
                return "LOAD_INFO"

        fake_dlt = types.ModuleType("dlt")
        fake_dlt.pipeline = lambda **kw: _FakePipeline()
        fake_dlt.destinations = types.SimpleNamespace(duckdb=lambda path: ("duckdb", path))

        # The shim imports tycoon.ingestion.destination, which needs the real
        # dlt. Load it before dlt is faked so the class passes run on its own.
        import tycoon.ingestion.destination  # noqa: F401

        monkeypatch.setitem(sys.modules, "google_sheets", fake_gs)
        monkeypatch.setitem(sys.modules, "dlt", fake_dlt)

        from tycoon.ingestion.source_manager import _SHIMS

        ns: dict = {}
        exec(_SHIMS["google_sheets"], ns)

        source_config = types.SimpleNamespace(config=config, schema_name="raw_google_sheets")
        pipeline, load_info = ns["run_pipeline"]("my-sheet", source_config, "/tmp/raw.duckdb", max_records=max_records)
        return captured, fake_source, load_info

    def test_passes_spreadsheet_and_range_subset(self, monkeypatch):
        captured, _src, _ = self._exec_shim(
            monkeypatch,
            config={
                "spreadsheet_url_or_id": "https://docs.google.com/spreadsheets/d/ABC/edit",
                "range_names": "Sheet1, Q1 2026!A1:F",
            },
        )
        kwargs = captured["kwargs"]
        assert kwargs["spreadsheet_url_or_id"].endswith("/d/ABC/edit")
        # Comma-split, trimmed.
        assert kwargs["range_names"] == ["Sheet1", "Q1 2026!A1:F"]

    def test_blank_range_omits_range_names(self, monkeypatch):
        """Empty range → load all sheets: omit the kwarg, let dlt default."""
        captured, _src, _ = self._exec_shim(
            monkeypatch,
            config={"spreadsheet_url_or_id": "ABC", "range_names": ""},
        )
        assert "range_names" not in captured["kwargs"]

    def test_service_account_json_loaded_as_dict(self, monkeypatch, tmp_path):
        key_file = tmp_path / "sa.json"
        key_file.write_text('{"type": "service_account", "project_id": "demo"}')
        captured, _src, _ = self._exec_shim(
            monkeypatch,
            config={"spreadsheet_url_or_id": "ABC", "credentials_path": str(key_file)},
        )
        assert captured["kwargs"]["credentials"] == {
            "type": "service_account",
            "project_id": "demo",
        }

    def test_missing_creds_path_falls_back_to_dlt(self, monkeypatch):
        """A blank/absent key path passes no ``credentials`` — dlt then resolves
        from env / secrets.toml (the ADC / OAuth path)."""
        captured, _src, _ = self._exec_shim(
            monkeypatch,
            config={"spreadsheet_url_or_id": "ABC", "credentials_path": ""},
        )
        assert "credentials" not in captured["kwargs"]

    def test_creds_path_that_is_not_a_file_is_an_error(self, monkeypatch, tmp_path):
        # gh-349: a wrong path used to pass no credentials, so dlt fell back to
        # its own lookup and could open a browser sign-in.
        missing = tmp_path / "nope.json"
        with pytest.raises(ValueError, match="is not a file"):
            self._exec_shim(monkeypatch, config={"spreadsheet_url_or_id": "ABC", "credentials_path": str(missing)})

    def test_oauth_client_file_is_refused(self, monkeypatch, tmp_path):
        # gh-349: dlt reads an OAuth client file as GcpOAuthCredentials and runs
        # InstalledAppFlow.run_local_server, so a headless run hangs on a browser.
        key_file = tmp_path / "client_secret.json"
        key_file.write_text('{"installed": {"client_id": "x", "client_secret": "y"}}')
        with pytest.raises(ValueError, match="OAuth client file") as info:
            self._exec_shim(monkeypatch, config={"spreadsheet_url_or_id": "ABC", "credentials_path": str(key_file)})
        assert "service-account key" in str(info.value)

    @pytest.mark.parametrize("body", ['{"type": "authorized_user"}', "[1, 2]"])
    def test_json_that_is_not_a_service_account_key_is_refused(self, monkeypatch, tmp_path, body):
        key_file = tmp_path / "key.json"
        key_file.write_text(body)
        with pytest.raises(ValueError, match="not a service-account key"):
            self._exec_shim(monkeypatch, config={"spreadsheet_url_or_id": "ABC", "credentials_path": str(key_file)})

    def test_unreadable_json_is_refused(self, monkeypatch, tmp_path):
        key_file = tmp_path / "key.json"
        key_file.write_text("not json")
        with pytest.raises(ValueError, match="not a readable JSON key"):
            self._exec_shim(monkeypatch, config={"spreadsheet_url_or_id": "ABC", "credentials_path": str(key_file)})

    def test_key_errors_reach_the_user_unchanged(self, tmp_path):
        # The runner reclassifies shim errors by keyword; these messages must
        # come through as written, not as a generic auth or network error.
        from tycoon.ingestion.runner import _classify_error

        msg = f"Google Sheets credentials_path {tmp_path}/client_secret.json is an OAuth client file."
        assert str(_classify_error(ValueError(msg), "google_sheets")) == msg

    def test_max_records_applies_limit(self, monkeypatch):
        _captured, source, _ = self._exec_shim(
            monkeypatch,
            config={"spreadsheet_url_or_id": "ABC"},
            max_records=50,
        )
        assert source.limit == 50


@pytest.mark.parametrize(
    ("module", "pipeline_name", "dataset_name"),
    [
        ("mta_pipeline", "mta_gtfs", "raw_mta"),
        ("mta_bus_speeds_pipeline", "mta_bus_speeds", "raw_mta_bus_speeds"),
        ("nyc_dot_pipeline", "nyc_dot", "raw_nyc_dot"),
    ],
)
def test_legacy_nyc_pipeline_destination_comes_from_raw_destination(
    tmp_path, monkeypatch, module, pipeline_name, dataset_name
):
    """The destination equals what ``raw_destination`` builds for the same
    path: the project's raw DuckDB file, under the dataset name used before."""
    from tycoon.ingestion.destination import raw_destination

    calls: list[dict] = []

    class RecordedPipeline:
        """Stands in for dlt's pipeline at the dlt boundary: records the arguments
        ``dlt.pipeline`` was called with and loads nothing, so no network is hit."""

        def __init__(self, **kwargs):
            calls.append(kwargs)

        def run(self, *args, **kwargs):
            return None

    monkeypatch.setattr("dlt.pipeline", RecordedPipeline)
    raw_db_path = tmp_path / "data" / "raw.duckdb"

    mod = importlib.import_module(f"tycoon.ingestion.{module}")
    mod.run_pipeline(raw_db_path, max_records=1)

    (call,) = calls
    destination = call["destination"]
    expected = raw_destination(raw_db_path)
    assert type(destination) is type(expected)
    assert destination.destination_name == "duckdb"
    assert destination.config_params == expected.config_params == {"credentials": str(raw_db_path)}
    assert call["pipeline_name"] == pipeline_name
    assert call["dataset_name"] == dataset_name
    assert raw_db_path.parent.is_dir()


@pytest.mark.parametrize("module", ["mta_pipeline", "mta_bus_speeds_pipeline", "nyc_dot_pipeline"])
def test_legacy_nyc_pipeline_builds_no_destination_of_its_own(module):
    """Each pipeline gets its destination from ``raw_destination``, never by
    calling ``dlt.destinations.duckdb`` itself."""
    import tycoon.ingestion as ingestion_pkg

    source = (Path(ingestion_pkg.__file__).parent / f"{module}.py").read_text()
    assert "dlt.destinations.duckdb(" not in source
    assert "from tycoon.ingestion.destination import raw_destination" in source
    assert "raw_destination(raw_db_path)" in source
