"""tycoon's warning channel: categories, the deprecation helper, CLI rendering.

The CLI tests run the real root group from `tycoon.cli` with one extra command
attached, because no shipped command emits a tycoon warning yet. The group is
built fresh per test by `typer.main.get_command`, so the shipped app is never
modified. `CliRunner.invoke` only accepts a Typer app, so `_invoke` drives the
group inside the runner's own stream isolation instead.
"""

from __future__ import annotations

import ast
import json
import os
import re
import subprocess
import sys
import textwrap
import warnings
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import pytest
import typer
from typer.core import TyperCommand, TyperGroup
from typer.testing import CliRunner

import tycoon
from tycoon.cli import app
from tycoon.deprecation import (
    TycoonConfigWarning,
    TycoonDeprecationWarning,
    TycoonWarning,
    config_warning,
    deprecated,
)

SRC = Path(tycoon.__file__).parent

OLD_FLAG = "`--legacy-flag`"
OLD_FLAG_MESSAGE = "`--legacy-flag` is deprecated and will be removed in tycoon 0.4.0. Use `--new-flag` instead."


@dataclass(frozen=True)
class _Run:
    exit_code: int
    stdout: str
    stderr: str


def _cli_with(callback: Callable[[], None]) -> TyperGroup:
    group = typer.main.get_command(app)
    assert isinstance(group, TyperGroup)
    group.add_command(TyperCommand("emit", callback=callback))
    return group


def _emit_json_with_warnings() -> None:
    deprecated(OLD_FLAG, removed_in="0.4.0", replacement="`--new-flag`")
    deprecated(OLD_FLAG, removed_in="0.4.0", replacement="`--new-flag`")
    config_warning("tycoon.yml: 'dbt_projet_dir' is not a tycoon setting and is ignored.")
    typer.echo(json.dumps({"rows": 3}))


def _invoke(group: TyperGroup) -> _Run:
    exit_code = 0
    with CliRunner().isolation() as (stdout, stderr, _):
        try:
            group.main(["emit"], prog_name="tycoon")
        except SystemExit as exc:
            exit_code = exc.code if isinstance(exc.code, int) else 1
        return _Run(exit_code, stdout.getvalue().decode(), stderr.getvalue().decode())


def _warn_lines(stderr: str) -> list[str]:
    return [line for line in stderr.splitlines() if line.startswith("WARN ")]


# -- The helper, for library callers -------------------------------------------


def test_deprecated_message_names_replacement_and_removal_version():
    with pytest.warns(TycoonDeprecationWarning) as record:
        deprecated(OLD_FLAG, removed_in="0.4.0", replacement="`--new-flag`")

    assert str(record[0].message) == OLD_FLAG_MESSAGE


def test_deprecated_message_with_every_part():
    with pytest.warns(TycoonDeprecationWarning) as record:
        deprecated(
            "`database.path`",
            removed_in="0.4.0",
            replacement="`database.raw`",
            since="0.2.6",
            how_to_migrate="Run `tycoon init --upgrade` to rewrite tycoon.yml.",
        )

    assert str(record[0].message) == (
        "`database.path` is deprecated since tycoon 0.2.6 and will be removed in tycoon 0.4.0. "
        "Use `database.raw` instead. Run `tycoon init --upgrade` to rewrite tycoon.yml."
    )


def test_deprecated_message_without_a_replacement():
    with pytest.warns(TycoonDeprecationWarning) as record:
        deprecated("`tycoon data analyze`", removed_in="0.4.0")

    assert str(record[0].message) == "`tycoon data analyze` is deprecated and will be removed in tycoon 0.4.0."


def test_deprecation_warning_is_a_future_warning_so_python_shows_it():
    assert issubclass(TycoonDeprecationWarning, FutureWarning)
    assert issubclass(TycoonDeprecationWarning, TycoonWarning)
    assert issubclass(TycoonConfigWarning, TycoonWarning)
    assert not issubclass(TycoonWarning, DeprecationWarning)


def test_deprecation_warning_is_visible_under_default_filters():
    script = "from tycoon.deprecation import deprecated\ndeprecated('`--legacy-flag`', removed_in='0.4.0')\n"
    env = {k: v for k, v in os.environ.items() if k != "PYTHONWARNINGS"}

    result = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, env=env, check=True)

    assert "TycoonDeprecationWarning: `--legacy-flag` is deprecated" in result.stderr


def _old_api() -> None:
    deprecated("`old_api()`", removed_in="0.4.0")


