"""Tests for local scheduled runs (#48).

Scheduler tests run against a fake host: `sys.platform` picks the launchd or
systemd backend, `HOME` points at a temp directory, and stub `launchctl`,
`systemctl` and `tycoon` scripts on `PATH` record their argv. The real
unit-file rendering and the real `subprocess.run` calls are exercised; only
the platform's scheduler binaries are fake.
"""

from __future__ import annotations

import os
import plistlib
import stat
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import pytest

from tests.fixtures.tycoon_factory import make_tycoon_project
from tycoon import schedule as sched
from tycoon.cli import app

_STUB = """#!/bin/sh
for arg in "$@"; do printf '%s\\t' "$arg"; done >> "{calls}"
printf '\\n' >> "{calls}"
if [ -f "{fail}" ]; then cat "{fail}" >&2; exit 1; fi
"""


@dataclass
class SchedulerHost:
    """A temp HOME plus stub scheduler binaries that record how they were called."""

    home: Path
    bin_dir: Path

    @property
    def tycoon(self) -> str:
        return str(self.bin_dir / "tycoon")

    def calls(self, tool: str) -> list[list[str]]:
        log = self.bin_dir / f"{tool}.calls"
        if not log.exists():
            return []
        return [line.split("\t")[:-1] for line in log.read_text().splitlines()]

    def fail(self, tool: str, stderr: str) -> None:
        (self.bin_dir / f"{tool}.fail").write_text(stderr)


