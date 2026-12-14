"""The findings service behind `tycoon fire` and `firehouse`.

Each test builds a real project with the shared factory (tycoon.yml and a
compiled manifest), then captures dbt runs into the metadata store through
the real `capture_dbt` path. No tycoon module is patched.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from tests.fixtures import tycoon_factory as factory
from tycoon.config import TycoonConfig
from tycoon.core.errors import MetadataStoreMissing
from tycoon.core.events import DbtRunCompleted
from tycoon.metadata_backends.duckdb_file import DuckDBFileBackend
from tycoon.observability import capture_dbt, metadata_db_path
from tycoon.services.findings import Finding, Findings, resolve_run, run_findings, standing_findings

ORDERS = "model.fx_dbt.stg_orders"
REVENUE = "model.fx_dbt.fct_revenue"
NOT_NULL = "test.fx_dbt.not_null_stg_orders_id"
POSITIVE = "test.fx_dbt.assert_revenue_positive"


@pytest.fixture
def cfg(tmp_path: Path) -> TycoonConfig:
    """A project whose compiled manifest holds two models and two tests, with no run captured yet."""
    root = factory.make_tycoon_project(
        tmp_path / "project",
        models=(factory.ModelSpec("staging", "stg_orders"), factory.ModelSpec("marts", "fct_revenue")),
        tests=(
            factory.TestSpec("not_null_stg_orders_id", attached_node=ORDERS),
            factory.TestSpec("assert_revenue_positive", attached_node=REVENUE),
        ),
        with_metadata=False,
    )
    return TycoonConfig(project_root=root)


def _write_run_results(cfg: TycoonConfig, invocation_id: str, statuses: dict[str, str], day: int = 1) -> None:
    stamp = datetime(2026, 9, day, 10, tzinfo=UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    target = cfg.dbt_project_dir / "target"
    target.mkdir(parents=True, exist_ok=True)
    payload = {
        "metadata": {"invocation_id": invocation_id, "generated_at": stamp},
        "args": {"which": "build"},
        "results": [
            {
                "unique_id": uid,
                "status": status,
                "timing": [{"name": "execute", "started_at": stamp, "completed_at": stamp}],
            }
            for uid, status in statuses.items()
        ],
    }
    (target / "run_results.json").write_text(json.dumps(payload))


def _capture(
    cfg: TycoonConfig, invocation_id: str, statuses: dict[str, str], day: int = 1, command: str = "build"
) -> None:
    """dbt's run_results.json for one run, captured as `tycoon data transform` does."""
    _write_run_results(cfg, invocation_id, statuses, day)
    assert capture_dbt(metadata_db_path(cfg.root), cfg.dbt_project_dir, command=command) == invocation_id


def _record_transform_event(
    cfg: TycoonConfig, at: datetime, command: str = "build", event_id: str | None = None
) -> str:
    """The DbtRunCompleted event `tycoon data transform` writes after capturing; returns its history id."""
    event = DbtRunCompleted(source_id="dbt", runtime_id="dbt", command=command, target="dev", timestamp=at)
    if event_id is not None:
        event = event.model_copy(update={"event_id": event_id})
    with DuckDBFileBackend(metadata_db_path(cfg.root)) as backend:
        backend.append_event(event)
    return event.event_id


class TestStandingFindings:
    def test_each_test_counts_by_its_newest_result(self, cfg):
        _capture(cfg, "inv-1", {ORDERS: "success", NOT_NULL: "fail", POSITIVE: "fail"}, day=1)
        _capture(cfg, "inv-2", {ORDERS: "error", NOT_NULL: "pass"}, day=2)

        assert standing_findings(cfg) == Findings(
            origin="metadata",
            fires=(Finding(test="assert_revenue_positive", status="fail"),),
            models_errored=1,
        )

    def test_nodes_missing_from_the_manifest_drop_out(self, cfg):
        _capture(cfg, "inv-1", {"test.fx_dbt.renamed_away": "fail", "model.fx_dbt.removed": "error", NOT_NULL: "error"})

        findings = standing_findings(cfg)

        assert findings is not None
        assert findings.fires == (Finding(test="not_null_stg_orders_id", status="error"),)
        assert findings.models_errored == 0

    def test_nothing_captured_falls_back_to_run_results(self, cfg):
        _write_run_results(cfg, "inv-1", {POSITIVE: "fail", NOT_NULL: "error", ORDERS: "error"})

        assert standing_findings(cfg) == Findings(
            origin="run_results",
            fires=(
                Finding(test="assert_revenue_positive", status="fail"),
                Finding(test="not_null_stg_orders_id", status="error"),
            ),
            models_errored=1,
        )

    def test_an_unreadable_store_falls_back_to_run_results(self, cfg):
        meta = metadata_db_path(cfg.root)
        meta.parent.mkdir(parents=True)
        meta.write_text("not a database")
        _write_run_results(cfg, "inv-1", {NOT_NULL: "fail"})

        findings = standing_findings(cfg)

        assert findings is not None
        assert findings.origin == "run_results"
        assert findings.fires == (Finding(test="not_null_stg_orders_id", status="fail"),)

    def test_nothing_has_run(self, cfg):
        assert standing_findings(cfg) is None
        assert not metadata_db_path(cfg.root).exists()


