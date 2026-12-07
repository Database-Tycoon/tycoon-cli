"""`scripts/assemble_changelog.py`, which moves changelog.d/ fragments into CHANGELOG.md (#620)."""

import difflib
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
SCRIPT = REPO / "scripts" / "assemble_changelog.py"

HEADER = "# Changelog\n\nIntro.\n\n"
RELEASED = """## [0.2.5] - 2026-11-20

### Fixed

- Old fix ([#400][]).

[#400]: https://example.com/400
"""


def _url(n: int) -> str:
    return f"https://example.com/{n}"


def _run(tmp_path: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "--changelog",
            str(tmp_path / "CHANGELOG.md"),
            "--fragments",
            str(tmp_path / "changelog.d"),
            *args,
        ],
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.fixture
def project(tmp_path: Path) -> Path:
    (tmp_path / "changelog.d").mkdir()
    (tmp_path / "changelog.d" / "README.md").write_text("# Changelog fragments\n\nNot an entry.\n")
    (tmp_path / "CHANGELOG.md").write_text(
        HEADER
        + "## [Unreleased]\n\n"
        + "### Added\n\n- Existing addition ([#500][]).\n\n"
        + "### Security\n\n- Existing security fix ([#510][]).\n\n"
        + f"[#500]: {_url(500)}\n[#510]: {_url(510)}\n\n"
        + RELEASED
    )
    return tmp_path


def _fragment(project: Path, name: str, text: str) -> Path:
    path = project / "changelog.d" / name
    path.write_text(text)
    return path


def _unreleased(project: Path) -> str:
    text = (project / "CHANGELOG.md").read_text()
    return text.split("## [Unreleased]\n", 1)[1].split("## [0.2.5]", 1)[0]


def test_no_fragments_leaves_changelog_unchanged(project: Path) -> None:
    before = (project / "CHANGELOG.md").read_text()

    result = _run(project)

    assert result.returncode == 0, result.stderr
    assert (project / "CHANGELOG.md").read_text() == before
    assert (project / "changelog.d" / "README.md").exists()


def test_no_fragments_leaves_the_repository_changelog_unchanged(tmp_path: Path) -> None:
    (tmp_path / "changelog.d").mkdir()
    (tmp_path / "CHANGELOG.md").write_text((REPO / "CHANGELOG.md").read_text())

    assert _run(tmp_path).returncode == 0
    assert (tmp_path / "CHANGELOG.md").read_text() == (REPO / "CHANGELOG.md").read_text()


def test_fragments_in_several_sections_land_in_keep_a_changelog_order(project: Path) -> None:
    _fragment(project, "600.added.md", f"- New addition ([#600][]).\n\n[#600]: {_url(600)}\n")
    _fragment(project, "601.fixed.md", f"- New fix ([#601][]).\n\n[#601]: {_url(601)}\n")
    _fragment(project, "602.deprecated.md", f"- New deprecation ([#602][]).\n\n[#602]: {_url(602)}\n")

    result = _run(project)

    assert result.returncode == 0, result.stderr
    assert _unreleased(project) == (
        "\n### Added\n\n- Existing addition ([#500][]).\n- New addition ([#600][]).\n\n"
        "### Deprecated\n\n- New deprecation ([#602][]).\n\n"
        "### Fixed\n\n- New fix ([#601][]).\n\n"
        "### Security\n\n- Existing security fix ([#510][]).\n\n"
        f"[#500]: {_url(500)}\n[#510]: {_url(510)}\n[#600]: {_url(600)}\n"
        f"[#601]: {_url(601)}\n[#602]: {_url(602)}\n\n"
    )
    assert sorted(p.name for p in (project / "changelog.d").iterdir()) == ["README.md"]
    assert (project / "CHANGELOG.md").read_text().endswith(RELEASED)


def test_existing_entries_stay_first_and_new_ones_sort_by_issue(project: Path) -> None:
    _fragment(project, "100.added.md", "- Issue 100 ([#100][]).\n")
    _fragment(project, "20.added.2.md", "- Issue 20, second entry.\n")
    _fragment(project, "20.added.md", "Issue 20, no bullet given.\n")

    assert _run(project).returncode == 0

    added = _unreleased(project).split("### Added\n\n", 1)[1].split("\n\n", 1)[0]
    assert added.splitlines() == [
        "- Existing addition ([#500][]).",
        "- Issue 20, no bullet given.",
        "- Issue 20, second entry.",
        "- Issue 100 ([#100][]).",
    ]