def test_deprecated_blames_the_caller_of_the_deprecated_function():
    with pytest.warns(TycoonDeprecationWarning) as record:
        _old_api()

    assert record[0].filename == __file__
    assert record[0].lineno == test_deprecated_blames_the_caller_of_the_deprecated_function.__code__.co_firstlineno + 2


def test_library_caller_can_escalate_deprecations_to_errors():
    with warnings.catch_warnings():
        warnings.simplefilter("error", TycoonDeprecationWarning)
        with pytest.raises(TycoonDeprecationWarning, match="will be removed in tycoon 0.4.0"):
            _old_api()


def test_config_warning_category():
    with pytest.warns(TycoonConfigWarning, match="is not a tycoon setting"):
        config_warning("tycoon.yml: 'dbt_projet_dir' is not a tycoon setting and is ignored.")


# -- Rendering in the CLI ------------------------------------------------------


def test_cli_prints_each_warning_once_to_stderr_and_keeps_stdout_clean():
    result = _invoke(_cli_with(_emit_json_with_warnings))

    assert result.exit_code == 0
    assert json.loads(result.stdout) == {"rows": 3}
    assert _warn_lines(result.stderr) == [
        f"WARN {OLD_FLAG_MESSAGE}",
        "WARN tycoon.yml: 'dbt_projet_dir' is not a tycoon setting and is ignored.",
    ]


def test_cli_shows_the_warning_again_on_the_next_invocation():
    group = _cli_with(_emit_json_with_warnings)

    first = _invoke(group)
    second = _invoke(group)

    assert _warn_lines(first.stderr) == _warn_lines(second.stderr)
    assert len(_warn_lines(second.stderr)) == 2


def test_cli_restores_warning_state_after_the_invocation():
    filters_before = list(warnings.filters)
    showwarning_before = warnings.showwarning

    _invoke(_cli_with(_emit_json_with_warnings))

    assert warnings.filters == filters_before
    assert warnings.showwarning is showwarning_before


def test_cli_keeps_the_exit_code_of_a_command_that_warns():
    def warn_then_fail() -> None:
        deprecated(OLD_FLAG, removed_in="0.4.0", replacement="`--new-flag`")
        raise typer.Exit(3)

    result = _invoke(_cli_with(warn_then_fail))

    assert result.exit_code == 3
    assert _warn_lines(result.stderr) == [f"WARN {OLD_FLAG_MESSAGE}"]


def test_cli_leaves_other_warning_categories_to_python():
    def third_party_warning() -> None:
        warnings.warn("a library said something", UserWarning, stacklevel=1)

    with pytest.warns(UserWarning, match="a library said something"):
        result = _invoke(_cli_with(third_party_warning))

    assert _warn_lines(result.stderr) == []


def test_cli_respects_a_filter_the_user_set():
    with warnings.catch_warnings():
        warnings.filterwarnings("ignore", category=TycoonDeprecationWarning)
        result = _invoke(_cli_with(_emit_json_with_warnings))

    assert _warn_lines(result.stderr) == [
        "WARN tycoon.yml: 'dbt_projet_dir' is not a tycoon setting and is ignored.",
    ]


def test_cli_does_not_print_rich_markup_in_a_message():
    def bracketed() -> None:
        config_warning("Install it with pip install 'database-tycoon[motherduck]'.")

    result = _invoke(_cli_with(bracketed))

    assert _warn_lines(result.stderr) == ["WARN Install it with pip install 'database-tycoon[motherduck]'."]


_STANDALONE_CLI = textwrap.dedent(
    """
    import typer
    from typer.core import TyperCommand
    from tycoon.cli import app
    from tycoon.deprecation import deprecated

    def emit():
        deprecated("`--legacy-flag`", removed_in="0.4.0", replacement="`--new-flag`")
        typer.echo("output")

    group = typer.main.get_command(app)
    group.add_command(TyperCommand("emit", callback=emit))
    group(["emit"], prog_name="tycoon")
    """
)


@pytest.mark.parametrize(
    ("pythonwarnings", "expect_warning"),
    [
        (None, True),
        ("ignore::FutureWarning", False),
        ("ignore::UserWarning", False),
        ("ignore:`--legacy-flag` is deprecated", False),
    ],
)
def test_pythonwarnings_filters_cli_warnings(pythonwarnings: str | None, expect_warning: bool):
    env = {k: v for k, v in os.environ.items() if k != "PYTHONWARNINGS"}
    if pythonwarnings:
        env["PYTHONWARNINGS"] = pythonwarnings

    result = subprocess.run(
        [sys.executable, "-c", _STANDALONE_CLI], capture_output=True, text=True, env=env, check=True
    )

    assert result.stdout == "output\n"
    assert ("WARN `--legacy-flag` is deprecated" in result.stderr) is expect_warning


