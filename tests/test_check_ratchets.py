"""`scripts/check_ratchets.py`, the ratchet check from #586.

Every test runs the script's `main()` against a real git repository with a
base and a head commit, the way CI runs it.
"""

import importlib.util
import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[1]

BARE_EXCEPT = """\
  - name: bare_except_exception
    pattern: 'except Exception[[:space:]]*:'
    paths: [src]
    why: Catch the specific error.
"""
SYS_EXIT = """\
  - name: exits_in_src
    pattern: 'sys\\.exit\\('
    paths: [src/tycoon]  # library code only
    why: Raise a typed error instead.
"""


@pytest.fixture(scope="module")
def ratchets():
    spec = importlib.util.spec_from_file_location("check_ratchets", REPO / "scripts" / "check_ratchets.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules["check_ratchets"] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def repo(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    for var in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{var}_NAME", "test")
        monkeypatch.setenv(f"GIT_{var}_EMAIL", "test@example.com")
    for var in ("RATCHETS_MODE", "GITHUB_STEP_SUMMARY", "RATCHETS_REPORT_FILE"):
        monkeypatch.delenv(var, raising=False)

    def run(*args):
        return subprocess.run(["git", *args], check=True, capture_output=True, text=True).stdout.strip()

    run("init", "-q", "-b", "base")
    return run


def _write(path, text):
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)


def _config(*ratchets, mode="warn"):
    _write(".github/ratchets.yml", f"mode: {mode}\n\nratchets:\n" + "\n".join(ratchets))


def _commit(repo, message, files):
    for path, text in files.items():
        _write(path, text)
    repo("add", "-A")
    repo("commit", "-qm", message)
    return repo("rev-parse", "HEAD")


def _run(ratchets, monkeypatch, tmp_path, base, head):
    report = tmp_path / "report.md"
    monkeypatch.setenv("BASE_SHA", base)
    monkeypatch.setenv("HEAD_SHA", head)
    monkeypatch.setenv("RATCHETS_REPORT_FILE", str(report))
    code = ratchets.main()
    return code, report.read_text() if report.exists() else ""


def test_a_rise_is_reported_with_the_files_where_it_went_up(ratchets, repo, tmp_path, monkeypatch, capsys):
    _config(BARE_EXCEPT, SYS_EXIT)
    base = _commit(repo, "base", {"src/a.py": "try:\n    x()\nexcept Exception:\n    pass\n", "src/b.py": "y = 1\n"})
    head = _commit(
        repo,
        "pr",
        {
            "src/a.py": "try:\n    x()\nexcept Exception :\n    log()\n",
            "src/b.py": "try:\n    y()\nexcept Exception:\n    pass\n",
        },
    )

    code, report = _run(ratchets, monkeypatch, tmp_path, base, head)

    assert code == 0
    assert "| `bare_except_exception` | 1 | 2 | :warning: +1 |" in report
    assert "**`bare_except_exception`** went up by 1. Catch the specific error." in report
    assert "- `src/b.py`: 0 → 1" in report
    assert "src/a.py" not in report
    assert "| `exits_in_src` | 0 | 0 | unchanged |" in report
    assert "warn** mode, so it is not blocking yet" in report
    assert "::warning file=src/b.py::bare_except_exception rose from 0 to 1 in this file." in capsys.readouterr().out


def test_a_fall_is_reported_as_progress(ratchets, repo, tmp_path, monkeypatch):
    _config(SYS_EXIT)
    base = _commit(repo, "base", {"src/tycoon/cli.py": "import sys\nsys.exit(1)\nsys.exit(2)\n"})
    head = _commit(repo, "pr", {"src/tycoon/cli.py": "import sys\nsys.exit(1)\n"})

    code, report = _run(ratchets, monkeypatch, tmp_path, base, head)

    assert code == 0
    assert "| `exits_in_src` | 2 | 1 | :tada: -1 |" in report
    assert "### Progress\n\n- `exits_in_src`: 2 → 1" in report
    assert "### Rises" not in report
    assert "no ratchet went up" in report


