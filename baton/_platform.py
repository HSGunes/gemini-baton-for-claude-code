"""Cross-platform OS primitives (POSIX and Windows) using Python stdlib only."""

from __future__ import annotations

from contextlib import contextmanager
import ctypes
import os
import shlex
import shutil
import signal
import subprocess
import sys
import time
from typing import Any, Iterator

IS_WINDOWS = os.name == "nt"


def _is_windows() -> bool:
    return os.name == "nt"

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows
    fcntl = None  # type: ignore[assignment]

try:
    import msvcrt
except ImportError:  # pragma: no cover - POSIX
    msvcrt = None  # type: ignore[assignment]


def get_home_dir() -> str:
    """Return user home directory, honoring explicit HOME env var on all platforms."""
    env_home = os.environ.get("HOME", "").strip()
    if env_home:
        return env_home
    return os.path.expanduser("~")


def find_executable(binary: str) -> str | None:
    """Resolve an executable on PATH or explicit path (including .py scripts on Windows)."""
    if not binary or not str(binary).strip():
        return None
    bin_s = str(binary).strip()
    found = shutil.which(bin_s)
    if _is_windows():
        pathext = {
            ext.strip().lower()
            for ext in os.environ.get(
                "PATHEXT", ".COM;.EXE;.BAT;.CMD"
            ).split(";")
            if ext.strip()
        }
        pathext.add(".py")
        if found:
            _, ext = os.path.splitext(found)
            if ext.lower() in pathext:
                return found
            return None
        if bin_s.lower().endswith(".py") and os.path.isfile(bin_s):
            return os.path.abspath(bin_s)
        return None
    return found


def resolve_exec_cmd(binary: str) -> list[str]:
    """Return argv prefix to run binary cross-platform (handles .py and .cmd/.bat on Windows)."""
    bin_s = str(binary).strip()
    if _is_windows():
        if bin_s.lower().endswith(".py"):
            return [sys.executable, bin_s]
        found = shutil.which(bin_s)
        if found:
            return [found]
    return [bin_s]


def popen_detached_kwargs() -> dict[str, Any]:
    """Return subprocess.Popen kwargs to isolate a child process group/session."""
    if _is_windows():
        flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) | getattr(
            subprocess, "CREATE_NO_WINDOW", 0
        )
        return {"creationflags": flags} if flags else {}
    return {"start_new_session": True}


def format_shell_cmd(argv: list[str]) -> str:
    """Quote a command list for the host platform's default shell."""
    if _is_windows():
        return subprocess.list2cmdline(argv)
    return " ".join(shlex.quote(a) for a in argv)


def atomic_replace(src: str, dst: str) -> None:
    """Replace dst with src, retrying transient Windows sharing violations."""
    if not _is_windows():
        os.replace(src, dst)
        return
    for attempt in range(8):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if attempt == 7:
                raise
            time.sleep(0.02 * (attempt + 1))


def _is_pid_alive_windows(pid: int) -> bool:
    """Check whether a Windows PID is still active using Win32 kernel32."""
    process_query_limited_info = 0x1000
    still_active = 259
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
        kernel32.OpenProcess.argtypes = [
            ctypes.c_uint32,
            ctypes.c_int,
            ctypes.c_uint32,
        ]
        kernel32.OpenProcess.restype = ctypes.c_void_p
        kernel32.GetExitCodeProcess.argtypes = [
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_uint32),
        ]
        kernel32.GetExitCodeProcess.restype = ctypes.c_int
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        kernel32.CloseHandle.restype = ctypes.c_int

        handle = kernel32.OpenProcess(process_query_limited_info, 0, int(pid))
        if not handle:
            return False
        try:
            exit_code = ctypes.c_uint32(0)
            if not kernel32.GetExitCodeProcess(
                handle, ctypes.byref(exit_code)
            ):
                return False
            return exit_code.value == still_active
        finally:
            kernel32.CloseHandle(handle)
    except Exception:
        return False


