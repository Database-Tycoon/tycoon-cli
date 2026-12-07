#!/usr/bin/env python3
"""Move changelog fragments from changelog.d/ into CHANGELOG.md.

Each PR adds its changelog entry as its own file, named
`<issue>.<section>.md` (or `<issue>.<section>.<n>.md` for a second entry in
the same section), so two PRs never edit the same lines. A maintainer runs
this script when finalizing a release, before turning `[Unreleased]` into the
dated heading.

The script adds each fragment's entry to its section under `[Unreleased]`,
after the entries already there and in issue-number order, creates a missing
section in Keep a Changelog order, merges the fragments' link references into
the block that ends `[Unreleased]`, and deletes the fragments it used.

  python scripts/assemble_changelog.py            # assemble
  python scripts/assemble_changelog.py --check    # validate only, change nothing

When CHANGELOG.md has no `## [Unreleased]` heading, as after a release was
dated, the script adds one above the first released section.

Exit code: 0 on success, 1 when a fragment is invalid or its link reference
contradicts one already in CHANGELOG.md or another fragment.

The script is deliberately dependency-free, like scripts/pr_size_check.py.
"""

from __future__ import annotations

import argparse
import re
import sys
from dataclasses import dataclass
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]

SECTIONS = ("added", "changed", "deprecated", "removed", "fixed", "security")
IGNORED_NAMES = {"README.md"}

FRAGMENT_NAME = re.compile(r"^(?P<issue>\d+)\.(?P<section>[a-z]+)(?:\.(?P<n>\d+))?\.md$")
LINK_REFERENCE = re.compile(r"^\[(?P<label>[^\]]+)\]:\s+\S")
RELEASE_HEADING = re.compile(r"^## \[")
SECTION_HEADING = re.compile(r"^### (?P<title>.+?)\s*$")
MARKDOWN_HEADING = re.compile(r"^#{1,6}\s")
UNRELEASED_HEADING = "## [Unreleased]"


class FragmentError(Exception):
    pass


@dataclass(frozen=True)
class Fragment:
    path: Path
    issue: int
    section: str
    n: int
    entry: list[str]
    references: list[str]

    @property
    def order(self) -> tuple[int, int]:
        return (self.issue, self.n)


def find_fragments(directory: Path) -> list[Path]:
    if not directory.is_dir():
        return []
    return sorted(p for p in directory.iterdir() if p.name not in IGNORED_NAMES and not p.name.startswith("."))


def read_fragment(path: Path) -> Fragment:
    match = FRAGMENT_NAME.match(path.name)
    if not path.is_file() or not match:
        raise FragmentError(f"{path.name}: not a fragment name; use <issue>.<section>.md, for example 571.fixed.md")
    section = match["section"]
    if section not in SECTIONS:
        raise FragmentError(f"{path.name}: unknown section {section!r}; use one of {', '.join(SECTIONS)}")

    entry: list[str] = []
    references: list[str] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.rstrip()
        (references if LINK_REFERENCE.match(line) else entry).append(line)
    entry = _strip_blank_edges(entry)
    if any(MARKDOWN_HEADING.match(line) for line in entry):
        raise FragmentError(
            f"{path.name}: has a heading line; the file name sets the section, so write only the entry"
            " (see changelog.d/README.md)"
        )
    if not entry:
        raise FragmentError(f"{path.name}: has no entry text")
    if not entry[0].startswith(("- ", "* ")):
        entry[0] = f"- {entry[0]}"

    return Fragment(
        path=path,
        issue=int(match["issue"]),
        section=section,
        n=int(match["n"] or 1),
        entry=entry,
        references=references,
    )


def _strip_blank_edges(lines: list[str]) -> list[str]:
    start, end = 0, len(lines)
    while start < end and not lines[start].strip():
        start += 1
    while end > start and not lines[end - 1].strip():
        end -= 1
    return lines[start:end]


def _reference_sort_key(line: str) -> tuple[int, int, str]:
    label = LINK_REFERENCE.match(line)["label"]
    number = re.fullmatch(r"#(\d+)", label)
    return (0, int(number[1]), label) if number else (1, 0, label.lower())