def test_moving_a_match_between_files_is_unchanged(ratchets, repo, tmp_path, monkeypatch):
    _config(SYS_EXIT)
    base = _commit(repo, "base", {"src/tycoon/a.py": "sys.exit(1)\n", "src/tycoon/b.py": "\n"})
    head = _commit(repo, "pr", {"src/tycoon/a.py": "\n", "src/tycoon/b.py": "sys.exit(1)\n"})

    code, report = _run(ratchets, monkeypatch, tmp_path, base, head)

    assert code == 0
    assert "| `exits_in_src` | 1 | 1 | unchanged |" in report
    assert "### Rises" not in report


def test_paths_limit_what_is_counted(ratchets, repo, tmp_path, monkeypatch):
    _config(SYS_EXIT)
    base = _commit(repo, "base", {"README.md": "hello\n"})
    head = _commit(repo, "pr", {"src/tycoon_city/x.py": "sys.exit(1)\n", "tests/test_x.py": "sys.exit(1)\n"})

    code, report = _run(ratchets, monkeypatch, tmp_path, base, head)

    assert code == 0
    assert "| `exits_in_src` | 0 | 0 | unchanged |" in report


def test_exclude_pathspecs_leave_paths_out(ratchets, repo, tmp_path, monkeypatch):
    _config(SYS_EXIT.replace("paths: [src/tycoon]", "paths: [src/tycoon, ':(exclude)src/tycoon/commands']"))
    base = _commit(repo, "base", {"src/tycoon/lib.py": "\n"})
    head = _commit(repo, "pr", {"src/tycoon/commands/run.py": "sys.exit(1)\n", "src/tycoon/lib.py": "sys.exit(1)\n"})

    code, report = _run(ratchets, monkeypatch, tmp_path, base, head)

    assert code == 0
    assert "| `exits_in_src` | 0 | 1 | :warning: +1 |" in report
    assert "- `src/tycoon/lib.py`: 0 → 1" in report
    assert "commands/run.py" not in report


def test_unusual_file_names_are_reported_unquoted(ratchets, repo, tmp_path, monkeypatch):
    _config(SYS_EXIT)
    base = _commit(repo, "base", {"src/tycoon/a.py": "\n"})
    head = _commit(repo, "pr", {'src/tycoon/odd "name".py': "sys.exit(1)\n"})

    _code, report = _run(ratchets, monkeypatch, tmp_path, base, head)

    assert '- `src/tycoon/odd "name".py`: 0 → 1' in report


def test_file_names_with_line_breaks_or_invalid_utf8_are_counted(ratchets, repo, tmp_path, monkeypatch, capsys):
    _config(SYS_EXIT)
    base = _commit(repo, "base", {"src/tycoon/a.py": "\n"})
    # Added through the index: some filesystems refuse names that aren't UTF-8.
    blob = subprocess.run(
        ["git", "hash-object", "-w", "--stdin"], input=b"sys.exit(1)\n", capture_output=True, check=True
    ).stdout.strip()
    for name in (b"new\nline.py", b"record\x1esep.py", "line sep.py".encode(), b"latin\xe9.py"):
        subprocess.run(
            ["git", "update-index", "--add", "--cacheinfo", b"100644," + blob + b",src/tycoon/" + name], check=True
        )
    repo("commit", "-qm", "pr")
    head = repo("rev-parse", "HEAD")

    code, report = _run(ratchets, monkeypatch, tmp_path, base, head)

    assert code == 0
    assert "| `exits_in_src` | 0 | 4 |" in report
    assert "- `src/tycoon/latin\\xe9.py`: 0 → 1" in report
    assert "::error" not in capsys.readouterr().out


def test_file_names_cannot_break_out_of_their_code_span(ratchets, repo, tmp_path, monkeypatch):
    _config(SYS_EXIT)
    base = _commit(repo, "base", {"src/tycoon/a.py": "\n"})
    blob = subprocess.run(
        ["git", "hash-object", "-w", "--stdin"], input=b"sys.exit(1)\n", capture_output=True, check=True
    ).stdout.strip()
    for name in (b"tick`ed.py", b"two``ticks.py", b"`edge`", b"x\n# heading\r\n- injected.py"):
        subprocess.run(
            ["git", "update-index", "--add", "--cacheinfo", b"100644," + blob + b",src/tycoon/" + name], check=True
        )
    repo("commit", "-qm", "pr")
    head = repo("rev-parse", "HEAD")

    _code, report = _run(ratchets, monkeypatch, tmp_path, base, head)

    assert "- ``src/tycoon/tick`ed.py``: 0 → 1" in report
    assert "- ```src/tycoon/two``ticks.py```: 0 → 1" in report
    assert "- `` src/tycoon/`edge` ``: 0 → 1" in report
    assert "- `src/tycoon/x\\n# heading\\r\\n- injected.py`: 0 → 1" in report
    assert "\n# heading" not in report
    assert "\r" not in report


