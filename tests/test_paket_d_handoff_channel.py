"""Paket D testleri: baton aktar (oturum devri), --channel push ve MCP elicitation."""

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

import baton_kopru

AJAN_PY = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "ajan.py"))


def _setup_env(base_dir: Any) -> tuple[dict[str, str], Any, Any]:
    state_dir = base_dir / "state"
    settings_path = base_dir / "settings.json"
    state_dir.mkdir(parents=True, exist_ok=True)
    settings_path.write_text(
        json.dumps({"permissions": {"allow": []}}), encoding="utf-8"
    )

    fake_agy = base_dir / "fake_agy.py"
    fake_agy.write_text(
        """#!/usr/bin/env python3
import json, os, time
mode = os.environ.get("FAKE_AGY_MODE", "success")
print(json.dumps({"event": "init", "conversation_id": "conv-d-1", "init": {"model": "test"}}), flush=True)
if mode == "sleep":
    time.sleep(float(os.environ.get("FAKE_AGY_SLEEP", "10")))
if mode == "quota_fail":
    print(json.dumps({
        "event": "result",
        "result": {
            "conversation_id": "conv-d-1",
            "status": "ERROR",
            "error": "429 quota exhausted",
            "response": "",
            "duration_seconds": 0.1,
        },
    }), flush=True)
else:
    print(json.dumps({
        "event": "result",
        "result": {
            "conversation_id": "conv-d-1",
            "status": "SUCCESS",
            "response": json.dumps({
                "ozet": "Devam tamam",
                "degisen_dosyalar": ["app.py"],
                "calistirilan_testler": [],
                "acik_konular": ["edge case X"] if os.environ.get("FAKE_OPEN") == "1" else [],
                "basarili": True,
            }),
            "duration_seconds": 0.1,
        },
    }), flush=True)
""",
        encoding="utf-8",
    )
    fake_agy.chmod(fake_agy.stat().st_mode | stat.S_IEXEC)

    env = dict(os.environ)
    env["AJAN_DIZIN"] = str(state_dir)
    env["AJAN_AYAR"] = str(settings_path)
    env["AJAN_AGY"] = str(fake_agy)
    env["AJAN_DIL"] = "tr"
    for k in ("BATON_DEPTH", "BATON_CANLI_KOORDINATOR", "AJAN_KOPRU", "AJAN_KOPRU_DB"):
        env.pop(k, None)
    return env, state_dir, settings_path


def _run_baton(
    args: list[str], env: dict[str, str], cwd: Any = None, timeout: float = 20.0
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, AJAN_PY, *args],
        env=env,
        cwd=str(cwd) if cwd is not None else None,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )


