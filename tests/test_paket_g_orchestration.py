"""Paket G testleri: hooks CLI/_hook, toplu DAG runner, MCP subscribe/tasks, bridge validate ve evals."""

from __future__ import annotations

import io
import json
import os
import queue
import shutil
import stat
import subprocess
import sys
import threading
from typing import Any

from baton import hooks, toplu
import baton_kopru

AJAN_PY = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "ajan.py"))
REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))


def _init_repo(repo: Any) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-b", "main"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "t@example.com"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=repo, check=True)
    (repo / "shared.py").write_text("X = 0\n", encoding="utf-8")
    (repo / "a.py").write_text("A = 0\n", encoding="utf-8")
    (repo / "b.py").write_text("B = 0\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)


def test_hooks_install_status_remove_and_hook_events(tmp_path: Any) -> None:
    """baton hooks install/status/remove kullanıcı kancalarını korumalı; _hook olayları doğru kod dönmeli."""
    proj = tmp_path / "proj"
    proj.mkdir()
    settings_path = hooks.resolve_settings_path("project", project_dir=str(proj))
    os.makedirs(os.path.dirname(settings_path), exist_ok=True)

    # Mevcut kullanıcı kancası ve özel ayarlar korunmalı
    existing = {
        "customKey": 123,
        "hooks": {
            "SessionStart": [
                {"hooks": [{"type": "command", "command": "echo user-hook"}]}
            ],
            "PreToolUse": [
                {"matcher": "Write", "hooks": [{"type": "command", "command": "echo keep-me"}]}
            ],
        },
    }
    with open(settings_path, "w", encoding="utf-8") as f:
        json.dump(existing, f)

    st0 = hooks.status_hooks(settings_path)
    assert st0["all_installed"] is False
    assert set(st0["missing"]) == {"SessionStart", "SubagentStop", "PostToolUse"}

    # İdempotent çift kurulum -> tekil Baton kayıtları, kullanıcı kancaları bozulmaz
    r1 = hooks.install_hooks(settings_path, script_path=AJAN_PY)
    r2 = hooks.install_hooks(settings_path, script_path=AJAN_PY)
    assert r1["ok"] is True and r2["ok"] is True

    st1 = hooks.status_hooks(settings_path)
    assert st1["all_installed"] is True
    data = json.loads(open(settings_path, encoding="utf-8").read())
    assert data["customKey"] == 123
    assert len(data["hooks"]["SessionStart"]) == 2  # 1 user + 1 baton
    assert data["hooks"]["PreToolUse"][0]["hooks"][0]["command"] == "echo keep-me"
    # PostToolUse async olmalı
    post_baton = data["hooks"]["PostToolUse"][0]["hooks"][0]
    assert post_baton["async"] is True
    assert hooks.MANAGED_FLAG in post_baton["command"]

    # Kaldırma yalnız Baton kancalarını siler
    rm = hooks.remove_hooks(settings_path)
    assert rm["removed"] == 3
    data_after = json.loads(open(settings_path, encoding="utf-8").read())
    assert data_after["customKey"] == 123
    assert len(data_after["hooks"]["SessionStart"]) == 1
    assert data_after["hooks"]["SessionStart"][0]["hooks"][0]["command"] == "echo user-hook"
    assert "SubagentStop" not in data_after["hooks"]
    assert "PostToolUse" not in data_after["hooks"]
    assert data_after["hooks"]["PreToolUse"][0]["hooks"][0]["command"] == "echo keep-me"

    # User scope yolu da çözümlenmeli
    user_p = hooks.resolve_settings_path("user", user_home=str(tmp_path / "home"))
    assert user_p.endswith(os.path.join(".claude", "settings.json"))

    # _hook session-start & post-bash: bekleyen soru + aktif görev bildirimi
    state = tmp_path / "st"
    state.mkdir()
    db_path = baton_kopru.get_kopru_db_path(str(state))
    baton_kopru.soru_ac(db_path, etiket="live_t", soru="devam?")

    code_ss, out_ss, _ = hooks.run_hook_event("session-start", state_root=str(state))
    assert code_ss == 0
    assert "live_t" in out_ss

    code_pb, out_pb, _ = hooks.run_hook_event("post-bash", state_root=str(state))
    assert code_pb == 0
    assert "live_t" in out_pb

    # _hook subagent-stop: yüksek seviye bulgu (gizli anahtar) -> exit 2; temiz -> exit 0
    repo = tmp_path / "repo_hook"
    _init_repo(repo)
    bad_dir = state / "audit_bad"
    bad_dir.mkdir()
    (repo / "a.py").write_text("TOKEN = 'AKIA1234567890ABCDEF'\n", encoding="utf-8")
    (bad_dir / "meta.json").write_text(
        json.dumps(
            {
                "etiket": "audit_bad",
                "durum": "bitti",
                "yaz": [str(repo)],
                "orijinal_yaz": [str(repo)],
                "git_repo_root": str(repo),
                "git_base_sha": subprocess.check_output(
                    ["git", "rev-parse", "HEAD"], cwd=repo, text=True
                ).strip(),
                "yazilan_dosyalar": [str(repo / "a.py")],
            }
        ),
        encoding="utf-8",
    )
    code_bad, _, err_bad = hooks.run_hook_event(
        "subagent-stop",
        state_root=str(state),
        stdin_text=json.dumps({"etiket": "audit_bad"}),
    )
    assert code_bad == 2
    assert "olasi_gizli_anahtar" in err_bad

    # Temiz değişiklik -> exit 0
    (repo / "a.py").write_text("A = 42\n", encoding="utf-8")
    code_ok, _, err_ok = hooks.run_hook_event(
        "subagent-stop",
        state_root=str(state),
        stdin_text=json.dumps({"etiket": "audit_bad"}),
    )
    assert code_ok == 0
    assert err_ok == ""


def test_toplu_dag_validation_waves_skip_and_conflict_matrix(tmp_path: Any) -> None:
    """baton toplu DAG doğrulama, --onizle, dalga yürütme, hata atlama ve çakışma matrisi üretmeli."""
    state = tmp_path / "st"
    state.mkdir()
    settings = tmp_path / "settings.json"
    settings.write_text(json.dumps({"permissions": {"allow": []}}), encoding="utf-8")
    repo = tmp_path / "repo"
    _init_repo(repo)

    # 1. Döngü / eksik bağımlılık / yinelenen etiket reddedilmeli
    bad_plan = tmp_path / "bad.json"
    bad_plan.write_text(
        json.dumps(
            {
                "gorevler": [
                    {"etiket": "t1", "gorev": "a", "sonra": ["t2"]},
                    {"etiket": "t2", "gorev": "b", "sonra": ["t1"]},
                ]
            }
        ),
        encoding="utf-8",
    )
    res_cyc = toplu.run_batch_plan(str(bad_plan), state_root=str(state))
    assert res_cyc["ok"] is False
    assert any("Cyclic" in e for e in res_cyc["hatalar"])

    # 2. Sahte agy: görev adına göre worktree'de dosya değiştirir (t_a ve t_b ikisi de shared.py'ye dokunur; t_fail başarısız olur)
    fake_agy = tmp_path / "fake_agy.py"
    fake_agy.write_text(
        """#!/usr/bin/env python3
import json, os, re, sys
cwd = os.getcwd()
gmd = os.path.join(cwd, "GEMINI.md")
txt = open(gmd, encoding="utf-8").read() if os.path.isfile(gmd) else ""
m_wt = re.search(r"worktree:\\s*([^\\s(]+)", txt)
wt = m_wt.group(1) if m_wt else ""
tag = os.path.basename(os.path.dirname(cwd))
print(json.dumps({"event": "init", "conversation_id": f"c-{tag}", "init": {"model": "test"}}), flush=True)
if tag == "t_fail":
    print(json.dumps({
        "event": "result",
        "result": {
            "conversation_id": f"c-{tag}",
            "status": "SUCCESS",
            "response": json.dumps({"ozet": "fail", "degisen_dosyalar": [], "calistirilan_testler": [], "acik_konular": ["boom"], "basarili": False}),
            "duration_seconds": 0.1,
        },
    }), flush=True)
    sys.exit(0)
if wt and os.path.isdir(wt):
    with open(os.path.join(wt, "shared.py"), "w", encoding="utf-8") as f:
        f.write(f"X = '{tag}'\\n")
    with open(os.path.join(wt, f"{tag}.txt"), "w", encoding="utf-8") as f:
        f.write(f"ok {tag}\\n")
print(json.dumps({
    "event": "result",
    "result": {
        "conversation_id": f"c-{tag}",
        "status": "SUCCESS",
        "response": json.dumps({"ozet": f"done {tag}", "degisen_dosyalar": [], "calistirilan_testler": [], "acik_konular": [], "basarili": True}),
        "duration_seconds": 0.1,
    },
}), flush=True)
""",
        encoding="utf-8",
    )
    fake_agy.chmod(fake_agy.stat().st_mode | stat.S_IEXEC)

    plan_file = tmp_path / "plan.json"
    plan_file.write_text(
        json.dumps(
            {
                "pano": {"sprint_contract": "v1"},
                "gorevler": [
                    {
                        "etiket": "t_a",
                        "gorev": "Edit shared and a",
                        "yaz": [str(repo)],
                        "worktree": True,
                        "gecici_izin": True,
                    },
                    {
                        "etiket": "t_b",
                        "gorev": "Edit shared and b",
                        "yaz": [str(repo)],
                        "worktree": True,
                        "gecici_izin": True,
                    },
                    {
                        "etiket": "t_fail",
                        "gorev": "Will fail",
                        "oku": [str(repo)],
                    },
                    {
                        "etiket": "t_down",
                        "gorev": "Depends on t_fail",
                        "oku": [str(repo)],
                        "sonra": ["t_fail"],
                    },
                ],
            }
        ),
        encoding="utf-8",
    )

    env = dict(os.environ)
    env["AJAN_DIZIN"] = str(state)
    env["AJAN_AYAR"] = str(settings)
    env["AJAN_AGY"] = str(fake_agy)
    env["AJAN_DIL"] = "tr"
    env.pop("BATON_DEPTH", None)

    # --onizle görev başlatmadan dalgaları göstermeli
    r_dry = subprocess.run(
        [sys.executable, AJAN_PY, "toplu", str(plan_file), "--onizle", "--json"],
        env=env,
        capture_output=True,
        text=True,
        timeout=15.0,
    )
    assert r_dry.returncode == 0, r_dry.stderr
    dry_data = json.loads(r_dry.stdout)
    assert dry_data["dry_run"] is True
    assert dry_data["dalgalar"] == [["t_a", "t_b", "t_fail"], ["t_down"]]
    assert not (state / "t_a").exists()

    # Gerçek koşu: t_a ve t_b paralel biter, t_down atlanır, shared.py çakışma matrisinde görünür, ana repo temiz kalır
    r_run = subprocess.run(
        [sys.executable, AJAN_PY, "toplu", str(plan_file), "--es-zamanli", "2", "--json"],
        env=env,
        capture_output=True,
        text=True,
        timeout=45.0,
    )
    assert r_run.returncode == 1  # t_fail başarısız olduğu için
    run_data = json.loads(r_run.stdout)
    assert run_data["sonuclar"]["t_a"]["basarili"] is True, run_data["sonuclar"]["t_a"]
    assert run_data["sonuclar"]["t_b"]["basarili"] is True, run_data["sonuclar"]["t_b"]
    assert run_data["sonuclar"]["t_fail"]["basarili"] is False
    assert run_data["sonuclar"]["t_down"]["durum"] == "atlandi"
    assert "shared.py" in run_data["dosya_cakismalari"]
    assert run_data["dosya_cakismalari"]["shared.py"] == ["t_a", "t_b"]
    assert run_data["uygulama_onizleme"]["t_a"]["ok"] is True
    # Pano yazılmış olmalı ve ana repo dokunulmamış olmalı
    board_rows = baton_kopru.pano_oku(
        baton_kopru.get_kopru_db_path(str(state)), anahtar="sprint_contract"
    )
    assert board_rows and board_rows[0]["deger"] == "v1"
    assert (repo / "shared.py").read_text(encoding="utf-8") == "X = 0\n"


def test_mcp_resources_subscribe_and_tasks_lifecycle(tmp_path: Any) -> None:
    """MCP resources/subscribe bildirim göndermeli; tasks/list|get|result|cancel çalışmalı."""
    state = tmp_path / "st"
    state.mkdir()
    db_path = baton_kopru.get_kopru_db_path(str(state))

    # Hazır bir tamamlanmış görev ve bir canlı görev oluştur
    done_dir = state / "task_done"
    done_dir.mkdir()
    (done_dir / "meta.json").write_text(
        json.dumps(
            {
                "etiket": "task_done",
                "durum": "bitti",
                "baslangic_zamani": "2026-12-20T20:00:00",
                "son_adim": "agent_response",
            }
        ),
        encoding="utf-8",
    )
    (done_dir / "rapor.json").write_text(
        json.dumps({"ozet": "tamam", "basarili": True}), encoding="utf-8"
    )

    sleeper = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(30)"],
        start_new_session=True,
    )
    try:
        live_dir = state / "task_live"
        live_dir.mkdir()
        (live_dir / "meta.json").write_text(
            json.dumps(
                {
                    "etiket": "task_live",
                    "durum": "calisiyor",
                    "pid": sleeper.pid,
                    "baslangic_zamani": "2026-12-20T20:01:00",
                    "son_adim": "read_file",
                }
            ),
            encoding="utf-8",
        )

        # 1. initialize capabilities + tasks/list, get, result, cancel
        init_r = baton_kopru.handle_mcp_request(
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
            db_path=db_path,
            state_root=str(state),
        )
        assert init_r is not None
        caps = init_r["result"]["capabilities"]
        assert caps["resources"]["subscribe"] is True
        assert "list" in caps["tasks"] and "cancel" in caps["tasks"]

        lst_r = baton_kopru.handle_mcp_request(
            {"jsonrpc": "2.0", "id": 2, "method": "tasks/list", "params": {}},
            db_path=db_path,
            state_root=str(state),
        )
        assert lst_r is not None
        ids = {t["taskId"]: t["status"] for t in lst_r["result"]["tasks"]}
        assert ids["task_done"] == "completed"
        assert ids["task_live"] == "working"

        # working görevin result'ı -32001 dönmeli; done görevin result'ı raporu dönmeli
        res_working = baton_kopru.handle_mcp_request(
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tasks/result",
                "params": {"taskId": "task_live"},
            },
            db_path=db_path,
            state_root=str(state),
        )
        assert res_working is not None and res_working["error"]["code"] == -32001

        res_done = baton_kopru.handle_mcp_request(
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tasks/result",
                "params": {"taskId": "task_done"},
            },
            db_path=db_path,
            state_root=str(state),
        )
        assert res_done is not None
        assert res_done["result"]["structuredContent"]["rapor"]["ozet"] == "tamam"
        assert res_done["result"]["_meta"]["io.modelcontextprotocol/related-task"]["taskId"] == "task_done"

        # tasks/cancel çalışan görevi iptal etmeli
        can_r = baton_kopru.handle_mcp_request(
            {
                "jsonrpc": "2.0",
                "id": 5,
                "method": "tasks/cancel",
                "params": {"taskId": "task_live"},
            },
            db_path=db_path,
            state_root=str(state),
        )
        assert can_r is not None
        assert can_r["result"]["status"] == "cancelled"
        sleeper.wait(timeout=5.0)
    finally:
        if sleeper.poll() is None:
            sleeper.kill()
            sleeper.wait(timeout=2.0)

    # 2. run_mcp_server üzerinden resources/subscribe -> notifications/resources/updated -> unsubscribe
    in_q: queue.Queue[str | None] = queue.Queue()
    out_lines: list[dict[str, Any]] = []
    out_lock = threading.Lock()
    sub_evt = threading.Event()
    unsub_evt = threading.Event()
    unsub_done = threading.Event()
    out_evt = threading.Event()
    extra_notif_evt = threading.Event()

    class _QueueIn:
        def readline(self) -> str:
            item = in_q.get()
            return "" if item is None else item

    class _CaptureOut(io.StringIO):
        def write(self, s: str) -> int:
            for ln in s.splitlines():
                if ln.strip():
                    msg = json.loads(ln)
                    with out_lock:
                        out_lines.append(msg)
                        if msg.get("id") == 11:
                            sub_evt.set()
                        elif msg.get("id") == 12:
                            unsub_evt.set()
                        if msg.get("method") == "notifications/resources/updated":
                            out_evt.set()
                            if unsub_done.is_set():
                                extra_notif_evt.set()
            return len(s)

    srv_thread = threading.Thread(
        target=baton_kopru.run_mcp_server,
        kwargs={
            "db_path": db_path,
            "state_root": str(state),
            "stdin": _QueueIn(),
            "stdout": _CaptureOut(),
            "resource_poll_interval": 0.05,
        },
        daemon=True,
    )
    srv_thread.start()
    in_q.put(json.dumps({"jsonrpc": "2.0", "id": 10, "method": "initialize", "params": {}}) + "\n")
    in_q.put(
        json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 11,
                "method": "resources/subscribe",
                "params": {"uri": "baton://board"},
            }
        )
        + "\n"
    )
    assert sub_evt.wait(timeout=3.0), f"No subscribe response received: {out_lines}"
    baton_kopru.pano_yaz(db_path, anahtar="k1", deger="v1", yazar="claude")
    assert out_evt.wait(timeout=3.0), f"No resource update received: {out_lines}"
    with out_lock:
        notifs = [m for m in out_lines if m.get("method") == "notifications/resources/updated"]
    assert notifs[0]["params"]["uri"] == "baton://board"

    # Unsubscribe sonrası yeni değişiklik bildirim üretmemeli
    in_q.put(
        json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 12,
                "method": "resources/unsubscribe",
                "params": {"uri": "baton://board"},
            }
        )
        + "\n"
    )
    assert unsub_evt.wait(timeout=3.0), f"No unsubscribe response received: {out_lines}"
    with out_lock:
        count_before = sum(
            1 for m in out_lines if m.get("method") == "notifications/resources/updated"
        )
        unsub_done.set()
    baton_kopru.pano_yaz(db_path, anahtar="k2", deger="v2", yazar="claude")
    assert not extra_notif_evt.wait(timeout=0.15), f"Unexpected update after unsubscribe: {out_lines}"
    in_q.put(None)
    srv_thread.join(timeout=3.0)
    with out_lock:
        notifs_after = [m for m in out_lines if m.get("method") == "notifications/resources/updated"]
    assert len(notifs_after) == count_before


