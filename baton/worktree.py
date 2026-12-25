"""Git worktree isolation, cleanup, baseline tracking, and task diff helpers."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
from typing import Any, Iterator

from baton import _platform

WORKTREE_BRANCH_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,127}$")
WORKTREE_AUTO = "__AUTO__"


@contextmanager
def _repo_git_lock(repo_or_wt: str) -> Iterator[None]:
    """Serialize mutating git worktree/ref operations on the same repo across parallel workers."""
    if not repo_or_wt:
        yield
        return
    common_dir = ""
    try:
        p = _run_git(
            repo_or_wt,
            ["rev-parse", "--git-common-dir"],
            timeout=5.0,
        )
        if p.returncode == 0 and p.stdout.strip():
            raw_cd = p.stdout.strip()
            common_dir = (
                raw_cd
                if os.path.isabs(raw_cd)
                else os.path.normpath(os.path.join(repo_or_wt, raw_cd))
            )
    except Exception:
        common_dir = ""
    lock_target = common_dir or repo_or_wt
    key = hashlib.sha256(
        os.path.normcase(os.path.realpath(lock_target)).encode(
            "utf-8", errors="replace"
        )
    ).hexdigest()[:16]
    lock_path = os.path.join(tempfile.gettempdir(), f"baton_wt_{key}.lock")
    with _platform.file_lock(lock_path):
        yield


def _run_git(
    repo_or_dir: str,
    args: list[str],
    *,
    timeout: float = 15.0,
) -> subprocess.CompletedProcess[str]:
    """Run a git command with UTF-8 decoding and bounded timeout."""
    return subprocess.run(
        ["git", "-C", repo_or_dir, *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )


def _nearest_existing_dir(path: str) -> str | None:
    """Walk up from path until an existing directory is found."""
    cur = os.path.abspath(os.path.expanduser(path))
    while True:
        if os.path.isdir(cur):
            return cur
        if os.path.exists(cur):
            cur = os.path.dirname(cur)
            continue
        parent = os.path.dirname(cur)
        if parent == cur:
            return None
        cur = parent


def find_git_root(path: str) -> str | None:
    """Return the normalized git top-level directory containing path, or None."""
    start_dir = _nearest_existing_dir(path)
    if not start_dir:
        return None
    try:
        proc = _run_git(start_dir, ["rev-parse", "--show-toplevel"], timeout=5.0)
    except Exception:
        return None
    if proc.returncode != 0:
        return None
    top = proc.stdout.strip()
    return os.path.realpath(top) if top else None


def git_head_sha(repo_root: str) -> str | None:
    """Return the full HEAD commit SHA of repo_root, or None if unborn/unavailable."""
    try:
        proc = _run_git(repo_root, ["rev-parse", "--verify", "HEAD"], timeout=5.0)
    except Exception:
        return None
    if proc.returncode != 0:
        return None
    sha = proc.stdout.strip()
    return sha or None


def git_dirty_files(repo_root: str, strict: bool = False) -> list[str] | None:
    """Return sorted repo-relative paths of currently modified or untracked files.

    When strict=True and git status fails or times out, return None so callers fail closed.
    """
    try:
        proc = _run_git(
            repo_root, ["status", "--porcelain", "-z", "-uall"], timeout=10.0
        )
    except Exception:
        return None if strict else []
    if proc.returncode != 0:
        return None if strict else []
    tokens = proc.stdout.split("\0")
    dirty: list[str] = []
    idx = 0
    while idx < len(tokens):
        entry = tokens[idx]
        idx += 1
        if len(entry) < 4:
            continue
        status = entry[:2]
        path_part = entry[3:]
        if path_part:
            dirty.append(path_part)
        if ("R" in status or "C" in status) and idx < len(tokens):
            orig_part = tokens[idx]
            idx += 1
            if orig_part:
                dirty.append(orig_part)
    return sorted(set(dirty))


def resolve_repo_for_task(
    yaz_list: list[str], oku_list: list[str]
) -> str | None:
    """Locate the git repository root from --yaz, --oku, or current directory."""
    candidates = [*yaz_list, *oku_list, os.getcwd()]
    for cand in candidates:
        root = find_git_root(cand)
        if root:
            return root
    return None


def _is_valid_branch_name(branch: str) -> bool:
    if not branch or not WORKTREE_BRANCH_RE.fullmatch(branch):
        return False
    if ".." in branch or "//" in branch or "/." in branch:
        return False
    if branch.endswith("/") or branch.endswith(".lock"):
        return False
    return True


def _local_branch_exists(repo_root: str, branch_name: str) -> bool:
    try:
        proc = _run_git(
            repo_root,
            ["show-ref", "--verify", "--quiet", f"refs/heads/{branch_name}"],
            timeout=5.0,
        )
        return proc.returncode == 0
    except Exception:
        return False


def _sanitize_ref_segment(etiket: str) -> str:
    clean = re.sub(r"\.{2,}", "_", (etiket or "").strip())
    clean = re.sub(r"[^A-Za-z0-9._-]", "_", clean).strip(".")
    if clean.endswith(".lock"):
        clean = clean[:-5] + "_lock"
    return clean or "task"


def make_worktree_branch_name(
    repo_root: str, etiket: str, requested: str | None
) -> str:
    """Validate an explicit branch name or generate a unique baton/<tag>-<ts> branch."""
    if requested is not None and requested != WORKTREE_AUTO:
        cleaned = requested.strip()
        if not _is_valid_branch_name(cleaned):
            raise ValueError(cleaned)
        return cleaned
    ts = datetime.now().strftime("%Y%m%d-%H%M%S")
    safe_tag = _sanitize_ref_segment(etiket)
    base = f"baton/{safe_tag}-{ts}"
    candidate = base
    i = 1
    while _local_branch_exists(repo_root, candidate) or not _is_valid_branch_name(
        candidate
    ):
        candidate = f"{base}-{i}"
        i += 1
    return candidate


def create_worktree(
    repo_root: str, worktree_dir: str, branch_name: str
) -> tuple[str, str]:
    """Create a git worktree at worktree_dir on branch_name (existing or new from HEAD)."""
    with _repo_git_lock(repo_root):
        if not git_head_sha(repo_root):
            raise ValueError("no_head")
        abs_wt = os.path.abspath(worktree_dir)
        if _local_branch_exists(repo_root, branch_name):
            cmd = ["worktree", "add", abs_wt, branch_name]
        else:
            cmd = ["worktree", "add", "-b", branch_name, abs_wt, "HEAD"]
        try:
            proc = _run_git(repo_root, cmd, timeout=30.0)
        except Exception as e:
            raise RuntimeError(str(e)) from e
        if proc.returncode != 0:
            err = (
                proc.stderr or proc.stdout or f"exit {proc.returncode}"
            ).strip()
            raise RuntimeError(err)
        return abs_wt, branch_name


def repair_worktree(repo_root: str, new_worktree_dir: str) -> None:
    """Best-effort repair after moving an archived task directory."""
    with _repo_git_lock(repo_root):
        try:
            _run_git(
                repo_root,
                ["worktree", "repair", os.path.abspath(new_worktree_dir)],
                timeout=10.0,
            )
        except Exception:
            pass


def _cleanup_checkpoint_refs(repo_root: str, etiket: str) -> None:
    if not etiket:
        return
    prefixes = [f"refs/baton/checkpoints/{_sanitize_ref_segment(etiket)}/"]
    raw_prefix = f"refs/baton/checkpoints/{etiket}/"
    if raw_prefix not in prefixes:
        prefixes.append(raw_prefix)
    for prefix in prefixes:
        try:
            proc = _run_git(
                repo_root,
                ["for-each-ref", "--format=%(refname)", prefix],
                timeout=5.0,
            )
            if proc.returncode != 0:
                continue
            for ref in proc.stdout.splitlines():
                clean_ref = ref.strip()
                if clean_ref.startswith(prefix):
                    _run_git(
                        repo_root, ["update-ref", "-d", clean_ref], timeout=5.0
                    )
        except Exception:
            pass


def remove_worktree(
    repo_root: str,
    worktree_dir: str,
    *,
    branch_name: str = "",
    etiket: str = "",
    force_delete_branch: bool = False,
) -> bool:
    """Remove a task worktree, prune stale metadata, and safely delete auto-created baton/ branch and checkpoint refs."""
    with _repo_git_lock(repo_root):
        abs_wt = os.path.abspath(worktree_dir)
        tag = (etiket or "").strip()
        if not tag and os.path.basename(abs_wt) == "worktree":
            tag = os.path.basename(os.path.dirname(abs_wt))
        _cleanup_checkpoint_refs(repo_root, tag)
        try:
            _run_git(
                repo_root,
                ["worktree", "remove", "--force", abs_wt],
                timeout=15.0,
            )
        except Exception:
            pass
        if os.path.exists(abs_wt):
            shutil.rmtree(abs_wt, ignore_errors=True)
        try:
            _run_git(repo_root, ["worktree", "prune"], timeout=10.0)
        except Exception:
            pass
        if branch_name and branch_name.startswith("baton/"):
            del_flag = "-D" if force_delete_branch else "-d"
            try:
                _run_git(
                    repo_root, ["branch", del_flag, branch_name], timeout=5.0
                )
            except Exception:
                pass
        return not os.path.exists(abs_wt)


def remap_paths_to_worktree(
    paths: list[str], repo_root: str, worktree_dir: str
) -> list[str]:
    """Remap paths located inside repo_root to their equivalent paths inside worktree_dir."""
    real_root = os.path.realpath(repo_root)
    norm_root = os.path.normcase(real_root)
    abs_wt = os.path.abspath(worktree_dir)
    remapped: list[str] = []
    for p in paths:
        abs_p = os.path.abspath(os.path.expanduser(p))
        real_p = os.path.realpath(abs_p)
        norm_p = os.path.normcase(real_p)
        try:
            common = os.path.commonpath([norm_root, norm_p])
        except ValueError:
            remapped.append(abs_p)
            continue
        if common == norm_root:
            rel = os.path.relpath(real_p, real_root)
            remapped.append(abs_wt if rel == "." else os.path.join(abs_wt, rel))
        else:
            remapped.append(abs_p)
    return remapped


def _load_rapor_changed_files(task_dir: str) -> list[str]:
    rapor_path = os.path.join(task_dir, "rapor.json")
    if not os.path.isfile(rapor_path):
        return []
    try:
        with open(rapor_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict) and isinstance(
            data.get("degisen_dosyalar"), list
        ):
            return [
                str(p) for p in data["degisen_dosyalar"] if isinstance(p, str)
            ]
    except Exception:
        pass
    return []


def _to_git_rel(rel: str) -> str:
    """Normalize a repo-relative path to forward slashes for git commands."""
    return rel.replace("\\", "/") if os.sep == "\\" else rel


def _untracked_no_index_diff(git_dir: str, rel_path: str) -> str:
    """Return unified diff for an untracked file using `git diff --no-index`."""
    git_rel = _to_git_rel(rel_path)
    try:
        proc = _run_git(
            git_dir,
            [
                "-c",
                "core.quotepath=false",
                "diff",
                "--no-index",
                "--",
                "/dev/null",
                git_rel,
            ],
            timeout=15.0,
        )
    except Exception:
        return ""
    if proc.returncode in (0, 1):
        return proc.stdout
    return ""


def _to_repo_rel_paths(git_dir: str, raw_paths: list[str]) -> list[str]:
    real_root = os.path.realpath(git_dir)
    norm_real_root = os.path.normcase(real_root)
    abs_root = os.path.abspath(git_dir)
    norm_abs_root = os.path.normcase(abs_root)
    rels: list[str] = []
    seen: set[str] = set()
    for raw in raw_paths:
        if not raw or not raw.strip():
            continue
        candidate = raw.strip()
        abs_p = (
            os.path.abspath(os.path.expanduser(candidate))
            if os.path.isabs(candidate)
            else os.path.abspath(os.path.join(real_root, candidate))
        )
        # Keep in-repo symlinks even if their target points outside the repo.
        if os.path.islink(abs_p):
            parent_real = os.path.realpath(os.path.dirname(abs_p))
            norm_parent_real = os.path.normcase(parent_real)
            try:
                if (
                    os.path.commonpath([norm_real_root, norm_parent_real])
                    == norm_real_root
                ):
                    rel_parent = os.path.relpath(parent_real, real_root)
                    base = os.path.basename(abs_p)
                    rel = _to_git_rel(
                        base
                        if rel_parent == "."
                        else os.path.join(rel_parent, base)
                    )
                    if rel not in seen:
                        seen.add(rel)
                        rels.append(rel)
                    continue
            except ValueError:
                pass
            norm_abs_p = os.path.normcase(abs_p)
            try:
                if (
                    os.path.commonpath([norm_abs_root, norm_abs_p])
                    == norm_abs_root
                    and norm_abs_p != norm_abs_root
                ):
                    rel = _to_git_rel(os.path.relpath(abs_p, abs_root))
                    if rel not in seen:
                        seen.add(rel)
                        rels.append(rel)
                    continue
            except ValueError:
                pass
        real_p = os.path.realpath(abs_p)
        norm_real_p = os.path.normcase(real_p)
        try:
            common = os.path.commonpath([norm_real_root, norm_real_p])
        except ValueError:
            continue
        if common != norm_real_root or norm_real_p == norm_real_root:
            continue
        rel = _to_git_rel(os.path.relpath(real_p, real_root))
        if rel not in seen:
            seen.add(rel)
            rels.append(rel)
    return rels


def collect_task_diff(
    meta: dict[str, Any],
    task_dir: str,
    *,
    stat_only: bool = False,
) -> dict[str, Any]:
    """Collect git diff information scoped to a task's worktree or written files."""
    wt_path = meta.get("worktree_path")
    repo_root = meta.get("git_repo_root")
    if wt_path and os.path.isdir(str(wt_path)):
        is_worktree = True
        git_dir = str(wt_path)
    elif repo_root and os.path.isdir(str(repo_root)):
        is_worktree = False
        git_dir = str(repo_root)
    else:
        return {"error": "not_git"}

    base_sha = str(meta.get("git_base_sha") or "HEAD")
    stat_text = ""
    diff_parts: list[str] = []
    tracked_files: list[str] = []
    untracked_files: list[str] = []

    if is_worktree:
        names_proc = _run_git(
            git_dir,
            ["-c", "core.quotepath=false", "diff", "--name-only", base_sha],
            timeout=15.0,
        )
        if names_proc.returncode == 0:
            tracked_files = [
                ln.strip() for ln in names_proc.stdout.splitlines() if ln.strip()
            ]
        untracked_proc = _run_git(
            git_dir,
            [
                "-c",
                "core.quotepath=false",
                "ls-files",
                "--others",
                "--exclude-standard",
            ],
            timeout=15.0,
        )
        if untracked_proc.returncode == 0:
            untracked_files = [
                ln.strip()
                for ln in untracked_proc.stdout.splitlines()
                if ln.strip()
            ]
        stat_proc = _run_git(
            git_dir,
            ["-c", "core.quotepath=false", "diff", "--stat", base_sha],
            timeout=15.0,
        )
        if stat_proc.returncode == 0:
            stat_text = stat_proc.stdout.rstrip()
        if not stat_only:
            diff_proc = _run_git(
                git_dir,
                ["-c", "core.quotepath=false", "diff", base_sha],
                timeout=30.0,
            )
            if diff_proc.returncode == 0 and diff_proc.stdout.strip():
                diff_parts.append(diff_proc.stdout.rstrip())
            for ufile in untracked_files:
                udiff = _untracked_no_index_diff(git_dir, ufile).rstrip()
                if udiff:
                    diff_parts.append(udiff)
    else:
        raw_written = [
            p for p in (meta.get("yazilan_dosyalar") or []) if isinstance(p, str)
        ]
        if not raw_written:
            raw_written = _load_rapor_changed_files(task_dir)
        rel_paths = _to_repo_rel_paths(git_dir, raw_written)
        dirty_before = set(meta.get("git_dirty_before") or [])
        newly_dirty = [
            p for p in git_dirty_files(git_dir) if p not in dirty_before
        ]
        for nd in newly_dirty:
            if nd not in rel_paths:
                rel_paths.append(nd)
        if rel_paths:
            ls_proc = _run_git(
                git_dir,
                ["-c", "core.quotepath=false", "ls-files", "-z", "--", *rel_paths],
                timeout=10.0,
            )
            tracked_set = (
                {p for p in ls_proc.stdout.split("\0") if p}
                if ls_proc.returncode == 0
                else set()
            )
            tracked_candidates = [p for p in rel_paths if p in tracked_set]
            for p in rel_paths:
                if p not in tracked_set and os.path.lexists(
                    os.path.join(git_dir, p)
                ):
                    untracked_files.append(p)
            if tracked_candidates:
                names_proc = _run_git(
                    git_dir,
                    [
                        "-c",
                        "core.quotepath=false",
                        "diff",
                        "--name-only",
                        base_sha,
                        "--",
                        *tracked_candidates,
                    ],
                    timeout=15.0,
                )
                if names_proc.returncode == 0:
                    tracked_files = [
                        ln.strip()
                        for ln in names_proc.stdout.splitlines()
                        if ln.strip()
                    ]
                stat_proc = _run_git(
                    git_dir,
                    [
                        "-c",
                        "core.quotepath=false",
                        "diff",
                        "--stat",
                        base_sha,
                        "--",
                        *tracked_candidates,
                    ],
                    timeout=15.0,
                )
                if stat_proc.returncode == 0:
                    stat_text = stat_proc.stdout.rstrip()
                if not stat_only:
                    diff_proc = _run_git(
                        git_dir,
                        [
                            "-c",
                            "core.quotepath=false",
                            "diff",
                            base_sha,
                            "--",
                            *tracked_candidates,
                        ],
                        timeout=30.0,
                    )
                    if diff_proc.returncode == 0 and diff_proc.stdout.strip():
                        diff_parts.append(diff_proc.stdout.rstrip())
            if not stat_only:
                for ufile in untracked_files:
                    udiff = _untracked_no_index_diff(git_dir, ufile).rstrip()
                    if udiff:
                        diff_parts.append(udiff)

    all_files = sorted(set(tracked_files) | set(untracked_files))
    diff_text = "\n".join(diff_parts)
    has_changes = bool(
        diff_text.strip() or stat_text.strip() or untracked_files or tracked_files
    )
    return {
        "etiket": meta.get("etiket"),
        "is_worktree": is_worktree,
        "repo_root": git_dir,
        "worktree_path": meta.get("worktree_path"),
        "worktree_branch": meta.get("worktree_branch"),
        "base_sha": base_sha,
        "files": all_files,
        "untracked": sorted(set(untracked_files)),
        "has_changes": has_changes,
        "stat": stat_text,
        "diff": diff_text,
    }


