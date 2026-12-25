"""Paket B testleri: MCP köprü DX, proje kapsamlı pano ve 2026 MCP protokolü."""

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

import ajan
from baton import doktor, rapor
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
print(json.dumps({"event": "init", "conversation_id": "conv-b-1", "init": {"model": "test"}}), flush=True)
if mode == "sleep":
    time.sleep(float(os.environ.get("FAKE_AGY_SLEEP", "10")))
if mode == "freeform":
    response_text = "# Serbest İnceleme\\n\\n" + ("Detaylı bulgu satırı. " * 30)
else:
    response_text = json.dumps({
        "ozet": "Tamam",
        "degisen_dosyalar": [],
        "calistirilan_testler": [],
        "acik_konular": [],
        "basarili": True,
    })
print(json.dumps({
    "event": "result",
    "result": {
        "conversation_id": "conv-b-1",
        "status": "SUCCESS",
        "response": response_text,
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
    for k in (
        "BATON_DEPTH",
        "BATON_MAX_DEPTH",
        "BATON_CANLI_KOORDINATOR",
        "BATON_PROJE",
        "AJAN_KOPRU",
        "AJAN_KOPRU_DB",
    ):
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


def test_pano_migration_project_scope_delete_and_prune(tmp_path: Any) -> None:
    """Eski 4 sütunlu pano tablosu proje sütununa göçmeli; kapsam, silme ve temizlik çalışmalı."""
    env, state_dir, _ = _setup_env(tmp_path / "pano_mig")
    db_path = str(state_dir / "kopru.db")

    # Eski 4 sütunlu şema oluştur
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            """
            CREATE TABLE pano (
                anahtar TEXT PRIMARY KEY,
                deger TEXT NOT NULL,
                yazar TEXT NOT NULL,
                guncelleme TEXT NOT NULL
            )
            """
        )
        conn.execute(
            "INSERT INTO pano (anahtar, deger, yazar, guncelleme) VALUES (?, ?, ?, ?)",
            ("eski_global", "v0", "claude", "2020-01-01T00:00:00"),
        )
        conn.commit()

    # Göç otomatik çalışmalı ve yeni proje kapsamlı kayıtlar yazılmalı
    baton_kopru.pano_yaz(db_path, "k_a", "val_a", yazar="claude", proje="/repo/alpha")
    baton_kopru.pano_yaz(db_path, "k_b", "val_b", yazar="claude", proje="/repo/beta")
    baton_kopru.pano_yaz(db_path, "k_g", "val_g", yazar="claude", proje="")
    # Aynı projede güncelleme proje kapsamını korur; farklı projede aynı anahtar birbirini ezmez
    updated = baton_kopru.pano_yaz(db_path, "k_a", "val_a2", yazar="gemini", proje="/repo/alpha")
    assert updated["proje"] == os.path.abspath("/repo/alpha")
    baton_kopru.pano_yaz(db_path, "k_a", "val_beta_same_key", yazar="claude", proje="/repo/beta")
    beta_same = baton_kopru.pano_oku(db_path, anahtar="k_a", proje="/repo/beta")
    assert beta_same[0]["deger"] == "val_beta_same_key"
    alpha_same = baton_kopru.pano_oku(db_path, anahtar="k_a", proje="/repo/alpha")
    assert alpha_same[0]["deger"] == "val_a2"
    # Proje B'den silme Proje A'nın anahtarını etkilemez
    sil_b = baton_kopru.pano_sil(db_path, "k_a", proje="/repo/beta")
    assert sil_b["silindi"] is True
    assert baton_kopru.pano_oku(db_path, anahtar="k_a", proje="/repo/alpha")[0]["deger"] == "val_a2"

    alpha_items = baton_kopru.pano_oku(db_path, proje="/repo/alpha")
    assert {it["anahtar"] for it in alpha_items} == {"eski_global", "k_a", "k_g"}
    assert "k_b" not in {it["anahtar"] for it in alpha_items}

    # Eski pano kaydı temizlikte silinmeli, yeniler korunmalı
    cleaned = baton_kopru.kopru_temizle(db_path, gun=7)
    assert cleaned["pano"] == 1
    assert "eski_global" not in {it["anahtar"] for it in baton_kopru.pano_oku(db_path)}
    assert "k_a" in {it["anahtar"] for it in baton_kopru.pano_oku(db_path)}

    # CLI: pano yaz/oku --proje ve pano sil / board rm
    r_set = _run_baton(
        ["pano", "yaz", "cli_k", "cli_v", "--proje", "/repo/gamma"], env=env
    )
    assert r_set.returncode == 0, r_set.stderr
    r_get = _run_baton(
        ["pano", "oku", "--proje", "/repo/gamma"], env=env
    )
    assert r_get.returncode == 0
    assert "cli_k [gamma]" in r_get.stdout
    assert "k_a" not in r_get.stdout

    r_del = _run_baton(["board", "rm", "cli_k"], env=env)
    assert r_del.returncode == 0
    r_del_miss = _run_baton(["pano", "sil", "cli_k"], env=env)
    assert r_del_miss.returncode == 1

    # MCP pano_sil
    sil_res, sil_err = baton_kopru.handle_mcp_tool_call(
        "pano_sil", {"anahtar": "k_b"}, db_path=db_path, rol="claude"
    )
    assert sil_err is False
    assert sil_res == {"anahtar": "k_b", "proje": "", "silindi": True}


def test_claude_danis_cwd_inference_en_prompt_cost_and_read_audit(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """dosyalar verilirse cwd türetilmeli, EN başlıklar, maliyet/süre ve okundu=1 audit çalışmalı."""
    env, state_dir, settings_path = _setup_env(tmp_path / "danis")
    proj = tmp_path / "proj"
    src = proj / "src"
    src.mkdir(parents=True)
    f_a = src / "a.py"
    f_b = src / "b.py"
    f_a.write_text("x = 1\n", encoding="utf-8")
    f_b.write_text("y = 2\n", encoding="utf-8")

    claude_log = tmp_path / "claude_calls.log"
    fake_claude = tmp_path / "fake_claude.py"
    fake_claude.write_text(
        f"""#!/usr/bin/env python3
import json, os, sys
with open({repr(str(claude_log))}, "a", encoding="utf-8") as f:
    f.write(json.dumps({{"argv": sys.argv[1:], "cwd": os.getcwd()}}) + "\\n")
print(json.dumps({{
    "type": "result",
    "subtype": "success",
    "is_error": False,
    "result": "EN_OK",
    "session_id": "sess-b-9",
    "total_cost_usd": 0.042,
    "duration_ms": 321,
}}))
""",
        encoding="utf-8",
    )
    fake_claude.chmod(fake_claude.stat().st_mode | stat.S_IEXEC)

    monkeypatch.setenv("AJAN_CLAUDE", str(fake_claude))
    monkeypatch.setenv("AJAN_DIL", "en")
    monkeypatch.delenv("BATON_DEPTH", raising=False)
    db_path = str(state_dir / "kopru.db")

    res = baton_kopru.claude_danis_calistir(
        soru="Is this clean?",
        baglam="Checking helpers",
        dosyalar=[str(f_a), str(f_b)],
        db_path=db_path,
    )
    assert res["basarili"] is True
    assert res["cost_usd"] == 0.042
    assert res["duration_ms"] == 321

    call = json.loads(claude_log.read_text(encoding="utf-8").splitlines()[0])
    assert os.path.realpath(call["cwd"]) == os.path.realpath(str(src))
    argv = call["argv"]
    assert argv[argv.index("--tools") + 1] == "Read,Grep,Glob"
    prompt_txt = argv[argv.index("-p") + 1]
    assert "Context:\nChecking helpers" in prompt_txt
    assert "Question:\nIs this clean?" in prompt_txt

    # Audit mesajları okundu=1 yazıldığı için doktor unread_messages == 0 olmalı
    d_res = doktor.run_doktor_checks(str(state_dir), str(settings_path))
    assert d_res["kopru_db"]["unread_messages"] == 0


def test_context_aware_mcp_tools_2026_protocol_and_opportunistic_messages(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Rol/derinlik/koordinatör bağlamlı araç listesi, annotations, structuredContent, EN ve yeni_mesajlar."""
    state_dir = tmp_path / "mcp_state"
    state_dir.mkdir()
    db_path = str(state_dir / "kopru.db")

    monkeypatch.setenv("AJAN_DIL", "en")
    # 1. Görev-kapsamlı Gemini (BATON_DEPTH=1, etiket="t1"): claude_sor var, claude_danis yok
    monkeypatch.setenv("BATON_DEPTH", "1")
    monkeypatch.delenv("BATON_CANLI_KOORDINATOR", raising=False)
    tools_task = baton_kopru._build_mcp_tools("gemini", etiket="t1")
    names_task = {t["name"] for t in tools_task}
    assert "claude_sor" in names_task
    assert "claude_danis" not in names_task
    assert "soru_yanitla" not in names_task
    assert {"pano_sil", "gorev_diff", "gorev_denetle"}.issubset(names_task)
    # Çağrı reddedilmeli
    _, blocked = baton_kopru.handle_mcp_tool_call(
        "claude_danis", {"soru": "x"}, db_path=db_path, rol="gemini", etiket="t1"
    )
    assert blocked is True

    # 2. Bağımsız üst-düzey Gemini (BATON_DEPTH=0, etiket="", canlı koordinatör yok): claude_danis var, claude_sor yok
    monkeypatch.setenv("BATON_DEPTH", "0")
    tools_top = baton_kopru._build_mcp_tools("gemini", etiket="")
    names_top = {t["name"] for t in tools_top}
    assert "claude_danis" in names_top
    assert "claude_sor" not in names_top
    _, blocked2 = baton_kopru.handle_mcp_tool_call(
        "claude_sor", {"soru": "x"}, db_path=db_path, rol="gemini", etiket=""
    )
    assert blocked2 is True

    # 3. rol='hepsi' tüm araçları korur
    all_names = {t["name"] for t in baton_kopru._build_mcp_tools("hepsi")}
    assert {"claude_sor", "claude_danis", "soru_yanitla", "pano_sil", "gorev_diff", "gorev_denetle"}.issubset(all_names)

    # 4. annotations, outputSchema ve EN açıklama kontrolü
    by_name = {t["name"]: t for t in tools_top}
    assert by_name["pano_oku"]["annotations"]["readOnlyHint"] is True
    assert by_name["pano_sil"]["annotations"]["destructiveHint"] is True
    assert by_name["claude_danis"]["annotations"]["openWorldHint"] is True
    assert "outputSchema" in by_name["pano_yaz"]
    assert "shared board" in by_name["pano_yaz"]["description"].lower()

    # 5. initialize capabilities + instructions + structuredContent + opportunistic yeni_mesajlar
    baton_kopru.mesaj_gonder(
        db_path, gonderen="claude", alici="gemini:t1", icerik="Kapsamı daralt"
    )
    baton_kopru.mesaj_gonder(
        db_path, gonderen="gemini:t1", alici="gemini:t1", icerik="kendi_yankim"
    )

    reqs = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-11-25"}},
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": "pano_yaz", "arguments": {"anahtar": "k", "deger": "v"}},
        },
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "pano_yaz", "arguments": {"anahtar": "", "deger": "v"}},
        },
    ]
    in_buf = io.StringIO("\n".join(json.dumps(r) for r in reqs) + "\n")
    out_buf = io.StringIO()
    monkeypatch.setenv("BATON_DEPTH", "1")
    baton_kopru.run_mcp_server(
        db_path=db_path, rol="gemini", etiket="t1", stdin=in_buf, stdout=out_buf, state_root=str(state_dir)
    )
    resps = [json.loads(ln) for ln in out_buf.getvalue().splitlines() if ln.strip()]
    init_res = resps[0]["result"]
    assert init_res["protocolVersion"] == "2025-11-25"
    assert {"tools", "resources", "prompts"}.issubset(init_res["capabilities"])
    assert init_res["instructions"]

    ok_res = resps[1]["result"]
    assert ok_res["isError"] is False
    assert ok_res["structuredContent"]["anahtar"] == "k"
    assert [m["icerik"] for m in ok_res["structuredContent"]["yeni_mesajlar"]] == ["Kapsamı daralt"]
    assert json.loads(ok_res["content"][0]["text"]) == ok_res["structuredContent"]

    err_res = resps[2]["result"]
    assert err_res["isError"] is True
    assert "structuredContent" not in err_res


def test_mcp_resources_prompts_gorev_diff_and_denetle(tmp_path: Any) -> None:
    """Resources (traversal korumalı), Prompts, gorev_diff ve gorev_denetle doğrulanmalı."""
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    db_path = str(state_dir / "kopru.db")

    # Gerçek küçük git deposu oluştur
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-b", "main"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "t@example.com"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=repo, check=True)
    test_file = repo / "test_sample.py"
    test_file.write_text("def test_ok():\n    assert 1 == 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)
    base_sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()

    # Görev dizini ve assertion gevşetilmiş + uzun değişiklik
    big_comment = "\n".join(f"# line {i} " + ("x" * 20) for i in range(40))
    test_file.write_text(f"def test_ok():\n    pass\n{big_comment}\n", encoding="utf-8")
    tdir = state_dir / "diff_t"
    tdir.mkdir()
    ajan.save_meta(
        str(tdir),
        {
            "etiket": "diff_t",
            "durum": "bitti",
            "yaz": [str(repo)],
            "git_repo_root": str(repo),
            "git_base_sha": base_sha,
            "yazilan_dosyalar": [str(test_file)],
        },
    )
    (tdir / "rapor.json").write_text(
        json.dumps({"ozet": "Bitti", "degisen_dosyalar": ["test_sample.py"], "basarili": True}),
        encoding="utf-8",
    )
    baton_kopru.pano_yaz(db_path, "karar", "tamam", yazar="claude")
    baton_kopru.soru_ac(db_path, etiket="diff_t", soru="Onay?")

    # 1. gorev_diff varsayılan stat_only=True ve kırpma
    d_stat, err_stat = baton_kopru.handle_mcp_tool_call(
        "gorev_diff", {"etiket": "diff_t"}, db_path=db_path, rol="hepsi", state_root=str(state_dir)
    )
    assert err_stat is False
    assert d_stat["diff"] == ""
    assert "test_sample.py" in d_stat["files"]

    d_full, err_full = baton_kopru.handle_mcp_tool_call(
        "gorev_diff",
        {"etiket": "diff_t", "stat_only": False, "maks_karakter": 500},
        db_path=db_path,
        rol="hepsi",
        state_root=str(state_dir),
    )
    assert err_full is False
    assert d_full["kirpildi"] is True
    assert len(d_full["diff"]) == 500

    # 2. gorev_denetle test_gevsetme bulmalı
    aud, err_aud = baton_kopru.handle_mcp_tool_call(
        "gorev_denetle", {"etiket": "diff_t"}, db_path=db_path, rol="hepsi", state_root=str(state_dir)
    )
    assert err_aud is False
    assert aud["temiz"] is False
    assert any(b["tur"] == "test_gevsetme" for b in aud["bulgular"])

    # 3. MCP Resources
    r_list = baton_kopru.handle_mcp_request(
        {"jsonrpc": "2.0", "id": 1, "method": "resources/list"},
        db_path=db_path,
        state_root=str(state_dir),
    )
    uris = {r["uri"] for r in r_list["result"]["resources"]}
    assert uris == {"baton://tasks", "baton://board", "baton://questions/pending"}

    rt_list = baton_kopru.handle_mcp_request(
        {"jsonrpc": "2.0", "id": 2, "method": "resources/templates/list"},
        db_path=db_path,
        state_root=str(state_dir),
    )
    tpl_uris = {r["uriTemplate"] for r in rt_list["result"]["resourceTemplates"]}
    assert tpl_uris == {"baton://tasks/{etiket}/report", "baton://tasks/{etiket}/diff"}

    for uri in ("baton://tasks", "baton://board", "baton://questions/pending", "baton://tasks/diff_t/report", "baton://tasks/diff_t/diff"):
        rr = baton_kopru.handle_mcp_request(
            {"jsonrpc": "2.0", "id": 3, "method": "resources/read", "params": {"uri": uri}},
            db_path=db_path,
            state_root=str(state_dir),
        )
        assert "result" in rr, rr
        assert rr["result"]["contents"][0]["text"]

    r_trav = baton_kopru.handle_mcp_request(
        {"jsonrpc": "2.0", "id": 4, "method": "resources/read", "params": {"uri": "baton://tasks/../../etc/report"}},
        db_path=db_path,
        state_root=str(state_dir),
    )
    assert r_trav["error"]["code"] == -32602

    # 4. MCP Prompts
    p_list = baton_kopru.handle_mcp_request(
        {"jsonrpc": "2.0", "id": 5, "method": "prompts/list"},
        db_path=db_path,
        state_root=str(state_dir),
    )
    assert {p["name"] for p in p_list["result"]["prompts"]} == {
        "adversarial-diff-review",
        "task-brief",
        "handoff-summary",
    }

    for p_name, p_args in (
        ("adversarial-diff-review", {"etiket": "diff_t", "focus": "tests"}),
        ("task-brief", {"hedef": "Add cache", "kapsam": "src/cache.py", "kriterler": "pytest"}),
        ("handoff-summary", {"etiket": "diff_t"}),
    ):
        pg = baton_kopru.handle_mcp_request(
            {"jsonrpc": "2.0", "id": 6, "method": "prompts/get", "params": {"name": p_name, "arguments": p_args}},
            db_path=db_path,
            state_root=str(state_dir),
        )
        assert "result" in pg, pg
        assert pg["result"]["messages"][0]["content"]["text"]

    p_miss = baton_kopru.handle_mcp_request(
        {"jsonrpc": "2.0", "id": 7, "method": "prompts/get", "params": {"name": "task-brief", "arguments": {}}},
        db_path=db_path,
        state_root=str(state_dir),
    )
    assert p_miss["error"]["code"] == -32602


def test_notifications_progress_for_soru_and_claude_danis(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """_meta.progressToken verildiğinde stdio üstünden notifications/progress üretilmeli."""
    state_dir = tmp_path / "prog"
    state_dir.mkdir()
    db_path = str(state_dir / "kopru.db")

    # 1. Doğrudan soru_bekle progress_cb testi (sleep yarışsız: ilk progress tick'inde yanıtla)
    q = baton_kopru.soru_ac(db_path, etiket="p_t", soru="Bekle?")
    ticks: list[tuple[float, float | None, str]] = []

    def _on_progress(p: float, tot: float | None, msg: str) -> None:
        ticks.append((p, tot, msg))
        if len(ticks) == 1:
            baton_kopru.soru_yanitla(db_path, yanit="ok", soru_id=q["id"])

    ans = baton_kopru.soru_bekle(
        db_path,
        q["id"],
        zaman_asimi=2.0,
        poll_interval=0.05,
        progress_cb=_on_progress,
        progress_interval=0.05,
    )
    assert ans["durum"] == "yanitlandi"
    assert len(ticks) >= 1

    # 2. Doğrudan claude_danis_calistir progress_cb testi (Popen yolu)
    slow_claude = tmp_path / "slow_claude.py"
    slow_claude.write_text(
        """#!/usr/bin/env python3
import json, time
time.sleep(0.25)
print(json.dumps({"result": "YAVAS_OK", "session_id": "s1", "total_cost_usd": 0.0, "duration_ms": 250}))
""",
        encoding="utf-8",
    )
    slow_claude.chmod(slow_claude.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("AJAN_CLAUDE", str(slow_claude))
    monkeypatch.delenv("BATON_DEPTH", raising=False)
    danis_ticks: list[tuple[float, float | None, str]] = []
    d_res = baton_kopru.claude_danis_calistir(
        soru="Slow?",
        progress_cb=lambda p, tot, msg: danis_ticks.append((p, tot, msg)),
        progress_interval=0.05,
    )
    assert d_res["basarili"] is True
    assert d_res["yanit"] == "YAVAS_OK"
    assert len(danis_ticks) >= 1

    # 3. run_mcp_server _meta.progressToken -> notifications/progress çerçevesi
    orig_soru_fn = baton_kopru.soru_ac_ve_bekle

    def _fake_soru(*args: Any, **kwargs: Any) -> dict[str, Any]:
        cb = kwargs.get("progress_cb")
        assert callable(cb)
        cb(0.2, 10.0, "bekleniyor")
        return {"id": "s-1", "etiket": "p_t", "durum": "yanitlandi", "yanit": "evet"}

    monkeypatch.setattr(baton_kopru, "soru_ac_ve_bekle", _fake_soru)
    req = {
        "jsonrpc": "2.0",
        "id": 9,
        "method": "tools/call",
        "params": {
            "name": "claude_sor",
            "arguments": {"soru": "Test?"},
            "_meta": {"progressToken": "tok-42"},
        },
    }
    in_buf = io.StringIO(json.dumps(req) + "\n")
    out_buf = io.StringIO()
    baton_kopru.run_mcp_server(
        db_path=db_path, rol="gemini", etiket="p_t", stdin=in_buf, stdout=out_buf, state_root=str(state_dir)
    )
    monkeypatch.setattr(baton_kopru, "soru_ac_ve_bekle", orig_soru_fn)
    msgs = [json.loads(ln) for ln in out_buf.getvalue().splitlines() if ln.strip()]
    assert len(msgs) == 2
    assert msgs[0]["method"] == "notifications/progress"
    assert msgs[0]["params"]["progressToken"] == "tok-42"
    assert msgs[1]["id"] == 9


def test_gemini_md_peer_context_serbest_cikti_and_extract_rapor_reconcile(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """GEMINI.md ön bağlam + serbest çıktı + extract_rapor birleştirme + tam rapor çıktısı."""
    monkeypatch.setenv("AJAN_DIL", "tr")
    md_free = rapor.build_gemini_md(["/src"], [], "İncele", serbest_cikti=True)
    assert "Yanıt sonunda JSON" not in md_free
    assert '"ozet"' not in md_free

    # extract_rapor: boş degisen_dosyalar -> gözlenen listeye düşmeli
    r_empty = rapor.extract_rapor(
        '{"ozet": "ok", "degisen_dosyalar": [], "calistirilan_testler": [], "acik_konular": [], "basarili": true}',
        ["/repo/src/a.py"],
        [],
    )
    assert r_empty["degisen_dosyalar"] == ["/repo/src/a.py"]

    # reconcile_observed=True: eşleşen göreli/mutlak yolları tekrarlamadan eksikleri birleştir
    r_merged = rapor.extract_rapor(
        '{"ozet": "ok", "degisen_dosyalar": ["src/a.py"], "calistirilan_testler": [], "acik_konular": [], "basarili": true, "tasarim_notlari": "Temiz ayrım"}',
        ["/repo/src/a.py", "/repo/src/b.py"],
        [],
        reconcile_observed=True,
    )
    assert r_merged["degisen_dosyalar"] == ["src/a.py", "/repo/src/b.py"]
    assert r_merged["tasarim_notlari"] == "Temiz ayrım"

    # Entegrasyon: cmd_baslat ön bağlam gömmeli ve serbest-cikti tam yanit.md göstermeli
    env, state_dir, _ = _setup_env(tmp_path / "gmd")
    db_path = str(state_dir / "kopru.db")

    # Boşken Ortak Bağlam bölümü olmamalı
    r_clean = _run_baton(["baslat", "bos_ctx", "-m", "Görev", "--bekle"], env=env)
    assert r_clean.returncode == 0, r_clean.stderr
    assert "Ortak Bağlam" not in (state_dir / "bos_ctx" / "GEMINI.md").read_text(encoding="utf-8")

    # Pano + okunmamış mesaj + canlı kardeş görev ekle
    baton_kopru.pano_yaz(db_path, "sozlesme", "JSON v2", yazar="claude")
    baton_kopru.mesaj_gonder(db_path, gonderen="claude", alici="gemini", icerik="DİKKAT_MESAJ")
    env_sleep = dict(env, FAKE_AGY_MODE="sleep", FAKE_AGY_SLEEP="8")
    assert _run_baton(["baslat", "kardes_g", "-m", "Kardeş"], env=env_sleep).returncode == 0

    env_free = dict(env, FAKE_AGY_MODE="freeform")
    r_free = _run_baton(
        ["baslat", "incele_g", "-m", "İnceleme", "--serbest-cikti", "--bekle"],
        env=env_free,
    )
    assert r_free.returncode == 0, r_free.stderr
    gmd_txt = (state_dir / "incele_g" / "GEMINI.md").read_text(encoding="utf-8")
    assert "## Ortak Bağlam" in gmd_txt
    assert "kardes_g" in gmd_txt
    assert "sozlesme: JSON v2" in gmd_txt
    assert "DİKKAT_MESAJ" in gmd_txt
    assert "Yanıt sonunda JSON" not in gmd_txt

    r_rep = _run_baton(["rapor", "incele_g"], env=env)
    assert r_rep.returncode == 0
    assert "# Serbest İnceleme" in r_rep.stdout
    assert len(r_rep.stdout) > 500

    _run_baton(["iptal", "kardes_g"], env=env)
