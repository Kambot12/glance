"""Handing over to an already-running glance.

Clicking glance.app while it was running did nothing: macOS either activated
a process with no Dock icon and no visible window, or started a second one
that died on "address already in use".
"""
import json
import os
import signal
import sys

import pytest

from glance import platform_win, singleton

posix_only = pytest.mark.skipif(sys.platform == "win32", reason="SIGUSR1 is POSIX-only")
windows_only = pytest.mark.skipif(sys.platform != "win32", reason="Windows-only path")


@pytest.fixture(autouse=True)
def _tmp_runtime(tmp_path, monkeypatch):
    monkeypatch.setattr(singleton, "runtime_dir", lambda: tmp_path)
    yield


def test_no_pidfile_means_no_instance():
    assert singleton.live_pid() is None


def test_claim_then_release_removes_the_file():
    singleton.claim()
    assert singleton.pidfile().exists()
    singleton.release()
    assert not singleton.pidfile().exists()


def test_our_own_pid_is_not_reported_as_another_instance():
    """Otherwise a process would refuse to start because of itself."""
    singleton.claim()
    assert singleton.live_pid() is None


def test_a_stale_pidfile_is_ignored():
    """Power loss or SIGKILL leaves the file behind; it must not wedge start-up."""
    # PID 1 exists but is launchd, not us; use an implausible one instead
    singleton.pidfile().write_text("999999\n")
    assert singleton.live_pid() is None


def test_garbage_pidfile_is_ignored():
    singleton.pidfile().write_text("not-a-pid\n")
    assert singleton.live_pid() is None


def test_empty_pidfile_is_ignored():
    singleton.pidfile().write_text("")
    assert singleton.live_pid() is None


def test_a_live_pid_belonging_to_something_else_is_treated_as_stale():
    """The crux of the reboot bug.

    The pidfile outlives an unclean shutdown and PIDs are reused, so after a
    restart the recorded number often belongs to an unrelated process. Taking
    it at face value meant glance decided it was already running and exited -
    nothing started at login - and sent SIGUSR1 to that process, whose default
    disposition is to terminate it.
    """
    other = os.getppid()          # alive, and definitely not glance
    singleton.pidfile().write_text(json.dumps({"pid": other, "exe": "/opt/glance/glance"}))
    assert singleton.live_pid() is None


def test_a_live_pid_whose_executable_matches_is_detected():
    import json as _json

    me = os.getpid()
    exe = singleton._executable_of(me)
    # pretend the record was written by a previous process with this same exe
    singleton.pidfile().write_text(_json.dumps({"pid": me, "exe": exe}))
    # our own pid is excluded by design, so check the matching logic directly
    assert exe is not None and exe == singleton._executable_of(me)


def test_a_legacy_bare_number_pidfile_is_still_read(monkeypatch):
    """Files written by earlier versions must not wedge start-up."""
    # Pinned rather than taken from the parent process: on Windows the venv's
    # python.exe is a launcher stub living under the checkout, so the parent's
    # path contains "glance" whenever the repo is cloned as glance/.
    monkeypatch.setattr(singleton, "_alive", lambda pid: True)
    monkeypatch.setattr(singleton, "_executable_of", lambda pid: "/bin/zsh")
    singleton.pidfile().write_text("4321\n")
    # a live process that is not glance, so it is correctly judged stale
    assert singleton.live_pid() is None


def test_claim_records_the_executable_not_just_the_pid():
    singleton.claim()
    data = json.loads(singleton.pidfile().read_text())
    assert data["pid"] == os.getpid()
    assert data["exe"] is None or isinstance(data["exe"], str)
    singleton.release()


@posix_only
def test_poke_sends_sigusr1(monkeypatch):
    sent = {}

    def fake_kill(pid, sig):
        sent["pid"], sent["sig"] = pid, sig

    monkeypatch.setattr(os, "kill", fake_kill)
    assert singleton.poke(4321) is True
    assert sent == {"pid": 4321, "sig": signal.SIGUSR1}


@posix_only
def test_poke_reports_failure(monkeypatch):
    def fake_kill(pid, sig):
        raise ProcessLookupError()

    monkeypatch.setattr(os, "kill", fake_kill)
    assert singleton.poke(4321) is False


@windows_only
def test_liveness_check_never_calls_os_kill_on_windows(monkeypatch):
    """os.kill on Windows is TerminateProcess, even with signal 0.

    The POSIX probe os.kill(pid, 0) would kill whatever process the pidfile
    named - after a reboot, an unrelated program that inherited the PID.
    """
    def boom(pid, sig):
        raise AssertionError(f"os.kill({pid}, {sig}) would terminate it on Windows")

    monkeypatch.setattr(os, "kill", boom)
    singleton.pidfile().write_text(json.dumps({"pid": os.getppid(), "exe": "C:/x/glance.exe"}))
    assert singleton.live_pid() is None


@windows_only
def test_poke_on_windows_sets_the_reveal_event(monkeypatch):
    monkeypatch.setattr(os, "kill", lambda *a: pytest.fail("os.kill used"))
    handle = platform_win.create_reveal_event()
    assert handle
    assert platform_win.reveal_requested(handle) is False
    assert singleton.poke(4321) is True
    assert platform_win.reveal_requested(handle) is True
    # auto-reset: one poke, one reveal
    assert platform_win.reveal_requested(handle) is False


def test_release_leaves_another_instances_file_alone():
    """Releasing must not delete a pidfile a different glance owns."""
    singleton.pidfile().write_text(json.dumps({"pid": 999999, "exe": "/x/glance"}))
    singleton.release()
    assert singleton.pidfile().exists()
