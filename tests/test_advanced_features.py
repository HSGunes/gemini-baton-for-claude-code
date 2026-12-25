"""Tests for baton uygula, denetle, .baton.json, error stats/stall detection, and --sonra."""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
import time
from typing import Any

import pytest

import ajan
from baton import denetle, ortam, yapilandirma

AJAN_PY = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "ajan.py"))


def _run_baton(
    args: list[str], env: dict[str, str], cwd: str | None = None
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, AJAN_PY, *args],
        env=env,
        cwd=cwd,
        capture_output=True,
        text=True,
        timeout=20.0,
    )


def _init_git_repo(repo_dir: Any) -> str:
    repo_dir.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", str(repo_dir)], check=True, capture_output=True)
    subprocess.run(
        ["git", "-C", str(repo_dir), "config", "user.email", "test@example.com"],
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "-C", str(repo_dir), "config", "user.name", "Test User"],
        check=True,
        capture_output=True,
    )
    (repo_dir / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    (repo_dir / "tests").mkdir(exist_ok=True)
    (repo_dir / "tests" / "test_app.py").write_text(
        "def test_ok():\n    assert 1 == 1\n    assert 2 == 2\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "-C", str(repo_dir), "add", "."], check=True, capture_output=True)
    subprocess.run(
        ["git", "-C", str(repo_dir), "commit", "-m", "init"],
        check=True,
        capture_output=True,
    )
    return str(repo_dir)


def _make_fake_agy(bin_dir: Any) -> tuple[str, str]:
    bin_dir.mkdir(parents=True, exist_ok=True)
    log_path = bin_dir / "agy_calls.log"
    script = bin_dir / "fake_agy_adv.py"
    script.write_text(
        f"""#!/usr/bin/env python3
import json, os, sys, time
if len(sys.argv) >= 2 and sys.argv[1] == "models":
    sys.stdout.write("gemini-4-neon-xhigh\\tGemini 4 Neon (XHigh)\\n")
    sys.exit(0)
with open({repr(str(log_path))}, "a", encoding="utf-8") as lf:
    lf.write(json.dumps({{"argv": sys.argv[1:], "cwd": os.getcwd()}}) + "\\n")
conv_id = "conv-adv-1"
print(json.dumps({{"event": "init", "conversation_id": conv_id, "init": {{"model": "test"}}}}), flush=True)
if os.environ.get("FAKE_SILENT_HANG") == "1":
    while True:
        time.sleep(0.5)
sleep_s = float(os.environ.get("FAKE_SLEEP_S", "0") or 0)
if sleep_s > 0:
    time.sleep(sleep_s)
if os.environ.get("FAKE_FAIL") == "1":
    print(json.dumps({{"event": "result", "result": {{"conversation_id": conv_id, "status": "ERROR", "response": "", "error": "boom"}}}}), flush=True)
    sys.exit(1)
edit_rel = os.environ.get("FAKE_EDIT_REL")
if edit_rel:
    add_dirs = [sys.argv[i + 1] for i, a in enumerate(sys.argv) if a == "--add-dir" and i + 1 < len(sys.argv)]
    if add_dirs:
        target = os.path.join(add_dirs[0], edit_rel)
        os.makedirs(os.path.dirname(target), exist_ok=True)
        with open(target, "w", encoding="utf-8") as f:
            f.write(os.environ.get("FAKE_EDIT_CONTENT", "VALUE = 2\\n"))
        print(json.dumps({{
            "event": "step_update",
            "step_update": {{
                "conversation_id": conv_id,
                "step_index": 1,
                "state": "DONE",
                "step_type": "tool",
                "tool_name": "write_file",
                "tool_info": {{"parameters": {{"Path": target}}}},
            }},
        }}), flush=True)
resp = json.dumps({{
    "ozet": os.environ.get("FAKE_SUMMARY", "done"),
    "degisen_dosyalar": [edit_rel] if edit_rel else [],
    "calistirilan_testler": [],
    "acik_konular": [],
    "basarili": True,
}})
print(json.dumps({{
    "event": "result",
    "result": {{
        "conversation_id": conv_id,
        "status": "SUCCESS",
        "response": resp,
        "duration_seconds": 0.2,
    }},
}}), flush=True)
""",
        encoding="utf-8",
    )
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    return str(script), str(log_path)


def _setup_env(
    tmp_path: Any, allow_rules: list[str] | None = None
) -> tuple[dict[str, str], Any, Any, str]:
    state_dir = tmp_path / "state"
    state_dir.mkdir(parents=True, exist_ok=True)
    settings_path = tmp_path / "settings.json"
    settings_path.write_text(
        json.dumps({"permissions": {"allow": allow_rules or []}}),
        encoding="utf-8",
    )
    agy_bin, log_path = _make_fake_agy(tmp_path / "bin")
    env = os.environ.copy()
    env.update(
        {
            "AJAN_DIZIN": str(state_dir),
            "AJAN_AYAR": str(settings_path),
            "AJAN_AGY": agy_bin,
            "AJAN_DIL": "tr",
            "AJAN_KOPRU": "0",
            "AJAN_YAPILANDIRMA": "0",
        }
    )
    return env, state_dir, settings_path, log_path


def test_baton_uygula_patch_merge_squash_dry_run_dirty_and_conflict(
    tmp_path: Any,
) -> None:
    repo = _init_git_repo(tmp_path / "repo")
    env, state_dir, _, _ = _setup_env(tmp_path / "env", allow_rules=[f"write_file({repo})"])

    # 1. patch apply + untracked file + dry-run
    env_edit = dict(env, FAKE_EDIT_REL="app.py", FAKE_EDIT_CONTENT="VALUE = 10\n")
    r = _run_baton(
        ["baslat", "wt_patch", "-m", "e", "--yaz", repo, "--worktree", "--bekle"],
        env=env_edit,
        cwd=repo,
    )
    assert r.returncode == 0, r.stderr
    meta = ajan.load_meta(str(state_dir / "wt_patch"))
    assert meta is not None
    wt_dir = meta["worktree_path"]
    with open(os.path.join(wt_dir, "extra.py"), "w", encoding="utf-8") as ef:
        ef.write("EXTRA = 1\n")

    # Dirty main repo must be refused cleanly
    (tmp_path / "repo" / "app.py").write_text("VALUE = 999\n", encoding="utf-8")
    r_dirty = _run_baton(["uygula", "wt_patch"], env=env)
    assert r_dirty.returncode == 1
    assert "kirli" in r_dirty.stderr.lower()
    (tmp_path / "repo" / "app.py").write_text("VALUE = 1\n", encoding="utf-8")

    # Dry run does not mutate main repo
    r_dry = _run_baton(["uygula", "wt_patch", "--onizle"], env=env)
    assert r_dry.returncode == 0, r_dry.stderr
    assert (tmp_path / "repo" / "app.py").read_text(encoding="utf-8") == "VALUE = 1\n"
    assert not (tmp_path / "repo" / "extra.py").exists()

    # Apply patch + cleanup worktree
    r_app = _run_baton(["uygula", "wt_patch", "--temizle"], env=env)
    assert r_app.returncode == 0, r_app.stderr
    assert (tmp_path / "repo" / "app.py").read_text(encoding="utf-8") == "VALUE = 10\n"
    assert (tmp_path / "repo" / "extra.py").read_text(encoding="utf-8") == "EXTRA = 1\n"
    assert not os.path.exists(wt_dir)

    # Restore clean repo for merge test
    subprocess.run(["git", "-C", repo, "checkout", "--", "app.py"], check=True)
    os.unlink(tmp_path / "repo" / "extra.py")

    # 2. merge apply
    env_m = dict(env, FAKE_EDIT_REL="app.py", FAKE_EDIT_CONTENT="VALUE = 20\n")
    assert _run_baton(
        ["baslat", "wt_merge", "-m", "m", "--yaz", repo, "--worktree", "feat/m", "--bekle"],
        env=env_m,
        cwd=repo,
    ).returncode == 0
    r_merge = _run_baton(["uygula", "wt_merge", "--yontem", "merge", "--temizle"], env=env)
    assert r_merge.returncode == 0, r_merge.stderr
    assert (tmp_path / "repo" / "app.py").read_text(encoding="utf-8") == "VALUE = 20\n"
    log_out = subprocess.run(
        ["git", "-C", repo, "log", "-1", "--pretty=%s"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert "feat/m" in log_out

    # 3. squash apply
    env_s = dict(env, FAKE_EDIT_REL="app.py", FAKE_EDIT_CONTENT="VALUE = 30\n")
    assert _run_baton(
        ["baslat", "wt_squash", "-m", "s", "--yaz", repo, "--worktree", "feat/s", "--bekle"],
        env=env_s,
        cwd=repo,
    ).returncode == 0
    r_sq = _run_baton(["apply", "wt_squash", "--method", "squash"], env=env)
    assert r_sq.returncode == 0, r_sq.stderr
    assert (tmp_path / "repo" / "app.py").read_text(encoding="utf-8") == "VALUE = 30\n"
    subprocess.run(["git", "-C", repo, "reset", "--hard", "HEAD"], check=True)

    # 4. conflict leaves main repo clean
    env_c = dict(env, FAKE_EDIT_REL="app.py", FAKE_EDIT_CONTENT="VALUE = 40\n")
    assert _run_baton(
        ["baslat", "wt_conf", "-m", "c", "--yaz", repo, "--worktree", "feat/c", "--bekle"],
        env=env_c,
        cwd=repo,
    ).returncode == 0
    (tmp_path / "repo" / "app.py").write_text("VALUE = 99\n", encoding="utf-8")
    subprocess.run(["git", "-C", repo, "add", "app.py"], check=True)
    subprocess.run(["git", "-C", repo, "commit", "-m", "diverge"], check=True)

    r_conf = _run_baton(["uygula", "wt_conf", "--yontem", "merge"], env=env)
    assert r_conf.returncode == 1
    assert "çakışma" in r_conf.stderr.lower()
    st_after = subprocess.run(
        ["git", "-C", repo, "status", "--porcelain"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert st_after.strip() == ""


def test_baton_denetle_and_diff_audit(tmp_path: Any) -> None:
    repo = _init_git_repo(tmp_path / "repo")
    env, state_dir, _, _ = _setup_env(tmp_path / "env", allow_rules=[f"write_file({repo})"])

    # Synthetic diff with relaxed test, skip, deletion, secret, and out-of-scope file
    fake_secret = "AKIA" + "1234567890ABCDEF"
    diff_text = (
        "diff --git a/tests/test_app.py b/tests/test_app.py\n"
        "--- a/tests/test_app.py\n"
        "+++ b/tests/test_app.py\n"
        "@@ -1,3 +1,3 @@\n"
        " def test_ok():\n"
        "-    assert 1 == 1\n"
        "+    pytest.mark.skip('later')\n"
        "diff --git a/old.py b/old.py\n"
        "deleted file mode 100644\n"
        "--- a/old.py\n"
        "+++ /dev/null\n"
        "diff --git a/secret.py b/secret.py\n"
        "--- /dev/null\n"
        "+++ b/secret.py\n"
        "@@ -0,0 +1 @@\n"
        f'+KEY = "{fake_secret}"\n'
    )
    meta = {
        "etiket": "aud_t",
        "yaz": [os.path.join(repo, "src")],
        "orijinal_yaz": [os.path.join(repo, "src")],
    }
    res = denetle.audit_task_diff(
        meta,
        {
            "is_worktree": False,
            "repo_root": repo,
            "files": ["tests/test_app.py", "old.py", "secret.py"],
            "diff": diff_text,
        },
    )
    types = {b["tur"] for b in res["bulgular"]}
    assert "test_gevsetme" in types
    assert "silinen_dosya" in types
    assert "olasi_gizli_anahtar" in types
    assert "kapsam_disi" in types
    assert res["temiz"] is False
    # Secret must be masked in finding messages
    assert all(fake_secret not in b["mesaj"] for b in res["bulgular"])

    # Read-only violation
    ro_res = denetle.audit_task_diff(
        {"etiket": "ro_t", "yaz": []},
        {"is_worktree": False, "repo_root": repo, "files": ["app.py"], "diff": ""},
    )
    assert any(b["tur"] == "salt_okunur_ihlali" for b in ro_res["bulgular"])

    # CLI integration: diff --denetle and denetle --siki
    env_e = dict(env, FAKE_EDIT_REL="tests/test_app.py", FAKE_EDIT_CONTENT="def test_ok():\n    pass\n")
    assert _run_baton(
        ["baslat", "aud_cli", "-m", "x", "--yaz", repo, "--worktree", "--bekle"],
        env=env_e,
        cwd=repo,
    ).returncode == 0
    r_dd = _run_baton(["diff", "aud_cli", "--denetle", "--json"], env=env)
    assert r_dd.returncode == 0
    payload = json.loads(r_dd.stdout)
    assert payload["denetim"]["temiz"] is False
    assert _run_baton(["denetle", "aud_cli", "--siki"], env=env).returncode == 1
    assert state_dir.exists()


def test_project_config_precedence_readonly_and_dogrula_fallback(
    tmp_path: Any,
) -> None:
    repo = _init_git_repo(tmp_path / "cfg_repo")
    cfg_file = tmp_path / "cfg_repo" / ".baton.json"
    verify_ok = f'{sys.executable} -c "import os; assert os.path.isfile(\'app.py\')"'
    cfg_file.write_text(
        json.dumps(
            {
                "model": "flash",
                "effort": "low",
                "yaz": ["."],
                "worktree": True,
                "ek_kural": "Keep functions small.",
                "dogrulama_komutu": verify_ok,
            }
        ),
        encoding="utf-8",
    )

    env, state_dir, _, log_path = _setup_env(tmp_path / "cfg_env", allow_rules=[])
    env.pop("AJAN_YAPILANDIRMA", None)

    # 1. Missing permission on .baton.json yaz still stops with exit 2
    r_perm = _run_baton(["baslat", "cfg_perm", "-m", "hi"], env=env, cwd=repo)
    assert r_perm.returncode == 2

    # Grant permission on repo
    settings_path = tmp_path / "cfg_env" / "settings.json"
    settings_path.write_text(
        json.dumps({"permissions": {"allow": [f"write_file({repo})"]}}),
        encoding="utf-8",
    )

    # 2. Read-only --oku MUST NOT inherit yaz from .baton.json
    r_ro = _run_baton(
        ["baslat", "cfg_ro", "-m", "inspect", "--oku", repo, "--worktree-yok", "--bekle"],
        env=env,
        cwd=repo,
    )
    assert r_ro.returncode == 0, r_ro.stderr
    meta_ro = ajan.load_meta(str(state_dir / "cfg_ro"))
    assert meta_ro is not None
    assert meta_ro["yaz"] == []
    assert meta_ro["worktree_path"] is None
    assert meta_ro["model"] == "flash"
    assert meta_ro["effort"] == "low"
    assert "Keep functions small." in (state_dir / "cfg_ro" / "GEMINI.md").read_text(encoding="utf-8")

    # 3. CLI --model overrides .baton.json; worktree inherited; dogrula runs without --test
    r_ov = _run_baton(
        ["baslat", "cfg_ov", "-m", "work", "--model", "neon-low", "--bekle"],
        env=env,
        cwd=repo,
    )
    assert r_ov.returncode == 0, r_ov.stderr
    meta_ov = ajan.load_meta(str(state_dir / "cfg_ov"))
    assert meta_ov is not None
    assert meta_ov["model"] == "neon-low"
    assert meta_ov["worktree_path"] is not None
    assert os.path.isdir(meta_ov["worktree_path"])

    r_ver = _run_baton(["dogrula", "cfg_ov"], env=env, cwd=repo)
    assert r_ver.returncode == 0, r_ver.stdout + r_ver.stderr
    assert "DOGRULANDI" in r_ver.stdout

    # Sanity: config helper rejects non-object JSON
    bad = tmp_path / "bad.json"
    bad.write_text("[1, 2]", encoding="utf-8")
    with pytest.raises(ValueError):
        yapilandirma.load_config_file(str(bad))
    assert os.path.isfile(log_path)


def test_istatistik_hatalar_stall_detection_and_idle_watchdog(
    tmp_path: Any,
) -> None:
    env, state_dir, _, _ = _setup_env(tmp_path / "st_env")

    def _seed(tag: str, meta: dict[str, Any]) -> None:
        tdir = state_dir / tag
        tdir.mkdir(parents=True, exist_ok=True)
        ajan.save_meta(str(tdir), meta)

    _seed("e1", {"etiket": "e1", "durum": "hata", "hata": "Invalid model xyz", "model": "bad"})
    _seed("e2", {"etiket": "e2", "durum": "hata", "hata": "Boş yanıt döndü", "model": "neon"})
    _seed("e3", {"etiket": "e3", "durum": "hata", "hata": "Hareketsizlik zaman aşımı (10s)", "model": "neon"})
    _seed("e4", {"etiket": "e4", "durum": "hata", "hata": "agy çıkış kodu: 2", "model": "flash"})

    r_st = _run_baton(["istatistik", "--hatalar", "--json"], env=env)
    assert r_st.returncode == 0
    st = json.loads(r_st.stdout)
    assert st["hata_kategorileri"]["model_kota"] == 1
    assert st["hata_kategorileri"]["bos_yanit"] == 1
    assert st["hata_kategorileri"]["zaman_asimi"] == 1
    assert st["hata_kategorileri"]["agy_cikis"] == 1
    assert len(st["son_hatalar"]) == 4

    r_txt = _run_baton(["istatistik", "--hatalar"], env=env)
    assert "Hata kategorileri" in r_txt.stdout
    assert "Son hatalar" in r_txt.stdout

    # Stall detection annotation & exemption
    live_dir = state_dir / "stalled_job"
    live_dir.mkdir(parents=True, exist_ok=True)
    old_iso = "2020-01-01T00:00:00"
    ajan.save_meta(
        str(live_dir),
        {
            "etiket": "stalled_job",
            "durum": "calisiyor",
            "pid": os.getpid(),
            "baslangic_zamani": old_iso,
            "son_adim": "read_file foo.py",
        },
    )
    stalled, idle_s = ortam.is_task_stalled(
        str(live_dir), ajan.load_meta(str(live_dir)) or {}, threshold_s=10.0
    )
    assert stalled is True and idle_s > 10.0

    r_dur = _run_baton(["durum", "stalled_job", "--json"], env=env)
    d_json = json.loads(r_dur.stdout)
    assert d_json["takili"] is True
    assert "TAKILI?" in d_json["son_adim"]

    r_dash = _run_baton(["izle", "--tumu", "--tek-kare"], env=env)
    assert "TAKILI?" in r_dash.stdout

    # Exempt background waiting
    bg_meta = ajan.load_meta(str(live_dir)) or {}
    bg_meta["son_adim"] = "arka plan görevi bekleniyor"
    ajan.save_meta(str(live_dir), bg_meta)
    assert ortam.is_task_stalled(str(live_dir), bg_meta, threshold_s=10.0)[0] is False

    # Idle watchdog terminates silent hanging fake agy
    env_hang = dict(env, FAKE_SILENT_HANG="1")
    r_hang = _run_baton(
        ["baslat", "hang_job", "-m", "hang", "--hareketsiz-sure", "0.4", "--bekle"],
        env=env_hang,
    )
    assert r_hang.returncode == 1
    meta_hang = ajan.load_meta(str(state_dir / "hang_job"))
    assert meta_hang is not None
    assert meta_hang["durum"] == "hata"
    assert "hareketsizlik" in str(meta_hang["hata"]).lower()


def test_sonra_dependencies_success_failure_validation_and_cancel(
    tmp_path: Any,
) -> None:
    env, state_dir, _, log_path = _setup_env(tmp_path / "dep_env")

    # Missing dep & self dep rejected
    assert _run_baton(["baslat", "x", "-m", "x", "--sonra", "x"], env=env).returncode == 1
    assert _run_baton(["baslat", "x", "-m", "x", "--sonra", "missing"], env=env).returncode == 1

    # Start A and B (brief sleep), then C --sonra A --sonra B
    env_a = dict(env, FAKE_SLEEP_S="0.4", FAKE_SUMMARY="Summary A")
    env_b = dict(env, FAKE_SLEEP_S="0.4", FAKE_SUMMARY="Summary B")
    assert _run_baton(["baslat", "dep_a", "-m", "A"], env=env_a).returncode == 0
    assert _run_baton(["baslat", "dep_b", "-m", "B"], env=env_b).returncode == 0
    r_c = _run_baton(
        ["baslat", "dep_c", "-m", "C", "--sonra", "dep_a", "--sonra", "dep_b"],
        env=env,
    )
    assert r_c.returncode == 0, r_c.stderr
    assert _run_baton(["bekle", "dep_c"], env=env).returncode == 0

    gem_c = (state_dir / "dep_c" / "GEMINI.md").read_text(encoding="utf-8")
    assert "dep_a: Summary A" in gem_c
    assert "dep_b: Summary B" in gem_c

    # Cycle detection
    ajan.save_meta(str(state_dir / "cyc_a"), {"etiket": "cyc_a", "durum": "calisiyor", "sonra": ["cyc_b"]})
    assert _run_baton(["baslat", "cyc_b", "-m", "b", "--sonra", "cyc_a"], env=env).returncode == 1

    # Failed prerequisite aborts dependent without invoking agy
    before_calls = sum(1 for ln in open(log_path, encoding="utf-8") if ln.strip())
    env_fail = dict(env, FAKE_SLEEP_S="0.3", FAKE_FAIL="1")
    assert _run_baton(["baslat", "dep_fail", "-m", "fail"], env=env_fail).returncode == 0
    assert _run_baton(["baslat", "dep_after_fail", "-m", "never", "--sonra", "dep_fail"], env=env).returncode == 0
    assert _run_baton(["bekle", "dep_after_fail"], env=env).returncode == 1
    meta_af = ajan.load_meta(str(state_dir / "dep_after_fail"))
    assert meta_af is not None
    assert meta_af["durum"] == "hata"
    assert "dep_fail" in str(meta_af["hata"])
    after_calls = sum(1 for ln in open(log_path, encoding="utf-8") if ln.strip())
    assert after_calls == before_calls + 1  # only dep_fail called agy

    # Cancel while waiting on dependency
    env_slow = dict(env, FAKE_SLEEP_S="3.0")
    assert _run_baton(["baslat", "dep_slow", "-m", "slow"], env=env_slow).returncode == 0
    assert _run_baton(["baslat", "dep_wait_cancel", "-m", "wait", "--sonra", "dep_slow"], env=env).returncode == 0
    deadline = time.monotonic() + 5.0
    ready = False
    while time.monotonic() < deadline:
        m_slow = ajan.load_meta(str(state_dir / "dep_slow")) or {}
        m_wait = ajan.load_meta(str(state_dir / "dep_wait_cancel")) or {}
        slow_pid = m_slow.get("pid")
        wait_pid = m_wait.get("pid") or m_wait.get("bekci_pid")
        if (
            isinstance(slow_pid, int)
            and ortam.is_pid_alive(slow_pid)
            and isinstance(wait_pid, int)
            and ortam.is_pid_alive(wait_pid)
        ):
            ready = True
            break
        time.sleep(0.02)
    assert ready, "Timed out waiting for dep_slow and dep_wait_cancel to become live"
    assert _run_baton(["iptal", "dep_wait_cancel"], env=env).returncode == 0
    _run_baton(["iptal", "dep_slow"], env=env)
    assert ajan.load_meta(str(state_dir / "dep_wait_cancel"))["durum"] == "iptal"