def test_a_developer_color_grep_setting_does_not_garble_file_names(ratchets, repo, tmp_path, monkeypatch):
    _config(SYS_EXIT)
    base = _commit(repo, "base", {"src/tycoon/a.py": "sys.exit(1)\n"})
    head = _commit(repo, "pr", {"src/tycoon/a.py": "sys.exit(1)\n", "src/tycoon/b.py": "sys.exit(1)\n"})
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", "color.grep")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", "always")

    code, report = _run(ratchets, monkeypatch, tmp_path, base, head)

    assert code == 0
    assert ratchets.count_lines(head, ratchets.load_config(Path(".github/ratchets.yml")).ratchets[0]) == {
        "src/tycoon/a.py": 1,
        "src/tycoon/b.py": 1,
    }
    assert "| `exits_in_src` | 1 | 2 | :warning: +1 |" in report
    assert "- `src/tycoon/b.py`: 0 → 1" in report
    assert "a.py" not in report
    assert "\x1b" not in report


def test_a_base_with_no_merge_base_is_compared_directly_with_a_warning(ratchets, repo, tmp_path, monkeypatch, capsys):
    _config(SYS_EXIT)
    base = _commit(repo, "base", {"src/tycoon/a.py": "\n"})
    repo("checkout", "-q", "--orphan", "unrelated")
    head = _commit(repo, "pr", {"src/tycoon/a.py": "sys.exit(1)\n"})

    code, report = _run(ratchets, monkeypatch, tmp_path, base, head)

    assert code == 0
    assert f"comparing merge base `{base[:8]}`" in report
    assert "| `exits_in_src` | 0 | 1 |" in report
    assert f"::warning::no merge base for {base} and {head}; comparing against the base tip" in capsys.readouterr().out


def test_quoted_list_items_keep_their_commas_brackets_and_quotes(ratchets, repo, tmp_path, monkeypatch):
    paths = "[src/tycoon, ':(exclude,glob)src/tycoon/commands/**', ':(exclude)src/tycoon/[x]y.py', 'it''s']"
    _config(SYS_EXIT.replace("[src/tycoon]", paths))
    base = _commit(repo, "base", {"src/tycoon/lib.py": "\n"})
    head = _commit(
        repo,
        "pr",
        {
            "src/tycoon/lib.py": "sys.exit(1)\n",
            "src/tycoon/commands/deep/run.py": "sys.exit(1)\n",
            "src/tycoon/[x]y.py": "sys.exit(1)\n",
        },
    )

    code, report = _run(ratchets, monkeypatch, tmp_path, base, head)

    assert code == 0
    assert "| `exits_in_src` | 0 | 1 |" in report
    assert "- `src/tycoon/lib.py`: 0 → 1" in report
    assert ratchets.load_config(Path(".github/ratchets.yml")).ratchets[0].paths == (
        "src/tycoon",
        ":(exclude,glob)src/tycoon/commands/**",
        ":(exclude)src/tycoon/[x]y.py",
        "it's",
    )


def test_a_pattern_with_no_matches_counts_zero(ratchets, repo, tmp_path, monkeypatch, capsys):
    _config(BARE_EXCEPT)
    base = _commit(repo, "base", {"src/a.py": "x = 1\n"})
    head = _commit(repo, "pr", {"src/a.py": "x = 2\n"})

    code, report = _run(ratchets, monkeypatch, tmp_path, base, head)

    assert code == 0
    assert "| `bare_except_exception` | 0 | 0 | unchanged |" in report
    assert "::error" not in capsys.readouterr().out


