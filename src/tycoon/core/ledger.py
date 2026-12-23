"""Typed records written to and read from the run ledger in the metadata store.

Every datetime a read returns is aware and in UTC, whatever time zone wrote the
row or reads it.

The records capture writes are plain dataclasses, not validated models. They
carry the values a dbt artifact or a dlt trace held, as parsed, and the store
converts each one to its column's type exactly as earlier releases did.
Validating them here would turn a value DuckDB has always accepted, or rejected
with its own error, into a different outcome.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from pydantic import AwareDatetime, BaseModel


@dataclass(frozen=True)
class DbtNodeExecution:
    """One node's row in a dbt invocation to be recorded (a ``dbt_nodes`` row)."""

    unique_id: str
    resource_type: str
    status: str  # dbt's word, as it wrote it
    execution_time_s: float | None
    rows_affected: int | None
    compile_time_s: float | None
    message: str | None


@dataclass(frozen=True)
class DbtInvocation:
    """One dbt invocation to be recorded (a ``dbt_runs`` row) and its nodes."""

    invocation_id: str
    command: str
    started_at: datetime | None
    elapsed_s: float | None
    success: bool
    models_ok: int
    models_errored: int
    tests_passed: int
    tests_failed: int
    dbt_version: str | None
    target: str | None
    nodes: tuple[DbtNodeExecution, ...]


@dataclass(frozen=True)
class ManifestSnapshot:
    """The fingerprint of one dbt manifest (a ``dbt_manifest_snapshots`` row).

    ``fingerprint`` maps each model, seed and snapshot's unique id to its
    ``resource_type``, ``checksum`` and ``columns``; it is ``None`` when a
    stored snapshot's fingerprint can't be read.

    Unlike the other records a read returns, this one is a dataclass on
    purpose: ``latest_manifest_snapshot`` returns the same record that
    ``record_manifest_snapshot`` writes, so a snapshot read back can be
    compared with, or written as, one built from a manifest.
    """

    invocation_id: str
    generated_at: datetime | None
    dbt_schema_version: str | None
    fingerprint: dict[str, dict] | None


@dataclass(frozen=True)
class SchemaChange:
    """One difference between two manifest snapshots (a ``dbt_schema_changes`` row).

    ``column_name`` is ``""`` for a change to the whole node.
    """

    change_type: str  # model_added, model_removed, sql_changed, column_added, column_removed, column_type_changed
    unique_id: str
    column_name: str
    old_value: str | None
    new_value: str | None


@dataclass(frozen=True)
class DltTraceJob:
    """One job of a load package in a dlt trace (a ``dlt_trace_jobs`` row)."""

    load_id: str
    job_id: str
    table_name: str | None
    file_format: str | None
    state: str | None  # dlt's word, such as completed_jobs or failed_jobs
    file_size_bytes: int | None
    elapsed_s: float | None
    failed_message: str | None
    created_at: datetime | None


@dataclass(frozen=True)
class DltTraceStep:
    """One step of a dlt trace (a ``dlt_trace_steps`` row) and the jobs it reported.

    Only a ``load`` or ``run`` step carries jobs.
    """

    step: str  # extract, normalize, load or run
    started_at: datetime | None
    finished_at: datetime | None
    duration_s: float | None
    exception: str | None
    jobs: tuple[DltTraceJob, ...]


@dataclass(frozen=True)
class DltTrace:
    """One dlt pipeline run, from its trace (a ``dlt_trace_runs`` row), and its steps."""

    transaction_id: str | int  # dlt writes a str; a hand-built trace's int is stored as text
    pipeline_name: str | None
    started_at: datetime | None
    finished_at: datetime | None
    duration_s: float | None
    engine_version: int | str | None  # dlt writes an int; text DuckDB can read as one is stored as one
    success: bool
    exception: str | None  # the first step's exception, when a step raised
    steps: tuple[DltTraceStep, ...]


class NodeStanding(BaseModel, frozen=True):
    """One dbt node's standing across every captured invocation that included it."""

    unique_id: str
    resource_type: str
    latest_status: str  # dbt's word in the newest invocation that included the node
    latest_at: AwareDatetime | None  # start of that invocation; None when dbt recorded no start time
    last_success_at: AwareDatetime | None  # start of the newest invocation where status was success or pass


class DbtInvocationSummary(BaseModel, frozen=True):
    """One captured dbt invocation and its totals."""

    invocation_id: str
    command: str | None
    target: str | None
    started_at: AwareDatetime | None
    captured_at: AwareDatetime | None
    elapsed_seconds: float | None  # dbt's elapsed_time for the whole invocation
    models_ok: int
    models_errored: int
    tests_passed: int
    tests_failed: int


class DbtNodeResult(BaseModel, frozen=True):
    """One node's result in one captured dbt invocation."""

    invocation_id: str
    unique_id: str
    resource_type: str
    status: str  # dbt's word: success, error, fail, pass, warn, skipped


class MetadataCounts(BaseModel, frozen=True):
    """How much run history the store holds. A table the store lacks counts as zero."""

    dlt_loads: int
    dbt_invocations: int