def _run_git_env(
    repo_or_dir: str,
    args: list[str],
    *,
    env: dict[str, str],
    timeout: float = 20.0,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", repo_or_dir, *args],
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )


def collect_repo_diff(
    repo_root: str,
    *,
    base_ref: str = "",
    maks_karakter: int = 18000,
) -> dict[str, Any]:
    """Collect a bounded repository diff (against base_ref or HEAD) for adversarial review."""
    ref = (base_ref or "").strip()
    is_unborn = False
    if ref:
        chk = _run_git(
            repo_root, ["rev-parse", "--verify", f"{ref}^{{commit}}"], timeout=5.0
        )
        if chk.returncode != 0:
            chk = _run_git(repo_root, ["rev-parse", "--verify", ref], timeout=5.0)
        if chk.returncode != 0:
            return {"error": "invalid_ref", "ref": ref}
        diff_target = [ref]
        label = ref
    else:
        head_sha = git_head_sha(repo_root)
        if head_sha:
            diff_target = ["HEAD"]
            label = "HEAD"
        else:
            is_unborn = True
            diff_target = []
            label = "INDEX"

    stat_parts: list[str] = []
    diff_parts: list[str] = []
    if is_unborn:
        for extra in (["--cached"], []):
            sp = _run_git(
                repo_root,
                ["-c", "core.quotepath=false", "diff", "--stat", *extra, "--"],
                timeout=15.0,
            )
            if sp.returncode == 0 and sp.stdout.strip():
                stat_parts.append(sp.stdout.rstrip())
            dp = _run_git(
                repo_root,
                ["-c", "core.quotepath=false", "diff", *extra, "--"],
                timeout=30.0,
            )
            if dp.returncode == 0 and dp.stdout.strip():
                diff_parts.append(dp.stdout.rstrip())
    else:
        stat_proc = _run_git(
            repo_root,
            ["-c", "core.quotepath=false", "diff", "--stat", *diff_target, "--"],
            timeout=15.0,
        )
        if stat_proc.returncode != 0:
            return {"error": "invalid_ref", "ref": label}
        if stat_proc.stdout.strip():
            stat_parts.append(stat_proc.stdout.rstrip())
        diff_proc = _run_git(
            repo_root,
            ["-c", "core.quotepath=false", "diff", *diff_target, "--"],
            timeout=30.0,
        )
        if diff_proc.returncode != 0:
            return {"error": "invalid_ref", "ref": label}
        if diff_proc.stdout.strip():
            diff_parts.append(diff_proc.stdout.rstrip())

    untracked_proc = _run_git(
        repo_root,
        [
            "-c",
            "core.quotepath=false",
            "ls-files",
            "--others",
            "--exclude-standard",
        ],
        timeout=15.0,
    )
    untracked = (
        [ln.strip() for ln in untracked_proc.stdout.splitlines() if ln.strip()]
        if untracked_proc.returncode == 0
        else []
    )
    for ufile in untracked[:30]:
        udiff = _untracked_no_index_diff(repo_root, ufile).rstrip()
        if udiff:
            diff_parts.append(udiff)

    stat_text = "\n".join(stat_parts)
    raw_diff = "\n".join(diff_parts)
    cap = max(500, min(100_000, int(maks_karakter)))
    kirpildi = len(raw_diff) > cap
    diff_text = raw_diff[:cap] if kirpildi else raw_diff
    has_changes = bool(stat_text.strip() or raw_diff.strip() or untracked)
    return {
        "has_changes": has_changes,
        "stat": stat_text,
        "diff": diff_text,
        "untracked": untracked,
        "kirpildi": kirpildi,
        "base_ref": label,
    }