def test_paths_that_match_no_files_are_a_warning(ratchets, repo, tmp_path, monkeypatch, capsys):
    _config(SYS_EXIT.replace("[src/tycoon]", "[srcc, ':(glob)src/**/missing.py']"), BARE_EXCEPT)
    base = _commit(repo, "base", {"src/tycoon/a.py": "sys.exit(1)\n", "src/a.py": "x = 1\n"})
    head = _commit(repo, "pr", {"src/tycoon/b.py": "sys.exit(1)\n"})

    code, report = _run(ratchets, monkeypatch, tmp_path, base, head)

    assert code == 0
    assert "| `exits_in_src` | 0 | 0 | unchanged |" in report
    warnings = [line for line in capsys.readouterr().out.splitlines() if line.startswith("::")]
    assert warnings == [
        f"::warning::exits_in_src: paths srcc, :(glob)src/**/missing.py match no files at {head}; "
        "check .github/ratchets.yml"
    ]


def test_a_ratchet_at_zero_whose_files_still_exist_is_not_warned_about(ratchets, repo, tmp_path, monkeypatch, capsys):
    _config(SYS_EXIT, mode="fail")
    base = _commit(repo, "base", {"src/tycoon/a.py": "sys.exit(1)\n"})
    head = _commit(repo, "pr", {"src/tycoon/a.py": "\n"})

    code, report = _run(ratchets, monkeypatch, tmp_path, base, head)

    assert code == 0
    assert "| `exits_in_src` | 1 | 0 | :tada: -1 |" in report
    assert "::warning" not in capsys.readouterr().out


def test_counts_from_the_merge_base_so_base_branch_progress_is_not_blamed_on_the_pr(
    ratchets, repo, tmp_path, monkeypatch
):
    _config(SYS_EXIT)
    _commit(repo, "fork point", {"src/tycoon/a.py": "sys.exit(1)\n"})
    repo("checkout", "-qb", "pr")
    head = _commit(repo, "pr", {"README.md": "docs\n"})
    repo("checkout", "-q", "base")
    base = _commit(repo, "cleanup on base", {"src/tycoon/a.py": "\n"})

    code, report = _run(ratchets, monkeypatch, tmp_path, base, head)

    assert code == 0
    assert "| `exits_in_src` | 1 | 1 | unchanged |" in report


def test_fail_mode_exits_1_on_a_rise(ratchets, repo, tmp_path, monkeypatch, capsys):
    _config(SYS_EXIT, mode="fail")
    base = _commit(repo, "base", {"src/tycoon/a.py": "\n"})
    head = _commit(repo, "pr", {"src/tycoon/a.py": "sys.exit(1)\n"})

    code, report = _run(ratchets, monkeypatch, tmp_path, base, head)

    assert code == 1
    assert "This check is **blocking**" in report
    assert "::error file=src/tycoon/a.py::exits_in_src rose from 0 to 1" in capsys.readouterr().out


def test_fail_mode_exits_0_without_a_rise(ratchets, repo, tmp_path, monkeypatch):
    _config(SYS_EXIT, mode="fail")
    base = _commit(repo, "base", {"src/tycoon/a.py": "sys.exit(1)\n"})
    head = _commit(repo, "pr", {"src/tycoon/a.py": "\n"})

    assert _run(ratchets, monkeypatch, tmp_path, base, head)[0] == 0


def test_mode_override_from_the_environment(ratchets, repo, tmp_path, monkeypatch):
    _config(SYS_EXIT, mode="warn")
    base = _commit(repo, "base", {"src/tycoon/a.py": "\n"})
    head = _commit(repo, "pr", {"src/tycoon/a.py": "sys.exit(1)\n"})
    monkeypatch.setenv("RATCHETS_MODE", "fail")

    assert _run(ratchets, monkeypatch, tmp_path, base, head)[0] == 1


def test_the_report_is_appended_to_the_job_summary(ratchets, repo, tmp_path, monkeypatch):
    _config(SYS_EXIT)
    base = _commit(repo, "base", {"src/tycoon/a.py": "\n"})
    head = _commit(repo, "pr", {"src/tycoon/a.py": "x\n"})
    summary = tmp_path / "summary.md"
    summary.write_text("earlier step\n")
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))

    _run(ratchets, monkeypatch, tmp_path, base, head)

    assert summary.read_text().startswith("earlier step\n## Ratchet check\n")


