from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated, Literal
from uuid import uuid4

from pydantic import AwareDatetime, BaseModel, Field


class BaseEvent(BaseModel):
    event_id: str = Field(default_factory=lambda: str(uuid4()))
    event_type: str
    source_id: str
    runtime_id: str
    timestamp: AwareDatetime = Field(default_factory=lambda: datetime.now(tz=UTC))


class RunStarted(BaseEvent):
    event_type: Literal["run_started"] = "run_started"
    options: dict = Field(default_factory=dict)


class RunCompleted(BaseEvent):
    event_type: Literal["run_completed"] = "run_completed"
    load_id: str = ""
    duration_seconds: float = 0.0
    rows_loaded: dict[str, int] = Field(default_factory=dict)
    tables_created: list[str] = Field(default_factory=list)
    tables_updated: list[str] = Field(default_factory=list)
    # Defaults keep ledger rows written before these fields existed readable.
    zero_rows: bool = False
    warnings: list[str] = Field(default_factory=list)


class RunFailed(BaseEvent):
    event_type: Literal["run_failed"] = "run_failed"
    error: str
    partial_load_id: str = ""


class SchemaSnapshot(BaseEvent):
    event_type: Literal["schema_snapshot"] = "schema_snapshot"
    tables: dict[str, list[str]] = Field(default_factory=dict)


# The run_results.json statuses that mean a node failed. Listing failures
# rather than the benign statuses keeps a status dbt adds later (``no-op``
# arrived in 1.10, gh-341) from reading as an error. ``skipped`` is left out
# because dbt only skips a node downstream of a failure, which is counted.
DBT_ERROR_STATUSES = frozenset({"error", "fail", "runtime error", "partial success"})

# The dbt commands whose node results say whether a model built or a test passed.
# ``docs generate`` and ``compile`` write run_results.json too, and mark every
# node they compile ``success``, failing tests included. The commands are listed
# so that one dbt adds later doesn't count as a build until it is known to be one.
# ``tycoon_city/catalog/run_history.py`` keeps its own copy, since it can't import tycoon.
DBT_EXECUTING_COMMANDS = frozenset({"build", "retry", "run", "seed", "snapshot", "test"})


class DbtRunCompleted(BaseEvent):
    event_type: Literal["dbt_run_completed"] = "dbt_run_completed"
    command: str
    target: str
    models_run: int = 0
    models_passed: int = 0
    models_errored: int = 0
    duration_seconds: float = 0.0
    # None on ledger rows written before dbt's exit code was recorded (gh-377).
    exit_code: int | None = None
    error: str | None = None

    @property
    def failed(self) -> bool:
        return self.models_errored > 0 or self.exit_code not in (None, 0)


# The source freshness statuses that fail ``dbt source freshness`` (exit 1).
# Like DBT_ERROR_STATUSES, failures are listed so that a status dbt adds later
# reads as not failed rather than invalidating the event.
FRESHNESS_ERROR_STATUSES = frozenset({"error", "runtime error"})


class SourceFreshnessResult(BaseModel):
    unique_id: str
    # dbt's verdict as written, not a Literal: a status a later dbt adds must
    # not make the whole event fail validation and drop out of history.
    status: str
    max_loaded_at: datetime | None = None
    snapshotted_at: datetime | None = None
    age_seconds: float | None = None
    error: str | None = None

    @property
    def errored(self) -> bool:
        return self.status.lower() in FRESHNESS_ERROR_STATUSES

    @property
    def warned(self) -> bool:
        return self.status.lower() == "warn"


class SourceFreshnessChecked(BaseEvent):
    """One ``dbt source freshness`` invocation and dbt's verdict per source.

    ``error`` is for failures that are not about one source (dbt stopped
    before checking, or its artifacts could not be read); a source's own
    error stays on its result. Every field added later needs a default, so
    rows written before it still validate.
    """

    event_type: Literal["source_freshness_checked"] = "source_freshness_checked"
    target: str
    select: str | None = None
    dbt_invocation_id: str | None = None
    duration_seconds: float = 0.0
    exit_code: int
    error: str | None = None
    sources: list[SourceFreshnessResult] = Field(default_factory=list)

    @property
    def failed(self) -> bool:
        return self.exit_code != 0 or any(s.errored for s in self.sources)

    @property
    def warned(self) -> bool:
        return not self.failed and any(s.warned for s in self.sources)


Event = Annotated[
    RunStarted | RunCompleted | RunFailed | SchemaSnapshot | DbtRunCompleted | SourceFreshnessChecked,
    Field(discriminator="event_type"),
]