@pytest.fixture
def scheduler_host(tmp_path, monkeypatch) -> Callable[[str], SchedulerHost]:
    """Return a function that fakes a host running the given `sys.platform`."""
    if os.name == "nt":
        pytest.skip("the stub scheduler binaries are POSIX shell scripts")
    host = SchedulerHost(home=tmp_path / "home", bin_dir=tmp_path / "bin")
    host.home.mkdir()
    host.bin_dir.mkdir()
    for tool in ("launchctl", "systemctl", "tycoon"):
        stub = host.bin_dir / tool
        stub.write_text(_STUB.format(calls=host.bin_dir / f"{tool}.calls", fail=host.bin_dir / f"{tool}.fail"))
        stub.chmod(stub.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("HOME", str(host.home))
    monkeypatch.setenv("PATH", f"{host.bin_dir}{os.pathsep}{os.environ.get('PATH', '')}")

    def on(platform: str) -> SchedulerHost:
        monkeypatch.setattr(sys, "platform", platform)
        return host

    return on


def _spec(tmp_path, **kw):
    base = dict(
        name="daily-refresh",
        args=["data", "run-all", "--notify"],
        hour=4,
        minute=30,
        cadence="daily",
        project_root=tmp_path / "proj",
    )
    base.update(kw)
    return sched.ScheduleSpec(**base)


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------


class TestValidation:
    @pytest.mark.parametrize("name", ["daily", "daily-refresh", "x", "a1-b2"])
    def test_valid_names(self, name):
        sched.validate_name(name)  # no raise

    @pytest.mark.parametrize("name", ["Daily", "has space", "-leading", "with_underscore", ""])
    def test_invalid_names(self, name):
        with pytest.raises(sched.ScheduleError):
            sched.validate_name(name)

    def test_parse_time_ok(self):
        assert sched.parse_time("04:00") == (4, 0)
        assert sched.parse_time("23:59") == (23, 59)

    @pytest.mark.parametrize("bad", ["4pm", "24:00", "12:60", "9", "12:5"])
    def test_parse_time_bad(self, bad):
        with pytest.raises(sched.ScheduleError):
            sched.parse_time(bad)


# ---------------------------------------------------------------------------
# Unit-file rendering
# ---------------------------------------------------------------------------


class TestRendering:
    def test_launchd_daily_interval(self, tmp_path):
        pl = plistlib.loads(sched.render_launchd_plist(_spec(tmp_path), home=tmp_path))
        assert pl["Label"] == "com.databasetycoon.daily-refresh"
        assert pl["StartCalendarInterval"] == {"Hour": 4, "Minute": 30}
        assert pl["ProgramArguments"][-3:] == ["data", "run-all", "--notify"]
        assert pl["RunAtLoad"] is False

    def test_launchd_hourly_interval(self, tmp_path):
        pl = plistlib.loads(sched.render_launchd_plist(_spec(tmp_path, cadence="hourly"), home=tmp_path))
        assert pl["StartCalendarInterval"] == {"Minute": 30}

    def test_launchd_weekly_interval(self, tmp_path):
        pl = plistlib.loads(sched.render_launchd_plist(_spec(tmp_path, cadence="weekly", weekday=3), home=tmp_path))
        assert pl["StartCalendarInterval"]["Weekday"] == 3

    def test_systemd_oncalendar_daily(self, tmp_path):
        timer = sched.render_systemd_timer(_spec(tmp_path))
        assert "OnCalendar=*-*-* 04:30:00" in timer
        assert "Persistent=true" in timer

    def test_systemd_oncalendar_weekly(self, tmp_path):
        timer = sched.render_systemd_timer(_spec(tmp_path, cadence="weekly", weekday=1))
        assert "OnCalendar=Mon *-*-* 04:30:00" in timer

    def test_systemd_service_has_workdir_and_exec(self, tmp_path):
        svc = sched.render_systemd_service(_spec(tmp_path), home=tmp_path)
        assert f"WorkingDirectory={tmp_path / 'proj'}" in svc
        assert "ExecStart=" in svc and '"data" "run-all" "--notify"' in svc


# ---------------------------------------------------------------------------
# systemd unit-file injection hardening (#67)
# ---------------------------------------------------------------------------


class TestSystemdQuoting:
    @pytest.fixture
    def exec_start(self, tmp_path, scheduler_host) -> Callable[[list[str]], str]:
        scheduler_host("linux")

        def line(args: list[str]) -> str:
            svc = sched.render_systemd_service(_spec(tmp_path, args=args), home=tmp_path)
            return next(row for row in svc.splitlines() if row.startswith("ExecStart="))

        return line

    def test_plain_args_quoted(self, exec_start, tmp_path):
        assert exec_start(["data", "run-all"]) == f'ExecStart="{tmp_path / "bin" / "tycoon"}" "data" "run-all"'

    def test_arg_with_space_stays_one_token(self, exec_start):
        assert '"my model"' in exec_start(["data", "run", "--select", "my model"])

    def test_arg_with_double_quote_escaped(self, exec_start):
        assert '"say \\"hi\\""' in exec_start(['say "hi"'])

    def test_arg_with_backslash_escaped(self, exec_start):
        assert '"a\\\\b"' in exec_start(["a\\b"])

    def test_dollar_doubled_against_env_expansion(self, exec_start):
        assert '"a$$VAR"' in exec_start(["a$VAR"])

    def test_percent_doubled_against_specifier_expansion(self, exec_start):
        assert "\"LIKE '%%abc%%'\"" in exec_start(["LIKE '%abc%'"])


class TestControlCharRejection:
    """A newline inside a shlex-quoted token would inject unit directives."""

    @pytest.mark.parametrize("plat", ["linux", "darwin"])
    @pytest.mark.parametrize("evil", ["run\nExecStartPre=/bin/evil", "run\rx", "run\0x"])
    def test_control_char_in_arg_raises_before_writing(self, tmp_path, scheduler_host, plat, evil):
        host = scheduler_host(plat)
        with pytest.raises(sched.ScheduleError, match="must not contain"):
            sched.add(_spec(tmp_path, args=["data", evil]), home=host.home)
        assert host.calls("launchctl") == []
        assert host.calls("systemctl") == []
        assert not sched.systemd_user_dir(host.home).exists()
        assert not sched.launch_agents_dir(host.home).exists()

    def test_newline_in_project_root_raises(self, tmp_path, scheduler_host):
        host = scheduler_host("linux")
        spec = _spec(tmp_path, project_root=tmp_path / "pro\nj\nExecStart=/bin/evil")
        with pytest.raises(sched.ScheduleError, match="must not contain"):
            sched.add(spec, home=host.home)
        assert not sched.systemd_user_dir(host.home).exists()

    def test_launchd_rendering_untouched_by_quoting(self, tmp_path):
        # plistlib already escapes everything — args must round-trip verbatim,
        # with no systemd-style quoting leaking into ProgramArguments.
        spec = _spec(tmp_path, args=["data", "run", "--select", 'my "model"'])
        pl = plistlib.loads(sched.render_launchd_plist(spec, home=tmp_path))
        assert pl["ProgramArguments"][-1] == 'my "model"'


# ---------------------------------------------------------------------------
# add / list / remove — launchd backend
# ---------------------------------------------------------------------------


class TestLaunchdBackend:
    def test_add_writes_plist_and_loads(self, tmp_path, scheduler_host):
        host = scheduler_host("darwin")
        msg = sched.add(_spec(tmp_path), home=host.home)

        plist = sched.launchd_plist_path("daily-refresh", host.home)
        assert plist.exists()
        assert sched.log_dir("daily-refresh", host.home).exists()
        assert "launchd" in msg
        assert host.calls("launchctl") == [["unload", str(plist)], ["load", str(plist)]]

    def test_list_globs_managed_plists(self, tmp_path, scheduler_host):
        host = scheduler_host("darwin")
        sched.add(_spec(tmp_path, name="a"), home=host.home)
        sched.add(_spec(tmp_path, name="b"), home=host.home)
        # An unrelated plist must not show up.
        (sched.launch_agents_dir(host.home) / "com.other.thing.plist").write_text("x")
        assert sched.list_schedules(home=host.home) == ["a", "b"]

    def test_remove_unloads_and_deletes(self, tmp_path, scheduler_host):
        host = scheduler_host("darwin")
        sched.add(_spec(tmp_path), home=host.home)
        plist = sched.launchd_plist_path("daily-refresh", host.home)
        assert plist.exists()
        sched.remove("daily-refresh", home=host.home)
        assert not plist.exists()
        assert host.calls("launchctl")[-1] == ["unload", str(plist)]

    def test_remove_missing_raises(self, scheduler_host):
        host = scheduler_host("darwin")
        with pytest.raises(sched.ScheduleError):
            sched.remove("ghost", home=host.home)

    def test_add_scheduler_failure_raises(self, tmp_path, scheduler_host):
        host = scheduler_host("darwin")
        host.fail("launchctl", "boom")
        with pytest.raises(sched.ScheduleError, match="boom"):
            sched.add(_spec(tmp_path), home=host.home)


# ---------------------------------------------------------------------------
# add / list / remove — systemd backend
# ---------------------------------------------------------------------------


class TestSystemdBackend:
    def test_add_writes_timer_and_service(self, tmp_path, scheduler_host):
        host = scheduler_host("linux")
        sched.add(_spec(tmp_path), home=host.home)
        unit_dir = sched.systemd_user_dir(host.home)
        assert (unit_dir / "tycoon-daily-refresh.timer").exists()
        assert (unit_dir / "tycoon-daily-refresh.service").exists()
        assert host.calls("systemctl") == [
            ["--user", "daemon-reload"],
            ["--user", "enable", "--now", "tycoon-daily-refresh.timer"],
        ]

    def test_list_and_remove_round_trip(self, tmp_path, scheduler_host):
        host = scheduler_host("linux")
        sched.add(_spec(tmp_path), home=host.home)
        assert sched.list_schedules(home=host.home) == ["daily-refresh"]
        sched.remove("daily-refresh", home=host.home)
        assert sched.list_schedules(home=host.home) == []


# ---------------------------------------------------------------------------
# Unsupported platform
# ---------------------------------------------------------------------------


def test_unsupported_platform_errors(tmp_path, scheduler_host):
    host = scheduler_host("win32")
    with pytest.raises(sched.ScheduleError, match="Windows"):
        sched.add(_spec(tmp_path), home=host.home)


# ---------------------------------------------------------------------------
# `tycoon schedule` command
# ---------------------------------------------------------------------------


@pytest.fixture
def project(tmp_path, monkeypatch) -> Path:
    root = make_tycoon_project(tmp_path / "proj", with_manifest=False, with_metadata=False)
    monkeypatch.chdir(root)
    return root


def _installed_plist(host: SchedulerHost, name: str) -> dict:
    return plistlib.loads(sched.launchd_plist_path(name, host.home).read_bytes())


class TestScheduleCommand:
    def test_add_requires_project(self, cli_runner, tmp_path, monkeypatch):
        empty = tmp_path / "empty"
        empty.mkdir()
        monkeypatch.chdir(empty)
        result = cli_runner.invoke(app, ["schedule", "add", "daily-refresh"])
        assert result.exit_code == 1
        assert "tycoon init" in (result.stderr or result.output)

    def test_add_bad_cadence_exits_2(self, cli_runner, project):
        result = cli_runner.invoke(app, ["schedule", "add", "x", "--cadence", "monthly"])
        assert result.exit_code == 2

    def test_add_bad_time_exits_2(self, cli_runner, project):
        result = cli_runner.invoke(app, ["schedule", "add", "x", "--at", "9pm"])
        assert result.exit_code == 2

    def test_add_happy_path(self, cli_runner, project, scheduler_host):
        host = scheduler_host("darwin")
        result = cli_runner.invoke(
            app,
            ["schedule", "add", "nightly", "--command", "data run-all", "--at", "02:15", "--notify"],
        )
        assert result.exit_code == 0, result.output
        plist = _installed_plist(host, "nightly")
        assert plist["ProgramArguments"] == [host.tycoon, "data", "run-all", "--notify"]
        assert plist["StartCalendarInterval"] == {"Hour": 2, "Minute": 15}
        assert Path(plist["WorkingDirectory"]).resolve() == project.resolve()
        assert ["load", str(sched.launchd_plist_path("nightly", host.home))] in host.calls("launchctl")

    def test_add_from_a_subdirectory_runs_in_the_project_root(self, cli_runner, project, monkeypatch, scheduler_host):
        host = scheduler_host("darwin")
        (project / "dbt").mkdir(exist_ok=True)
        monkeypatch.chdir(project / "dbt")
        result = cli_runner.invoke(app, ["schedule", "add", "nightly"])
        assert result.exit_code == 0, result.output
        assert Path(_installed_plist(host, "nightly")["WorkingDirectory"]).resolve() == project.resolve()

    def test_add_on_linux_enables_a_systemd_timer(self, cli_runner, project, scheduler_host):
        host = scheduler_host("linux")
        result = cli_runner.invoke(app, ["schedule", "add", "nightly"])
        assert result.exit_code == 0, result.output
        assert ["--user", "enable", "--now", "tycoon-nightly.timer"] in host.calls("systemctl")

    def test_add_duplicate_without_force_exits_1(self, cli_runner, project, scheduler_host):
        scheduler_host("darwin")
        assert cli_runner.invoke(app, ["schedule", "add", "nightly"]).exit_code == 0
        result = cli_runner.invoke(app, ["schedule", "add", "nightly"])
        assert result.exit_code == 1
        assert "--force" in (result.stderr or result.output)
        assert cli_runner.invoke(app, ["schedule", "add", "nightly", "--force"]).exit_code == 0

    def test_list_empty(self, cli_runner, project, scheduler_host):
        scheduler_host("darwin")
        result = cli_runner.invoke(app, ["schedule", "list"])
        assert result.exit_code == 0
        assert "No tycoon schedules" in result.output

    def test_list_shows_installed(self, cli_runner, project, scheduler_host):
        scheduler_host("darwin")
        cli_runner.invoke(app, ["schedule", "add", "nightly"])
        result = cli_runner.invoke(app, ["schedule", "list"])
        assert result.exit_code == 0
        assert "nightly" in result.output

    def test_status_missing_exits_1(self, cli_runner, project, scheduler_host):
        scheduler_host("darwin")
        result = cli_runner.invoke(app, ["schedule", "status", "ghost"])
        assert result.exit_code == 1

    def test_add_from_a_project_without_schema_version(self, cli_runner, tmp_path, monkeypatch, scheduler_host):
        """A tycoon.yml written by tycoon 0.1.x (no schema_version, metadata or stack) still schedules."""
        root = tmp_path / "legacy"
        root.mkdir()
        legacy_yml = (
            "name: legacy\nversion: 0.1.0\n"
            "database:\n  raw: data/raw.duckdb\n  warehouse: data/warehouse.duckdb\n"
            "sources: {}\n"
        )
        (root / "tycoon.yml").write_text(legacy_yml)
        monkeypatch.chdir(root)
        host = scheduler_host("darwin")

        result = cli_runner.invoke(app, ["schedule", "add", "nightly"])

        assert result.exit_code == 0, result.output
        assert Path(_installed_plist(host, "nightly")["WorkingDirectory"]).resolve() == root.resolve()
        assert (root / "tycoon.yml").read_text() == legacy_yml


# ---------------------------------------------------------------------------
# doctor schedules row
# ---------------------------------------------------------------------------


class TestDoctorSchedulesRow:
    def test_reports_count(self, capsys, tmp_path, scheduler_host):
        from tycoon.commands import doctor

        host = scheduler_host("darwin")
        sched.add(_spec(tmp_path, name="a"), home=host.home)
        sched.add(_spec(tmp_path, name="b"), home=host.home)
        doctor._check_schedules()
        out = capsys.readouterr().out
        assert "2 installed" in out

    def test_reports_none(self, capsys, scheduler_host):
        from tycoon.commands import doctor

        scheduler_host("darwin")
        doctor._check_schedules()
        out = capsys.readouterr().out
        assert "none installed" in out

    @pytest.mark.skipif(
        sys.platform not in ("darwin",) and not sys.platform.startswith("linux"), reason="needs launchd or systemd"
    )
    @pytest.mark.skipif(not hasattr(os, "geteuid") or os.geteuid() == 0, reason="root ignores directory permissions")
    def test_names_the_cause_when_the_schedule_directory_is_unreadable(self, tmp_path, monkeypatch, capsys):
        from tycoon.commands import doctor

        # Relies on Path.exists() raising PermissionError for an unreadable parent
        # directory; Python 3.14 returns False instead, so revisit this test then.
        home = tmp_path / "home"
        parent = home / ("Library" if sys.platform == "darwin" else ".config")
        parent.mkdir(parents=True)
        monkeypatch.setenv("HOME", str(home))
        parent.chmod(0)
        try:
            doctor._check_schedules()
        finally:
            parent.chmod(0o700)
        out = capsys.readouterr().out
        assert "could not enumerate" in out
        assert "PermissionError" in out
        assert "unsupported platform" not in out


class TestAddCommandPrefixStrip:
    """The `add` CLI command should tolerate a redundant leading `tycoon`."""

    def test_strips_leading_tycoon_from_command(self, cli_runner, project, scheduler_host):
        host = scheduler_host("darwin")
        result = cli_runner.invoke(app, ["schedule", "add", "daily-refresh", "--command", "tycoon data run-all"])
        assert result.exit_code == 0, result.output
        assert _installed_plist(host, "daily-refresh")["ProgramArguments"] == [host.tycoon, "data", "run-all"]

    def test_empty_command_after_strip_exits_2(self, cli_runner, project, scheduler_host):
        # "--command tycoon" strips to [] — must be rejected, not scheduled as
        # a bare `tycoon` that just prints help on a timer.
        host = scheduler_host("darwin")
        result = cli_runner.invoke(app, ["schedule", "add", "daily-refresh", "--command", "tycoon"])
        assert result.exit_code == 2, result.output
        assert "cannot be empty" in (result.stderr or result.output)
        assert host.calls("launchctl") == []
        assert not sched.launchd_plist_path("daily-refresh", host.home).exists()

    def test_keeps_command_without_tycoon_prefix(self, cli_runner, project, scheduler_host):
        host = scheduler_host("darwin")
        result = cli_runner.invoke(app, ["schedule", "add", "daily-refresh", "--command", "data run-all"])
        assert result.exit_code == 0, result.output
        assert _installed_plist(host, "daily-refresh")["ProgramArguments"] == [host.tycoon, "data", "run-all"]
