"""Declarative parallel DAG batch runner & fan-in conflict matrix (baton toplu / batch)."""

from __future__ import annotations

from collections import deque
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import os
import subprocess
import sys
from typing import Any

from baton import _platform, bekci, denetle, ortam, worktree
import baton_kopru

try:
    import tomllib  # type: ignore[import-not-found]
except ImportError:  # Python 3.10
    tomllib = None  # type: ignore[assignment]


def load_plan(plan_path: str) -> dict[str, Any]:
    """Load a batch DAG plan from .json (always) or .toml (Python 3.11+ stdlib tomllib)."""
    abs_path = os.path.abspath(os.path.expanduser(plan_path))
    if not os.path.isfile(abs_path):
        raise ValueError(f"Plan file not found: {plan_path}")
    ext = os.path.splitext(abs_path)[1].lower()
    if ext == ".toml":
        if tomllib is None:
            raise ValueError(
                "TOML plans require Python 3.11+ (tomllib); use JSON on Python 3.10."
            )
        try:
            with open(abs_path, "rb") as bf:
                raw = tomllib.load(bf)
        except Exception as e:
            raise ValueError(f"Invalid TOML plan ({plan_path}): {e}") from e
    else:
        try:
            with open(abs_path, "r", encoding="utf-8") as f:
                raw = json.load(f)
        except Exception as e:
            raise ValueError(f"Invalid JSON plan ({plan_path}): {e}") from e
    if not isinstance(raw, dict):
        raise ValueError("Plan root must be an object/table.")
    return raw


def _as_str_list(val: Any) -> list[str]:
    if val is None:
        return []
    if isinstance(val, str):
        return [val.strip()] if val.strip() else []
    if isinstance(val, list):
        return [str(v).strip() for v in val if isinstance(v, str) and v.strip()]
    return []