def is_pid_alive(pid: int | None) -> bool:
    """Check whether a process ID is currently alive (non-zombie)."""
    if not pid or isinstance(pid, bool) or pid <= 0:
        return False
    if _is_windows():
        return _is_pid_alive_windows(pid)

    if hasattr(os, "waitpid") and hasattr(os, "WNOHANG"):
        try:
            wpid, _ = os.waitpid(pid, os.WNOHANG)
            if wpid == pid:
                return False
        except ChildProcessError:
            pass
        except OSError:
            pass

    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return False
    except OSError:
        return False

    stat_path = f"/proc/{pid}/stat"
    if os.path.isdir("/proc"):
        try:
            with open(stat_path, "r", encoding="utf-8", errors="replace") as f:
                stat_data = f.read()
            rparen = stat_data.rfind(")")
            if rparen != -1:
                after = stat_data[rparen + 1 :].lstrip()
                if after and after[0] in ("Z", "X"):
                    return False
        except OSError:
            pass
    else:
        try:
            proc = subprocess.run(
                ["ps", "-o", "stat=", "-p", str(pid)],
                capture_output=True,
                text=True,
                timeout=2.0,
            )
            state = proc.stdout.strip()
            if state and state[0] == "Z":
                return False
        except Exception:
            pass
    return True


def terminate_pid_tree(
    pid: int | None,
    *,
    force: bool = False,
    include_group: bool = True,
) -> None:
    """Terminate a PID (and optionally its child process group/tree) cross-platform."""
    if not pid or isinstance(pid, bool) or pid <= 0:
        return
    if _is_windows():
        cmd = ["taskkill", "/T", "/PID", str(pid)]
        if force:
            cmd.insert(1, "/F")
        try:
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            proc = subprocess.run(
                cmd,
                capture_output=True,
                timeout=5.0,
                creationflags=flags,
            )
            if proc.returncode == 0:
                return
        except Exception:
            pass
        if force:
            try:
                os.kill(pid, signal.SIGTERM)
            except OSError:
                pass
        return

    sig = signal.SIGKILL if (force and hasattr(signal, "SIGKILL")) else signal.SIGTERM
    try:
        if include_group and hasattr(os, "getpgid") and hasattr(os, "killpg"):
            try:
                pgid = os.getpgid(pid)
                if pgid > 0 and pgid != os.getpgrp():
                    os.killpg(pgid, sig)
                    return
            except OSError:
                pass
        os.kill(pid, sig)
    except OSError:
        pass


def terminate_pgid(pgid: int | None, *, force: bool = False) -> None:
    """Terminate a POSIX process group by PGID, or a Windows PID tree."""
    if not pgid or isinstance(pgid, bool) or pgid <= 0:
        return
    if _is_windows():
        terminate_pid_tree(pgid, force=force, include_group=True)
        return
    sig = signal.SIGKILL if (force and hasattr(signal, "SIGKILL")) else signal.SIGTERM
    if hasattr(os, "killpg") and hasattr(os, "getpgrp"):
        try:
            if pgid != os.getpgrp():
                os.killpg(pgid, sig)
                return
        except OSError:
            pass
    try:
        os.kill(pgid, sig)
    except OSError:
        pass


def is_pgid_alive(pgid: int | None) -> bool:
    """Return True if any process in pgid (POSIX) or pid (Windows) is alive."""
    if not pgid or isinstance(pgid, bool) or pgid <= 0:
        return False
    if _is_windows():
        return is_pid_alive(pgid)
    if hasattr(os, "killpg"):
        try:
            os.killpg(pgid, 0)
            return True
        except ProcessLookupError:
            return False
        except PermissionError:
            return False
        except OSError:
            return False
    return is_pid_alive(pgid)


@contextmanager
def file_lock(lock_path: str) -> Iterator[None]:
    """Cross-platform advisory exclusive file lock (fcntl.flock on POSIX, msvcrt on Windows)."""
    parent = os.path.dirname(lock_path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    if fcntl is not None:
        with open(lock_path, "a+", encoding="utf-8") as lf:
            fcntl.flock(lf.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(lf.fileno(), fcntl.LOCK_UN)
        return

    if msvcrt is not None:
        fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
        locked = False
        try:
            try:
                if os.fstat(fd).st_size == 0:
                    os.write(fd, b"\0")
            except OSError:
                pass
            deadline = time.monotonic() + 30.0
            while True:
                try:
                    os.lseek(fd, 0, os.SEEK_SET)
                    msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                    locked = True
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        raise
                    time.sleep(0.02)
            yield
        finally:
            if locked:
                try:
                    os.lseek(fd, 0, os.SEEK_SET)
                    msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
                except OSError:
                    pass
            try:
                os.close(fd)
            except OSError:
                pass
        return

    yield