def test_bridge_plugin_strict_validate_evals_and_directory_policy(tmp_path: Any) -> None:
    """write_agy_bridge_plugin manifesti agy plugin validate --strict geçmeli; plugins/baton-relay/ temiz kalmalı."""
    pdir = baton_kopru.write_agy_bridge_plugin(
        str(tmp_path), AJAN_PY, "val_t", str(tmp_path)
    )
    manifest = json.loads(
        open(os.path.join(pdir, "plugin.json"), encoding="utf-8").read()
    )
    assert manifest["name"] == "baton"
    assert manifest["version"]
    assert manifest["description"]
    assert os.path.isfile(os.path.join(pdir, "mcp_config.json"))

    real_agy = shutil.which("agy")
    if real_agy:
        val = subprocess.run(
            [real_agy, "plugin", "validate", "--strict", "--json", pdir],
            capture_output=True,
            text=True,
            timeout=15.0,
        )
        assert val.returncode == 0, f"agy plugin validate --strict failed:\n{val.stdout}\n{val.stderr}"

    # Repo-root evals/ yapısı (plugins/baton-relay/ dışında!)
    for case in ("trigger-precision", "permission-fail-closed", "readonly-review"):
        assert os.path.isfile(os.path.join(REPO_ROOT, "evals", case, "prompt.md"))
        assert os.path.isfile(
            os.path.join(REPO_ROOT, "evals", case, "graders", "criteria.md")
        )

    # Anthropic dizin politikası: plugins/baton-relay/ yalnızca .md, .json, .png içermeli
    plugin_root = os.path.join(REPO_ROOT, "plugins", "baton-relay")
    allowed_exts = {".md", ".json", ".png"}
    for root, _, files in os.walk(plugin_root):
        for fn in files:
            ext = os.path.splitext(fn)[1].lower()
            rel = os.path.relpath(os.path.join(root, fn), plugin_root)
            assert ext in allowed_exts, f"Disallowed file in plugins/baton-relay/: {rel}"
            assert fn not in ("hooks.json", ".mcp.json"), f"Forbidden manifest: {rel}"
