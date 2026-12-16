#!/usr/bin/env python3
"""Ratchet check: report when a PR adds to a pattern we're reducing (#586).

Each ratchet in .github/ratchets.yml is a regex and the paths it applies to.
The script counts the matching lines with `git grep -E -c` on the PR's merge
base and on its head, without checking either out, and reports:

  * a rise, with the files whose count went up
  * a fall, as progress
  * no change

`mode: warn` reports rises without failing; `mode: fail` blocks.

The script is deliberately dependency-free so it can run under a bare
`python` in CI or `uv run` locally. CI runs it from the PR's base ref, so a PR
cannot loosen the ratchets that judge it.

Environment:
  BASE_SHA              the PR's base commit (required)
  HEAD_SHA              the PR's head commit (default: HEAD)
  RATCHETS_MODE         optional override of the config `mode`
  GITHUB_STEP_SUMMARY   optional path; the markdown report is appended here
  RATCHETS_REPORT_FILE  optional path; the markdown report is written here too

Exit code: 0 unless a rise is found while mode == "fail", or the config,
the environment or git is unusable.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

CONFIG_PATH = Path(".github/ratchets.yml")
MODES = ("warn", "fail")
RATCHET_KEYS = ("name", "pattern", "paths", "why")
NAME_RE = re.compile(r"[a-z][a-z0-9_]*")
QUOTED = r"'(?:[^']|'')*'"
# A flow list whose quoted items may hold commas and brackets: [a, ':(exclude,glob)b/[xy]*'].
LIST_RE = re.compile(rf"\[((?:{QUOTED}|[^\]'])*)\]\s*(#.*)?$")
LIST_ITEM_RE = re.compile(rf"(?:{QUOTED}|[^,'])+")
# One `git grep -z -c` record: the path, a NUL, the count, a newline. A path
# can't hold a NUL but can hold a newline, so records are matched, not split.
GREP_COUNT_RE = re.compile(rb"([^\0]*)\0([0-9]+)\n")


class ConfigError(Exception):
    pass


class GitError(Exception):
    pass


@dataclass(frozen=True)
class Ratchet:
    name: str
    pattern: str
    paths: tuple[str, ...]
    why: str


@dataclass(frozen=True)
class Config:
    mode: str
    ratchets: tuple[Ratchet, ...]


@dataclass(frozen=True)
class Count:
    ratchet: Ratchet
    base: dict[str, int]
    head: dict[str, int]

    @property
    def base_total(self) -> int:
        return sum(self.base.values())

    @property
    def head_total(self) -> int:
        return sum(self.head.values())

    @property
    def change(self) -> int:
        return self.head_total - self.base_total

    def rising_files(self) -> list[tuple[str, int, int]]:
        return [
            (path, self.base.get(path, 0), n) for path, n in sorted(self.head.items()) if n > self.base.get(path, 0)
        ]


# --------------------------------------------------------------------------- #
# config: the subset of YAML .github/ratchets.yml uses
# --------------------------------------------------------------------------- #
def load_config(path: Path) -> Config:
    if not path.exists():
        raise ConfigError(f"{path} not found")

    top: dict[str, str | list[str]] = {}
    ratchets: list[dict[str, str | list[str]]] = []
    in_ratchets = False
    for lineno, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        where = f"{path}:{lineno}"
        item = re.match(r"  - ([A-Za-z_]+):(?:\s+(.*))?$", raw)
        field = re.match(r"    ([A-Za-z_]+):(?:\s+(.*))?$", raw)
        key = re.match(r"([A-Za-z_]+):(?:\s+(.*))?$", raw)
        if in_ratchets and item:
            ratchets.append({})
            _set(ratchets[-1], item, where)
        elif in_ratchets and field and ratchets:
            _set(ratchets[-1], field, where)
        elif key:
            _set(top, key, where)
            in_ratchets = key.group(1) == "ratchets"
            if in_ratchets and top["ratchets"] != "":
                raise ConfigError(f"{where}: write ratchets as an indented list of `- name:` items")
        else:
            raise ConfigError(f"{where}: can't read {raw.strip()!r}")

    unknown = sorted(set(top) - {"mode", "ratchets"})
    if unknown:
        raise ConfigError(f"{path}: unknown key(s) {', '.join(unknown)}")
    mode = top.get("mode", "warn")
    if not isinstance(mode, str) or mode.lower() not in MODES:
        raise ConfigError(f"{path}: invalid mode {mode!r} (expected warn or fail)")
    if not ratchets:
        raise ConfigError(f"{path}: no ratchets defined")
    return Config(mode=mode.lower(), ratchets=tuple(_ratchet(r, path) for r in ratchets))


def _set(target: dict, match: re.Match[str], where: str) -> None:
    key = match.group(1)
    if key in target:
        raise ConfigError(f"{where}: duplicate key {key!r}")
    target[key] = _value(match.group(2) or "", where)


def _value(text: str, where: str) -> str | list[str]:
    if text.startswith("'"):
        m = re.match(r"'((?:[^']|'')*)'\s*(#.*)?$", text)
        if not m:
            raise ConfigError(f"{where}: unterminated single-quoted value")
        return m.group(1).replace("''", "'")
    if text.startswith('"'):
        raise ConfigError(f"{where}: use single quotes; double quotes change what backslashes mean")
    if text.startswith("["):
        m = LIST_RE.match(text)
        if not m:
            raise ConfigError(f"{where}: unterminated list")
        items = [_value(part.strip(), where) for part in LIST_ITEM_RE.findall(m.group(1)) if part.strip()]
        if not all(isinstance(i, str) for i in items):
            raise ConfigError(f"{where}: lists can't be nested")
        return items
    # A plain value ends at ` #`. The key regexes eat the space before the
    # value, so a `#` at the start is a comment too: `ratchets:  # ...`.
    return re.split(r"(?:^|\s+)#", text, maxsplit=1)[0].strip()


def _ratchet(fields: dict[str, str | list[str]], path: Path) -> Ratchet:
    label = fields.get("name") or "a ratchet"
    missing = [k for k in RATCHET_KEYS if not fields.get(k)]
    if missing:
        raise ConfigError(f"{path}: {label} is missing {', '.join(missing)}")
    unknown = sorted(set(fields) - set(RATCHET_KEYS))
    if unknown:
        raise ConfigError(f"{path}: {label} has unknown key(s) {', '.join(unknown)}")
    name, pattern, why, paths = fields["name"], fields["pattern"], fields["why"], fields["paths"]
    if not isinstance(name, str) or not NAME_RE.fullmatch(name):
        raise ConfigError(f"{path}: ratchet name {name!r} must be lower_snake_case")
    if not isinstance(pattern, str) or not isinstance(why, str):
        raise ConfigError(f"{path}: {name} pattern and why must be strings")
    return Ratchet(name, pattern, tuple([paths] if isinstance(paths, str) else paths), why)


# --------------------------------------------------------------------------- #
# git plumbing
# --------------------------------------------------------------------------- #
def merge_base(base_sha: str, head_sha: str) -> str:
    result = subprocess.run(["git", "merge-base", base_sha, head_sha], capture_output=True, text=True)
    found = result.stdout.strip()
    if found:
        return found
    # A stale base SHA after a force-push race has no merge base; compare
    # against the base itself rather than failing the job, and say so, since
    # cleanup on the base after the fork then counts against the PR.
    print(f"::warning::{_escape(f'no merge base for {base_sha} and {head_sha}; comparing against the base tip')}")
    return base_sha


def count_lines(rev: str, ratchet: Ratchet) -> dict[str, int]:
    """Matching lines per file at `rev`, as `git grep -E -c` counts them."""
    result = subprocess.run(
        # -z ends each path with a NUL instead of C-quoting unusual names, and
        # --no-color overrides a developer's color.grep=always, whose escape
        # codes would wrap the `rev:` prefix and every path.
        ["git", "grep", "--no-color", "-z", "-E", "-c", "-e", ratchet.pattern, rev, "--", *ratchet.paths],
        capture_output=True,
    )
    # git grep exits 1 for "no match" and 128 for a bad revision or regex.
    if result.returncode == 1 and not result.stderr.strip():
        return {}
    if result.returncode != 0:
        stderr = result.stderr.decode(errors="replace").strip()
        raise GitError(f"git grep for {ratchet.name} at {rev} failed: {stderr}")
    prefix = f"{rev}:".encode()
    # backslashreplace keeps a name that isn't UTF-8 readable in the report,
    # and the same at base and head, where a strict decode would crash and a
    # surrogate escape would crash later, when the report is written.
    return {
        path.removeprefix(prefix).decode(errors="backslashreplace"): int(n)
        for path, n in GREP_COUNT_RE.findall(result.stdout)
    }


def count_all(config: Config, base: str, head: str) -> list[Count]:
    return [Count(r, count_lines(base, r), count_lines(head, r)) for r in config.ratchets]


def matches_any_file(rev: str, ratchet: Ratchet) -> bool:
    """Whether the ratchet's paths name at least one file at `rev`.

    Only asked when no file matched the pattern, so every file the paths name
    is one without a match, and `git grep -L` lists it. This reads the paths
    exactly as the count does; `git ls-tree` rejects pathspec magic such as
    ':(exclude)' and doesn't expand wildcards, so it would disagree.
    """
    result = subprocess.run(
        ["git", "grep", "--no-color", "-z", "-L", "-E", "-e", ratchet.pattern, rev, "--", *ratchet.paths],
        capture_output=True,
    )
    if result.returncode not in (0, 1) or result.stderr.strip():
        stderr = result.stderr.decode(errors="replace").strip()
        raise GitError(f"git grep for {ratchet.name} at {rev} failed: {stderr}")
    return bool(result.stdout)


def unmatched_paths(counts: list[Count], head: str) -> list[str]:
    """Warnings for ratchets whose paths name no file at head.

    A renamed directory or a typo in `paths` otherwise reads as `0 | 0 |
    unchanged` for good. A ratchet that reached zero still names its files,
    so it isn't warned about.
    """
    return [
        "::warning::"
        + _escape(
            f"{c.ratchet.name}: paths {', '.join(c.ratchet.paths)} match no files at {head}; check .github/ratchets.yml"
        )
        for c in counts
        if not c.head and not matches_any_file(head, c.ratchet)
    ]


# --------------------------------------------------------------------------- #
# report
# --------------------------------------------------------------------------- #
def render(counts: list[Count], *, mode: str, base: str, head: str) -> str:
    rises = [c for c in counts if c.change > 0]
    falls = [c for c in counts if c.change < 0]
    out = [
        "## Ratchet check",
        "",
        f"**mode:** `{mode}`  |  comparing merge base `{base[:8]}` with head `{head[:8]}`",
        "",
        "| Ratchet | Base | Head | Change |",
        "|---|---:|---:|---|",
    ]
    for c in counts:
        if c.change > 0:
            change = f":warning: +{c.change}"
        elif c.change < 0:
            change = f":tada: {c.change}"
        else:
            change = "unchanged"
        out.append(f"| `{c.ratchet.name}` | {c.base_total} | {c.head_total} | {change} |")
    out.append("")

    if rises:
        out += ["### Rises", ""]
        for c in rises:
            out += [f"**`{c.ratchet.name}`** went up by {c.change}. {c.ratchet.why}", ""]
            out += [f"- {_code(path)}: {before} → {after}" for path, before, after in c.rising_files()]
            out.append("")
    if falls:
        out += ["### Progress", ""]
        out += [f"- `{c.ratchet.name}`: {c.base_total} → {c.head_total}" for c in falls]
        out.append("")

    if not rises:
        out.append("**Result:** :white_check_mark: no ratchet went up.")
    elif mode == "fail":
        out.append("**Result:** :x: a ratchet went up. This check is **blocking**.")
    else:
        out.append(
            "**Result:** :warning: a ratchet went up. This check is in **warn** mode, so it is not blocking yet."
        )
    return "\n".join(out) + "\n"


def _code(text: str) -> str:
    """`text` as a Markdown code span that nothing in it can end early.

    A file name is chosen by the PR author and lands in a bot comment. Line
    breaks are shown as `\\n` and `\\r` so they can't start a new block, and
    the fence is one backtick longer than the longest run inside (CommonMark).
    Padding keeps a leading or trailing backtick or space from merging with
    the fence or being stripped.
    """
    text = text.replace("\r", "\\r").replace("\n", "\\n")
    fence = "`" * (max((len(run) for run in re.findall(r"`+", text)), default=0) + 1)
    if text[:1] in ("`", " ") or text[-1:] in ("`", " "):
        text = f" {text} "
    return f"{fence}{text}{fence}"


def annotations(counts: list[Count], *, mode: str) -> list[str]:
    level = "error" if mode == "fail" else "warning"
    return [
        f"::{level} file={_escape(path, prop=True)}::"
        + _escape(f"{c.ratchet.name} rose from {before} to {after} in this file. {c.ratchet.why}")
        for c in counts
        if c.change > 0
        for path, before, after in c.rising_files()
    ]


def _escape(value: str, *, prop: bool = False) -> str:
    value = value.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
    if prop:
        value = value.replace(":", "%3A").replace(",", "%2C")
    return value


def emit(text: str, notes: list[str]) -> None:
    summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary_path:
        with open(summary_path, "a", encoding="utf-8") as fh:
            fh.write(text)
    report_file = os.environ.get("RATCHETS_REPORT_FILE")
    if report_file:
        Path(report_file).write_text(text, encoding="utf-8")
    print(text)
    for note in notes:
        print(note)


# --------------------------------------------------------------------------- #
# main
# --------------------------------------------------------------------------- #
def main() -> int:
    try:
        config = load_config(CONFIG_PATH)
    except ConfigError as exc:
        print(f"::error::{_escape(str(exc))}")
        return 1
    mode = (os.environ.get("RATCHETS_MODE") or config.mode).strip().lower()
    if mode not in MODES:
        print(f"::error::invalid ratchets mode {mode!r} (expected warn or fail)")
        return 1

    base_sha = os.environ.get("BASE_SHA", "").strip()
    head_sha = os.environ.get("HEAD_SHA", "HEAD").strip() or "HEAD"
    if not base_sha:
        print("::error::BASE_SHA is required")
        return 1

    base = merge_base(base_sha, head_sha)
    try:
        counts = count_all(config, base, head_sha)
        warnings = unmatched_paths(counts, head_sha)
    except GitError as exc:
        print(f"::error::{_escape(str(exc))}")
        return 1

    emit(render(counts, mode=mode, base=base, head=head_sha), warnings + annotations(counts, mode=mode))
    if mode == "fail" and any(c.change > 0 for c in counts):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
