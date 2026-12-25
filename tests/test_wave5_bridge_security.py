"""Wave 5 security & bridge hardening tests (hooks, izinler, baton_kopru)."""

from __future__ import annotations

import io
import json
import os
import sqlite3
import stat
import subprocess
import sys
from typing import Any

import pytest

from baton import hooks, izinler
import baton_kopru


def _init_git_repo(repo: Any) -> str:
    repo.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["git", "init", "-b", "main"], cwd=repo, check=True, capture_output=True
    )
    subprocess.run(
        ["git", "config", "user.email", "test@example.com"], cwd=repo, check=True
    )
    subprocess.run(
        ["git", "config", "user.name", "Test"], cwd=repo, check=True
    )
    (repo / "app.py").write_text("X = 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(
        ["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True
    )
    return str(repo)


# ---------------------------------------------------------------------------
# 1. baton/hooks.py: gemini-pre-write fail-closed & gemini-stop pass/block
# ---------------------------------------------------------------------------
def test_gemini_pre_write_fail_closed_hardening(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """gemini-pre-write: >64KiB OOB, truncated, malformed/empty, missing path/meta, NUL, placeholder+real secret."""
    state = tmp_path / "st"
    state.mkdir()
    allowed_dir = tmp_path / "allowed"
    allowed_dir.mkdir()
    outside_dir = tmp_path / "outside"
    outside_dir.mkdir()

    t_rw = state / "rw_task"
    t_rw.mkdir()
    (t_rw / "meta.json").write_text(
        json.dumps(
            {"etiket": "rw_task", "durum": "calisiyor", "yaz": [str(allowed_dir)]}
        ),
        encoding="utf-8",
    )

    # 1. >64 KiB out-of-scope write read via sys.stdin MUST be parsed & blocked (no 64KiB truncation bypass)
    big_content = "A" * 100_000
    big_payload = json.dumps(
        {
            "tool_input": {
                "Path": str(outside_dir / "escape_big.py"),
                "Content": big_content,
            }
        }
    )
    assert len(big_payload) > 65536
    monkeypatch.setattr(sys, "stdin", io.StringIO(big_payload))
    rc_big, _, err_big = hooks.run_hook_event(
        "gemini-pre-write", state_root=str(state), etiket="rw_task"
    )
    assert rc_big == 2
    assert "outside --yaz scope" in err_big

    # 2. >max_bytes truncated stdin MUST fail closed
    monkeypatch.setattr(hooks, "_PRE_WRITE_STDIN_MAX_BYTES", 512)
    monkeypatch.setattr(
        sys,
        "stdin",
        io.StringIO(
            json.dumps(
                {
                    "tool_input": {
                        "Path": str(allowed_dir / "ok.py"),
                        "Content": "B" * 1024,
                    }
                }
            )
        ),
    )
    rc_trunc, _, err_trunc = hooks.run_hook_event(
        "gemini-pre-write", state_root=str(state), etiket="rw_task"
    )
    assert rc_trunc == 2
    assert "limit" in err_trunc.lower()
    monkeypatch.setattr(hooks, "_PRE_WRITE_STDIN_MAX_BYTES", 16 * 1024 * 1024)

    # 3. Malformed JSON, non-dict JSON, and empty stdin MUST fail closed
    for bad_in in ("{not valid json", "[1, 2, 3]", "", "   \n  "):
        rc_bad, _, _ = hooks.run_hook_event(
            "gemini-pre-write",
            state_root=str(state),
            etiket="rw_task",
            stdin_text=bad_in,
        )
        assert rc_bad == 2, f"Expected exit 2 for payload {bad_in!r}"

    # 4. Missing/unreadable meta when etiket supplied MUST fail closed
    rc_nometa, _, err_nometa = hooks.run_hook_event(
        "gemini-pre-write",
        state_root=str(state),
        etiket="missing_task",
        stdin_text=json.dumps(
            {"tool_input": {"Path": str(allowed_dir / "ok.py"), "Content": "x = 1"}}
        ),
    )
    assert rc_nometa == 2
    assert "missing" in err_nometa.lower()

    # 5. Empty / missing target_path MUST fail closed (both rw and ro tasks)
    t_ro = state / "ro_task"
    t_ro.mkdir()
    (t_ro / "meta.json").write_text(
        json.dumps({"etiket": "ro_task", "durum": "calisiyor", "yaz": []}),
        encoding="utf-8",
    )
    for tag in ("rw_task", "ro_task"):
        for payload_no_path in (
            json.dumps({"tool_input": {"Content": "x = 1"}}),
            json.dumps({"tool_input": {"Path": "   ", "Content": "x = 1"}}),
        ):
            rc_np, _, err_np = hooks.run_hook_event(
                "gemini-pre-write",
                state_root=str(state),
                etiket=tag,
                stdin_text=payload_no_path,
            )
            assert rc_np == 2
            assert "path" in err_np.lower()

    # 6. NUL byte in target_path MUST fail closed (never fall through to fail-open)
    rc_nul, _, err_nul = hooks.run_hook_event(
        "gemini-pre-write",
        state_root=str(state),
        etiket="rw_task",
        stdin_text=json.dumps(
            {
                "tool_input": {
                    "Path": f"{allowed_dir}/ok.py\x00/etc/passwd",
                    "Content": "x = 1",
                }
            }
        ),
    )
    assert rc_nul == 2
    assert "nul" in err_nul.lower() or "error" in err_nul.lower()

    # 7. Unexpected internal exception inside guard MUST fail closed (exit 2)
    def _boom(_a: str, _b: str) -> bool:
        raise RuntimeError("boom")

    monkeypatch.setattr(izinler, "path_covers", _boom)
    rc_err, _, err_exc = hooks.run_hook_event(
        "gemini-pre-write",
        state_root=str(state),
        etiket="rw_task",
        stdin_text=json.dumps(
            {"tool_input": {"Path": str(allowed_dir / "ok.py"), "Content": "x = 1"}}
        ),
    )
    assert rc_err == 2
    assert "boom" in err_exc
    monkeypatch.undo()

    # 8. Placeholder match BEFORE a real secret in the same payload MUST still block
    combined_secret = (
        "EXAMPLE = 'sk-example00000000000000000000'\n"
        "REAL = 'sk-liveProdSecretKey9876543210ABCDE'\n"
    )
    rc_sec, _, err_sec = hooks.run_hook_event(
        "gemini-pre-write",
        state_root=str(state),
        etiket="rw_task",
        stdin_text=json.dumps(
            {
                "tool_input": {
                    "Path": str(allowed_dir / "cfg.py"),
                    "Content": combined_secret,
                }
            }
        ),
    )
    assert rc_sec == 2
    assert "secret" in err_sec.lower()

    # 9. Placeholder-only payload inside allowed dir MUST pass
    rc_ph_only, _, _ = hooks.run_hook_event(
        "gemini-pre-write",
        state_root=str(state),
        etiket="rw_task",
        stdin_text=json.dumps(
            {
                "tool_input": {
                    "Path": str(allowed_dir / "cfg.py"),
                    "Content": "EXAMPLE = 'sk-example00000000000000000000'\n",
                }
            }
        ),
    )
    assert rc_ph_only == 0


def test_gemini_stop_hook_pass_and_block(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Direct hooks.run_hook_event('gemini-stop', ...) passes clean diff and blocks high-severity in strict mode."""
    repo = _init_git_repo(tmp_path / "repo")
    state = tmp_path / "st"
    tdir = state / "stop_t"
    tdir.mkdir(parents=True)
    (tdir / "meta.json").write_text(
        json.dumps(
            {
                "etiket": "stop_t",
                "durum": "calisiyor",
                "yaz": [repo],
                "orijinal_yaz": [repo],
                "worktree_path": repo,
                "git_repo_root": repo,
            }
        ),
        encoding="utf-8",
    )

    # Clean edit inside scope -> pass (0, no warnings)
    (tmp_path / "repo" / "app.py").write_text("X = 2\n", encoding="utf-8")
    monkeypatch.setenv("AJAN_GEMINI_STOP_STRICT", "1")
    rc_clean, _, err_clean = hooks.run_hook_event(
        "gemini-stop", state_root=str(state), etiket="stop_t"
    )
    assert rc_clean == 0
    assert err_clean == ""

    # High-severity secret added in diff -> advisory (0 + warning) by default, block (2) when STRICT=1
    (tmp_path / "repo" / "app.py").write_text(
        "AWS = 'AKIA1234567890ABCDEF'\n", encoding="utf-8"
    )
    monkeypatch.delenv("AJAN_GEMINI_STOP_STRICT", raising=False)
    rc_adv, _, err_adv = hooks.run_hook_event(
        "gemini-stop", state_root=str(state), etiket="stop_t"
    )
    assert rc_adv == 0
    assert "baton-guard:stop_t" in err_adv

    monkeypatch.setenv("AJAN_GEMINI_STOP_STRICT", "1")
    rc_blk, _, err_blk = hooks.run_hook_event(
        "gemini-stop", state_root=str(state), etiket="stop_t"
    )
    assert rc_blk == 2
    assert "baton-guard:stop_t" in err_blk


# ---------------------------------------------------------------------------
# 2. baton_kopru.py: claude_danis_calistir stdin=DEVNULL & flag injection
# ---------------------------------------------------------------------------
def test_claude_danis_stdin_devnull_and_flag_injection(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """claude_danis_calistir passes stdin=DEVNULL (no hang / parent stdin untouched) and rejects flag injection."""
    calls_log = tmp_path / "claude_calls.log"
    fake_claude = tmp_path / "fake_claude.py"
    fake_claude.write_text(
        f"""#!/usr/bin/env python3
import json, sys
stdin_data = sys.stdin.read()
with open({repr(str(calls_log))}, "a", encoding="utf-8") as f:
    f.write(json.dumps({{"argv": sys.argv[1:], "stdin_len": len(stdin_data)}}) + "\\n")
print(json.dumps({{"result": f"OK_STDIN_{{len(stdin_data)}}", "session_id": "s-1"}}))
""",
        encoding="utf-8",
    )
    fake_claude.chmod(fake_claude.stat().st_mode | stat.S_IEXEC)

    monkeypatch.setenv("AJAN_CLAUDE", str(fake_claude))
    monkeypatch.delenv("BATON_DEPTH", raising=False)

    # 1. Flag injection / whitespace / NUL rejection (must NOT spawn claude)
    bad_cases = [
        {"model": "-x"},
        {"model": "--dangerously-skip-permissions"},
        {"model": "sonnet --bad"},
        {"model": "sonnet\x00x"},
        {"effort": "-high"},
        {"fallback_model": "--bad-fb"},
        {"oturum_id": "--bad"},
        {"oturum_id": "abc def"},
        {"oturum_id": "abc\x00def"},
    ]
    for kwargs in bad_cases:
        res = baton_kopru.claude_danis_calistir(soru="Check", **kwargs)
        assert res["basarili"] is False, f"Should reject {kwargs}"
        assert res["oturum_id"] is None
        assert res["hata"]
    assert not calls_log.exists(), "Rejected calls must never invoke claude binary"

    # 2. Child script reads parent stdin inside a real subprocess pipe;
    #    claude_danis_calistir (both non-progress and progress_cb) must leave parent stdin untouched and not hang.
    runner = tmp_path / "parent_runner.py"
    repo_root = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
    runner.write_text(
        f"""import json, sys
sys.path.insert(0, {repr(repo_root)})
import baton_kopru

r1 = baton_kopru.claude_danis_calistir(soru="q1", zaman_asimi=5.0)
ticks = []
r2 = baton_kopru.claude_danis_calistir(
    soru="q2",
    zaman_asimi=5.0,
    progress_cb=lambda p, t, m: ticks.append(p),
    progress_interval=0.05,
)
parent_remaining = sys.stdin.read()
print(json.dumps({{"r1": r1["yanit"], "r2": r2["yanit"], "parent_stdin": parent_remaining}}))
""",
        encoding="utf-8",
    )
    env = dict(os.environ, AJAN_CLAUDE=str(fake_claude))
    env.pop("BATON_DEPTH", None)
    proc = subprocess.run(
        [sys.executable, str(runner)],
        input="KEEP_PARENT_STDIN_INTACT\n",
        env=env,
        capture_output=True,
        text=True,
        timeout=15.0,
    )
    assert proc.returncode == 0, proc.stderr
    out = json.loads(proc.stdout)
    assert out["r1"] == "OK_STDIN_0"
    assert out["r2"] == "OK_STDIN_0"
    assert out["parent_stdin"] == "KEEP_PARENT_STDIN_INTACT\n"


# ---------------------------------------------------------------------------
# 3. baton_kopru.py: dizin_listele sandbox escape & DoS hardening
# ---------------------------------------------------------------------------
def test_dizin_listele_sandbox_escape_and_dos_hardening(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """dizin_listele: no unscoped exposure on allow_elicitation, symlink escape skipped, NUL/empty scope blocked, MAX_SCAN cap."""
    state = tmp_path / "st"
    state.mkdir()
    db_path = str(state / "kopru.db")

    # 1. allow_elicitation=True at BATON_DEPTH>=1 with etiket="" MUST NOT expose dizin_listele
    monkeypatch.setenv("BATON_DEPTH", "1")
    monkeypatch.delenv("BATON_CANLI_KOORDINATOR", raising=False)
    tools_delegated = baton_kopru._build_mcp_tools(
        "gemini", etiket="", allow_elicitation=True
    )
    assert tools_delegated == []
    _, blocked_call = baton_kopru.handle_mcp_tool_call(
        "dizin_listele",
        {"dizin": str(tmp_path)},
        db_path=db_path,
        rol="gemini",
        etiket="",
        state_root=str(state),
        allow_elicitation=True,
    )
    assert blocked_call is True

    # Even at BATON_DEPTH=0 with etiket="", gemini MUST NOT get unscoped dizin_listele
    monkeypatch.setenv("BATON_DEPTH", "0")
    tools_top = baton_kopru._build_mcp_tools(
        "gemini", etiket="", allow_elicitation=True
    )
    assert "dizin_listele" not in {t["name"] for t in tools_top}
    assert "claude_sor" in {t["name"] for t in tools_top}

    # With etiket set, dizin_listele IS exposed
    monkeypatch.setenv("BATON_DEPTH", "1")
    tools_scoped = baton_kopru._build_mcp_tools(
        "gemini", etiket="t_sec", allow_elicitation=True
    )
    assert "dizin_listele" in {t["name"] for t in tools_scoped}

    # 2. File symlink pointing outside --oku & broken symlink MUST be skipped; in-scope symlink kept
    allowed = tmp_path / "allowed"
    allowed.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (allowed / "inside.txt").write_text("ok", encoding="utf-8")
    (outside / "secret.txt").write_text("secret", encoding="utf-8")
    (allowed / "escape_file.txt").symlink_to(outside / "secret.txt")
    (allowed / "broken_link.txt").symlink_to(allowed / "does_not_exist.txt")
    (allowed / "valid_link.txt").symlink_to(allowed / "inside.txt")
    (allowed / "escape_dir").symlink_to(outside)

    tdir = state / "t_sec"
    tdir.mkdir()
    (tdir / "meta.json").write_text(
        json.dumps(
            {"etiket": "t_sec", "durum": "calisiyor", "yaz": [], "oku": [str(allowed)]}
        ),
        encoding="utf-8",
    )

    res_list, is_err = baton_kopru.handle_mcp_tool_call(
        "dizin_listele",
        {},
        db_path=db_path,
        rol="gemini",
        etiket="t_sec",
        state_root=str(state),
    )
    assert is_err is False
    listed_names = {os.path.basename(p) for p in res_list["dosyalar"]}
    assert "inside.txt" in listed_names
    assert "valid_link.txt" in listed_names
    assert "escape_file.txt" not in listed_names
    assert "broken_link.txt" not in listed_names
    assert "secret.txt" not in listed_names

    # 3. NUL byte in dizin returns clean tool error dict (no ValueError crash)
    res_nul, err_nul = baton_kopru.handle_mcp_tool_call(
        "dizin_listele",
        {"dizin": f"{allowed}\x00/etc"},
        db_path=db_path,
        rol="gemini",
        etiket="t_sec",
        state_root=str(state),
    )
    assert err_nul is True
    assert res_nul.get("hata")

    # 4. Empty scope (yaz=[], oku=[]) fails closed
    t_empty = state / "t_empty"
    t_empty.mkdir()
    (t_empty / "meta.json").write_text(
        json.dumps({"etiket": "t_empty", "durum": "calisiyor", "yaz": [], "oku": []}),
        encoding="utf-8",
    )
    res_empty, err_empty = baton_kopru.handle_mcp_tool_call(
        "dizin_listele",
        {"dizin": str(allowed)},
        db_path=db_path,
        rol="gemini",
        etiket="t_empty",
        state_root=str(state),
    )
    assert err_empty is True
    assert res_empty.get("hata")

    # 5. MAX_SCAN cap sets kirpildi=True and terminates cleanly
    big_dir = tmp_path / "big_dir"
    big_dir.mkdir()
    for i in range(40):
        (big_dir / f"f_{i:03d}.txt").write_text("x", encoding="utf-8")
    t_big = state / "t_big"
    t_big.mkdir()
    (t_big / "meta.json").write_text(
        json.dumps(
            {"etiket": "t_big", "durum": "calisiyor", "yaz": [], "oku": [str(big_dir)]}
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(baton_kopru, "_DIZIN_LISTELE_MAX_SCAN", 15)
    res_cap = baton_kopru.dizin_listele_oku(
        str(state), etiket="t_big", desen="*.never_matches", limit=200
    )
    assert res_cap["hata"] is None
    assert res_cap["kirpildi"] is True
    assert res_cap["adet"] == 0


# ---------------------------------------------------------------------------
# 4. baton/izinler.py: session settings, empty write_file(), null allow, path_covers
# ---------------------------------------------------------------------------
def test_izinler_session_settings_and_edge_cases(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """build_session_settings preserves wt_yaz after stripping broad parent & unsandboxed; empty write_file() & null allow safe."""
    parent = tmp_path / "workspace"
    main_repo = parent / "repo"
    wt_yaz = parent / "wt_yaz"
    main_repo.mkdir(parents=True)
    wt_yaz.mkdir(parents=True)

    # 1. Broad write_file(/parent) + legacy unsandboxed(/parent/repo) with exclude_write_dirs=[main_repo]
    #    MUST strip both excluded rules AND still add write_file(wt_yaz)!
    settings = tmp_path / "settings.json"
    settings.write_text(
        json.dumps(
            {
                "permissions": {
                    "allow": [
                        f"write_file({parent})",
                        f"unsandboxed({main_repo})",
                        "command(pytest)",
                    ],
                    "deny": ["command(rm -rf)"],
                }
            }
        ),
        encoding="utf-8",
    )
    sess = izinler.build_session_settings(
        [str(wt_yaz)],
        ["pytest"],
        str(settings),
        exclude_write_dirs=[str(main_repo)],
    )
    allow = sess["permissions"]["allow"]
    assert f"write_file({parent})" not in allow
    assert f"unsandboxed({main_repo})" not in allow
    assert f"write_file({os.path.abspath(str(wt_yaz))})" in allow
    assert "command(pytest)" in allow
    assert sess["permissions"]["deny"] == ["command(rm -rf)"]

    # 2. Empty write_file() MUST NOT match CWD
    monkeypatch.chdir(main_repo)
    settings_empty = tmp_path / "settings_empty_rule.json"
    settings_empty.write_text(
        json.dumps({"permissions": {"allow": ["write_file()", "write_file(   )"]}}),
        encoding="utf-8",
    )
    missing = izinler.check_permissions([str(main_repo)], [], str(settings_empty))
    assert missing == [f"write_file({os.path.abspath(str(main_repo))})"]

    # 3. allow: null, permissions: null, and non-string entries MUST be handled safely
    for bad_data in (
        {"permissions": None},
        {"permissions": {"allow": None}},
        {"permissions": {"allow": [123, None, {"x": 1}, "write_file()"]}},
    ):
        p = tmp_path / "bad_allow.json"
        p.write_text(json.dumps(bad_data), encoding="utf-8")
        miss = izinler.check_permissions([str(wt_yaz)], ["pytest"], str(p))
        assert f"write_file({os.path.abspath(str(wt_yaz))})" in miss
        assert "command(pytest)" in miss

    # 4. path_covers rejects empty, whitespace, and NUL byte safely without raising
    assert izinler.path_covers("", str(wt_yaz)) is False
    assert izinler.path_covers("   ", str(wt_yaz)) is False
    assert izinler.path_covers(str(wt_yaz), "") is False
    assert izinler.path_covers(f"{wt_yaz}\x00x", str(wt_yaz)) is False
    assert izinler.path_covers(str(wt_yaz), f"{wt_yaz}/a\x00b") is False


# ---------------------------------------------------------------------------
# 5. baton_kopru.py: mesajlari_okundu_isaretle, kopru_temizle, read-only _db_conn, late JSON-RPC
# ---------------------------------------------------------------------------
def test_bridge_read_marking_purge_readonly_conn_and_late_jsonrpc(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """mesajlari_okundu_isaretle, kopru_temizle role-addressed purge, read-only _db_conn, and late JSON-RPC ignore."""
    db_path = str(tmp_path / "kopru.db")

    # 1. mesajlari_okundu_isaretle: safe no-op on empty list / missing db
    assert baton_kopru.mesajlari_okundu_isaretle(db_path, []) == 0
    assert baton_kopru.mesajlari_okundu_isaretle(db_path, [1, 2]) == 0

    m_direct = baton_kopru.mesaj_gonder(
        db_path, "claude", "gemini:t1", "direct msg"
    )
    m_role = baton_kopru.mesaj_gonder(db_path, "claude", "gemini", "role msg")
    m_bcast = baton_kopru.mesaj_gonder(db_path, "claude", "hepsi", "bcast msg")
    m_unread = baton_kopru.mesaj_gonder(db_path, "claude", "gemini", "still unread")

    # Mark direct + role + bcast read by gemini:t1
    cnt = baton_kopru.mesajlari_okundu_isaretle(
        db_path,
        [m_direct["id"], m_role["id"], m_bcast["id"]],
        okuyucu="gemini:t1",
    )
    assert cnt == 3
    # Idempotent second call returns 0
    assert (
        baton_kopru.mesajlari_okundu_isaretle(
            db_path,
            [m_direct["id"], m_role["id"], m_bcast["id"]],
            okuyucu="gemini:t1",
        )
        == 0
    )

    # gemini:t1 sees only m_unread; gemini:t2 still sees m_role, m_bcast, m_unread (NOT m_direct)
    t1_unread = baton_kopru.mesajlari_oku(
        db_path,
        alici=["gemini", "gemini:t1"],
        okuyucu="gemini:t1",
        sadece_okunmamis=True,
        okundu_isaretle=False,
    )
    assert [m["id"] for m in t1_unread] == [m_unread["id"]]

    t2_unread = baton_kopru.mesajlari_oku(
        db_path,
        alici=["gemini", "gemini:t2"],
        okuyucu="gemini:t2",
        sadece_okunmamis=True,
        okundu_isaretle=False,
    )
    assert {m["id"] for m in t2_unread} == {
        m_role["id"],
        m_bcast["id"],
        m_unread["id"],
    }

    # Direct message had okundu=1, while role & bcast stayed okundu=0 (tracked via mesaj_okuma)
    with sqlite3.connect(db_path) as conn:
        status_map = dict(
            conn.execute("SELECT id, okundu FROM mesajlar").fetchall()
        )
    assert status_map[m_direct["id"]] == 1
    assert status_map[m_role["id"]] == 0
    assert status_map[m_bcast["id"]] == 0

    # Empty okuyucu sets okundu=1 unconditionally on specified IDs
    m_any = baton_kopru.mesaj_gonder(db_path, "claude", "gemini", "any msg")
    assert baton_kopru.mesajlari_okundu_isaretle(db_path, [m_any["id"]]) == 1
    with sqlite3.connect(db_path) as conn:
        assert (
            conn.execute(
                "SELECT okundu FROM mesajlar WHERE id = ?", (m_any["id"],)
            ).fetchone()[0]
            == 1
        )

    # 2. kopru_temizle purges aged role-addressed (alici='gemini') messages read via mesaj_okuma,
    #    while preserving truly unread messages
    with sqlite3.connect(db_path) as conn:
        conn.execute("UPDATE mesajlar SET zaman = '2020-01-01T00:00:00'")
        conn.commit()
    purged = baton_kopru.kopru_temizle(db_path, gun=7)
    assert purged["mesaj"] == 4  # m_direct, m_role, m_bcast, m_any
    remaining = baton_kopru.mesajlari_oku(
        db_path, sadece_okunmamis=False, okundu_isaretle=False
    )
    assert [m["id"] for m in remaining] == [m_unread["id"]]

    # 3. Read-only _db_conn on initialized DB avoids write-locking (_enable_wal_safe/_ensure_schema skipped)
    baton_kopru._INITIALIZED_DBS.clear()

    def _no_write_init(*_args: Any, **_kwargs: Any) -> None:
        raise AssertionError("Read-only _db_conn must not invoke write init")

    monkeypatch.setattr(baton_kopru, "_enable_wal_safe", _no_write_init)
    monkeypatch.setattr(baton_kopru, "_ensure_schema", _no_write_init)

    # Hold an active write lock from a separate connection while doing a read-only open
    writer = sqlite3.connect(db_path, timeout=2.0, isolation_level=None)
    try:
        writer.execute("BEGIN IMMEDIATE")
        with baton_kopru._db_conn(db_path, write=False) as ro_conn:
            row = ro_conn.execute("SELECT COUNT(*) FROM mesajlar").fetchone()
            assert row[0] == 1
        # db_key was cached in _INITIALIZED_DBS
        st = os.stat(os.path.abspath(db_path))
        assert (os.path.abspath(db_path), st.st_ino) in baton_kopru._INITIALIZED_DBS
    finally:
        writer.execute("ROLLBACK")
        writer.close()

    # 4. Late JSON-RPC response frames (missing method, id + result/error) return None (not -32601)
    late_ok = baton_kopru.handle_mcp_request(
        {
            "jsonrpc": "2.0",
            "id": "elicit-1",
            "result": {"action": "accept", "content": {"yanit": "late"}},
        },
        db_path=db_path,
    )
    assert late_ok is None

    late_err = baton_kopru.handle_mcp_request(
        {
            "jsonrpc": "2.0",
            "id": "elicit-2",
            "error": {"code": -32000, "message": "timed out"},
        },
        db_path=db_path,
    )
    assert late_err is None

    # Genuine unknown method still returns -32601
    unknown = baton_kopru.handle_mcp_request(
        {"jsonrpc": "2.0", "id": 99, "method": "nonexistent/method"},
        db_path=db_path,
    )
    assert unknown is not None
    assert unknown["error"]["code"] == -32601