def test_one_issue_can_add_entries_to_two_sections(project: Path) -> None:
    _fragment(project, "571.added.md", "- Added for 571.\n")
    _fragment(project, "571.fixed.md", "- Fixed for 571.\n")

    assert _run(project).returncode == 0

    unreleased = _unreleased(project)
    assert "### Added\n\n- Existing addition ([#500][]).\n- Added for 571.\n" in unreleased
    assert "### Fixed\n\n- Fixed for 571.\n" in unreleased


def test_link_references_merge_without_duplicates_in_numeric_order(project: Path) -> None:
    _fragment(
        project,
        "9.fixed.md",
        f"- Fix ([#9][], part of [#500][]).\n\n[#500]: {_url(500)}\n[#9]: {_url(9)}\n",
    )
    _fragment(project, "10.fixed.md", f"- Fix ([#10][], part of [#9][]).\n\n[#9]: {_url(9)}\n[#10]: {_url(10)}\n")

    assert _run(project).returncode == 0

    references = [line for line in _unreleased(project).splitlines() if line.startswith("[#")]
    assert references == [
        f"[#9]: {_url(9)}",
        f"[#10]: {_url(10)}",
        f"[#500]: {_url(500)}",
        f"[#510]: {_url(510)}",
    ]


def test_unreleased_without_sections_or_references_gets_both(tmp_path: Path) -> None:
    (tmp_path / "changelog.d").mkdir()
    (tmp_path / "CHANGELOG.md").write_text(HEADER + "## [Unreleased]\n\n" + RELEASED)
    _fragment(tmp_path, "7.removed.md", f"- Removed ([#7][]).\n\n[#7]: {_url(7)}\n")

    assert _run(tmp_path).returncode == 0

    assert (tmp_path / "CHANGELOG.md").read_text() == (
        HEADER + "## [Unreleased]\n\n### Removed\n\n- Removed ([#7][]).\n\n" + f"[#7]: {_url(7)}\n\n" + RELEASED
    )


def test_changelog_without_unreleased_heading_gets_one_above_the_last_release(tmp_path: Path) -> None:
    (tmp_path / "changelog.d").mkdir()
    (tmp_path / "CHANGELOG.md").write_text(HEADER + RELEASED)
    fragment = _fragment(tmp_path, "7.added.md", f"- Added ([#7][]).\n\n[#7]: {_url(7)}\n")

    result = _run(tmp_path)

    assert result.returncode == 0, result.stderr
    assert not fragment.exists()
    assert (tmp_path / "CHANGELOG.md").read_text() == (
        HEADER + "## [Unreleased]\n\n### Added\n\n- Added ([#7][]).\n\n" + f"[#7]: {_url(7)}\n\n" + RELEASED
    )


def test_link_reference_with_a_different_url_fails_and_changes_nothing(project: Path) -> None:
    before = (project / "CHANGELOG.md").read_text()
    fragment = _fragment(project, "600.fixed.md", "- Fix ([#500][]).\n\n[#500]: https://example.com/elsewhere\n")

    result = _run(project)

    assert result.returncode == 1
    assert "600.fixed.md: link reference [#500] has a different URL" in result.stderr
    assert fragment.exists()
    assert (project / "CHANGELOG.md").read_text() == before


def test_link_reference_that_contradicts_a_released_section_fails_and_changes_nothing(project: Path) -> None:
    before = (project / "CHANGELOG.md").read_text()
    fragment = _fragment(
        project, "600.fixed.md", "- Fix, follow-up to [#400][].\n\n[#400]: https://example.com/elsewhere\n"
    )

    result = _run(project)

    assert result.returncode == 1
    assert "600.fixed.md: link reference [#400] has a different URL" in result.stderr
    assert fragment.exists()
    assert (project / "CHANGELOG.md").read_text() == before