def create_round_checkpoint(
    wt_path: str, etiket: str, tur: int, parent_sha: str
) -> dict[str, Any] | None:
    """Snapshot a worktree round into a pinned commit using a temp GIT_INDEX_FILE (non-invasive)."""
    if not wt_path or not os.path.isdir(wt_path) or not parent_sha:
        return None
    tmp_dir = tempfile.mkdtemp(prefix="baton-idx-")
    tmp_idx = os.path.join(tmp_dir, "index")
    env = dict(os.environ)
    env["GIT_INDEX_FILE"] = tmp_idx
    if not env.get("GIT_AUTHOR_NAME"):
        env["GIT_AUTHOR_NAME"] = "Baton"
    if not env.get("GIT_AUTHOR_EMAIL"):
        env["GIT_AUTHOR_EMAIL"] = "baton@local"
    if not env.get("GIT_COMMITTER_NAME"):
        env["GIT_COMMITTER_NAME"] = "Baton"
    if not env.get("GIT_COMMITTER_EMAIL"):
        env["GIT_COMMITTER_EMAIL"] = "baton@local"
    try:
        rt = _run_git_env(wt_path, ["read-tree", parent_sha], env=env)
        if rt.returncode != 0:
            return None
        add = _run_git_env(
            wt_path, ["-c", "core.quotepath=false", "add", "-A"], env=env
        )
        if add.returncode != 0:
            return None
        wt = _run_git_env(wt_path, ["write-tree"], env=env)
        if wt.returncode != 0 or not wt.stdout.strip():
            return None
        tree_sha = wt.stdout.strip()
        ct = _run_git_env(
            wt_path,
            [
                "commit-tree",
                tree_sha,
                "-p",
                parent_sha,
                "-m",
                f"baton({etiket}): round {int(tur)}",
            ],
            env=env,
        )
        if ct.returncode != 0 or not ct.stdout.strip():
            return None
        commit_sha = ct.stdout.strip()
        ref_name = (
            f"refs/baton/checkpoints/{_sanitize_ref_segment(etiket)}/r{int(tur)}"
        )
        with _repo_git_lock(wt_path):
            ur = _run_git(
                wt_path, ["update-ref", ref_name, commit_sha], timeout=10.0
            )
        if ur.returncode != 0:
            return None
        return {
            "tur": int(tur),
            "sha": commit_sha,
            "parent": parent_sha,
            "ref": ref_name,
            "zaman": datetime.now().isoformat(timespec="seconds"),
        }
    except Exception:
        return None
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def _find_checkpoint(meta: dict[str, Any], tur: int) -> dict[str, Any] | None:
    for cp in reversed(meta.get("checkpoints") or []):
        if isinstance(cp, dict) and int(cp.get("tur", -1)) == int(tur):
            return cp
    return None