def test_a_comment_after_a_key_with_no_value_is_ignored(ratchets, repo, tmp_path, monkeypatch):
    _write(".github/ratchets.yml", "mode: warn  # for now\n\nratchets:  # being reduced\n" + SYS_EXIT)
    base = _commit(repo, "base", {"src/tycoon/a.py": "\n"})
    head = _commit(repo, "pr", {"src/tycoon/a.py": "sys.exit(1)\n"})

    code, report = _run(ratchets, monkeypatch, tmp_path, base, head)

    assert code == 0
    assert "| `exits_in_src` | 0 | 1 | :warning: +1 |" in report
    config = ratchets.load_config(Path(".github/ratchets.yml"))
    expected = yaml.safe_load(Path(".github/ratchets.yml").read_text())
    assert config.mode == expected["mode"] == "warn"
    assert [r.name for r in config.ratchets] == [r["name"] for r in expected["ratchets"]] == ["exits_in_src"]


@pytest.mark.parametrize(
    ("config", "error"),
    [
        ("mode: block\nratchets:\n" + SYS_EXIT, "invalid mode 'block'"),
        ("mode: warn\n", "no ratchets defined"),
        ("mode: warn\nratchets:\n  - name: x\n    paths: [src]\n    why: y\n", "x is missing pattern"),
        ("mode: warn\nratchets:\n  - name: x\n    pattern: 'a'\n    paths: []\n    why: y\n", "x is missing paths"),
        (
            "mode: warn\nratchets:\n  - name: x\n    pattern: 'a'\n    paths: [src]\n    why: y\n    level: 2\n",
            "x has unknown key(s) level",
        ),
        ('mode: warn\nratchets:\n  - name: x\n    pattern: "a\\.b"\n', "use single quotes"),
        ("mode: warn\nratchets:\n  - name: x\n    pattern: 'a\n", "unterminated single-quoted value"),
        ("mode: warn\nratchets:\n  - name: x\n    paths: ['a, b]\n", "unterminated list"),
        ("mode: warn\nlimit: 3\nratchets:\n" + SYS_EXIT, "unknown key(s) limit"),
        ("mode: warn\nratchets:\n" + SYS_EXIT + SYS_EXIT.replace("    why", "    why: a\n    why"), "duplicate key"),
        ("mode: warn\nratchets:\n" + SYS_EXIT.replace("exits_in_src", "Exits"), "must be lower_snake_case"),
        ("mode: warn\nratchets:\n- name: x\n", "can't read"),
        ("mode: warn\nratchets:\n" + SYS_EXIT + "ratchets:\n" + BARE_EXCEPT, "duplicate key 'ratchets'"),
        ("mode: warn\nratchets: []\n" + SYS_EXIT, "indented list"),
    ],
)
def test_an_invalid_config_is_an_error_in_any_mode(ratchets, repo, tmp_path, monkeypatch, capsys, config, error):
    _write(".github/ratchets.yml", config)
    base = _commit(repo, "base", {"src/a.py": "\n"})

    code, report = _run(ratchets, monkeypatch, tmp_path, base, base)

    assert code == 1
    assert report == ""
    out = capsys.readouterr().out
    assert out.startswith("::error::")
    assert error in out


def test_a_missing_config_is_an_error(ratchets, repo, tmp_path, monkeypatch, capsys):
    base = _commit(repo, "base", {"src/a.py": "\n"})

    assert _run(ratchets, monkeypatch, tmp_path, base, base)[0] == 1
    assert ".github/ratchets.yml not found" in capsys.readouterr().out


def test_a_pattern_git_cannot_read_is_an_error(ratchets, repo, tmp_path, monkeypatch, capsys):
    _config(SYS_EXIT.replace("sys\\.exit\\(", "sys.exit("))
    base = _commit(repo, "base", {"src/tycoon/a.py": "\n"})

    assert _run(ratchets, monkeypatch, tmp_path, base, base)[0] == 1
    assert "git grep for exits_in_src" in capsys.readouterr().out


