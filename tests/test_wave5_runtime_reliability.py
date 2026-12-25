"""Wave 5 runtime reliability tests: bekci, ortam, worktree, and toplu."""

from __future__ import annotations

from datetime import datetime
import io
import json
import os
import stat
import subprocess
import sys
import time
from typing import Any

import pytest

from baton import bekci, ortam, rapor, toplu, worktree
import baton_kopru

AJAN_PY = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "ajan.py"))


def _clean_git_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    env = dict(os.environ)
    for k in (
        "GIT_AUTHOR_NAME",
        "GIT_AUTHOR_EMAIL",
        "GIT_COMMITTER_NAME",
        "GIT_COMMITTER_EMAIL",
        "GIT_CONFIG",
        "GIT_CONFIG_PARAMETERS",
        "GIT_CONFIG_COUNT",
    ):
        env.pop(k, None)
    if extra:
        env.update(extra)
    return env


def _init_repo(repo: Any, *, configure_identity: bool = True) -> str:
    repo.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["git", "init", "-b", "main", str(repo)],
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "-C", str(repo), "config", "core.autocrlf", "false"],
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "-C", str(repo), "config", "user.email", "t@example.com"],
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "-C", str(repo), "config", "user.name", "Test"],
        check=True,
        capture_output=True,
    )
    (repo / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    (repo / "shared.py").write_text("SHARED = 0\n", encoding="utf-8")
    subprocess.run(
        ["git", "-C", str(repo), "add", "."],
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "-C", str(repo), "commit", "-m", "init"],
        check=True,
        capture_output=True,
    )
    if not configure_identity:
        subprocess.run(
            ["git", "-C", str(repo), "config", "--unset", "user.name"],
            check=True,
            capture_output=True,
        )
        subprocess.run(
            ["git", "-C", str(repo), "config", "--unset", "user.email"],
            check=True,
            capture_output=True,
        )
    return str(repo)


def _base_env(
    tmp_path: Any, fake_agy_path: str, allow_rules: list[str] | None = None
) -> tuple[dict[str, str], Any, Any]:
    state_dir = tmp_path / "state"
    state_dir.mkdir(parents=True, exist_ok=True)
    settings_path = tmp_path / "settings.json"
    settings_path.write_text(
        json.dumps({"permissions": {"allow": allow_rules or []}}),
        encoding="utf-8",
    )
    env = dict(os.environ)
    env["AJAN_DIZIN"] = str(state_dir)
    env["AJAN_AYAR"] = str(settings_path)
    env["AJAN_AGY"] = fake_agy_path
    env["AJAN_DIL"] = "tr"
    env["AJAN_YAPILANDIRMA"] = "0"
    env["AJAN_KOTA_KAPALI"] = "1"
    for k in ("BATON_DEPTH", "AJAN_KOPRU", "AJAN_KOPRU_DB", "AJAN_MODEL"):
        env.pop(k, None)
    return env, state_dir, settings_path


def _run_cli(
    args: list[str],
    env: dict[str, str],
    *,
    cwd: str | None = None,
    timeout: float = 25.0,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, AJAN_PY, *args],
        env=env,
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )


# ---------------------------------------------------------------------------
# 1. bekci: _steer_loop preserves regular messages & marks only steer read
# ---------------------------------------------------------------------------
def test_steer_loop_forwards_yonlendir_and_leaves_regular_messages_unread(
    tmp_path: Any,
) -> None:
    stdin_log = tmp_path / "stdin_received.log"
    ready_flag = tmp_path / "ready.flag"
    fake_agy = tmp_path / "fake_steer_agy.py"
    fake_agy.write_text(
        f"""#!/usr/bin/env python3
import json, queue, sys, threading, time
if len(sys.argv) >= 2 and sys.argv[1] == "models":
    print("gemini-4-neon-xhigh\\tGemini 4 Neon (XHigh)")
    sys.exit(0)
print(json.dumps({{"event": "init", "conversation_id": "conv-steer-1", "init": {{"model": "test"}}}}), flush=True)
q = queue.Queue()
def _reader():
    try:
        while True:
            raw = sys.stdin.buffer.readline()
            if not raw:
                break
            q.put(raw.decode("utf-8", errors="replace"))
    except Exception:
        pass
    q.put(None)
threading.Thread(target=_reader, daemon=True).start()
try:
    first = q.get(timeout=8.0) or ""
except queue.Empty:
    first = ""
with open({repr(str(stdin_log))}, "a", encoding="utf-8") as sf:
    sf.write(first)
with open({repr(str(ready_flag))}, "w", encoding="utf-8") as rf:
    rf.write("ready")
deadline = time.time() + 8.0
while time.time() < deadline:
    rem = max(0.05, deadline - time.time())
    try:
        line = q.get(timeout=min(0.25, rem))
    except queue.Empty:
        continue
    if not line:
        break
    with open({repr(str(stdin_log))}, "a", encoding="utf-8") as sf:
        sf.write(line)
    if "Odak degisti" in line:
        break
print(json.dumps({{
    "event": "result",
    "result": {{
        "conversation_id": "conv-steer-1",
        "status": "SUCCESS",
        "response": json.dumps({{
            "ozet": "steered_ok",
            "degisen_dosyalar": [],
            "calistirilan_testler": [],
            "acik_konular": [],
            "basarili": True,
        }}),
        "duration_seconds": 0.2,
    }},
}}), flush=True)
""",
        encoding="utf-8",
    )
    fake_agy.chmod(fake_agy.stat().st_mode | stat.S_IEXEC)

    env, state_dir, _ = _base_env(tmp_path, str(fake_agy))
    db_path = baton_kopru.get_kopru_db_path(str(state_dir))

    # Pre-seed a regular message BEFORE launching; _steer_loop must NOT swallow it!
    reg_msg = baton_kopru.mesaj_gonder(
        db_path,
        gonderen="claude",
        alici="gemini:steer_t",
        konu="bilgi",
        icerik="Regular message must stay unread",
    )

    r_start = _run_cli(
        ["baslat", "steer_t", "-m", "initial task", "--canli-girdi"],
        env=env,
    )
    assert r_start.returncode == 0, r_start.stderr

    # Wait until fake_agy received the initial prompt
    deadline = time.time() + 6.0
    while not ready_flag.is_file() and time.time() < deadline:
        time.sleep(0.05)
    assert ready_flag.is_file(), "fake_agy did not signal readiness"

    # Send a concurrent steer message and another regular message
    steer_msg = baton_kopru.mesaj_gonder(
        db_path,
        gonderen="claude",
        alici="gemini:steer_t",
        konu="yonlendir",
        icerik="Odak degisti: once testleri yaz",
    )
    reg_msg2 = baton_kopru.mesaj_gonder(
        db_path,
        gonderen="claude",
        alici="gemini:steer_t",
        konu="not",
        icerik="Second regular message must stay unread",
    )

    r_wait = _run_cli(["bekle", "steer_t"], env=env)
    assert r_wait.returncode == 0, r_wait.stdout + r_wait.stderr

    meta = ortam.load_meta(str(state_dir / "steer_t"))
    assert meta is not None and meta["durum"] == "bitti"

    # Verify stdin lines received by agy
    received = [
        json.loads(ln)
        for ln in stdin_log.read_text(encoding="utf-8").splitlines()
        if ln.strip()
    ]
    contents = [item["message"]["content"] for item in received]
    assert any("Odak degisti: once testleri yaz" in c for c in contents)
    assert not any("Regular message" in c for c in contents)
    assert not any("Second regular message" in c for c in contents)

    # Verify DB read state: steer message read, regular messages STILL unread!
    unread = baton_kopru.mesajlari_oku(
        db_path,
        alici="gemini:steer_t",
        sadece_okunmamis=True,
        okundu_isaretle=False,
        okuyucu="gemini:steer_t",
    )
    unread_ids = {m["id"] for m in unread}
    assert reg_msg["id"] in unread_ids
    assert reg_msg2["id"] in unread_ids
    assert steer_msg["id"] not in unread_ids