def _normalize_task_item(
    raw: Any, idx: int, *, plan_dir: str, state_root: str = ""
) -> tuple[dict[str, Any] | None, list[str]]:
    errs: list[str] = []
    if not isinstance(raw, dict):
        return None, [f"Task #{idx + 1} must be an object."]

    etiket = str(raw.get("etiket") or raw.get("tag") or "").strip()
    if not etiket:
        errs.append(f"Task #{idx + 1} is missing 'etiket'/'tag'.")
    else:
        try:
            ortam.validate_etiket(etiket, state_root or None)
        except ValueError as e:
            errs.append(str(e))

    gorev = str(
        raw.get("gorev") or raw.get("prompt") or raw.get("message") or ""
    ).strip()
    raw_files = _as_str_list(
        raw.get("gorev_dosya")
        if raw.get("gorev_dosya") is not None
        else raw.get("task_file")
    )
    resolved_files: list[str] = []
    for rf in raw_files:
        cand = os.path.expanduser(rf)
        if not os.path.isabs(cand) and plan_dir:
            cand = os.path.abspath(os.path.join(plan_dir, cand))
        else:
            cand = os.path.abspath(cand)
        if not os.path.isfile(cand):
            errs.append(f"Task '{etiket or idx + 1}': task_file not found: {rf}")
        resolved_files.append(cand)

    if not gorev and not resolved_files:
        errs.append(
            f"Task '{etiket or idx + 1}' must specify 'gorev'/'prompt' or 'gorev_dosya'/'task_file'."
        )
    elif gorev and resolved_files:
        errs.append(
            f"Task '{etiket or idx + 1}' cannot specify both 'gorev'/'prompt' and 'gorev_dosya'/'task_file'."
        )

    def _resolve_dirs(vals: list[str]) -> list[str]:
        out: list[str] = []
        for p in vals:
            ep = os.path.expanduser(p)
            if not os.path.isabs(ep) and plan_dir:
                out.append(os.path.abspath(os.path.join(plan_dir, ep)))
            else:
                out.append(os.path.abspath(ep))
        return out

    yaz = _resolve_dirs(
        _as_str_list(raw.get("yaz") if raw.get("yaz") is not None else raw.get("write"))
    )
    oku = _resolve_dirs(
        _as_str_list(raw.get("oku") if raw.get("oku") is not None else raw.get("read"))
    )
    komut = _as_str_list(
        raw.get("komut") if raw.get("komut") is not None else raw.get("allow_cmd")
    )
    sonra = _as_str_list(
        raw.get("sonra")
        if raw.get("sonra") is not None
        else (raw.get("after") if raw.get("after") is not None else raw.get("deps"))
    )

    wt_val = raw.get("worktree", None)
    if wt_val is not None and not isinstance(wt_val, (bool, str)):
        errs.append(f"Task '{etiket or idx + 1}': 'worktree' must be bool or branch string.")

    maks_token_raw = (
        raw.get("maks_token")
        if raw.get("maks_token") is not None
        else raw.get("max_tokens")
    )
    maks_token: int | None = None
    if maks_token_raw is not None:
        if (
            isinstance(maks_token_raw, bool)
            or not isinstance(maks_token_raw, int)
            or maks_token_raw <= 0
        ):
            errs.append(f"Task '{etiket or idx + 1}': 'maks_token' must be a positive integer.")
        else:
            maks_token = maks_token_raw

    raw_vto = (
        raw.get("dogrulama_zaman_asimi")
        if raw.get("dogrulama_zaman_asimi") is not None
        else raw.get("verify_timeout")
    )
    dogrulama_zaman_asimi: float | None = None
    if raw_vto is not None:
        if (
            isinstance(raw_vto, bool)
            or not isinstance(raw_vto, (int, float))
            or float(raw_vto) <= 0
        ):
            errs.append(
                f"Task '{etiket or idx + 1}': 'dogrulama_zaman_asimi' must be a positive number."
            )
        else:
            dogrulama_zaman_asimi = float(raw_vto)

    task_obj = {
        "etiket": etiket,
        "gorev": gorev,
        "gorev_dosya": resolved_files,
        "yaz": yaz,
        "oku": oku,
        "komut": komut,
        "sonra": sonra,
        "model": str(raw.get("model") or "").strip(),
        "effort": str(raw.get("effort") or "").strip(),
        "sure": str(raw.get("sure") or raw.get("max_time") or "").strip(),
        "maks_token": maks_token,
        "worktree": wt_val,
        "gecici_izin": bool(
            raw.get("gecici_izin")
            if raw.get("gecici_izin") is not None
            else raw.get("temp_perms", False)
        ),
        "serbest_cikti": bool(
            raw.get("serbest_cikti")
            if raw.get("serbest_cikti") is not None
            else raw.get("freeform", False)
        ),
        "kopru": raw.get("kopru", raw.get("bridge", None)),
        "dogrulama_komutu": str(
            raw.get("dogrulama_komutu") or raw.get("verify_cmd") or ""
        ).strip(),
        "dogrulama_zaman_asimi": dogrulama_zaman_asimi,
        "_order": idx,
    }
    return task_obj, errs


def normalize_plan(
    raw: dict[str, Any], *, plan_dir: str = "", state_root: str = ""
) -> tuple[dict[str, Any], list[str]]:
    """Normalize top-level plan fields and task list."""
    errs: list[str] = []
    raw_tasks = (
        raw.get("gorevler")
        if raw.get("gorevler") is not None
        else raw.get("tasks")
    )
    if not isinstance(raw_tasks, list) or not raw_tasks:
        errs.append("Plan must contain a non-empty 'gorevler'/'tasks' list.")
        raw_tasks = []

    tasks: list[dict[str, Any]] = []
    for idx, item in enumerate(raw_tasks):
        t_obj, t_errs = _normalize_task_item(
            item, idx, plan_dir=plan_dir, state_root=state_root
        )
        errs.extend(t_errs)
        if t_obj is not None:
            tasks.append(t_obj)

    raw_pano = (
        raw.get("pano") if raw.get("pano") is not None else raw.get("board")
    )
    pano_map: dict[str, str] = {}
    if raw_pano is not None:
        if not isinstance(raw_pano, dict):
            errs.append("'pano'/'board' must be a key/value object.")
        else:
            for k, v in raw_pano.items():
                ks = str(k).strip()
                if ks:
                    pano_map[ks] = str(v)

    proje = str(raw.get("proje") or raw.get("project") or "").strip()
    sunucu = bool(
        raw.get("sunucu")
        if raw.get("sunucu") is not None
        else raw.get("server", False)
    )
    return {"tasks": tasks, "pano": pano_map, "proje": proje, "sunucu": sunucu}, errs