def test_baton_aktar_handoff_and_worktree_inplace(tmp_path: Any) -> None:
    """baton aktar çalışan görevi reddetmeli; kota hatası veya worktree görevini temiz devretmeli."""
    env, state_dir, _ = _setup_env(tmp_path / "aktar")

    # 1. Çalışan görevi devretmek çıkış 1 vermeli
    env_sleep = dict(env, FAKE_AGY_MODE="sleep", FAKE_AGY_SLEEP="10")
    assert _run_baton(["baslat", "live_t", "-m", "Uzun iş"], env=env_sleep).returncode == 0
    r_run = _run_baton(["aktar", "live_t"], env=env)
    assert r_run.returncode == 1
    assert "hâlâ çalışıyor" in r_run.stderr
    _run_baton(["iptal", "live_t"], env=env)

    # 2. Quota hatasına düşen gerçek git worktree görevini başka modele devret
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-b", "main"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "t@example.com"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=repo, check=True)
    (repo / "app.py").write_text("x = 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)

    env_fail = dict(env, FAKE_AGY_MODE="quota_fail")
    r_src = _run_baton(
        ["baslat", "kota_g", "-m", "Özgün hedef: parser ekle", "--yaz", str(repo), "--worktree", "--gecici-izin", "--bekle"],
        env=env_fail,
    )
    assert r_src.returncode == 1

    # devir sırasında başka model seçip ek not ekle
    r_ho = _run_baton(
        ["handoff", "kota_g", "--model", "flash", "-m", "Kaldığın yerden devam et", "--bekle"],
        env=env,
    )
    assert r_ho.returncode == 0, r_ho.stderr
    new_dir = state_dir / "kota_g-devir"
    assert new_dir.is_dir()
    new_meta = json.loads((new_dir / "meta.json").read_text(encoding="utf-8"))
    assert new_meta["devir_kaynak"] == "kota_g"
    assert new_meta["model"] == "flash"
    # Worktree sahipliği ve ana depo izolasyonu yeni göreve aktarılmalı
    assert new_meta["worktree_path"] == str(state_dir / "kota_g" / "worktree")
    assert new_meta["worktree_repo_root"] is not None
    assert str(state_dir / "kota_g" / "worktree") in new_meta["yaz"]
    sess_cfg = json.loads((new_dir / "oturum_ayarlari.json").read_text(encoding="utf-8"))
    assert f"write_file({os.path.realpath(str(repo))})" not in sess_cfg["permissions"]["allow"]
    gmd = (new_dir / "GEMINI.md").read_text(encoding="utf-8")
    assert "429 quota exhausted" in gmd
    assert "Özgün hedef: parser ekle" in gmd
    assert "Kaldığın yerden devam et" in gmd


def test_mcp_channel_push_and_clean_shutdown(tmp_path: Any) -> None:
    """--channel yalnız açıkken experimental['claude/channel'] ilan etmeli ve olayları push etmeli."""
    state_dir = tmp_path / "chan"
    state_dir.mkdir()
    db_path = str(state_dir / "kopru.db")

    # 1. channel=False -> experimental yok
    r_off = baton_kopru.handle_mcp_request(
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
        db_path=db_path,
        rol="claude",
        state_root=str(state_dir),
        channel=False,
    )
    assert "experimental" not in r_off["result"]["capabilities"]

    # 2. channel=True -> experimental.claude/channel ilan edilir
    r_on = baton_kopru.handle_mcp_request(
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
        db_path=db_path,
        rol="claude",
        state_root=str(state_dir),
        channel=True,
    )
    assert "claude/channel" in r_on["result"]["capabilities"]["experimental"]

    # 3. Canlı pipe üstünden yeni soru ve mesaj notifications/claude/channel olarak iletilir
    r_fd, w_fd = os.pipe()
    in_stream = os.fdopen(r_fd, "r", encoding="utf-8")
    writer = os.fdopen(w_fd, "w", encoding="utf-8")
    emitted: list[dict[str, Any]] = []
    emitted_lock = threading.Lock()
    init_done = threading.Event()
    channel_ready = threading.Event()
    got_two = threading.Event()

    class _CaptureOut:
        def write(self, data: str) -> int:
            for ln in data.splitlines():
                if ln.strip():
                    msg = json.loads(ln)
                    with emitted_lock:
                        emitted.append(msg)
                        if msg.get("id") == 1:
                            init_done.set()
                        elif msg.get("id") == 2:
                            channel_ready.set()
                        ch_cnt = sum(
                            1 for m in emitted if m.get("method") == "notifications/claude/channel"
                        )
                        if ch_cnt >= 2:
                            got_two.set()
            return len(data)

        def flush(self) -> None:
            pass

    srv_t = threading.Thread(
        target=baton_kopru.run_mcp_server,
        kwargs={
            "db_path": db_path,
            "rol": "claude",
            "stdin": in_stream,
            "stdout": _CaptureOut(),
            "state_root": str(state_dir),
            "channel": True,
            "channel_poll_interval": 0.05,
        },
    )
    srv_t.start()
    try:
        # Mevcut kayıtları initialize öncesi eklemediğimizden, aşağıdakilerin push edilmesi gerekir
        writer.write(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}) + "\n")
        writer.flush()
        assert init_done.wait(timeout=3.0), emitted
        # Ping bariyeri initialize sonrası _start_channel_if_needed() anlık görüntüsünün tamamlandığını garantiler
        writer.write(json.dumps({"jsonrpc": "2.0", "id": 2, "method": "ping"}) + "\n")
        writer.flush()
        assert channel_ready.wait(timeout=3.0), emitted
        baton_kopru.soru_ac(db_path, etiket="ch_t", soru="Async mi olsun?")
        baton_kopru.mesaj_gonder(db_path, gonderen="gemini:ch_t", alici="claude", icerik="Hazırım")
        assert got_two.wait(timeout=3.0), emitted
    finally:
        writer.close()
        srv_t.join(timeout=3.0)
        in_stream.close()
    assert not srv_t.is_alive()

    ch_events = [m for m in emitted if m.get("method") == "notifications/claude/channel"]
    assert len(ch_events) >= 2
    assert any("Async mi olsun?" in ev["params"]["content"] for ev in ch_events)
    assert any("Hazırım" in ev["params"]["content"] for ev in ch_events)


def test_mcp_elicitation_accept_and_interleaved_queue(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """İstemci capabilities.elicitation sunduğunda claude_sor elicitation/create göndermeli ve ara istekleri korumalı."""
    state_dir = tmp_path / "elicit"
    state_dir.mkdir()
    db_path = str(state_dir / "kopru.db")
    monkeypatch.delenv("BATON_CANLI_KOORDINATOR", raising=False)

    stream_items = [
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"protocolVersion": "2025-11-25", "capabilities": {"elicitation": {}}},
        },
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {
                "name": "claude_sor",
                "arguments": {
                    "soru": "Hangi format?",
                    "secenekler": ["json", "yaml"],
                },
            },
        },
        # Araya giren istek: pending_reqs kuyruğunda korunmalı ve sonra yanıtlanmalı
        {"jsonrpc": "2.0", "id": 99, "method": "ping"},
        # elicitation/create yanıtı
        {
            "jsonrpc": "2.0",
            "id": "elicit-1",
            "result": {"action": "accept", "content": {"yanit": "json"}},
        },
    ]
    in_buf = io.StringIO("\n".join(json.dumps(x) for x in stream_items) + "\n")
    out_buf = io.StringIO()
    baton_kopru.run_mcp_server(
        db_path=db_path,
        rol="gemini",
        etiket="el_t",
        stdin=in_buf,
        stdout=out_buf,
        state_root=str(state_dir),
    )

    msgs = [json.loads(ln) for ln in out_buf.getvalue().splitlines() if ln.strip()]
    assert msgs[0]["id"] == 1
    assert msgs[1]["method"] == "elicitation/create"
    assert msgs[1]["params"]["requestedSchema"]["properties"]["yanit"]["enum"] == ["json", "yaml"]
    call_resp = msgs[2]
    assert call_resp["id"] == 2
    payload = call_resp["result"]["structuredContent"]
    assert payload["durum"] == "yanitlandi"
    assert payload["yanit"] == "json"
    assert payload["kaynak"] == "elicitation"
    # Araya giren ping isteği de kaybolmadan yanıtlandı!
    assert msgs[3]["id"] == 99
    assert msgs[3]["result"] == {}
