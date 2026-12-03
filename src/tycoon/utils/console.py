"""Rich output helpers."""

import warnings
from collections.abc import Callable
from typing import TextIO

from rich.console import Console
from rich.markup import escape
from rich.panel import Panel
from rich.table import Table

from tycoon.deprecation import TycoonWarning

console = Console()
err_console = Console(stderr=True)


def status_table(rows: list[tuple[str, str, str]], title: str = "Status") -> Table:
    """Build a Rich table with Component / Status / Detail columns."""
    table = Table(title=title, show_lines=True)
    table.add_column("Component", style="cyan")
    table.add_column("Status", style="bold")
    table.add_column("Detail", style="dim")
    for component, status, detail in rows:
        style = "green" if status == "OK" else "red" if status == "FAIL" else "yellow"
        table.add_row(component, f"[{style}]{status}[/{style}]", detail)
    return table


def success(msg: str) -> None:
    console.print(f"[green bold]OK[/] {msg}")


def warn(msg: str) -> None:
    console.print(f"[yellow bold]WARN[/] {msg}")


def render_tycoon_warning_once() -> Callable[..., None]:
    """A `warnings.showwarning` hook for one CLI invocation.

    Prints each distinct TycoonWarning once, to stderr, as `WARN <message>`, so
    stdout carries only command output. Other categories go to the hook that
    was installed when this one was built.
    """
    previous = warnings.showwarning
    shown: set[tuple[type[Warning], str]] = set()

    def show(
        message: Warning | str,
        category: type[Warning],
        filename: str,
        lineno: int,
        file: TextIO | None = None,
        line: str | None = None,
    ) -> None:
        if not issubclass(category, TycoonWarning):
            previous(message, category, filename, lineno, file, line)
            return
        key = (category, str(message))
        if key in shown:
            return
        shown.add(key)
        err_console.print(f"[yellow bold]WARN[/] {escape(str(message))}", highlight=False, soft_wrap=True)

    return show


def error(msg: str) -> None:
    err_console.print(f"[red bold]ERROR[/] {msg}")


def info(msg: str) -> None:
    console.print(f"[blue]>[/] {msg}")


def header(msg: str) -> None:
    console.print(Panel(msg, style="bold cyan"))


def next_steps(*suggestions: tuple[str, str]) -> None:
    """Print 1–3 suggested next commands after a successful operation.

    Each suggestion is a (command, description) tuple.
    """
    if not suggestions:
        return
    console.print()
    console.print("[dim]What's next?[/dim]")
    for cmd, desc in suggestions:
        console.print(f"  [cyan bold]{cmd}[/cyan bold]  [dim]{desc}[/dim]")