def validate_plan(
    plan: dict[str, Any], *, state_root: str, plan_dir: str = ""
) -> tuple[list[list[dict[str, Any]]], list[str], dict[str, Any]]:
    """Validate DAG (duplicates, missing/self deps, cycles) and produce Kahn topological waves."""
    norm, errors = normalize_plan(plan, plan_dir=plan_dir, state_root=state_root)
    tasks: list[dict[str, Any]] = norm["tasks"]

    by_tag: dict[str, dict[str, Any]] = {}
    seen_wt_branches: dict[str, str] = {}
    for t in tasks:
        tag = t["etiket"]
        wt = t.get("worktree")
        if isinstance(wt, str):
            branch = wt.strip()
            if not branch or not worktree._is_valid_branch_name(branch):
                errors.append(
                    f"Task '{tag or t['_order'] + 1}': invalid worktree branch name '{wt}'."
                )
            elif branch in seen_wt_branches:
                errors.append(
                    f"Duplicate worktree branch '{branch}' used by tasks "
                    f"'{seen_wt_branches[branch]}' and '{tag}'."
                )
            else:
                seen_wt_branches[branch] = tag
        if not tag:
            continue
        if tag in by_tag:
            errors.append(f"Duplicate task tag in plan: '{tag}'.")
        else:
            by_tag[tag] = t

    if errors:
        return [], errors, norm

    # Dependency checks & in-degree graph (only edges between plan tasks count for waves)
    in_degree: dict[str, int] = {tag: 0 for tag in by_tag}
    dependents: dict[str, list[str]] = {tag: [] for tag in by_tag}

    for tag, t in by_tag.items():
        seen_deps: set[str] = set()
        for dep in t["sonra"]:
            if dep in seen_deps:
                continue
            seen_deps.add(dep)
            if dep == tag:
                errors.append(f"Task '{tag}' cannot depend on itself.")
                continue
            if dep in by_tag:
                in_degree[tag] += 1
                dependents[dep].append(tag)
            else:
                try:
                    ext_dir = ortam.validate_etiket(dep, state_root)
                except ValueError as e:
                    errors.append(
                        f"Task '{tag}' has invalid dependency '{dep}': {e}"
                    )
                    continue
                if not os.path.isfile(os.path.join(ext_dir, "meta.json")):
                    errors.append(
                        f"Task '{tag}' depends on missing task '{dep}'."
                    )

    if errors:
        return [], errors, norm

    waves: list[list[dict[str, Any]]] = []
    ready = deque(
        sorted(
            [tag for tag, deg in in_degree.items() if deg == 0],
            key=lambda tg: by_tag[tg]["_order"],
        )
    )
    visited = 0
    while ready:
        wave_tags = list(ready)
        ready.clear()
        waves.append([by_tag[tg] for tg in wave_tags])
        visited += len(wave_tags)
        next_ready: list[str] = []
        for tg in wave_tags:
            for nxt in dependents[tg]:
                in_degree[nxt] -= 1
                if in_degree[nxt] == 0:
                    next_ready.append(nxt)
        for nxt in sorted(next_ready, key=lambda x: by_tag[x]["_order"]):
            ready.append(nxt)

    if visited != len(by_tag):
        cyc = sorted(tag for tag, deg in in_degree.items() if deg > 0)
        errors.append(f"Cyclic dependency detected involving: {', '.join(cyc)}")
        return [], errors, norm

    return waves, [], norm