def test_link_reference_that_matches_a_released_section_is_added_under_unreleased(project: Path) -> None:
    _fragment(project, "600.fixed.md", f"- Fix, follow-up to [#400][].\n\n[#400]: {_url(400)}\n")

    assert _run(project).returncode == 0

    assert f"[#400]: {_url(400)}" in _unreleased(project).splitlines()
    assert (project / "CHANGELOG.md").read_text().endswith(RELEASED)


def test_one_fragment_leaves_the_rest_of_the_repository_changelog_untouched(tmp_path: Path) -> None:
    real = (REPO / "CHANGELOG.md").read_text()
    (tmp_path / "changelog.d").mkdir()
    (tmp_path / "CHANGELOG.md").write_text(real)
    bullet = "- Round-trip entry ([#999999][])."
    link = f"[#999999]: {_url(999999)}"
    _fragment(tmp_path, "999999.security.md", f"{bullet}\n\n{link}\n")

    assert _run(tmp_path).returncode == 0

    diff = list(difflib.ndiff(real.splitlines(), (tmp_path / "CHANGELOG.md").read_text().splitlines()))
    assert not [line for line in diff if line.startswith("- ")]
    added = {line[2:] for line in diff if line.startswith("+ ")}
    assert {bullet, link} <= added <= {bullet, link, "", "## [Unreleased]", "### Security"}


@pytest.mark.parametrize(
    ("name", "message"),
    [
        ("fix-the-thing.md", "not a fragment name"),
        ("571.fixed.txt", "not a fragment name"),
        ("gh-571.fixed.md", "not a fragment name"),
        ("571.improved.md", "unknown section 'improved'"),
        ("571.Fixed.md", "not a fragment name"),
    ],
)
def test_check_fails_on_a_bad_fragment(project: Path, name: str, message: str) -> None:
    before = (project / "CHANGELOG.md").read_text()
    _fragment(project, "600.added.md", "- Valid.\n")
    _fragment(project, name, "- Entry.\n")

    for args in (["--check"], []):
        result = _run(project, *args)
        assert result.returncode == 1
        assert name in result.stderr
        assert message in result.stderr

    assert (project / "CHANGELOG.md").read_text() == before
    assert (project / "changelog.d" / "600.added.md").exists()


def test_check_fails_on_a_fragment_with_a_heading(project: Path) -> None:
    _fragment(project, "571.fixed.md", "### Fixed\n\n- Entry.\n")

    for args in (["--check"], []):
        result = _run(project, *args)
        assert result.returncode == 1
        assert "571.fixed.md: has a heading line" in result.stderr
    assert (project / "changelog.d" / "571.fixed.md").exists()


def test_check_fails_on_an_empty_fragment(project: Path) -> None:
    _fragment(project, "600.added.md", f"\n[#600]: {_url(600)}\n")

    result = _run(project, "--check")

    assert result.returncode == 1
    assert "600.added.md: has no entry text" in result.stderr


def test_check_passes_and_changes_nothing(project: Path) -> None:
    before = (project / "CHANGELOG.md").read_text()
    fragment = _fragment(project, "600.added.md", "- Valid.\n")

    result = _run(project, "--check")

    assert result.returncode == 0, result.stderr
    assert fragment.exists()
    assert (project / "CHANGELOG.md").read_text() == before


def test_check_fails_on_a_link_reference_that_contradicts_the_changelog_and_changes_nothing(project: Path) -> None:
    before = (project / "CHANGELOG.md").read_text()
    fragment = _fragment(project, "600.fixed.md", "- Fix ([#500][]).\n\n[#500]: https://example.com/elsewhere\n")

    result = _run(project, "--check")

    assert result.returncode == 1
    assert "600.fixed.md: link reference [#500] has a different URL" in result.stderr
    assert fragment.exists()
    assert (project / "CHANGELOG.md").read_text() == before


def test_check_passes_on_a_tree_with_no_fragments(project: Path) -> None:
    assert _run(project, "--check").returncode == 0


def test_check_passes_on_this_repository() -> None:
    result = subprocess.run([sys.executable, str(SCRIPT), "--check"], capture_output=True, text=True, check=False)

    assert result.returncode == 0, result.stderr