class TestResolveRun:
    def test_an_invocation_prefix(self, cfg):
        _capture(cfg, "abc-111", {ORDERS: "success"}, day=1)
        _capture(cfg, "abd-222", {ORDERS: "success"}, day=2)

        assert resolve_run(cfg, "abc") == ["abc-111"]
        assert resolve_run(cfg, "ab") == ["abd-222", "abc-111"]
        assert resolve_run(cfg, "zzz") == []

    def test_the_history_id_of_the_transform_that_captured_it(self, cfg):
        _capture(cfg, "inv-1", {ORDERS: "success"})
        history_id = _record_transform_event(cfg, datetime.now(tz=UTC))

        assert resolve_run(cfg, history_id[:8]) == ["inv-1"]

    def test_an_invocation_prefix_wins_over_a_history_id(self, cfg):
        history_id = _record_transform_event(cfg, datetime.now(tz=UTC))
        _capture(cfg, f"{history_id[:6]}-invocation", {ORDERS: "success"})

        assert resolve_run(cfg, history_id[:6]) == [f"{history_id[:6]}-invocation"]

    def test_a_capture_older_than_the_window_does_not_match(self, cfg):
        _capture(cfg, "inv-1", {ORDERS: "success"})
        history_id = _record_transform_event(cfg, datetime.now(tz=UTC) + timedelta(minutes=11))

        assert resolve_run(cfg, history_id) == []

    def test_a_skipped_capture_does_not_borrow_the_previous_run(self, cfg):
        _capture(cfg, "inv-1", {ORDERS: "success"})
        now = datetime.now(tz=UTC)
        _record_transform_event(cfg, now + timedelta(seconds=1))
        skipped = _record_transform_event(cfg, now + timedelta(seconds=2))

        assert resolve_run(cfg, skipped) == []

    def test_a_run_of_another_command_does_not_match(self, cfg):
        _capture(cfg, "inv-1", {ORDERS: "success"}, command="run")
        history_id = _record_transform_event(cfg, datetime.now(tz=UTC), command="test")

        assert resolve_run(cfg, history_id) == []

    def test_an_ambiguous_history_prefix_returns_every_candidate(self, cfg):
        now = datetime.now(tz=UTC)
        _record_transform_event(cfg, now, event_id="abc1-0000")
        _record_transform_event(cfg, now, event_id="abc2-0000")
        _record_transform_event(cfg, now, event_id="def3-0000")

        assert sorted(resolve_run(cfg, "abc")) == ["abc1-0000", "abc2-0000"]

    def test_no_store_raises_store_missing(self, cfg):
        with pytest.raises(MetadataStoreMissing):
            resolve_run(cfg, "inv")
        assert not metadata_db_path(cfg.root).parent.exists()

    def test_an_unreadable_store_matches_nothing(self, cfg):
        meta = metadata_db_path(cfg.root)
        meta.parent.mkdir(parents=True)
        meta.write_text("not a database")

        assert resolve_run(cfg, "inv") == []


class TestRunFindings:
    def test_failing_tests_and_model_errors_in_one_run(self, cfg):
        _capture(cfg, "inv-1", {ORDERS: "error", NOT_NULL: "fail", POSITIVE: "pass"}, day=1)
        _capture(cfg, "inv-2", {POSITIVE: "fail"}, day=2, command="test")

        assert run_findings(cfg, "inv-1") == Findings(
            origin="metadata",
            fires=(Finding(test="not_null_stg_orders_id", status="fail"),),
            models_errored=1,
            invocation_id="inv-1",
            command="build",
        )
        assert run_findings(cfg, "inv-2").command == "test"

    def test_a_run_the_store_does_not_hold(self, cfg):
        _capture(cfg, "inv-1", {ORDERS: "success"})

        findings = run_findings(cfg, "inv-unknown")

        assert (findings.fires, findings.models_errored, findings.command) == ((), 0, None)
