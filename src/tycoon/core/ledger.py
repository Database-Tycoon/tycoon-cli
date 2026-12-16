"""Typed records read from the run ledger in the metadata store.

Every datetime here is aware and in UTC, whatever time zone wrote the row or
reads it.
"""

from __future__ import annotations

from pydantic import AwareDatetime, BaseModel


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