def collect_round_diff(
    meta: dict[str, Any], tur: int, *, stat_only: bool = False
) -> dict[str, Any]:
    """Return the diff introduced during a specific worktree round checkpoint."""
    cp = _find_checkpoint(meta, tur)
    if cp is None:
        return {"error": "checkpoint_not_found", "tur": int(tur)}
    wt_raw = str(meta.get("worktree_path") or "")
    wt_exists = bool(wt_raw and os.path.isdir(wt_raw))
    git_dir = (
        wt_raw
        if wt_exists
        else str(meta.get("worktree_repo_root") or meta.get("git_repo_root") or "")
    )
    if not git_dir or not os.path.isdir(git_dir):
        return {"error": "not_git"}
    parent_sha = str(cp.get("parent") or "")
    sha = str(cp.get("sha") or "")
    names_proc = _run_git(
        git_dir,
        ["-c", "core.quotepath=false", "diff", "--name-only", parent_sha, sha],
        timeout=15.0,
    )
    if names_proc.returncode != 0:
        return {"error": "checkpoint_not_found", "tur": int(tur)}
    files = [ln.strip() for ln in names_proc.stdout.splitlines() if ln.strip()]
    stat_proc = _run_git(
        git_dir,
        ["-c", "core.quotepath=false", "diff", "--stat", parent_sha, sha],
        timeout=15.0,
    )
    if stat_proc.returncode != 0:
        return {"error": "checkpoint_not_found", "tur": int(tur)}
    stat_text = stat_proc.stdout.rstrip()
    diff_text = ""
    if not stat_only:
        diff_proc = _run_git(
            git_dir,
            ["-c", "core.quotepath=false", "diff", parent_sha, sha],
            timeout=30.0,
        )
        if diff_proc.returncode != 0:
            return {"error": "checkpoint_not_found", "tur": int(tur)}
        diff_text = diff_proc.stdout.rstrip()
    return {
        "etiket": meta.get("etiket"),
        "tur": int(tur),
        "is_worktree": wt_exists,
        "repo_root": git_dir,
        "base_sha": parent_sha,
        "checkpoint_sha": sha,
        "files": files,
        "untracked": [],
        "has_changes": bool(files or stat_text.strip() or diff_text.strip()),
        "stat": stat_text,
        "diff": diff_text,
    }