def test_pythonwarnings_error_fails_the_cli_at_the_deprecated_use():
    env = {k: v for k, v in os.environ.items() if k != "PYTHONWARNINGS"}
    env["PYTHONWARNINGS"] = "error::FutureWarning"

    result = subprocess.run([sys.executable, "-c", _STANDALONE_CLI], capture_output=True, text=True, env=env)

    assert result.returncode != 0
    assert result.stdout == ""
    assert "TycoonDeprecationWarning: `--legacy-flag` is deprecated" in result.stderr


# -- Deprecations cannot outlive their removal version -------------------------


def _version_tuple(version: str) -> tuple[int, ...]:
    match = re.match(r"\d+(?:\.\d+)*", version)
    assert match, f"not a release version: {version!r}"
    return tuple(int(part) for part in match.group().split("."))


def _deprecated_calls(source: str) -> list[tuple[int, ast.expr | None]]:
    """Calls to `tycoon.deprecation.deprecated`, with their `removed_in` argument.

    Resolves the names a module binds by importing it: `from tycoon.deprecation
    import deprecated [as x]`, `import tycoon.deprecation [as m]`, `from tycoon
    import deprecation [as m]`, and the relative forms. Any other `deprecated`,
    such as Python's own `warnings.deprecated` decorator, is not tycoon's helper.
    """
    tree = ast.parse(source)
    helper_names: set[str] = set()
    module_names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            module = node.module or ""
            for alias in node.names:
                bound = alias.asname or alias.name
                if module in {"tycoon.deprecation", "deprecation"} and alias.name == "deprecated":
                    helper_names.add(bound)
                elif (module == "tycoon" or (node.level and not module)) and alias.name == "deprecation":
                    module_names.add(bound)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "tycoon.deprecation":
                    module_names.add(alias.asname or alias.name)

    calls = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        is_helper = (isinstance(func, ast.Name) and func.id in helper_names) or (
            isinstance(func, ast.Attribute) and func.attr == "deprecated" and ast.unparse(func.value) in module_names
        )
        if is_helper:
            removed_in = next((kw.value for kw in node.keywords if kw.arg == "removed_in"), None)
            calls.append((node.lineno, removed_in))
    return calls


def _overdue_deprecations(files: dict[str, str], current: str) -> list[str]:
    problems = []
    for path, source in files.items():
        for lineno, removed_in in _deprecated_calls(source):
            if not (isinstance(removed_in, ast.Constant) and isinstance(removed_in.value, str)):
                problems.append(f"{path}:{lineno}: removed_in must be a string literal")
            elif _version_tuple(current) >= _version_tuple(removed_in.value):
                problems.append(f"{path}:{lineno}: removal was due in {removed_in.value}")
    return problems


def test_overdue_check_flags_a_due_removal_and_a_non_literal_version():
    files = {
        "due.py": "from tycoon.deprecation import deprecated\ndeprecated('`--a`', removed_in='0.2.6')\n",
        "later.py": "from tycoon import deprecation\ndeprecation.deprecated('`--b`', removed_in='0.3.0')\n",
        "computed.py": "from ..deprecation import deprecated as dep\ndep('`--c`', removed_in=NEXT)\n",
        "module.py": "import tycoon.deprecation\ntycoon.deprecation.deprecated('`--d`', removed_in='0.1.0')\n",
    }

    assert _overdue_deprecations(files, current="0.2.6") == [
        "due.py:2: removal was due in 0.2.6",
        "computed.py:2: removed_in must be a string literal",
        "module.py:2: removal was due in 0.1.0",
    ]


def test_overdue_check_ignores_other_functions_named_deprecated():
    files = {
        "pep702.py": "import warnings\n@warnings.deprecated('use new_api()')\ndef old_api(): ...\n",
        "typing_ext.py": "from typing_extensions import deprecated\n@deprecated('use new_api()')\ndef old_api(): ...\n",
    }

    assert _overdue_deprecations(files, current="0.2.6") == []


def test_no_deprecation_in_src_is_past_its_removal_version():
    files = {str(path.relative_to(SRC.parent)): path.read_text(encoding="utf-8") for path in SRC.rglob("*.py")}

    assert _overdue_deprecations(files, current=tycoon.__version__) == []