def test_base_sha_is_required(ratchets, repo, monkeypatch, capsys):
    _config(SYS_EXIT)
    monkeypatch.delenv("BASE_SHA", raising=False)

    assert ratchets.main() == 1
    assert "BASE_SHA is required" in capsys.readouterr().out


def test_runs_from_a_directory_outside_the_checkout_as_ci_does(ratchets, repo, tmp_path, monkeypatch):
    base = _commit(repo, "base", {"src/tycoon/a.py": "\n"})
    head = _commit(repo, "pr", {"src/tycoon/a.py": "sys.exit(1)\n"})
    trusted = tmp_path.parent / f"{tmp_path.name}-trusted"
    trusted.mkdir()
    monkeypatch.chdir(trusted)
    _config(SYS_EXIT)
    monkeypatch.setenv("GIT_DIR", str(tmp_path / ".git"))

    code, report = _run(ratchets, monkeypatch, trusted, base, head)

    assert code == 0
    assert "- `src/tycoon/a.py`: 0 → 1" in report


# --------------------------------------------------------------------------- #
# the shipped config
# --------------------------------------------------------------------------- #
def test_shipped_config_reads_the_same_as_a_yaml_parser(ratchets):
    path = REPO / ".github" / "ratchets.yml"
    config = ratchets.load_config(path)
    expected = yaml.safe_load(path.read_text())

    assert config.mode == expected["mode"] == "warn"
    assert [(r.name, r.pattern, list(r.paths), r.why) for r in config.ratchets] == [
        (r["name"], r["pattern"], r["paths"], r["why"]) for r in expected["ratchets"]
    ]


def test_shipped_patterns_count_the_forms_they_name(ratchets, repo, tmp_path, monkeypatch):
    _write(".github/ratchets.yml", (REPO / ".github" / "ratchets.yml").read_text())
    base = _commit(repo, "base", {"README.md": "\n"})
    head = _commit(
        repo,
        "pr",
        {
            "src/tycoon/status.py": "from tycoon.config import (TycoonConfig, config)\n",
            "src/tycoon/commands/load.py": "con = duckdb.connect(path)\n",
            "src/tycoon/commands/run.py": "raise typer.Exit(1)\n",
            "src/tycoon/cli.py": "sys.exit(main())\n",
            "src/tycoon/project.py": "raise SystemExit(2)\n",
            "src/tycoon/runner.py": "try:\n    run()\nexcept Exception:\n    pass\n",
            "src/tycoon/sync.py": "try:\n    sync()\nexcept Exception as exc:\n    log(exc)\n",
            "src/tycoon/group.py": "try:\n    go()\nexcept ExceptionGroup:\n    pass\nexcept ValueError as exc:\n    pass\n",
            # Split so these files don't count towards the ratchets themselves.
            "tests/test_runner.py": "with patch(" + "'tycoon.runner.run'):\n    pass\n",
            "tests/test_status.py": "monkeypatch.set" + "attr(status_mod, 'config', cfg)\n",
        },
    )

    _code, report = _run(ratchets, monkeypatch, tmp_path, base, head)

    assert "| `config_singleton_imports` | 0 | 1 |" in report
    assert "| `duckdb_connect_in_commands` | 0 | 1 |" in report
    assert "| `bare_except_exception` | 0 | 2 |" in report
    assert "- `src/tycoon/sync.py`: 0 → 1" in report
    assert "group.py" not in report
    assert "| `exits_in_src` | 0 | 1 |" in report
    assert "- `src/tycoon/project.py`: 0 → 1" in report
    assert "| `patches_of_tycoon_internals` | 0 | 1 |" in report
    assert "| `config_singleton_patches` | 0 | 1 |" in report


def test_shipped_patterns_run_against_this_repository(ratchets, monkeypatch):
    if not (REPO / ".git").exists():
        pytest.skip("not a git checkout")
    monkeypatch.chdir(REPO)
    config = ratchets.load_config(REPO / ".github" / "ratchets.yml")

    counts = ratchets.count_all(config, "HEAD", "HEAD")

    assert [c.ratchet.name for c in counts] == [
        "config_singleton_imports",
        "duckdb_connect_in_commands",
        "bare_except_exception",
        "exits_in_src",
        "patches_of_tycoon_internals",
        "config_singleton_patches",
    ]