def rollback_worktree_to_round(
    meta: dict[str, Any], tur: int
) -> dict[str, Any]:
    """Restore a task worktree's working files to a round checkpoint and reset HEAD/index to base_sha."""
    wt_path = str(meta.get("worktree_path") or "")
    if not wt_path or not os.path.isdir(wt_path):
        return {"ok": False, "error": "no_worktree"}
    cp = _find_checkpoint(meta, tur)
    if cp is None:
        return {"ok": False, "error": "checkpoint_not_found", "tur": int(tur)}
    sha = str(cp.get("sha") or "")
    r1 = _run_git(wt_path, ["read-tree", "--reset", "-u", sha], timeout=15.0)
    if r1.returncode != 0:
        return {"ok": False, "error": (r1.stderr or r1.stdout).strip()}
    r2 = _run_git(wt_path, ["clean", "-fd"], timeout=15.0)
    if r2.returncode != 0:
        return {"ok": False, "error": (r2.stderr or r2.stdout).strip()}
    reset_target = str(meta.get("git_base_sha") or "HEAD")
    r3 = _run_git(wt_path, ["reset", "--mixed", reset_target], timeout=15.0)
    if r3.returncode != 0:
        return {"ok": False, "error": (r3.stderr or r3.stdout).strip()}
    # Prune abandoned checkpoint refs for rounds > tur
    pruned_refs: list[str] = []
    for old_cp in meta.get("checkpoints") or []:
        if isinstance(old_cp, dict) and int(old_cp.get("tur", 0)) > int(tur):
            ref = str(old_cp.get("ref") or "")
            if ref:
                _run_git(wt_path, ["update-ref", "-d", ref], timeout=5.0)
                pruned_refs.append(ref)
    return {
        "ok": True,
        "etiket": meta.get("etiket"),
        "tur": int(tur),
        "sha": sha,
        "pruned_refs": pruned_refs,
    }