def _build_baslat_cmd(
    task: dict[str, Any], *, script_path: str, use_server: bool = False
) -> list[str]:
    cmd = [sys.executable, os.path.abspath(script_path), "baslat", task["etiket"]]
    if task["gorev_dosya"]:
        for gf in task["gorev_dosya"]:
            cmd.extend(["-g", gf])
    if task["gorev"]:
        cmd.extend(["-m", task["gorev"]])
    for p in task["yaz"]:
        cmd.extend(["--yaz", p])
    for p in task["oku"]:
        cmd.extend(["--oku", p])
    for k in task["komut"]:
        cmd.extend(["--komut", k])
    for dep in task["sonra"]:
        cmd.extend(["--sonra", dep])
    if task["model"]:
        cmd.extend(["--model", task["model"]])
    if task["effort"]:
        cmd.extend(["--effort", task["effort"]])
    if task["sure"]:
        cmd.extend(["--sure", task["sure"]])
    if task["maks_token"] is not None:
        cmd.extend(["--maks-token", str(task["maks_token"])])
    wt = task["worktree"]
    if wt is True:
        cmd.append("--worktree")
    elif isinstance(wt, str) and wt.strip():
        cmd.extend(["--worktree", wt.strip()])
    elif wt is False:
        cmd.append("--worktree-yok")
    if task["gecici_izin"]:
        cmd.append("--gecici-izin")
    if task["serbest_cikti"]:
        cmd.append("--serbest-cikti")
    if task["kopru"] is False:
        cmd.append("--kopru-yok")
    elif task["kopru"] is True:
        cmd.append("--kopru")
    if use_server:
        cmd.append("--sunucu")
    cmd.append("--bekle")
    return cmd


def _ensure_agy_server_started() -> bool:
    """Best-effort warm start of `agy server` before multi-wave batch execution."""
    agy_bin = ortam.get_agy_binary()
    agy_cmd = _platform.resolve_exec_cmd(agy_bin)
    try:
        st = subprocess.run(
            [*agy_cmd, "server", "status"],
            capture_output=True,
            text=True,
            timeout=5.0,
        )
        out_low = (st.stdout or "").lower() + (st.stderr or "").lower()
        if st.returncode == 0 and "inactive" not in out_low and "not running" not in out_low:
            return True
        sr = subprocess.run(
            [*agy_cmd, "server", "start"],
            capture_output=True,
            text=True,
            timeout=10.0,
        )
        return sr.returncode == 0
    except Exception:
        return False


