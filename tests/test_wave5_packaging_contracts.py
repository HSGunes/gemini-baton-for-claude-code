"""Wave 5 packaging, launcher, manifest, and ajan facade contract tests."""

from __future__ import annotations

import importlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys

import pytest

import ajan
import baton
from baton import cli, katalog, toplu

REPO_ROOT = Path(__file__).resolve().parent.parent


def _read_pyproject_version(pyproject_path: Path) -> str:
    try:
        import tomllib  # type: ignore[import-not-found]
    except ImportError:
        in_project = False
        for raw_line in pyproject_path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if line.startswith("["):
                in_project = line == "[project]"
                continue
            if in_project:
                match = re.match(r'^version\s*=\s*"([^"]+)"', line)
                if match:
                    return match.group(1)
        raise AssertionError(
            "Could not locate [project].version in pyproject.toml"
        ) from None
    with pyproject_path.open("rb") as f:
        return str(tomllib.load(f)["project"]["version"])


def test_python_m_baton_help_isolated_and_module_entrypoint(tmp_path: Path) -> None:
    """`baton/__main__.py` must work cleanly under both `python -m baton` and `python -I`."""
    env = dict(os.environ)
    env["PYTHONPATH"] = str(REPO_ROOT)

    # 1. `python -m baton --help` from outside repo root via PYTHONPATH
    proc_mod = subprocess.run(
        [sys.executable, "-m", "baton", "--help"],
        cwd=str(tmp_path),
        env=env,
        capture_output=True,
        text=True,
        timeout=15.0,
    )
    assert proc_mod.returncode == 0, proc_mod.stderr
    assert "baslat" in proc_mod.stdout

    # 2. Isolated mode (`python -I`): run directly if installed in site-packages,
    #    otherwise run `baton/__main__.py` via runpy with only REPO_ROOT on sys.path.
    has_installed = (
        subprocess.run(
            [
                sys.executable,
                "-I",
                "-c",
                "import importlib.util, sys; sys.exit(0 if importlib.util.find_spec('baton') else 1)",
            ],
            cwd=str(tmp_path),
            capture_output=True,
            text=True,
            timeout=15.0,
        ).returncode
        == 0
    )
    if has_installed:
        proc_iso = subprocess.run(
            [sys.executable, "-I", "-m", "baton", "--help"],
            cwd=str(tmp_path),
            capture_output=True,
            text=True,
            timeout=15.0,
        )
        assert proc_iso.returncode == 0, proc_iso.stderr
        assert "baslat" in proc_iso.stdout

    proc_iso_repo = subprocess.run(
        [
            sys.executable,
            "-I",
            "-c",
            (
                "import runpy, sys; "
                "sys.path.insert(0, sys.argv[1]); "
                "sys.argv = ['baton', '--help']; "
                "runpy.run_module('baton', run_name='__main__')"
            ),
            str(REPO_ROOT),
        ],
        cwd=str(tmp_path),
        capture_output=True,
        text=True,
        timeout=15.0,
    )
    assert proc_iso_repo.returncode == 0, proc_iso_repo.stderr
    assert "baslat" in proc_iso_repo.stdout


def test_version_and_manifest_consistency() -> None:
    """Package, facade, pyproject.toml, plugin.json, and marketplace.json must stay in sync."""
    pyproject_ver = _read_pyproject_version(REPO_ROOT / "pyproject.toml")
    plugin = json.loads(
        (REPO_ROOT / "plugins" / "baton-relay" / ".claude-plugin" / "plugin.json").read_text(
            encoding="utf-8"
        )
    )
    marketplace = json.loads(
        (REPO_ROOT / ".claude-plugin" / "marketplace.json").read_text(encoding="utf-8")
    )

    assert baton.__version__
    assert baton.__version__ == ajan.__version__ == pyproject_ver == plugin["version"]
    assert marketplace["plugins"][0]["name"] == plugin["name"]