def _run_git_bytes(
    repo_or_dir: str,
    args: list[str],
    *,
    input_bytes: bytes | None = None,
    timeout: float = 30.0,
) -> subprocess.CompletedProcess[bytes]:
    """Run a git command preserving exact bytes (for binary patches)."""
    return subprocess.run(
        ["git", "-C", repo_or_dir, *args],
        input=input_bytes,
        capture_output=True,
        timeout=timeout,
    )


def _git_identity_args(repo_or_dir: str) -> list[str]:
    """Return fallback -c user.name / user.email git flags if identity isn't configured."""
    name_proc = _run_git(repo_or_dir, ["config", "user.name"], timeout=5.0)
    email_proc = _run_git(repo_or_dir, ["config", "user.email"], timeout=5.0)
    identity_args: list[str] = []
    if name_proc.returncode != 0 or not name_proc.stdout.strip():
        identity_args.extend(["-c", "user.name=Baton"])
    if email_proc.returncode != 0 or not email_proc.stdout.strip():
        identity_args.extend(["-c", "user.email=baton@local"])
    return identity_args


def _ensure_commit_in_worktree(wt_path: str, etiket: str) -> tuple[bool, str]:
    """Commit any uncommitted/untracked changes inside the task worktree."""
    status_proc = _run_git(wt_path, ["status", "--porcelain"], timeout=10.0)
    if status_proc.returncode != 0:
        return False, (status_proc.stderr or status_proc.stdout).strip()
    if not status_proc.stdout.strip():
        return True, ""

    add_proc = _run_git(wt_path, ["add", "-A"], timeout=15.0)
    if add_proc.returncode != 0:
        return False, (add_proc.stderr or add_proc.stdout).strip()

    identity_args = _git_identity_args(wt_path)
    commit_proc = _run_git(
        wt_path,
        [*identity_args, "commit", "-m", f"baton({etiket}): task changes"],
        timeout=20.0,
    )
    if commit_proc.returncode != 0:
        return False, (commit_proc.stderr or commit_proc.stdout).strip()
    return True, ""


