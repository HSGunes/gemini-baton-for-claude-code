"""Cross-platform Windows portability tests for baton._platform, izinler, and bin/*.cmd launchers."""

from __future__ import annotations

import ntpath
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import threading

import pytest

from baton import _platform, izinler

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_resolve_exec_cmd_windows_and_posix(monkeypatch: pytest.MonkeyPatch) -> None:
    """resolve_exec_cmd wraps .py scripts with sys.executable on Windows, keeps argv direct on POSIX."""
    monkeypatch.setattr(_platform, "_is_windows", lambda: True)
    assert _platform.resolve_exec_cmd("foo.py") == [sys.executable, "foo.py"]
    assert _platform.resolve_exec_cmd(r"C:\scripts\TOOL.PY") == [
        sys.executable,
        r"C:\scripts\TOOL.PY",
    ]
    monkeypatch.setattr(shutil, "which", lambda name: r"C:\bin\agy.cmd" if name == "agy" else None)
    assert _platform.resolve_exec_cmd("agy") == [r"C:\bin\agy.cmd"]
    assert _platform.resolve_exec_cmd("nonexistent_bin") == ["nonexistent_bin"]

    monkeypatch.setattr(_platform, "_is_windows", lambda: False)
    assert _platform.resolve_exec_cmd("foo.py") == ["foo.py"]
    assert _platform.resolve_exec_cmd("agy") == ["agy"]


def test_find_executable_windows_py_and_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """find_executable resolves existing .py scripts on Windows and returns None for missing ones."""
    script = tmp_path / "fake_agy.py"
    script.write_text("print('ok')\n", encoding="utf-8")
    missing = tmp_path / "does_not_exist.py"

    monkeypatch.setattr(_platform, "_is_windows", lambda: True)
    monkeypatch.setattr(shutil, "which", lambda _name: None)

    assert _platform.find_executable(str(script)) == os.path.abspath(str(script))
    assert _platform.find_executable(str(missing)) is None
    assert _platform.find_executable("") is None
    assert _platform.find_executable("   ") is None

    monkeypatch.setattr(
        shutil, "which", lambda name: r"C:\Tools\agy.exe" if name == "agy" else None
    )
    assert _platform.find_executable("agy") == r"C:\Tools\agy.exe"


def test_popen_detached_kwargs_windows_and_posix(monkeypatch: pytest.MonkeyPatch) -> None:
    """popen_detached_kwargs uses creationflags on Windows and start_new_session on POSIX."""
    monkeypatch.setattr(_platform, "_is_windows", lambda: True)
    monkeypatch.setattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200, raising=False)
    monkeypatch.setattr(subprocess, "CREATE_NO_WINDOW", 0x08000000, raising=False)
    win_kw = _platform.popen_detached_kwargs()
    assert "start_new_session" not in win_kw
    assert win_kw["creationflags"] == (0x00000200 | 0x08000000)

    monkeypatch.setattr(_platform, "_is_windows", lambda: False)
    posix_kw = _platform.popen_detached_kwargs()
    assert posix_kw == {"start_new_session": True}
    assert "creationflags" not in posix_kw


def test_popen_detached_kwargs_native() -> None:
    """Native OS popen_detached_kwargs returns the expected platform key."""
    kw = _platform.popen_detached_kwargs()
    if os.name == "nt":
        assert "start_new_session" not in kw
        assert kw.get("creationflags", 0) > 0
    else:
        assert kw == {"start_new_session": True}


def test_format_shell_cmd_windows_and_posix(monkeypatch: pytest.MonkeyPatch) -> None:
    """format_shell_cmd produces cmd.exe-safe double-quoted commands on Windows (no single quotes)."""
    argv = [
        r"C:\Program Files\Python\python.exe",
        r"C:\my dir\ajan.py",
        "_hook",
        "post-bash",
    ]

    monkeypatch.setattr(_platform, "_is_windows", lambda: True)
    win_cmd = _platform.format_shell_cmd(argv)
    assert "'" not in win_cmd
    assert r'"C:\Program Files\Python\python.exe"' in win_cmd
    assert r'"C:\my dir\ajan.py"' in win_cmd
    assert "_hook" in win_cmd
    assert "post-bash" in win_cmd

    monkeypatch.setattr(_platform, "_is_windows", lambda: False)
    posix_cmd = _platform.format_shell_cmd(argv)
    assert posix_cmd == " ".join(shlex.quote(a) for a in argv)


def test_atomic_replace_retries_permission_error_on_windows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """atomic_replace retries transient PermissionError on Windows and succeeds."""
    src = tmp_path / "src.tmp"
    dst = tmp_path / "dst.json"
    src.write_text('{"ok": true}\n', encoding="utf-8")
    dst.write_text('{"ok": false}\n', encoding="utf-8")

    real_replace = os.replace
    attempts = 0
    sleeps: list[float] = []

    def flaky_replace(a: str, b: str) -> None:
        nonlocal attempts
        attempts += 1
        if attempts < 3:
            raise PermissionError("transient Windows sharing violation")
        real_replace(a, b)

    monkeypatch.setattr(_platform, "_is_windows", lambda: True)
    monkeypatch.setattr(os, "replace", flaky_replace)
    monkeypatch.setattr(_platform.time, "sleep", sleeps.append)

    _platform.atomic_replace(str(src), str(dst))
    assert attempts == 3
    assert len(sleeps) == 2
    assert dst.read_text(encoding="utf-8") == '{"ok": true}\n'
    assert not src.exists()

    # Persistent PermissionError raises after exhausting retries
    src2 = tmp_path / "src2.tmp"
    src2.write_text("v2", encoding="utf-8")
    fail_count = 0

    def always_fail(_a: str, _b: str) -> None:
        nonlocal fail_count
        fail_count += 1
        raise PermissionError("locked")

    monkeypatch.setattr(os, "replace", always_fail)
    with pytest.raises(PermissionError):
        _platform.atomic_replace(str(src2), str(dst))
    assert fail_count == 8