# ---------------------------------------------------------------------------
# 2. bekci: malformed stream-json, crash cleanup, and dogrulama pgid kill
# ---------------------------------------------------------------------------
def test_bekci_malformed_stream_json_and_crash_cleanup(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    # (a) Malformed stream-json lines must not crash bekci or leak agy
    fake_agy = tmp_path / "fake_malformed_agy.py"
    fake_agy.write_text(
        """#!/usr/bin/env python3
import json, sys
if len(sys.argv) >= 2 and sys.argv[1] == "models":
    print("gemini-4-neon-xhigh\\tGemini 4 Neon (XHigh)")
    sys.exit(0)
print(json.dumps("hello"), flush=True)
print(json.dumps(None), flush=True)
print(json.dumps([1, 2, 3]), flush=True)
print("not even json {", flush=True)
print(json.dumps({"event": "init", "conversation_id": "conv-mal-1"}), flush=True)
print(json.dumps({"event": "step_update", "step_update": None}), flush=True)
print(json.dumps({"event": "step_update", "step_update": "oops"}), flush=True)
print(json.dumps({
    "event": "step_update",
    "step_update": {
        "step_index": 1,
        "tool_name": 12345,
        "tool_info": {"parameters": None},
        "usage": {"input_tokens": "NaN", "output_tokens": True, "total_tokens": "bad"},
    },
}), flush=True)
print(json.dumps({
    "event": "step_update",
    "step_update": {
        "step_index": 2,
        "tool_name": "read_file",
        "tool_info": {"parameters": {"Path": "/tmp/foo.py"}},
        "usage": {"input_tokens": 40, "output_tokens": 10},
    },
}), flush=True)
print(json.dumps({"event": "result", "result": None}), flush=True)
print(json.dumps({
    "event": "result",
    "result": {
        "conversation_id": "conv-mal-1",
        "status": "SUCCESS",
        "response": json.dumps({
            "ozet": "survived_malformed",
            "degisen_dosyalar": [],
            "calistirilan_testler": [],
            "acik_konular": [],
            "basarili": True,
        }),
        "duration_seconds": "not-a-float",
        "usage": {"input_tokens": 60, "output_tokens": 30, "total_tokens": "NaN"},
    },
}), flush=True)
""",
        encoding="utf-8",
    )
    fake_agy.chmod(fake_agy.stat().st_mode | stat.S_IEXEC)

    env, state_dir, _ = _base_env(tmp_path / "mal", str(fake_agy))
    r = _run_cli(["baslat", "mal_t", "-m", "parse test", "--bekle"], env=env)
    assert r.returncode == 0, r.stderr
    meta = ortam.load_meta(str(state_dir / "mal_t"))
    assert meta is not None
    assert meta["durum"] == "bitti"
    assert not ortam.is_pid_alive(meta.get("pid"))
    if os.path.isdir("/proc"):
        assert isinstance(meta.get("pid_starttime"), int) and meta["pid_starttime"] > 0
        assert isinstance(meta.get("bekci_starttime"), int) and meta["bekci_starttime"] > 0
    assert meta["token_toplami"]["total_tokens"] == 90

    # (b) Unexpected exception in run_bekci terminates agy group, cancels questions, persists durum="hata"
    crash_state = tmp_path / "crash_state"
    crash_tdir = crash_state / "crash_t"
    crash_tdir.mkdir(parents=True)
    sleep_agy = tmp_path / "sleep_agy.py"
    sleep_agy.write_text(
        """#!/usr/bin/env python3
import json, sys, time
if len(sys.argv) >= 2 and sys.argv[1] == "models":
    print("gemini-4-neon-xhigh\\tGemini 4 Neon (XHigh)")
    sys.exit(0)
print(json.dumps({"event": "init", "conversation_id": "c-crash"}), flush=True)
print(json.dumps({
    "event": "step_update",
    "step_update": {"step_index": 1, "tool_name": "write_file", "tool_info": {"parameters": {"Path": "/tmp/x.py"}}},
}), flush=True)
time.sleep(30)
""",
        encoding="utf-8",
    )
    sleep_agy.chmod(sleep_agy.stat().st_mode | stat.S_IEXEC)
    ortam.save_meta(
        str(crash_tdir),
        {
            "etiket": "crash_t",
            "durum": "calisiyor",
            "tur": 1,
            "turler": [],
            "yaz": [],
            "oku": [],
            "model": "neon",
            "serbest_cikti": True,
        },
    )
    db_crash = baton_kopru.get_kopru_db_path(str(crash_state))
    baton_kopru.soru_ac(db_crash, etiket="crash_t", soru="Are you there?")

    monkeypatch.setenv("AJAN_DIZIN", str(crash_state))
    monkeypatch.setenv("AJAN_AGY", str(sleep_agy))

    def _boom(_tool_name: str) -> bool:
        raise RuntimeError("boom-inside-bekci")

    monkeypatch.setattr(rapor, "is_write_tool", _boom)
    with pytest.raises(SystemExit) as exc:
        bekci.run_bekci("crash_t")
    assert exc.value.code == 1

    crash_meta = ortam.load_meta(str(crash_tdir))
    assert crash_meta is not None
    assert crash_meta["durum"] == "hata"
    assert "boom-inside-bekci" in str(crash_meta.get("hata") or "")
    assert not ortam.is_pid_alive(crash_meta.get("pid"))
    assert baton_kopru.bekleyen_sorulari_getir(db_crash, etiket="crash_t") == []
    monkeypatch.undo()

    # (b2) Pre-cancelled task aborts before Popen without spawning agy
    pre_state = tmp_path / "pre_cancel_state"
    pre_tdir = pre_state / "pre_cancel_t"
    pre_tdir.mkdir(parents=True)
    marker = tmp_path / "should_not_spawn.flag"
    canary_agy = tmp_path / "canary_agy.py"
    canary_agy.write_text(
        f"""#!/usr/bin/env python3
import sys
if len(sys.argv) >= 2 and sys.argv[1] == "models":
    print("gemini-4-neon-xhigh\\tGemini 4 Neon (XHigh)")
    sys.exit(0)
open({repr(str(marker))}, "w", encoding="utf-8").write("spawned")
""",
        encoding="utf-8",
    )
    canary_agy.chmod(canary_agy.stat().st_mode | stat.S_IEXEC)
    ortam.save_meta(
        str(pre_tdir),
        {
            "etiket": "pre_cancel_t",
            "durum": "iptal",
            "tur": 1,
            "turler": [],
            "yaz": [],
            "oku": [],
            "model": "neon",
            "serbest_cikti": True,
        },
    )
    monkeypatch.setenv("AJAN_DIZIN", str(pre_state))
    monkeypatch.setenv("AJAN_AGY", str(canary_agy))
    with pytest.raises(SystemExit) as exc_pre:
        bekci.run_bekci("pre_cancel_t")
    assert exc_pre.value.code == 0
    assert not marker.exists()
    monkeypatch.undo()

    # (c) run_dogrulama_komut kills grandchild process group on timeout
    gc_pid_file = tmp_path / "gc.pid"
    cmd = (
        f'{sys.executable} -c '
        f'"import os, subprocess, sys, time; '
        f'p = subprocess.Popen([sys.executable, \'-c\', \'import time; time.sleep(30)\']); '
        f'open({repr(str(gc_pid_file))}, \'w\').write(str(p.pid)); '
        f'print(\'started\', flush=True); p.wait()"'
    )
    rc, out = bekci.run_dogrulama_komut(cmd, zaman_asimi=0.5)
    assert rc == 124
    assert "started" in out
    assert gc_pid_file.is_file()
    gc_pid = int(gc_pid_file.read_text(encoding="utf-8").strip())
    deadline = time.time() + 2.0
    while ortam.is_pid_alive(gc_pid) and time.time() < deadline:
        time.sleep(0.05)
    assert not ortam.is_pid_alive(gc_pid), f"Grandchild PID {gc_pid} leaked after timeout"


# ---------------------------------------------------------------------------
# 3. ortam: update_meta, is_pid_alive, starttime, idle_seconds, validate_etiket
# ---------------------------------------------------------------------------
def test_ortam_update_meta_pid_starttime_idle_and_etiket(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    # (a) update_meta preserves durum="iptal"
    tdir = tmp_path / "task_meta"
    tdir.mkdir()
    ortam.save_meta(str(tdir), {"etiket": "task_meta", "durum": "iptal", "tur": 1})

    def _try_overwrite(m: dict[str, Any]) -> None:
        m["durum"] = "bitti"
        m["son_adim"] = "done"

    updated = ortam.update_meta(str(tdir), _try_overwrite, preserve_cancelled=True)
    assert updated is not None
    assert updated["durum"] == "iptal"
    assert updated["son_adim"] == "done"
    assert ortam.load_meta(str(tdir))["durum"] == "iptal"

    # _append_dogrulama_record uses update_meta and keeps durum="iptal"
    mem_meta = {"etiket": "task_meta", "durum": "bitti", "dogrulama": []}
    ortam._append_dogrulama_record(str(tdir), mem_meta, 1, "pytest", 0, "ok")
    disk_meta = ortam.load_meta(str(tdir))
    assert disk_meta is not None
    assert disk_meta["durum"] == "iptal"
    assert len(disk_meta["dogrulama"]) == 1

    # Missing dir returns None without creating it
    missing_dir = tmp_path / "does_not_exist"
    assert ortam.update_meta(str(missing_dir), lambda m: None) is None
    assert not missing_dir.exists()

    # (b) is_pid_alive returns False on PermissionError
    orig_kill = os.kill

    def _raise_perm(_pid: int, _sig: int) -> None:
        raise PermissionError("Operation not permitted")

    monkeypatch.setattr(os, "kill", _raise_perm)
    assert ortam.is_pid_alive(123456) is False
    monkeypatch.setattr(os, "kill", orig_kill)

    # (c) _read_proc_starttime & gorev_canli starttime verification
    if os.path.isdir("/proc"):
        my_pid = os.getpid()
        my_st = ortam._read_proc_starttime(my_pid)
        assert isinstance(my_st, int) and my_st > 0
        assert ortam.gorev_canli({"pid": my_pid, "pid_starttime": my_st}) is True
        assert ortam.gorev_canli({"pid": my_pid, "pid_starttime": my_st + 12345}) is False
        assert ortam.gorev_canli({"bekci_pid": my_pid, "bekci_starttime": my_st + 12345}) is False

    # Spaces & parentheses in /proc/<pid>/stat comm field (works on macOS too)
    fake_fields = ["S"] + [str(i) for i in range(4, 22)] + ["987654321", "0"]
    fake_stat = f"4242 (weird (proc) name) {' '.join(fake_fields)}\n"
    orig_open = open
    orig_isdir = os.path.isdir

    def _fake_open(path: Any, *args: Any, **kwargs: Any) -> Any:
        if str(path) == "/proc/4242/stat":
            return io.StringIO(fake_stat)
        return orig_open(path, *args, **kwargs)

    monkeypatch.setattr(
        ortam.os.path,
        "isdir",
        lambda p: True if str(p) == "/proc" else orig_isdir(p),
    )
    monkeypatch.setattr("builtins.open", _fake_open)
    assert ortam._read_proc_starttime(4242) == 987654321
    monkeypatch.undo()

    # (d) get_task_idle_seconds on tur=2 uses max(baslangic_zamani, olaylar.jsonl, hata.log)
    tdir2 = tmp_path / "task_round2"
    tdir2.mkdir()
    olaylar = tdir2 / "olaylar.jsonl"
    olaylar.write_text('{"event":"init"}\n', encoding="utf-8")
    old_ts = time.time() - 3600.0
    os.utime(olaylar, (old_ts, old_ts))

    meta_r2 = {
        "etiket": "task_round2",
        "durum": "calisiyor",
        "pid": os.getpid(),
        "tur": 2,
        "baslangic_zamani": datetime.now().isoformat(),
    }
    idle_r2 = ortam.get_task_idle_seconds(str(tdir2), meta_r2)
    assert idle_r2 is not None and idle_r2 < 5.0
    stalled, _ = ortam.is_task_stalled(str(tdir2), meta_r2, threshold_s=60.0)
    assert stalled is False

    # Also updates from non-empty hata.log mtime when baslangic_zamani & olaylar are old
    meta_r2["baslangic_zamani"] = datetime.fromtimestamp(old_ts).isoformat()
    hata_log = tdir2 / "hata.log"
    hata_log.write_text("INFO: active stderr\n", encoding="utf-8")
    idle_hata = ortam.get_task_idle_seconds(str(tdir2), meta_r2)
    assert idle_hata is not None and idle_hata < 5.0

    # (e) validate_etiket rejects leading hyphen (--help, -a) and leading punctuation
    st_root = tmp_path / "st_root"
    st_root.mkdir()
    for bad in ("--help", "-x", ".hidden", "_leading", "../escape", "", "a" * 65):
        with pytest.raises(ValueError):
            ortam.validate_etiket(bad, str(st_root))
    for good in ("a", "task-1", "A1_b.2-c", "z" * 64):
        assert ortam.validate_etiket(good, str(st_root)).endswith(good)


# ---------------------------------------------------------------------------
# 4. worktree: identity fallback, branch cleanup, conflicts, detached HEAD, strict dirty
# ---------------------------------------------------------------------------
def test_worktree_reliability_identity_cleanup_conflicts_detached_and_strict_dirty(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    # (a) git_dirty_files(strict=True) fails closed on error & apply_worktree refuses
    non_git = tmp_path / "not_a_repo"
    non_git.mkdir()
    assert worktree.git_dirty_files(str(non_git), strict=False) == []
    assert worktree.git_dirty_files(str(non_git), strict=True) is None

    repo_strict = _init_repo(tmp_path / "repo_strict")
    wt_strict_dir = str(tmp_path / "wt_strict")
    base_strict = worktree.git_head_sha(repo_strict)
    worktree.create_worktree(repo_strict, wt_strict_dir, "baton/strict-1")
    (tmp_path / "wt_strict" / "app.py").write_text("VALUE = 5\n", encoding="utf-8")
    meta_strict = {
        "etiket": "strict_t",
        "worktree_path": wt_strict_dir,
        "worktree_repo_root": repo_strict,
        "worktree_branch": "baton/strict-1",
        "git_base_sha": base_strict,
    }
    monkeypatch.setattr(worktree, "git_dirty_files", lambda r, strict=False: None if strict else [])
    res_strict = worktree.apply_worktree(meta_strict, str(tmp_path), yontem="patch")
    assert res_strict["ok"] is False
    assert (tmp_path / "repo_strict" / "app.py").read_text(encoding="utf-8") == "VALUE = 1\n"
    monkeypatch.undo()
    worktree.remove_worktree(repo_strict, wt_strict_dir, branch_name="baton/strict-1", force_delete_branch=True)

    # (b) apply_worktree merge succeeds in a repo with NO git user.name/user.email
    repo_noid = _init_repo(tmp_path / "repo_noid", configure_identity=False)
    base_noid = worktree.git_head_sha(repo_noid)
    wt_noid = str(tmp_path / "wt_noid")
    br_noid = worktree.make_worktree_branch_name(repo_noid, "noid", worktree.WORKTREE_AUTO)
    worktree.create_worktree(repo_noid, wt_noid, br_noid)
    (tmp_path / "wt_noid" / "app.py").write_text("VALUE = 100\n", encoding="utf-8")

    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    for k in ("GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL"):
        monkeypatch.delenv(k, raising=False)

    res_noid = worktree.apply_worktree(
        {
            "etiket": "noid",
            "worktree_path": wt_noid,
            "worktree_repo_root": repo_noid,
            "worktree_branch": br_noid,
            "git_base_sha": base_noid,
        },
        str(tmp_path),
        yontem="merge",
        temizle=True,
    )
    assert res_noid["ok"] is True, res_noid
    assert (tmp_path / "repo_noid" / "app.py").read_text(encoding="utf-8") == "VALUE = 100\n"
    assert not worktree._local_branch_exists(repo_noid, br_noid)
    monkeypatch.undo()

    # (c) squash + temizle=True deletes auto baton/ branch cleanly
    repo_sq = _init_repo(tmp_path / "repo_sq")
    base_sq = worktree.git_head_sha(repo_sq)
    wt_sq = str(tmp_path / "wt_sq")
    br_sq = worktree.make_worktree_branch_name(repo_sq, "sq_clean", worktree.WORKTREE_AUTO)
    worktree.create_worktree(repo_sq, wt_sq, br_sq)
    (tmp_path / "wt_sq" / "app.py").write_text("VALUE = 200\n", encoding="utf-8")
    res_sq = worktree.apply_worktree(
        {
            "etiket": "sq_clean",
            "worktree_path": wt_sq,
            "worktree_repo_root": repo_sq,
            "worktree_branch": br_sq,
            "git_base_sha": base_sq,
        },
        str(tmp_path),
        yontem="squash",
        temizle=True,
    )
    assert res_sq["ok"] is True and res_sq["cleaned"] is True
    assert not os.path.exists(wt_sq)
    assert not worktree._local_branch_exists(repo_sq, br_sq)
    assert (tmp_path / "repo_sq" / "app.py").read_text(encoding="utf-8") == "VALUE = 200\n"

    # (d) squash & patch conflict on diverged repo fail cleanly without dirtying repo
    repo_conf = _init_repo(tmp_path / "repo_conf")
    base_conf = worktree.git_head_sha(repo_conf)
    wt_conf = str(tmp_path / "wt_conf")
    br_conf = worktree.make_worktree_branch_name(repo_conf, "conf_t", worktree.WORKTREE_AUTO)
    worktree.create_worktree(repo_conf, wt_conf, br_conf)
    (tmp_path / "wt_conf" / "app.py").write_text("VALUE = 40\n", encoding="utf-8")
    (tmp_path / "wt_conf" / "new_in_wt.py").write_text("N = 1\n", encoding="utf-8")

    # Diverge main repo
    (tmp_path / "repo_conf" / "app.py").write_text("VALUE = 999\n", encoding="utf-8")
    subprocess.run(["git", "-C", repo_conf, "add", "app.py"], check=True)
    subprocess.run(["git", "-C", repo_conf, "commit", "-m", "diverge"], check=True, capture_output=True)

    meta_conf = {
        "etiket": "conf_t",
        "worktree_path": wt_conf,
        "worktree_repo_root": repo_conf,
        "worktree_branch": br_conf,
        "git_base_sha": base_conf,
    }
    res_patch_conf = worktree.apply_worktree(meta_conf, str(tmp_path), yontem="patch")
    assert res_patch_conf["ok"] is False
    assert res_patch_conf["error_key"] == "err_apply_conflict"
    assert worktree.git_dirty_files(repo_conf, strict=True) == []
    assert not (tmp_path / "repo_conf" / "new_in_wt.py").exists()

    res_sq_conf = worktree.apply_worktree(meta_conf, str(tmp_path), yontem="squash")
    assert res_sq_conf["ok"] is False
    assert res_sq_conf["error_key"] == "err_apply_conflict"
    assert worktree.git_dirty_files(repo_conf, strict=True) == []
    assert not (tmp_path / "repo_conf" / "new_in_wt.py").exists()
    assert not os.path.exists(os.path.join(repo_conf, ".git", "SQUASH_MSG"))
    worktree.remove_worktree(repo_conf, wt_conf, branch_name=br_conf, force_delete_branch=True)

    # (e) Detached HEAD commits in worktree are NOT silently lost
    repo_det = _init_repo(tmp_path / "repo_det")
    base_det = worktree.git_head_sha(repo_det)
    wt_det = str(tmp_path / "wt_det")
    br_det = worktree.make_worktree_branch_name(repo_det, "det_t", worktree.WORKTREE_AUTO)
    worktree.create_worktree(repo_det, wt_det, br_det)
    subprocess.run(["git", "-C", wt_det, "checkout", "--detach"], check=True, capture_output=True)
    (tmp_path / "wt_det" / "app.py").write_text("VALUE = 777\n", encoding="utf-8")
    subprocess.run(["git", "-C", wt_det, "add", "app.py"], check=True)
    subprocess.run(["git", "-C", wt_det, "commit", "-m", "detached agent commit"], check=True, capture_output=True)

    res_det = worktree.apply_worktree(
        {
            "etiket": "det_t",
            "worktree_path": wt_det,
            "worktree_repo_root": repo_det,
            "worktree_branch": br_det,
            "git_base_sha": base_det,
        },
        str(tmp_path),
        yontem="merge",
        temizle=True,
    )
    assert res_det["ok"] is True, res_det
    assert (tmp_path / "repo_det" / "app.py").read_text(encoding="utf-8") == "VALUE = 777\n"
    assert not worktree._local_branch_exists(repo_det, br_det)

    # (f) patch mode pre-validates untracked destinations & converts absolute in-wt symlink to relative
    repo_sym = _init_repo(tmp_path / "repo_sym")
    base_sym = worktree.git_head_sha(repo_sym)
    wt_sym = str(tmp_path / "wt_sym")
    br_sym = worktree.make_worktree_branch_name(repo_sym, "sym_rel", worktree.WORKTREE_AUTO)
    worktree.create_worktree(repo_sym, wt_sym, br_sym)
    (tmp_path / "wt_sym" / "app.py").write_text("VALUE = 888\n", encoding="utf-8")
    symlink_created = False
    try:
        os.symlink(os.path.join(wt_sym, "app.py"), os.path.join(wt_sym, "abs_link.py"))
        symlink_created = True
    except OSError:
        pass

    res_sym = worktree.apply_worktree(
        {
            "etiket": "sym_rel",
            "worktree_path": wt_sym,
            "worktree_repo_root": repo_sym,
            "worktree_branch": br_sym,
            "git_base_sha": base_sym,
        },
        str(tmp_path),
        yontem="patch",
        temizle=True,
    )
    assert res_sym["ok"] is True, res_sym
    assert not os.path.exists(wt_sym)
    if symlink_created:
        dst_link = os.path.join(repo_sym, "abs_link.py")
        assert os.path.islink(dst_link)
        assert not os.path.isabs(os.readlink(dst_link))
        assert os.path.isfile(dst_link)
        assert open(dst_link, encoding="utf-8").read() == "VALUE = 888\n"

    # Untracked destination whose parent is an existing file fails BEFORE git apply
    repo_anc = _init_repo(tmp_path / "repo_anc")
    base_anc = worktree.git_head_sha(repo_anc)
    wt_anc = str(tmp_path / "wt_anc")
    br_anc = worktree.make_worktree_branch_name(repo_anc, "anc_t", worktree.WORKTREE_AUTO)
    worktree.create_worktree(repo_anc, wt_anc, br_anc)
    (tmp_path / "wt_anc" / "app.py").write_text("VALUE = 321\n", encoding="utf-8")
    (tmp_path / "wt_anc" / "blocker").mkdir()
    (tmp_path / "wt_anc" / "blocker" / "file.txt").write_text("hi\n", encoding="utf-8")
    # Main repo commits a regular file at 'blocker'
    (tmp_path / "repo_anc" / "blocker").write_text("i am a file\n", encoding="utf-8")
    subprocess.run(["git", "-C", repo_anc, "add", "blocker"], check=True)
    subprocess.run(["git", "-C", repo_anc, "commit", "-m", "add blocker file"], check=True, capture_output=True)

    res_anc = worktree.apply_worktree(
        {
            "etiket": "anc_t",
            "worktree_path": wt_anc,
            "worktree_repo_root": repo_anc,
            "worktree_branch": br_anc,
            "git_base_sha": base_anc,
        },
        str(tmp_path),
        yontem="patch",
    )
    assert res_anc["ok"] is False
    assert (tmp_path / "repo_anc" / "app.py").read_text(encoding="utf-8") == "VALUE = 1\n"
    assert worktree.git_dirty_files(repo_anc, strict=True) == []
    worktree.remove_worktree(repo_anc, wt_anc, branch_name=br_anc, force_delete_branch=True)


# ---------------------------------------------------------------------------
# 5. toplu: stale meta, validation, transitive skip, multi-repo, server warn
# ---------------------------------------------------------------------------
def test_toplu_reliability_validation_stale_meta_transitive_skip_and_multirepo(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = tmp_path / "state"
    state.mkdir()

    # (a) validate_plan rejects external traversal, duplicate/invalid worktree branch, duplicate tag
    escape_dir = tmp_path / "escape"
    escape_dir.mkdir()
    (escape_dir / "meta.json").write_text(
        json.dumps({"etiket": "escape", "durum": "bitti"}), encoding="utf-8"
    )
    _, errs_esc, _ = toplu.validate_plan(
        {"gorevler": [{"etiket": "t1", "gorev": "x", "sonra": ["../escape"]}]},
        state_root=str(state),
    )
    assert errs_esc and any("invalid dependency" in e.lower() for e in errs_esc)

    _, errs_dup_br, _ = toplu.validate_plan(
        {
            "gorevler": [
                {"etiket": "t1", "gorev": "a", "worktree": "feat/shared"},
                {"etiket": "t2", "gorev": "b", "worktree": "feat/shared"},
            ]
        },
        state_root=str(state),
    )
    assert errs_dup_br and any("Duplicate worktree branch" in e for e in errs_dup_br)

    _, errs_bad_br, _ = toplu.validate_plan(
        {"gorevler": [{"etiket": "t1", "gorev": "a", "worktree": "bad..branch"}]},
        state_root=str(state),
    )
    assert errs_bad_br and any("invalid worktree branch" in e.lower() for e in errs_bad_br)

    _, errs_dup_tag, _ = toplu.validate_plan(
        {
            "gorevler": [
                {"etiket": "dup_t", "gorev": "a"},
                {"etiket": "dup_t", "gorev": "b"},
            ]
        },
        state_root=str(state),
    )
    assert errs_dup_tag and any("Duplicate task tag" in e for e in errs_dup_tag)

    # (b) baslat failure must NOT attribute stale bitti meta or preview old worktree
    repo1 = _init_repo(tmp_path / "repo1")
    repo2 = _init_repo(tmp_path / "repo2")
    calls_log = tmp_path / "toplu_agy_calls.log"
    fake_agy = tmp_path / "fake_toplu_agy.py"
    fake_agy.write_text(
        f"""#!/usr/bin/env python3
import json, os, re, sys
if len(sys.argv) >= 2 and sys.argv[1] == "models":
    print("gemini-4-neon-xhigh\\tGemini 4 Neon (XHigh)")
    sys.exit(0)
if len(sys.argv) >= 2 and sys.argv[1] == "server":
    sys.stderr.write("server unavailable\\n")
    sys.exit(1)
cwd = os.getcwd()
tag = os.path.basename(os.path.dirname(cwd))
with open({repr(str(calls_log))}, "a", encoding="utf-8") as cf:
    cf.write(tag + "\\n")
print(json.dumps({{"event": "init", "conversation_id": f"c-{{tag}}"}}), flush=True)
if tag == "task_a":
    print(json.dumps({{
        "event": "result",
        "result": {{
            "conversation_id": f"c-{{tag}}",
            "status": "ERROR",
            "response": "",
            "error": "task_a failed",
        }},
    }}), flush=True)
    sys.exit(1)
gmd = os.path.join(cwd, "GEMINI.md")
txt = open(gmd, encoding="utf-8").read() if os.path.isfile(gmd) else ""
m_wt = re.search(r"worktree:\\s*([^\\s(]+)", txt)
wt = m_wt.group(1) if m_wt else ""
if wt and os.path.isdir(wt):
    with open(os.path.join(wt, "shared.py"), "w", encoding="utf-8") as f:
        f.write(f"SHARED = '{{tag}}'\\n")
print(json.dumps({{
    "event": "result",
    "result": {{
        "conversation_id": f"c-{{tag}}",
        "status": "SUCCESS",
        "response": json.dumps({{
            "ozet": f"done {{tag}}",
            "degisen_dosyalar": [],
            "calistirilan_testler": [],
            "acik_konular": [],
            "basarili": True,
        }}),
        "duration_seconds": 0.1,
    }},
}}), flush=True)
""",
        encoding="utf-8",
    )
    fake_agy.chmod(fake_agy.stat().st_mode | stat.S_IEXEC)

    env, run_state, _ = _base_env(tmp_path / "run_env", str(fake_agy))
    for k, v in env.items():
        monkeypatch.setenv(k, v)

    # Pre-seed stale 'bitti' meta + real worktree with changes for 'stale_t'
    stale_wt = str(run_state / "stale_t" / "worktree")
    base1 = worktree.git_head_sha(repo1)
    worktree.create_worktree(repo1, stale_wt, "baton/stale-old")
    (run_state / "stale_t" / "worktree" / "app.py").write_text("VALUE = 555\n", encoding="utf-8")
    ortam.save_meta(
        str(run_state / "stale_t"),
        {
            "etiket": "stale_t",
            "durum": "bitti",
            "worktree_path": stale_wt,
            "worktree_repo_root": repo1,
            "worktree_branch": "baton/stale-old",
            "git_base_sha": base1,
        },
    )
    (run_state / "stale_t" / "rapor.json").write_text(
        json.dumps({"ozet": "old ok", "basarili": True}), encoding="utf-8"
    )

    # 'stale_t' asks for --yaz repo1 WITHOUT permission and gecici_izin=False -> baslat exits 2!
    stale_plan = tmp_path / "stale_plan.json"
    stale_plan.write_text(
        json.dumps(
            {
                "gorevler": [
                    {
                        "etiket": "stale_t",
                        "gorev": "should fail permission check",
                        "yaz": [repo1],
                        "gecici_izin": False,
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    res_stale = toplu.run_batch_plan(str(stale_plan), state_root=str(run_state))
    assert res_stale["ok"] is False
    st_info = res_stale["sonuclar"]["stale_t"]
    assert st_info["durum"] == "hata"
    assert st_info["basarili"] is False
    assert st_info["cikis_kodu"] == 2
    assert st_info["hata"]
    assert st_info["dosyalar"] == []
    assert "stale_t" not in res_stale["uygulama_onizleme"]
    worktree.remove_worktree(repo1, stale_wt, branch_name="baton/stale-old", force_delete_branch=True)

    # (c) Transitive skip A -> B -> C + multi-repo conflict key + server start warning
    plan_multi = tmp_path / "multi_plan.json"
    plan_multi.write_text(
        json.dumps(
            {
                "sunucu": True,
                "gorevler": [
                    {"etiket": "task_a", "gorev": "fail root", "oku": [repo1]},
                    {"etiket": "task_b", "gorev": "dep a", "oku": [repo1], "sonra": ["task_a"]},
                    {"etiket": "task_c", "gorev": "dep b", "oku": [repo1], "sonra": ["task_b"]},
                    {
                        "etiket": "r1_ok",
                        "gorev": "edit repo1",
                        "yaz": [repo1],
                        "worktree": True,
                        "gecici_izin": True,
                    },
                    {
                        "etiket": "r2_ok",
                        "gorev": "edit repo2",
                        "yaz": [repo2],
                        "worktree": True,
                        "gecici_izin": True,
                    },
                ],
            }
        ),
        encoding="utf-8",
    )
    res_multi = toplu.run_batch_plan(
        str(plan_multi), state_root=str(run_state), concurrency=3
    )
    assert res_multi["ok"] is False
    assert res_multi["uyarilar"] and any(
        "server" in w.lower() for w in res_multi["uyarilar"]
    )
    assert res_multi["sonuclar"]["task_a"]["basarili"] is False
    assert res_multi["sonuclar"]["task_b"]["durum"] == "atlandi"
    assert res_multi["sonuclar"]["task_b"]["basarisiz_bagimliliklar"] == ["task_a"]
    assert res_multi["sonuclar"]["task_c"]["durum"] == "atlandi"
    assert res_multi["sonuclar"]["task_c"]["basarisiz_bagimliliklar"] == ["task_b"]
    # agy must NEVER have been invoked for task_b or task_c
    invoked = calls_log.read_text(encoding="utf-8").splitlines()
    assert "task_a" in invoked
    assert "task_b" not in invoked
    assert "task_c" not in invoked
    # Both r1_ok and r2_ok edited shared.py in DIFFERENT repos -> ZERO file conflict!
    assert res_multi["sonuclar"]["r1_ok"]["basarili"] is True
    assert res_multi["sonuclar"]["r2_ok"]["basarili"] is True
    assert res_multi["dosya_cakismalari"] == {}
    assert "r1_ok" in res_multi["uygulama_onizleme"]
    assert "r2_ok" in res_multi["uygulama_onizleme"]
    assert "task_a" not in res_multi["uygulama_onizleme"]