def apply_worktree(
    meta: dict[str, Any],
    task_dir: str,
    *,
    yontem: str = "patch",
    onizle: bool = False,
    temizle: bool = False,
) -> dict[str, Any]:
    """Safely apply changes from a task's isolated git worktree to the main repo."""
    wt_path_raw = meta.get("worktree_path")
    repo_root_raw = meta.get("worktree_repo_root") or meta.get("git_repo_root")
    wt_branch = str(meta.get("worktree_branch") or "")
    etiket = str(meta.get("etiket") or "")
    base_sha = str(meta.get("git_base_sha") or "HEAD")

    if (
        not wt_path_raw
        or not repo_root_raw
        or not os.path.isdir(str(wt_path_raw))
        or not os.path.isdir(str(repo_root_raw))
    ):
        return {"ok": False, "error_key": "err_apply_no_worktree"}

    wt_path = str(wt_path_raw)
    repo_root = str(repo_root_raw)
    diff_info = collect_task_diff(meta, task_dir, stat_only=False)
    if not diff_info.get("has_changes"):
        cleaned = (
            remove_worktree(
                repo_root,
                wt_path,
                branch_name=wt_branch,
                etiket=etiket,
                force_delete_branch=True,
            )
            if (temizle and not onizle)
            else False
        )
        return {
            "ok": True,
            "no_changes": True,
            "yontem": yontem,
            "files": [],
            "cleaned": cleaned,
        }

    dirty_main = git_dirty_files(repo_root, strict=True)
    if dirty_main is None:
        return {
            "ok": False,
            "error_key": "err_apply_conflict",
            "detail": "git status failed on main repository; refusing to apply.",
        }
    if dirty_main:
        return {
            "ok": False,
            "error_key": "err_apply_dirty_repo",
            "dirty": dirty_main,
        }

    files = list(diff_info.get("files") or [])
    untracked = list(diff_info.get("untracked") or [])

    if yontem == "patch":
        patch_proc = _run_git_bytes(wt_path, ["diff", "--binary", base_sha])
        if patch_proc.returncode != 0:
            return {
                "ok": False,
                "error_key": "err_apply_conflict",
                "detail": patch_proc.stderr.decode("utf-8", errors="replace").strip(),
            }
        patch_bytes = patch_proc.stdout
        collisions = [
            rel
            for rel in untracked
            if os.path.lexists(os.path.join(repo_root, rel))
        ]
        if collisions:
            return {
                "ok": False,
                "error_key": "err_apply_conflict",
                "detail": f"existing untracked target(s): {', '.join(collisions)}",
            }
        real_wt = os.path.realpath(wt_path)
        norm_wt = os.path.normcase(real_wt)
        real_repo = os.path.realpath(repo_root)
        norm_repo = os.path.normcase(real_repo)
        untracked_plan: list[tuple[str, str, str | None]] = []
        for rel in untracked:
            if not rel or os.path.isabs(rel) or os.path.splitdrive(rel)[0]:
                return {
                    "ok": False,
                    "error_key": "err_apply_conflict",
                    "detail": f"invalid untracked path: {rel}",
                }
            norm_rel = os.path.normpath(rel)
            if norm_rel in (".", "..") or norm_rel.startswith(".." + os.sep):
                return {
                    "ok": False,
                    "error_key": "err_apply_conflict",
                    "detail": f"untracked path escapes repository: {rel}",
                }
            src = os.path.join(wt_path, rel)
            if not os.path.lexists(src):
                return {
                    "ok": False,
                    "error_key": "err_apply_conflict",
                    "detail": f"untracked source missing: {rel}",
                }
            if os.path.isdir(src) and not os.path.islink(src):
                return {
                    "ok": False,
                    "error_key": "err_apply_conflict",
                    "detail": f"untracked directory unsupported in patch mode: {rel}",
                }
            dst = os.path.join(repo_root, norm_rel)
            if os.path.lexists(dst):
                return {
                    "ok": False,
                    "error_key": "err_apply_conflict",
                    "detail": f"existing untracked target(s): {rel}",
                }
            rel_parts = norm_rel.split(os.sep)
            cur = repo_root
            for part in rel_parts[:-1]:
                cur = os.path.join(cur, part)
                if os.path.islink(cur):
                    real_cur = os.path.realpath(cur)
                    norm_cur = os.path.normcase(real_cur)
                    try:
                        in_repo = (
                            os.path.commonpath([norm_repo, norm_cur])
                            == norm_repo
                        )
                    except ValueError:
                        in_repo = False
                    if not in_repo or not os.path.isdir(real_cur):
                        return {
                            "ok": False,
                            "error_key": "err_apply_conflict",
                            "detail": f"untracked destination parent escapes repo or is not a dir: {rel}",
                        }
                elif os.path.lexists(cur) and not os.path.isdir(cur):
                    return {
                        "ok": False,
                        "error_key": "err_apply_conflict",
                        "detail": f"untracked destination parent is a file: {rel}",
                    }
            symlink_target: str | None = None
            if os.path.islink(src):
                link_target = os.readlink(src)
                if (
                    os.name == "nt"
                    and link_target.startswith("\\\\?\\")
                    and not link_target.startswith("\\\\?\\UNC\\")
                ):
                    link_target = link_target[4:]
                resolved_target = os.path.realpath(
                    os.path.join(os.path.dirname(src), link_target)
                )
                if (
                    os.name == "nt"
                    and resolved_target.startswith("\\\\?\\")
                    and not resolved_target.startswith("\\\\?\\UNC\\")
                ):
                    resolved_target = resolved_target[4:]
                norm_target = os.path.normcase(resolved_target)
                try:
                    escaped = (
                        os.path.commonpath([norm_wt, norm_target]) != norm_wt
                    )
                except ValueError:
                    escaped = True
                if escaped:
                    return {
                        "ok": False,
                        "error_key": "err_apply_conflict",
                        "detail": f"symlink escapes worktree: {rel}",
                    }
                if os.path.isabs(link_target):
                    # Convert absolute in-worktree symlink to repo-relative so
                    # --temizle never leaves a dangling link to deleted wt_path.
                    rel_in_wt = os.path.relpath(resolved_target, real_wt)
                    dst_target = (
                        real_repo
                        if rel_in_wt == "."
                        else os.path.join(real_repo, rel_in_wt)
                    )
                    dst_parent_real = os.path.dirname(
                        os.path.join(real_repo, norm_rel)
                    )
                    symlink_target = os.path.relpath(dst_target, dst_parent_real)
                else:
                    symlink_target = link_target
            untracked_plan.append((src, dst, symlink_target))
        if patch_bytes:
            check_proc = _run_git_bytes(
                repo_root, ["apply", "--check", "-"], input_bytes=patch_bytes
            )
            if check_proc.returncode != 0:
                return {
                    "ok": False,
                    "error_key": "err_apply_conflict",
                    "detail": check_proc.stderr.decode(
                        "utf-8", errors="replace"
                    ).strip(),
                }
        if onizle:
            return {
                "ok": True,
                "dry_run": True,
                "yontem": "patch",
                "files": files,
                "untracked": untracked,
                "cleaned": False,
                "branch": wt_branch,
            }
        if patch_bytes:
            apply_proc = _run_git_bytes(
                repo_root, ["apply", "-"], input_bytes=patch_bytes
            )
            if apply_proc.returncode != 0:
                return {
                    "ok": False,
                    "error_key": "err_apply_conflict",
                    "detail": apply_proc.stderr.decode(
                        "utf-8", errors="replace"
                    ).strip(),
                }
        for src, dst, symlink_target in untracked_plan:
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            if symlink_target is not None:
                try:
                    if _platform._is_windows() and os.path.isdir(src):
                        os.symlink(
                            symlink_target, dst, target_is_directory=True
                        )
                    else:
                        os.symlink(symlink_target, dst)
                except OSError as e:
                    if _platform._is_windows():
                        return {
                            "ok": False,
                            "error_key": "err_apply_conflict",
                            "detail": (
                                f"failed to create symlink '{dst}' -> '{symlink_target}' "
                                f"(Windows symlink privilege may be required): {e}"
                            ),
                        }
                    raise
            else:
                shutil.copy2(src, dst, follow_symlinks=False)
    else:
        if not wt_branch and not git_head_sha(wt_path):
            return {"ok": False, "error_key": "err_apply_no_worktree"}
        if onizle:
            patch_parts = _run_git_bytes(wt_path, ["diff", "--binary", base_sha])
            if patch_parts.returncode != 0:
                return {
                    "ok": False,
                    "error_key": "err_apply_conflict",
                    "detail": patch_parts.stderr.decode(
                        "utf-8", errors="replace"
                    ).strip(),
                }
            collisions = [
                rel
                for rel in untracked
                if os.path.lexists(os.path.join(repo_root, rel))
            ]
            if collisions:
                return {
                    "ok": False,
                    "error_key": "err_apply_conflict",
                    "detail": f"existing untracked target(s): {', '.join(collisions)}",
                }
            if patch_parts.stdout:
                check_proc = _run_git_bytes(
                    repo_root,
                    ["apply", "--check", "-"],
                    input_bytes=patch_parts.stdout,
                )
                if check_proc.returncode != 0:
                    return {
                        "ok": False,
                        "error_key": "err_apply_conflict",
                        "detail": check_proc.stderr.decode(
                            "utf-8", errors="replace"
                        ).strip(),
                    }
            return {
                "ok": True,
                "dry_run": True,
                "yontem": yontem,
                "files": files,
                "untracked": untracked,
                "cleaned": False,
                "branch": wt_branch,
            }

        ok_commit, commit_err = _ensure_commit_in_worktree(wt_path, etiket)
        if not ok_commit:
            return {
                "ok": False,
                "error_key": "err_apply_conflict",
                "detail": commit_err,
            }

        wt_head_sha = git_head_sha(wt_path)
        if not wt_head_sha:
            return {
                "ok": False,
                "error_key": "err_apply_conflict",
                "detail": "could not resolve worktree HEAD commit",
            }
        branch_sha: str | None = None
        if wt_branch:
            b_proc = _run_git(
                repo_root,
                ["rev-parse", "--verify", f"refs/heads/{wt_branch}"],
                timeout=5.0,
            )
            if b_proc.returncode == 0:
                branch_sha = b_proc.stdout.strip() or None

        identity_args = _git_identity_args(repo_root)
        if wt_branch and branch_sha == wt_head_sha:
            if yontem == "merge":
                merge_cmd = [
                    *identity_args,
                    "merge",
                    "--no-ff",
                    "--no-edit",
                    wt_branch,
                ]
            else:
                merge_cmd = [*identity_args, "merge", "--squash", wt_branch]
        else:
            if branch_sha and branch_sha != base_sha:
                anc_proc = _run_git(
                    repo_root,
                    ["merge-base", "--is-ancestor", branch_sha, wt_head_sha],
                    timeout=5.0,
                )
                if anc_proc.returncode != 0:
                    return {
                        "ok": False,
                        "error_key": "err_apply_conflict",
                        "detail": (
                            f"worktree HEAD ({wt_head_sha[:12]}) diverged from branch "
                            f"'{wt_branch}' ({branch_sha[:12]}); refusing to drop commits"
                        ),
                    }
            if yontem == "merge":
                merge_label = etiket or wt_branch or "worktree"
                merge_cmd = [
                    *identity_args,
                    "merge",
                    "--no-ff",
                    "-m",
                    f"Merge worktree '{merge_label}' ({wt_head_sha[:12]})",
                    wt_head_sha,
                ]
            else:
                merge_cmd = [*identity_args, "merge", "--squash", wt_head_sha]

        merge_proc = _run_git(repo_root, merge_cmd, timeout=30.0)
        if merge_proc.returncode != 0:
            git_dir_proc = _run_git(
                repo_root, ["rev-parse", "--git-dir"], timeout=5.0
            )
            git_dir_rel = git_dir_proc.stdout.strip() or ".git"
            git_dir_abs = (
                git_dir_rel
                if os.path.isabs(git_dir_rel)
                else os.path.join(repo_root, git_dir_rel)
            )
            if os.path.exists(os.path.join(git_dir_abs, "MERGE_HEAD")):
                _run_git(repo_root, ["merge", "--abort"], timeout=10.0)
            else:
                _run_git(repo_root, ["reset", "--merge"], timeout=10.0)
            squash_msg = os.path.join(git_dir_abs, "SQUASH_MSG")
            if os.path.exists(squash_msg):
                try:
                    os.unlink(squash_msg)
                except OSError:
                    pass
            detail = (merge_proc.stderr or merge_proc.stdout).strip()
            return {
                "ok": False,
                "error_key": "err_apply_conflict",
                "detail": detail,
            }

    cleaned = False
    if temizle and not onizle:
        cleaned = remove_worktree(
            repo_root,
            wt_path,
            branch_name=wt_branch,
            etiket=etiket,
            force_delete_branch=True,
        )

    return {
        "ok": True,
        "yontem": yontem,
        "files": files,
        "untracked": untracked,
        "cleaned": cleaned,
        "branch": wt_branch,
    }