def _execute_single_task(
    task: dict[str, Any],
    *,
    state_root: str,
    script_path: str,
    use_server: bool = False,
) -> dict[str, Any]:
    etiket = task["etiket"]
    cmd = _build_baslat_cmd(task, script_path=script_path, use_server=use_server)
    env = dict(os.environ)
    env["AJAN_DIZIN"] = os.path.abspath(state_root)

    proc = subprocess.run(
        cmd,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )

    if proc.returncode not in (0, 4):
        err_text = (
            (proc.stderr or "").strip()
            or (proc.stdout or "").strip()
            or f"baslat exited with code {proc.returncode}"
        )
        return {
            "etiket": etiket,
            "basarili": False,
            "durum": "hata",
            "cikis_kodu": proc.returncode,
            "hata": err_text[:500],
            "dosyalar": [],
            "denetim_yuksek": 0,
            "denetim_temiz": False,
            "dogrulama_ok": None,
            "worktree_path": None,
            "repo_root": "",
            "has_changes": False,
        }

    task_dir = os.path.join(state_root, etiket)
    meta = ortam.load_meta(task_dir) or {}
    durum = ortam.effective_task_status(meta) if meta else "hata"
    rapor_data: dict[str, Any] = {}
    rapor_path = os.path.join(task_dir, "rapor.json")
    if os.path.isfile(rapor_path):
        try:
            with open(rapor_path, "r", encoding="utf-8") as rf:
                loaded = json.load(rf)
            if isinstance(loaded, dict):
                rapor_data = loaded
        except Exception:
            pass

    rapor_ok = rapor_data.get("basarili")
    is_live_question = proc.returncode == 4 or durum == "calisiyor"
    if is_live_question:
        return {
            "etiket": etiket,
            "basarili": False,
            "durum": "soru_bekliyor" if proc.returncode == 4 else durum,
            "cikis_kodu": proc.returncode,
            "hata": (
                "Task paused waiting for a live question (exit 4); answer with 'baton yanitla'."
                if proc.returncode == 4
                else "Task is still running."
            ),
            "dosyalar": [],
            "denetim_yuksek": 0,
            "denetim_temiz": True,
            "dogrulama_ok": None,
            "worktree_path": meta.get("worktree_path"),
            "repo_root": "",
            "has_changes": False,
        }

    run_ok = proc.returncode == 0 and durum == "bitti" and (rapor_ok is not False)

    changed_files: list[str] = []
    audit_res: dict[str, Any] | None = None
    audit_high = 0
    diff_res: dict[str, Any] | None = None
    if meta:
        try:
            diff_res = worktree.collect_task_diff(meta, task_dir, stat_only=False)
            if not diff_res.get("error"):
                changed_files = list(diff_res.get("files") or [])
                audit_res = denetle.audit_task_diff(meta, diff_res)
                audit_high = sum(
                    1
                    for b in (audit_res.get("bulgular") or [])
                    if b.get("seviye") == "yuksek"
                )
        except Exception:
            pass

    dogrulama_ok: bool | None = None
    dogrulama_cikti: str | None = None
    dogrulama_komut = task.get("dogrulama_komutu") or ""
    if dogrulama_komut and run_ok:
        cwd_candidates: list[str] = []
        wt_p = str(meta.get("worktree_path") or "").strip()
        if wt_p:
            cwd_candidates.append(wt_p)
        if task["yaz"]:
            cwd_candidates.append(task["yaz"][0])
        if task["oku"]:
            cwd_candidates.append(task["oku"][0])
        verify_cwd = next(
            (cand for cand in cwd_candidates if cand and os.path.isdir(cand)),
            os.getcwd(),
        )
        verify_timeout = float(task.get("dogrulama_zaman_asimi") or 300.0)
        v_rc, v_out = bekci.run_dogrulama_komut(
            dogrulama_komut, cwd=verify_cwd, zaman_asimi=verify_timeout
        )
        dogrulama_ok = v_rc == 0
        if not dogrulama_ok and v_out:
            dogrulama_cikti = v_out[:500]

    raw_repo_root = str(
        meta.get("worktree_repo_root") or meta.get("git_repo_root") or ""
    ).strip()
    norm_repo_root = os.path.realpath(raw_repo_root) if raw_repo_root else ""

    overall_ok = bool(run_ok and audit_high == 0 and (dogrulama_ok is not False))
    res_item: dict[str, Any] = {
        "etiket": etiket,
        "basarili": overall_ok,
        "durum": durum,
        "cikis_kodu": proc.returncode,
        "hata": (
            meta.get("hata")
            or (proc.stderr.strip()[:300] if proc.returncode != 0 else None)
        ),
        "dosyalar": changed_files,
        "denetim_yuksek": audit_high,
        "denetim_temiz": (audit_res.get("temiz") if audit_res else True),
        "dogrulama_ok": dogrulama_ok,
        "worktree_path": meta.get("worktree_path"),
        "repo_root": norm_repo_root,
        "has_changes": bool(diff_res and diff_res.get("has_changes")),
    }
    if dogrulama_cikti is not None:
        res_item["dogrulama_cikti"] = dogrulama_cikti
    return res_item