def test_ajan_facade_reexports_and_delattr() -> None:
    """`ajan.py` facade must re-export new symbols and forward `__delattr__` to owner modules."""
    assert ajan.__version__ == baton.__version__
    assert ajan.cmd_hook_internal is cli.cmd_hook_internal
    assert ajan.cached_catalog_models is katalog.cached_catalog_models
    assert ajan.normalize_plan is toplu.normalize_plan

    for sym in (
        "__version__",
        "cmd_hook_internal",
        "cached_catalog_models",
        "normalize_plan",
    ):
        assert sym in ajan.__all__

    # Deleting an exported symbol via facade must also delete it from its owning submodule,
    # and monkeypatch restore must bring both back cleanly.
    orig_normalize = toplu.normalize_plan
    with pytest.MonkeyPatch.context() as mp:
        mp.delattr(ajan, "normalize_plan")
        assert not hasattr(ajan, "normalize_plan")
        assert not hasattr(toplu, "normalize_plan")
    assert ajan.normalize_plan is orig_normalize
    assert toplu.normalize_plan is orig_normalize

    # Deleting a non-exported ad-hoc attribute works, and missing attributes raise AttributeError.
    ajan._wave5_temp_marker = 42  # type: ignore[attr-defined]
    del ajan._wave5_temp_marker  # type: ignore[attr-defined]
    assert not hasattr(ajan, "_wave5_temp_marker")
    with pytest.raises(AttributeError):
        delattr(ajan, "_wave5_nonexistent_attr")


def test_platform_module_importable() -> None:
    """`baton._platform` must be importable and expose cross-platform primitives."""
    mod = importlib.import_module("baton._platform")
    for name in (
        "get_home_dir",
        "find_executable",
        "resolve_exec_cmd",
        "popen_detached_kwargs",
        "format_shell_cmd",
        "atomic_replace",
        "is_pid_alive",
        "terminate_pid_tree",
        "terminate_pgid",
        "is_pgid_alive",
        "file_lock",
    ):
        assert hasattr(mod, name), f"Missing baton._platform.{name}"


def test_bin_launchers_work_via_symlinks_and_readlink_fallback(tmp_path: Path) -> None:
    """POSIX `bin/baton` & `bin/ajan` work via symlinks; Windows `bin/*.cmd` run cleanly."""
    if os.name == "nt":
        for name in ("baton.cmd", "ajan.cmd"):
            target = REPO_ROOT / "bin" / name
            assert target.is_file(), f"Missing {target}"
            proc = subprocess.run(
                ["cmd.exe", "/c", str(target), "--help"],
                cwd=str(tmp_path),
                capture_output=True,
                text=True,
                timeout=15.0,
            )
            assert proc.returncode == 0, f"{name} failed: {proc.stderr}"
            assert "baslat" in proc.stdout
        return

    link_dir = tmp_path / "links dir"
    link_dir.mkdir()

    # Fake readlink that fails (simulates macOS/BSD readlink lacking -f) to verify python3 fallback
    fake_bin = tmp_path / "fake_bin"
    fake_bin.mkdir()
    fake_readlink = fake_bin / "readlink"
    fake_readlink.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    fake_readlink.chmod(fake_readlink.stat().st_mode | stat.S_IEXEC)

    fallback_env = dict(os.environ)
    fallback_env["PATH"] = f"{fake_bin}{os.pathsep}{os.environ.get('PATH', '')}"

    for name in ("baton", "ajan"):
        target = REPO_ROOT / "bin" / name
        assert target.is_file()
        assert os.access(target, os.X_OK)

        link_path = link_dir / f"{name}-symlink"
        link_path.symlink_to(target)

        proc = subprocess.run(
            [str(link_path), "--help"],
            cwd=str(tmp_path),
            capture_output=True,
            text=True,
            timeout=15.0,
        )
        assert proc.returncode == 0, f"{name} symlink failed: {proc.stderr}"
        assert "baslat" in proc.stdout

        proc_fb = subprocess.run(
            [str(link_path), "--help"],
            cwd=str(tmp_path),
            env=fallback_env,
            capture_output=True,
            text=True,
            timeout=15.0,
        )
        assert proc_fb.returncode == 0, f"{name} fallback failed: {proc_fb.stderr}"
        assert "baslat" in proc_fb.stdout
