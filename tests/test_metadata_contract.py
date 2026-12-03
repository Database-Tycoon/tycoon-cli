from __future__ import annotations

from datetime import UTC, datetime
from typing import Literal

import pytest

from tycoon.core.events import (
    BaseEvent,
    DbtRunCompleted,
    RunCompleted,
    RunStarted,
    SourceFreshnessChecked,
    SourceFreshnessResult,
)
from tycoon.core.metadata import EventFilter


@pytest.fixture(params=["duckdb_file"])
def backend(request, tmp_path):
    if request.param == "duckdb_file":
        from tycoon.metadata_backends.duckdb_file import DuckDBFileBackend

        with DuckDBFileBackend(tmp_path / ".tycoon" / "metadata.duckdb") as b:
            yield b


def test_append_and_query_basic(backend):
    event = RunStarted(source_id="chess", runtime_id="dlt-managed")
    backend.append_event(event)
    events = backend.query_events()
    assert len(events) == 1
    assert events[0].source_id == "chess"


def test_query_run_completed_with_rows_loaded(backend):
    event = RunCompleted(
        source_id="chess",
        runtime_id="dlt-managed",
        rows_loaded={"games": 123},
    )
    backend.append_event(event)
    results = backend.query_events(EventFilter(event_type="run_completed"))
    assert len(results) == 1
    assert results[0].rows_loaded == {"games": 123}


def test_append_and_query_dbt_run_completed(backend):
    event = DbtRunCompleted(
        source_id="dbt",
        runtime_id="dbt",
        command="build",
        target="dev",
        models_run=3,
    )
    backend.append_event(event)
    results = backend.query_events(EventFilter(event_type="dbt_run_completed"))
    assert len(results) == 1
    assert results[0].models_run == 3


def test_filter_by_source_id(backend):
    backend.append_event(RunStarted(source_id="chess", runtime_id="dlt-managed"))
    backend.append_event(RunStarted(source_id="github", runtime_id="dlt-managed"))
    results = backend.query_events(EventFilter(source_id="chess"))
    assert len(results) == 1
    assert results[0].source_id == "chess"


def test_upsert_and_read_snapshot(backend):
    backend.upsert_snapshot("schema", "chess", {"tables": ["games"]})
    result = backend.read_snapshot("schema", "chess")
    assert result == {"tables": ["games"]}


def test_upsert_overwrites_snapshot(backend):
    backend.upsert_snapshot("schema", "chess", {"tables": ["games"]})
    backend.upsert_snapshot("schema", "chess", {"tables": ["games", "players"]})
    result = backend.read_snapshot("schema", "chess")
    assert result == {"tables": ["games", "players"]}


def test_read_nonexistent_snapshot_returns_none(backend):
    result = backend.read_snapshot("schema", "nonexistent")
    assert result is None


def test_since_filter_tz_aware_excludes_earlier_events(backend):
    from datetime import datetime

    early = RunStarted(source_id="early", runtime_id="dlt-managed")
    early = early.model_copy(update={"timestamp": datetime(2024, 1, 1, 10, 0, tzinfo=UTC)})
    late = RunStarted(source_id="late", runtime_id="dlt-managed")
    late = late.model_copy(update={"timestamp": datetime(2024, 1, 1, 12, 0, tzinfo=UTC)})

    backend.append_event(early)
    backend.append_event(late)

    cutoff = datetime(2024, 1, 1, 11, 0, tzinfo=UTC)
    results = backend.query_events(EventFilter(since=cutoff))
    assert len(results) == 1
    assert results[0].source_id == "late"


def test_since_filter_naive_datetime_coerced_to_utc(backend):
    from datetime import datetime

    early = RunStarted(source_id="early", runtime_id="dlt-managed")
    early = early.model_copy(update={"timestamp": datetime(2024, 1, 1, 10, 0, tzinfo=UTC)})
    late = RunStarted(source_id="late", runtime_id="dlt-managed")
    late = late.model_copy(update={"timestamp": datetime(2024, 1, 1, 12, 0, tzinfo=UTC)})

    backend.append_event(early)
    backend.append_event(late)

    # naive datetime — backend must coerce to UTC before comparing
    naive_cutoff = datetime(2024, 1, 1, 11, 0)
    results = backend.query_events(EventFilter(since=naive_cutoff))
    assert len(results) == 1
    assert results[0].source_id == "late"


def test_append_and_query_source_freshness_checked(backend):
    event = SourceFreshnessChecked(
        source_id="dbt",
        runtime_id="dbt",
        target="dev",
        exit_code=1,
        sources=[SourceFreshnessResult(unique_id="source.p.raw.orders", status="runtime error", error="boom")],
    )
    backend.append_event(event)
    results = backend.query_events(EventFilter(event_type="source_freshness_checked"))
    assert results == [event]


class _EventFromANewerTycoon(BaseEvent):
    event_type: Literal["event_from_a_newer_tycoon"] = "event_from_a_newer_tycoon"


def test_unknown_event_type_is_skipped_while_the_rest_return(backend):
    """A file written by a newer tycoon still reads in an older one.

    An older tycoon opening a metadata file that holds an event type it
    doesn't know must return every other event, which is what makes adding
    an event type (such as source_freshness_checked) safe to downgrade from.
    """

    def at(minute: int) -> datetime:
        return datetime(2026, 12, 3, 9, minute, tzinfo=UTC)

    before = RunStarted(source_id="chess", runtime_id="dlt-managed", timestamp=at(0))
    after = DbtRunCompleted(source_id="dbt", runtime_id="dbt", command="build", target="dev", timestamp=at(2))
    backend.append_event(before)
    backend.append_event(_EventFromANewerTycoon(source_id="dbt", runtime_id="dbt", timestamp=at(1)))
    backend.append_event(after)

    results = backend.query_events()

    assert [e.event_id for e in results] == [before.event_id, after.event_id]