def run_batch_plan(
    plan_path: str,
    *,
    state_root: str,
    concurrency: int = 3,
    dry_run: bool = False,
    script_path: str | None = None,
    use_server: bool = False,
) -> dict[str, Any]:
    """Validate and execute a declarative parallel DAG plan, returning a conflict matrix."""
    abs_plan = os.path.abspath(os.path.expanduser(plan_path))
    plan_dir = os.path.dirname(abs_plan)
    try:
        raw = load_plan(abs_plan)
    except ValueError as e:
        return {
            "ok": False,
            "dry_run": dry_run,
            "hatalar": [str(e)],
            "dalgalar": [],
            "sonuclar": {},
            "dosya_cakismalari": {},
            "uygulama_onizleme": {},
        }

    waves, errors, norm = validate_plan(raw, state_root=state_root, plan_dir=plan_dir)
    if errors:
        return {
            "ok": False,
            "dry_run": dry_run,
            "hatalar": errors,
            "dalgalar": [],
            "sonuclar": {},
            "dosya_cakismalari": {},
            "uygulama_onizleme": {},
        }

    wave_names = [[t["etiket"] for t in w] for w in waves]
    pano_map: dict[str, str] = norm["pano"]
    proje_raw: str = norm["proje"]

    if dry_run:
        return {
            "ok": True,
            "dry_run": True,
            "hatalar": [],
            "dalgalar": wave_names,
            "toplam": sum(len(w) for w in waves),
            "pano_anahtarlari": sorted(pano_map.keys()),
        }

    # Write shared board entries before launching wave 1
    if pano_map:
        db_path = baton_kopru.get_kopru_db_path(state_root)
        proje_norm = baton_kopru._normalize_proje(proje_raw) if proje_raw else ""
        for k, v in pano_map.items():
            baton_kopru.pano_yaz(
                db_path, anahtar=k, deger=v, yazar="baton-toplu", proje=proje_norm
            )

    eff_script = os.path.abspath(script_path or ortam.get_cli_entrypoint())
    eff_workers = max(1, int(concurrency))
    eff_server = bool(use_server or norm.get("sunucu"))
    uyarilar: list[str] = []
    if eff_server and not _ensure_agy_server_started():
        warn_msg = (
            "Warning: shared 'agy server' failed to start; "
            "falling back to standalone execution without '--server'."
        )
        uyarilar.append(warn_msg)
        print(warn_msg, file=sys.stderr)
        eff_server = False
    sonuclar: dict[str, dict[str, Any]] = {}
    plan_tags = {t["etiket"] for w in waves for t in w}

    for wave in waves:
        to_run: list[dict[str, Any]] = []
        for task in wave:
            tag = task["etiket"]
            failed_deps = [
                dep
                for dep in task["sonra"]
                if dep in plan_tags and not sonuclar.get(dep, {}).get("basarili")
            ]
            if failed_deps:
                sonuclar[tag] = {
                    "etiket": tag,
                    "basarili": False,
                    "durum": "atlandi",
                    "neden": "bagimlilik_basarisiz",
                    "basarisiz_bagimliliklar": failed_deps,
                    "dosyalar": [],
                    "denetim_yuksek": 0,
                    "denetim_temiz": True,
                    "dogrulama_ok": None,
                }
            else:
                to_run.append(task)

        if not to_run:
            continue
        with ThreadPoolExecutor(max_workers=min(eff_workers, len(to_run))) as pool:
            futs = {
                pool.submit(
                    _execute_single_task,
                    t,
                    state_root=state_root,
                    script_path=eff_script,
                    use_server=eff_server,
                ): t["etiket"]
                for t in to_run
            }
            for fut in as_completed(futs):
                tag = futs[fut]
                try:
                    sonuclar[tag] = fut.result()
                except Exception as e:
                    sonuclar[tag] = {
                        "etiket": tag,
                        "basarili": False,
                        "durum": "hata",
                        "hata": str(e),
                        "dosyalar": [],
                        "denetim_yuksek": 0,
                        "denetim_temiz": False,
                        "dogrulama_ok": None,
                    }

    # Fan-in conflict matrix (read-only; NEVER mutates main checkout)
    file_to_tasks: dict[tuple[str, str], list[str]] = {}
    uygulama_onizleme: dict[str, dict[str, Any]] = {}
    distinct_repos: set[str] = set()
    for tag, res in sonuclar.items():
        raw_repo = str(res.get("repo_root") or "").strip()
        repo_key = os.path.realpath(raw_repo) if raw_repo else ""
        if repo_key:
            distinct_repos.add(repo_key)
        for rel in res.get("dosyalar") or []:
            file_to_tasks.setdefault((repo_key, rel), []).append(tag)
        if res.get("basarili") and res.get("worktree_path") and res.get("has_changes"):
            tdir = os.path.join(state_root, tag)
            meta = ortam.load_meta(tdir)
            if meta:
                uygulama_onizleme[tag] = worktree.apply_worktree(
                    meta, tdir, yontem="patch", onizle=True
                )

    multi_repo = len(distinct_repos) > 1
    dosya_cakismalari: dict[str, list[str]] = {}
    for (repo_key, rel), tags in sorted(file_to_tasks.items()):
        if len(tags) < 2:
            continue
        display_key = f"{repo_key}:{rel}" if (multi_repo and repo_key) else rel
        dosya_cakismalari[display_key] = sorted(tags)

    all_ok = bool(sonuclar) and all(
        bool(r.get("basarili")) for r in sonuclar.values()
    )
    return {
        "ok": all_ok,
        "dry_run": False,
        "hatalar": [],
        "uyarilar": uyarilar,
        "dalgalar": wave_names,
        "sonuclar": sonuclar,
        "dosya_cakismalari": dosya_cakismalari,
        "uygulama_onizleme": uygulama_onizleme,
    }