def test_file_lock_acquires_and_releases_exclusively(tmp_path: Path) -> None:
    """file_lock creates parent dirs, acquires/releases cleanly, and serializes concurrent access."""
    lock_path = tmp_path / "locks" / "meta.lock"
    counter_path = tmp_path / "counter.txt"
    counter_path.write_text("0", encoding="utf-8")

    with _platform.file_lock(str(lock_path)):
        assert lock_path.exists()

    # Re-acquiring after release succeeds and serializes two concurrent worker threads
    errors: list[Exception] = []

    def _worker() -> None:
        try:
            for _ in range(10):
                with _platform.file_lock(str(lock_path)):
                    val = int(counter_path.read_text(encoding="utf-8"))
                    counter_path.write_text(str(val + 1), encoding="utf-8")
        except Exception as exc:  # pragma: no cover
            errors.append(exc)

    t1 = threading.Thread(target=_worker)
    t2 = threading.Thread(target=_worker)
    t1.start()
    t2.start()
    t1.join(timeout=10.0)
    t2.join(timeout=10.0)
    assert not errors
    assert int(counter_path.read_text(encoding="utf-8")) == 20


def test_get_home_dir_honors_home_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """get_home_dir honors explicit HOME on all platforms and falls back to expanduser('~')."""
    custom_home = tmp_path / "custom_home"
    monkeypatch.setenv("HOME", str(custom_home))
    assert _platform.get_home_dir() == str(custom_home)

    monkeypatch.setenv("HOME", "   ")
    assert _platform.get_home_dir() == os.path.expanduser("~")

    monkeypatch.delenv("HOME", raising=False)
    assert _platform.get_home_dir() == os.path.expanduser("~")


def test_is_pid_alive_current_and_invalid() -> None:
    """is_pid_alive returns True for the current process and False for invalid PIDs."""
    assert _platform.is_pid_alive(os.getpid()) is True
    assert _platform.is_pid_alive(None) is False
    assert _platform.is_pid_alive(0) is False
    assert _platform.is_pid_alive(-1) is False
    assert _platform.is_pid_alive(False) is False
    assert _platform.is_pid_alive(True) is False


def test_izinler_path_covers_windows_mixed_case(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """izinler.path_covers handles mixed-case Windows paths and different drives safely."""
    parent_dir = tmp_path / "MyProject"
    child_dir = parent_dir / "SubDir"
    child_dir.mkdir(parents=True)
    child_file = child_dir / "App.py"
    child_file.write_text("x = 1\n", encoding="utf-8")

    assert izinler.path_covers(str(parent_dir), str(child_file)) is True
    assert izinler.path_covers(str(child_dir), str(parent_dir)) is False

    if os.name == "nt":
        assert izinler.path_covers(
            str(parent_dir).upper(), str(child_file).lower()
        ) is True
        assert izinler.path_covers(
            str(parent_dir).replace("\\", "/"), str(child_file)
        ) is True
        other_drive = (
            r"Z:\unrelated\file.py"
            if not str(parent_dir).upper().startswith("Z:")
            else r"Y:\unrelated\file.py"
        )
        assert izinler.path_covers(str(parent_dir), other_drive) is False
    else:
        with monkeypatch.context() as mp:
            mp.setattr(os.path, "normcase", ntpath.normcase)
            mp.setattr(os.path, "commonpath", ntpath.commonpath)
            mp.setattr(os.path, "realpath", ntpath.normpath)
            mp.setattr(os.path, "abspath", ntpath.normpath)
            mp.setattr(os.path, "expanduser", lambda p: p)

            assert (
                izinler.path_covers(
                    r"C:\Users\Dev\Project",
                    r"c:\users\dev\project\src\app.py",
                )
                is True
            )
            assert (
                izinler.path_covers(
                    r"c:/users/dev/project",
                    r"C:\Users\Dev\Project\src\app.py",
                )
                is True
            )
            assert (
                izinler.path_covers(
                    r"C:\Users\Dev\Project",
                    r"C:\Users\Dev\ProjectOther\app.py",
                )
                is False
            )
            assert (
                izinler.path_covers(
                    r"C:\Users\Dev\Project",
                    r"D:\Users\Dev\Project\app.py",
                )
                is False
            )


def test_windows_cmd_launchers_exist_and_target_ajan_py(tmp_path: Path) -> None:
    """bin/baton.cmd and bin/ajan.cmd must exist, invoke %~dp0..\\ajan.py, and run on Windows."""
    for name in ("baton.cmd", "ajan.cmd"):
        launcher = REPO_ROOT / "bin" / name
        assert launcher.is_file(), f"Missing Windows launcher: {launcher}"
        content = launcher.read_text(encoding="utf-8")
        assert "@echo off" in content
        assert r"%~dp0..\ajan.py" in content
        assert "py -3" in content

        if os.name == "nt":
            proc = subprocess.run(
                ["cmd.exe", "/c", str(launcher), "--help"],
                cwd=str(tmp_path),
                capture_output=True,
                text=True,
                timeout=15.0,
            )
            assert proc.returncode == 0, f"{name} failed: {proc.stderr}"
            assert "baslat" in proc.stdout