def assemble(changelog: str, fragments: list[Fragment]) -> str:
    lines = changelog.splitlines()
    if UNRELEASED_HEADING not in lines:
        first_release = next((i for i, line in enumerate(lines) if RELEASE_HEADING.match(line)), len(lines))
        lines[first_release:first_release] = [UNRELEASED_HEADING, ""]
    start = lines.index(UNRELEASED_HEADING)
    end = next((i for i in range(start + 1, len(lines)) if RELEASE_HEADING.match(lines[i])), len(lines))

    preamble: list[str] = []
    sections: list[tuple[str, list[str]]] = []
    references: dict[str, str] = {}
    for line in lines[start + 1 : end]:
        heading = SECTION_HEADING.match(line)
        reference = LINK_REFERENCE.match(line)
        if heading:
            sections.append((heading["title"], []))
        elif reference:
            references.setdefault(reference["label"], line)
        else:
            (sections[-1][1] if sections else preamble).append(line)

    # Reference labels are document-wide in Markdown, so a fragment must agree with
    # definitions in released sections too, not only with those under [Unreleased].
    released: dict[str, str] = {}
    for line in lines[:start] + lines[end:]:
        reference = LINK_REFERENCE.match(line)
        if reference:
            released.setdefault(reference["label"], line)

    for fragment in sorted(fragments, key=lambda f: f.order):
        title = fragment.section.capitalize()
        body = next((b for t, b in sections if t.lower() == fragment.section), None)
        if body is None:
            body = []
            sections.insert(_new_section_index(sections, fragment.section), (title, body))
        body[:] = _strip_blank_edges(body) + fragment.entry
        for line in fragment.references:
            label = LINK_REFERENCE.match(line)["label"]
            existing = references.get(label) or released.get(label) or line
            references.setdefault(label, line)
            if existing.split(maxsplit=1)[1] != line.split(maxsplit=1)[1]:
                raise FragmentError(
                    f"{fragment.path.name}: link reference [{label}] has a different URL from"
                    f" the existing one ({existing}); make them agree"
                )

    block = [UNRELEASED_HEADING, ""]
    if _strip_blank_edges(preamble):
        block += [*_strip_blank_edges(preamble), ""]
    for title, body in sections:
        block += [f"### {title}", "", *_strip_blank_edges(body), ""]
    if references:
        block += [*sorted(references.values(), key=_reference_sort_key), ""]

    return "\n".join(lines[:start] + block + lines[end:]).rstrip("\n") + "\n"


def _new_section_index(sections: list[tuple[str, list[str]]], section: str) -> int:
    rank = SECTIONS.index(section)
    for index, (title, _) in enumerate(sections):
        if title.lower() in SECTIONS and SECTIONS.index(title.lower()) > rank:
            return index
    return len(sections)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--check", action="store_true", help="validate fragments and that they assemble, change nothing"
    )
    parser.add_argument("--changelog", type=Path, default=REPO / "CHANGELOG.md")
    parser.add_argument("--fragments", type=Path, default=REPO / "changelog.d")
    args = parser.parse_args(argv)

    fragments: list[Fragment] = []
    errors: list[str] = []
    for path in find_fragments(args.fragments):
        try:
            fragments.append(read_fragment(path))
        except FragmentError as error:
            errors.append(str(error))
    if errors:
        for error in errors:
            print(f"error: {error}", file=sys.stderr)
        return 1

    if not fragments:
        if args.check:
            print("0 changelog fragment(s) OK")
        else:
            print(f"No fragments in {args.fragments.name}/; {args.changelog.name} unchanged")
        return 0

    # --check assembles too, and discards the result, so a fragment that cannot be merged
    # fails in CI instead of at release time.
    try:
        assembled = assemble(args.changelog.read_text(encoding="utf-8"), fragments)
    except FragmentError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    if args.check:
        print(f"{len(fragments)} changelog fragment(s) OK")
        return 0
    args.changelog.write_text(assembled, encoding="utf-8")
    for fragment in fragments:
        fragment.path.unlink()
    print(f"Moved {len(fragments)} fragment(s) from {args.fragments.name}/ into {args.changelog.name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
