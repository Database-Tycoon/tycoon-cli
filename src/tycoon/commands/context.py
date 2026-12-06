"""Per-invocation state the root CLI callback hands to every command."""

from __future__ import annotations

from dataclasses import dataclass

import click

from tycoon.config import TycoonConfig


@dataclass(frozen=True, slots=True)
class CliState:
    config: TycoonConfig


def project_config(ctx: click.Context) -> TycoonConfig:
    """The TycoonConfig the root callback built for this invocation."""
    state = ctx.find_object(CliState)
    if state is None:
        raise RuntimeError(
            "No CliState on the Click context: project_config() only works inside a command "
            "invoked through tycoon.cli.app."
        )
    return state.config
