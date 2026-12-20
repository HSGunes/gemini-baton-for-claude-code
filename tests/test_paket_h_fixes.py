"""Paket H testleri: P0/P1/P2 denetim düzeltmeleri ve Paket E/F/G kapsam tamamlama."""

from __future__ import annotations

import io
import json
import os
import stat
import subprocess
import sys
import threading
from typing import Any

import pytest

from baton import hooks, kota, toplu
import baton_kopru

AJAN_PY = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "ajan.py"))


def _init_repo(repo: Any) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-b", "main"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "t@example.com"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=repo, check=True)
    (repo / "app.py").write_text("X = 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)


def _make_fake_agy(path: Any, *, mode: str = "ok") -> str:
    path.write_text(
        f"""#!/usr/bin/env python3
import json, os, sys
if len(sys.argv) >= 2 and sys.argv[1] == "conversations":
    log = os.environ.get("FAKE_CONV_LOG", "")
    if log:
        with open(log, "a", encoding="utf-8") as f:
            f.write(json.dumps(sys.argv[1:]) + "\\n")
    if os.environ.get("FAKE_COMPACT_FAIL") == "1":
        sys.stderr.write("compact error\\n")
        sys.exit(1)
    sys.exit(0)
print(json.dumps({{"event": "init", "conversation_id": "conv-h-1", "init": {{"model": "test"}}}}), flush=True)
if {repr(mode)} == "no_total_tokens":
    print(json.dumps({{
        "event": "step_update",
        "step_update": {{
            "conversation_id": "conv-h-1",
            "step_index": 1,
            "state": "DONE",
            "step_type": "tool",
            "tool_name": "read_file",
            "usage": {{"input_tokens": 120, "output_tokens": 80}},
        }},
    }}), flush=True)
print(json.dumps({{
    "event": "result",
    "result": {{
        "conversation_id": "conv-h-1",
        "status": "SUCCESS",
        "response": json.dumps({{"ozet": "ok", "degisen_dosyalar": [], "calistirilan_testler": [], "acik_konular": [], "basarili": True}}),
        "duration_seconds": 0.1,
    }},
}}), flush=True)
""",
        encoding="utf-8",
    )
    path.chmod(path.stat().st_mode | stat.S_IEXEC)
    return str(path)


def test_toplu_p0_dogrulama_komutu_validation_and_concurrency_zero(tmp_path: Any) -> None:
    """P0: dogrulama_komutu tuple açmalı; geçersiz etiket / çift girdi / --es-zamanli 0 düzgün reddedilmeli."""
    state = tmp_path / "st"
    state.mkdir()
    settings = tmp_path / "settings.json"
    settings.write_text(json.dumps({"permissions": {"allow": []}}), encoding="utf-8")
    fake_agy = _make_fake_agy(tmp_path / "fake_agy.py")
    repo = tmp_path / "repo"
    _init_repo(repo)

    env = dict(os.environ)
    env["AJAN_DIZIN"] = str(state)
    env["AJAN_AYAR"] = str(settings)
    env["AJAN_AGY"] = fake_agy
    env["AJAN_DIL"] = "tr"
    env.pop("BATON_DEPTH", None)

    # 1. Geçersiz etiket ValueError fırlatmadan hatalar listesinde dönmeli
    bad_tag_plan = tmp_path / "bad_tag.json"
    bad_tag_plan.write_text(
        json.dumps({"gorevler": [{"etiket": "../evil", "gorev": "x"}]}),
        encoding="utf-8",
    )
    res_bad = toplu.run_batch_plan(str(bad_tag_plan), state_root=str(state))
    assert res_bad["ok"] is False and res_bad["hatalar"]

    # 2. Hem gorev hem gorev_dosya reddedilmeli
    gf = tmp_path / "task.md"
    gf.write_text("brief\n", encoding="utf-8")
    both_plan = tmp_path / "both.json"
    both_plan.write_text(
        json.dumps({"gorevler": [{"etiket": "t1", "gorev": "x", "gorev_dosya": str(gf)}]}),
        encoding="utf-8",
    )
    res_both = toplu.run_batch_plan(str(both_plan), state_root=str(state))
    assert res_both["ok"] is False and any("both" in e for e in res_both["hatalar"])

    # 3. --es-zamanli 0 reddedilmeli (sessizce 3'e dönmemeli)
    ok_plan = tmp_path / "ok.json"
    ok_plan.write_text(
        json.dumps(
            {
                "gorevler": [
                    {
                        "etiket": "t_v_pass",
                        "gorev": "pass",
                        "oku": [str(repo)],
                        "dogrulama_komutu": f"{sys.executable} -c 'print(1)'",
                    },
                    {
                        "etiket": "t_v_fail",
                        "gorev": "fail verify",
                        "oku": [str(repo)],
                        "dogrulama_komutu": f"{sys.executable} -c 'import sys; sys.exit(2)'",
                    },
                ]
            }
        ),
        encoding="utf-8",
    )
    r_zero = subprocess.run(
        [sys.executable, AJAN_PY, "toplu", str(ok_plan), "--es-zamanli", "0"],
        env=env,
        capture_output=True,
        text=True,
        timeout=15.0,
    )
    assert r_zero.returncode == 1

    # 4. P0: dogrulama_komutu başarılı görevde True, başarısızda False + dogrulama_cikti
    r_run = subprocess.run(
        [sys.executable, AJAN_PY, "toplu", str(ok_plan), "--json"],
        env=env,
        capture_output=True,
        text=True,
        timeout=30.0,
    )
    assert r_run.returncode == 1
    data = json.loads(r_run.stdout)
    assert data["sonuclar"]["t_v_pass"]["basarili"] is True
    assert data["sonuclar"]["t_v_pass"]["dogrulama_ok"] is True
    assert data["sonuclar"]["t_v_fail"]["basarili"] is False
    assert data["sonuclar"]["t_v_fail"]["dogrulama_ok"] is False


def test_mcp_tasks_cancel_authz_buffered_elicit_and_claude_danis_persist(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """MCP tasks/cancel rol yetkisi, _FdBufferedStream ardışık elicitation ve claude_danis oturum_kaydet."""
    state = tmp_path / "st"
    state.mkdir()
    db_path = baton_kopru.get_kopru_db_path(str(state))

    # 1. gemini rolü tasks/cancel reklamı yapmamalı ve çağrıyı reddetmeli
    init_g = baton_kopru.handle_mcp_request(
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
        db_path=db_path,
        rol="gemini",
        state_root=str(state),
    )
    assert init_g is not None
    assert "cancel" not in init_g["result"]["capabilities"]["tasks"]

    cancel_g = baton_kopru.handle_mcp_request(
        {"jsonrpc": "2.0", "id": 2, "method": "tasks/cancel", "params": {"taskId": "any"}},
        db_path=db_path,
        rol="gemini",
        state_root=str(state),
    )
    assert cancel_g is not None and cancel_g["error"]["code"] == -32602

    # 2. _FdBufferedStream: tek os.pipe yazımında ping + elicit yanıtı -> select 180s takılmamalı
    r_fd, w_fd = os.pipe()
    out_buf = io.StringIO()
    try:
        in_file = os.fdopen(r_fd, "rb", closefd=True)
        out_msgs: list[dict[str, Any]] = []
        elicit_seen = threading.Event()

        class _Out(io.StringIO):
            def write(self, s: str) -> int:
                for ln in s.splitlines():
                    if ln.strip():
                        m = json.loads(ln)
                        out_msgs.append(m)
                        if m.get("method") == "elicitation/create":
                            elicit_seen.set()
                return len(s)

        t = threading.Thread(
            target=baton_kopru.run_mcp_server,
            kwargs={
                "db_path": db_path,
                "rol": "gemini",
                "etiket": "el_t",
                "stdin": in_file,
                "stdout": _Out(),
                "state_root": str(state),
            },
            daemon=True,
        )
        t.start()
        os.write(
            w_fd,
            (
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": "initialize",
                        "params": {"capabilities": {"elicitation": {}}},
                    }
                )
                + "\n"
                + json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": 2,
                        "method": "tools/call",
                        "params": {
                            "name": "claude_sor",
                            "arguments": {"soru": "Onay?", "zaman_asimi": 5.0},
                        },
                    }
                )
                + "\n"
            ).encode("utf-8"),
        )
        assert elicit_seen.wait(timeout=3.0)
        el_id = next(m["id"] for m in out_msgs if m.get("method") == "elicitation/create")
        # Tek write() içinde önce ping sonra elicit yanıtı gönder (aynı 4KB buffer'a düşer!)
        os.write(
            w_fd,
            (
                json.dumps({"jsonrpc": "2.0", "id": 99, "method": "ping", "params": {}})
                + "\n"
                + json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": el_id,
                        "result": {"action": "accept", "content": {"yanit": "EVET_BUF"}},
                    }
                )
                + "\n"
            ).encode("utf-8"),
        )
        os.close(w_fd)
        w_fd = -1
        t.join(timeout=4.0)
        assert not t.is_alive()
        in_file.close()
        call_resp = next(m for m in out_msgs if m.get("id") == 2)
        assert call_resp["result"]["structuredContent"]["yanit"] == "EVET_BUF"
        assert any(m.get("id") == 99 for m in out_msgs)
    finally:
        if w_fd >= 0:
            os.close(w_fd)
        out_buf.close()

    # 3. claude_danis oturum_kaydet=True -> --no-session-persistence geçilmemeli
    cl_log = tmp_path / "cl.log"
    fake_cl = tmp_path / "fake_cl.py"
    fake_cl.write_text(
        f"""#!/usr/bin/env python3
import json, sys
with open({repr(str(cl_log))}, "a", encoding="utf-8") as f:
    f.write(json.dumps(sys.argv[1:]) + "\\n")
print(json.dumps({{"result": "PERSIST_OK", "session_id": "s-p1"}}))
""",
        encoding="utf-8",
    )
    fake_cl.chmod(fake_cl.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("AJAN_CLAUDE", str(fake_cl))
    monkeypatch.delenv("BATON_DEPTH", raising=False)

    r_p = baton_kopru.claude_danis_calistir(soru="Keep?", oturum_kaydet=True)
    assert r_p["basarili"] is True and r_p["oturum_kalici"] is True
    argv_p = json.loads(cl_log.read_text(encoding="utf-8").splitlines()[0])
    assert "--no-session-persistence" not in argv_p

    # _infer_cwd_and_add_dirs /private/tmp ayrık yolları ortak kabul etmemeli
    d_a = tmp_path / "a"
    d_b = tmp_path / "b"
    d_a.mkdir()
    d_b.mkdir()
    assert baton_kopru._infer_cwd_and_add_dirs([str(d_a), str(d_b)])[0] == os.path.realpath(str(tmp_path))


def test_hooks_security_traversal_stop_active_and_cli_subprocess(tmp_path: Any) -> None:
    """hooks.py path traversal & stop_hook_active koruması ve CLI hooks alt komutları."""
    state = tmp_path / "st"
    state.mkdir()
    repo = tmp_path / "repo"
    _init_repo(repo)
    (repo / "app.py").write_text("SECRET = 'AKIA1234567890ABCDEF'\n", encoding="utf-8")

    # Dış dizinde kötü niyetli meta.json (path traversal hedefi)
    outside = tmp_path / "evil_outside"
    outside.mkdir()
    (outside / "meta.json").write_text(
        json.dumps(
            {
                "etiket": "evil",
                "durum": "bitti",
                "yaz": [str(repo)],
                "git_repo_root": str(repo),
                "git_base_sha": subprocess.check_output(
                    ["git", "rev-parse", "HEAD"], cwd=repo, text=True
                ).strip(),
            }
        ),
        encoding="utf-8",
    )
    # Path traversal yoksayılmalı (exit 0)
    rc_trav, _, err_trav = hooks.run_hook_event(
        "subagent-stop",
        state_root=str(state),
        stdin_text=json.dumps({"tag": "../evil_outside"}),
    )
    assert rc_trav == 0 and err_trav == ""

    # Gerçek yüksek bulgulu görevde stop_hook_active=True sonsuz döngüyü önlemeli (exit 0)
    bad_t = state / "t_bad"
    bad_t.mkdir()
    (bad_t / "meta.json").write_text((outside / "meta.json").read_text(encoding="utf-8"), encoding="utf-8")
    rc_loop, _, _ = hooks.run_hook_event(
        "subagent-stop",
        state_root=str(state),
        stdin_text=json.dumps({"tag": "t_bad", "stop_hook_active": True}),
    )
    assert rc_loop == 0

    # CLI subprocess: baton hooks install -> status -> remove
    proj = tmp_path / "p_cli"
    proj.mkdir()
    env = dict(os.environ, AJAN_DIZIN=str(state), AJAN_DIL="tr")
    for sub in ("kur", "durum", "kaldir"):
        r = subprocess.run(
            [sys.executable, AJAN_PY, "hooks", sub, "--scope", "project", "--dizin", str(proj), "--json"],
            env=env,
            capture_output=True,
            text=True,
            timeout=15.0,
        )
        assert r.returncode == 0, r.stderr
        payload = json.loads(r.stdout)
        if sub == "durum":
            assert payload["all_installed"] is True


def test_durum_filters_incele_gorev_temizle_keep_agy_sikistir_errors_kota_min_and_bekci_tokens(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """durum --aktif/--son/--tumu, incele --gorev --rapor, temizle --agy-temizleme, sikistir hataları, kota min ve bekci total_tokens."""
    state = tmp_path / "st"
    state.mkdir()
    settings = tmp_path / "settings.json"
    settings.write_text(json.dumps({"permissions": {"allow": []}}), encoding="utf-8")
    conv_log = tmp_path / "conv.log"
    fake_agy = _make_fake_agy(tmp_path / "fake_agy.py", mode="no_total_tokens")
    repo = tmp_path / "repo"
    _init_repo(repo)

    env = dict(os.environ)
    env["AJAN_DIZIN"] = str(state)
    env["AJAN_AYAR"] = str(settings)
    env["AJAN_AGY"] = fake_agy
    env["AJAN_DIL"] = "tr"
    env["FAKE_CONV_LOG"] = str(conv_log)
    env.pop("BATON_DEPTH", None)

    # 1. total_tokens yoksa input+output toplamı kaydedilmeli
    r1 = subprocess.run(
        [sys.executable, AJAN_PY, "baslat", "tok_fb", "-m", "iş", "--yaz", str(repo), "--worktree", "--gecici-izin", "--bekle"],
        env=env,
        capture_output=True,
        text=True,
        timeout=25.0,
    )
    assert r1.returncode == 0, r1.stderr
    m1 = json.loads((state / "tok_fb" / "meta.json").read_text(encoding="utf-8"))
    assert m1["token_toplami"]["total_tokens"] == 200

    # Worktree içinde gerçek değişiklik yap ve baton incele --gorev tok_fb --rapor çalıştır
    wt_dir = state / "tok_fb" / "worktree"
    (wt_dir / "app.py").write_text("X = 99\n", encoding="utf-8")
    r_inc = subprocess.run(
        [sys.executable, AJAN_PY, "incele", "--gorev", "tok_fb", "--etiket", "rev_tok", "--rapor"],
        env=env,
        capture_output=True,
        text=True,
        timeout=25.0,
    )
    assert r_inc.returncode == 0, r_inc.stderr
    assert "ok" in r_inc.stdout

    # Arşiv klasörü oluştur ve durum --aktif / --son / --tumu doğrula
    arch = state / "tok_fb.20261220-120000"
    arch.mkdir()
    (arch / "meta.json").write_text(json.dumps({"etiket": "tok_fb", "durum": "bitti"}), encoding="utf-8")
    d_def = json.loads(
        subprocess.check_output([sys.executable, AJAN_PY, "durum", "--json"], env=env, text=True)
    )
    assert "tok_fb.20261220-120000" not in {item["etiket"] for item in d_def}
    d_all = json.loads(
        subprocess.check_output([sys.executable, AJAN_PY, "durum", "--tumu", "--json"], env=env, text=True)
    )
    assert "tok_fb.20261220-120000" in {item["etiket"] for item in d_all}
    d_son = json.loads(
        subprocess.check_output([sys.executable, AJAN_PY, "durum", "--son", "1", "--json"], env=env, text=True)
    )
    assert len(d_son) == 1

    # sikistir hata yolu (compact fail -> exit 1)
    r_cf = subprocess.run(
        [sys.executable, AJAN_PY, "sikistir", "tok_fb"],
        env=dict(env, FAKE_COMPACT_FAIL="1"),
        capture_output=True,
        text=True,
        timeout=15.0,
    )
    assert r_cf.returncode == 1

    # aktar A -> B, ardından A'yı tekrar baslatınca (arşiv) B'nin worktree yolu güncellenmeli
    r_ak = subprocess.run(
        [sys.executable, AJAN_PY, "aktar", "tok_fb", "--yeni-etiket", "tok_b", "--bekle"],
        env=env,
        capture_output=True,
        text=True,
        timeout=25.0,
    )
    assert r_ak.returncode == 0, r_ak.stderr
    r_re = subprocess.run(
        [sys.executable, AJAN_PY, "baslat", "tok_fb", "-m", "yeni", "--oku", str(repo), "--bekle"],
        env=env,
        capture_output=True,
        text=True,
        timeout=25.0,
    )
    assert r_re.returncode == 0, r_re.stderr
    mb = json.loads((state / "tok_b" / "meta.json").read_text(encoding="utf-8"))
    assert os.path.isdir(mb["worktree_path"])

    # temizle --gun 0 --agy-temizleme agy conversations clean çağırmamalı
    r_cl = subprocess.run(
        [sys.executable, AJAN_PY, "temizle", "--gun", "0", "--agy-temizleme"],
        env=env,
        capture_output=True,
        text=True,
        timeout=15.0,
    )
    assert r_cl.returncode == 0
    logged = conv_log.read_text(encoding="utf-8") if conv_log.exists() else ""
    assert "clean" not in logged

    # kota multi-group min + case-insensitive AJAN_KOTA_KAPALI=TRUE
    parsed = kota._parse_usage_payload(
        {
            "groups": [
                {"name": "Gemini Pro", "buckets": [{"window": "5h", "remaining_fraction": 0.04}]},
                {"name": "Gemini Flash", "buckets": [{"window": "5h", "remaining_fraction": 0.95}]},
            ]
        }
    )
    assert parsed is not None and parsed["gemini_5h"] == 0.04
    monkeypatch.setenv("AJAN_KOTA_KAPALI", "TRUE")
    assert kota.fetch_agy_quota(str(state), force=True) is None
