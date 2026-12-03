"""Time formatting shared by the commands that print run and build times."""

from __future__ import annotations

import datetime


def _as_utc(ts: datetime.datetime) -> datetime.datetime:
    """Treat a naive timestamp as UTC, which is how tycoon stores them."""
    return ts.replace(tzinfo=datetime.UTC) if ts.tzinfo is None else ts


def local_timestamp(ts: datetime.datetime | None) -> str:
    """``ts`` as local wall-clock time with its UTC offset, e.g. ``2026-12-03 14:05 -0500``."""
    if ts is None:
        return "—"
    return _as_utc(ts).astimezone().strftime("%Y-%m-%d %H:%M %z")


def freshness_label(ts: datetime.datetime | None) -> tuple[str, str]:
    """Return ``(label, rich style)`` describing how long ago ``ts`` was."""
    if ts is None:
        return "never", "red"

    age = datetime.datetime.now(tz=datetime.UTC) - _as_utc(ts)
    hours = age.total_seconds() / 3600

    if hours < 1:
        return f"{int(age.total_seconds() / 60)}m ago", "green"
    if hours < 24:
        return f"{int(hours)}h ago", "green"
    if hours < 24 * 7:
        return f"{int(hours / 24)}d ago", "yellow"
    return f"{int(hours / 24)}d ago", "red"
