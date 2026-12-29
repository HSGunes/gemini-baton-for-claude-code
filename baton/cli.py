"""CLI command handlers and argparse entry point for Baton Relay."""

from __future__ import annotations

import argparse
from datetime import datetime
import json
import math
import os
import re
import shutil
import subprocess
import sys
import time
from typing import Any

import baton
from baton import (
    _platform,
    arastir,
    bekci,
    denetle,
    doktor,
    gecmis,
    gorsel,
    guncelleme,
    hooks,
    istatistik,
    izinler,
    katalog,
    kota,
    kur,
    medya,
    mesajlar,
    ortam,
    rapor,
    sablon,
    toplu,
    worktree,
    yapilandirma,
)
import baton_kopru


def _detect_dep_cycle(
    state_root: str, root_etiket: str, direct_deps: list[str]
) -> list[str] | None:
    """Detect dependency cycles if root_etiket depends on direct_deps."""
    visiting: list[str] = [root_etiket]
    visited: set[str] = set()

    def _dfs(node: str, deps: list[str]) -> list[str] | None:
        for dep in deps:
            if dep in visiting:
                idx = visiting.index(dep)
                return [*visiting[idx:], dep]
            if dep in visited:
                continue
            visiting.append(dep)
            dep_meta = ortam.load_meta(os.path.join(state_root, dep))
            next_deps = (
                [str(x) for x in dep_meta.get("sonra", [])]
                if dep_meta and isinstance(dep_meta.get("sonra"), list)
                else []
            )
            cyc = _dfs(dep, next_deps)
            if cyc:
                return cyc
            visiting.pop()
            visited.add(dep)
        return None

    return _dfs(root_etiket, direct_deps)


def cmd_baslat(args: argparse.Namespace) -> None:
    etiket = args.etiket
    state_root = ortam.get_state_root()
    task_dir = ortam.require_task_dir(etiket, state_root)
    depth = baton_kopru.get_depth()
    max_depth = baton_kopru.get_max_depth()
    if depth >= max_depth:
        print(
            mesajlar.tr(
                "err_recursion_blocked", depth=depth, max_depth=max_depth
            ),
            file=sys.stderr,
        )
        sys.exit(1)
    if getattr(args, "orkestra", False):
        if args.model is not None:
            print(mesajlar.tr("err_orkestra_ve_model"), file=sys.stderr)
            sys.exit(1)
        args.model = "orkestra"
    izin_ekle = bool(getattr(args, "izin_ekle", False))
    gecici_izin = bool(getattr(args, "gecici_izin", False))
    if izin_ekle and gecici_izin:
        print(mesajlar.tr("err_izin_bayraklari_cakisiyor"), file=sys.stderr)
        sys.exit(1)
    kopru_flag = bool(getattr(args, "kopru", False))
    kopru_yok_flag = bool(getattr(args, "kopru_yok", False))
    if kopru_flag and kopru_yok_flag:
        print(mesajlar.tr("err_kopru_bayraklari_cakisiyor"), file=sys.stderr)
        sys.exit(1)
    if not ortam._require_agy_binary():
        sys.exit(1)
    settings_path = ortam.get_settings_path()

    raw_yaz = [
        os.path.abspath(os.path.expanduser(p)) for p in (args.yaz or [])
    ]
    raw_oku = [
        os.path.abspath(os.path.expanduser(p)) for p in (args.oku or [])
    ]
    raw_komut = [c.strip() for c in (args.komut or []) if c.strip()]
    task_file_roots = [
        os.path.abspath(os.path.expanduser(p))
        for p in (args.gorev_dosyalari or [])
    ]
    try:
        cfg_path, cfg = yapilandirma.find_project_config(
            [*raw_yaz, *raw_oku, *task_file_roots]
        )
    except ValueError as e:
        print(mesajlar.tr("err_config_invalid", err=e), file=sys.stderr)
        sys.exit(1)

    tpl_name = str(getattr(args, "sablon", None) or "").strip()
    tpl_info: dict[str, Any] | None = None
    tpl_project_root = (
        raw_yaz[0]
        if raw_yaz
        else (raw_oku[0] if raw_oku else (os.path.dirname(cfg_path) if cfg_path else None))
    )
    if tpl_name:
        try:
            tpl_info = sablon.load_template(
                tpl_name, project_root=tpl_project_root
            )
        except ValueError as e:
            print(str(e), file=sys.stderr)
            sys.exit(1)

    force_readonly = bool(getattr(args, "_force_readonly", False))
    if tpl_info and tpl_info.get("default_readonly") and not raw_yaz:
        force_readonly = True
    if raw_yaz:
        yaz_list = raw_yaz
        oku_list = raw_oku if raw_oku else list(cfg.get("oku") or [])
        komut_list = raw_komut if raw_komut else list(cfg.get("komut") or [])
        is_readonly_override = False
    elif raw_oku or force_readonly:
        # Salt-okunur çağrıda .baton.json içindeki yaz, komut ve worktree ayarlarını devralma.
        yaz_list = []
        oku_list = raw_oku
        komut_list = raw_komut
        is_readonly_override = True
    else:
        yaz_list = list(cfg.get("yaz") or [])
        oku_list = list(cfg.get("oku") or [])
        komut_list = raw_komut if raw_komut else list(cfg.get("komut") or [])
        is_readonly_override = False

    cli_effort = args.effort
    if args.model is None and cfg.get("model"):
        args.model = str(cfg["model"])
    resolved_model_preview = katalog.resolve_model(args.model)
    if args.model:
        cached_models = katalog.cached_catalog_models(state_root)
        if cached_models:
            known_ids = {m["id"] for m in cached_models}
            if resolved_model_preview not in known_ids:
                fam_names = list(katalog.families(cached_models).keys())
                aileler_txt = ", ".join(fam_names) if fam_names else "-"
                print(
                    mesajlar.tr(
                        "warn_unknown_model",
                        model=resolved_model_preview,
                        aileler=aileler_txt,
                    ),
                    file=sys.stderr,
                )
    is_orch_model = bool(
        katalog.ORCHESTRATOR_RE.fullmatch(resolved_model_preview)
    )
    if cli_effort is None and cfg.get("effort") and not is_orch_model:
        args.effort = str(cfg["effort"])
    if args.effort is not None:
        m_tier = katalog.GEMINI_MODEL_RE.fullmatch(resolved_model_preview)
        if is_orch_model or (m_tier and m_tier.group(3) != args.effort):
            print(
                mesajlar.tr(
                    "warn_effort_model_conflict",
                    model=resolved_model_preview,
                    effort=args.effort,
                ),
                file=sys.stderr,
            )
    if args.sure is None and cfg.get("sure"):
        args.sure = str(cfg["sure"])

    raw_idle = getattr(args, "hareketsiz_sure", None)
    if raw_idle is not None and (
        not math.isfinite(float(raw_idle)) or float(raw_idle) <= 0
    ):
        print(mesajlar.tr("err_invalid_idle_timeout"), file=sys.stderr)
        sys.exit(1)
    hareketsiz_sure = (
        float(raw_idle)
        if raw_idle is not None
        else cfg.get("hareketsiz_sure")
    )
    raw_maks_token = getattr(args, "maks_token", None)
    if raw_maks_token is not None:
        if int(raw_maks_token) <= 0:
            print(mesajlar.tr("err_invalid_max_token"), file=sys.stderr)
            sys.exit(1)
        maks_token: int | None = int(raw_maks_token)
    else:
        cfg_mt = cfg.get("maks_token")
        maks_token = int(cfg_mt) if isinstance(cfg_mt, int) and cfg_mt > 0 else None
    raw_yeniden_dene = getattr(args, "yeniden_dene", None)
    yeniden_dene: int | None = None
    if raw_yeniden_dene is not None:
        if isinstance(raw_yeniden_dene, bool) or not (0 <= int(raw_yeniden_dene) <= 5):
            print(mesajlar.tr("err_invalid_retries"), file=sys.stderr)
            sys.exit(1)
        yeniden_dene = int(raw_yeniden_dene)
    cfg_extra_rules = cfg.get("ek_kural")
    cfg_verify_cmd = cfg.get("dogrulama_komutu")

    worktree_yok = bool(getattr(args, "worktree_yok", False))
    worktree_opt = getattr(args, "worktree", None)
    if worktree_yok:
        worktree_opt = None
    elif (
        worktree_opt is None
        and not is_readonly_override
        and cfg.get("worktree") is True
    ):
        worktree_opt = worktree.WORKTREE_AUTO

    deps_list: list[str] = []
    for raw_dep in (getattr(args, "sonra", None) or []):
        dep = str(raw_dep).strip()
        if not dep:
            continue
        ortam.require_task_dir(dep, state_root)
        if dep == etiket:
            print(mesajlar.tr("err_dep_self", etiket=etiket), file=sys.stderr)
            sys.exit(1)
        if dep not in deps_list:
            deps_list.append(dep)
    needs_dep_wait = False
    if deps_list:
        cyc = _detect_dep_cycle(state_root, etiket, deps_list)
        if cyc:
            print(
                mesajlar.tr("err_dep_cycle", cycle=" -> ".join(cyc)),
                file=sys.stderr,
            )
            sys.exit(1)
        for dep in deps_list:
            dep_dir = os.path.join(state_root, dep)
            if not os.path.isdir(dep_dir):
                print(mesajlar.tr("err_dep_not_found", dep=dep), file=sys.stderr)
                sys.exit(1)
            dep_meta = ortam.load_meta(dep_dir)
            dep_status = (
                ortam.effective_task_status(dep_meta) if dep_meta else "kayip"
            )
            if dep_status in ("hata", "iptal", "kayip"):
                print(
                    mesajlar.tr(
                        "err_dep_failed", dep=dep, durum=dep_status
                    ),
                    file=sys.stderr,
                )
                sys.exit(1)
            if dep_status != "bitti":
                needs_dep_wait = True

    git_repo_root = worktree.resolve_repo_for_task(yaz_list, oku_list)
    git_base_sha = (
        worktree.git_head_sha(git_repo_root) if git_repo_root else None
    )
    git_dirty_before = (
        worktree.git_dirty_files(git_repo_root) if git_repo_root else []
    )
    wt_branch_requested: str | None = None
    if worktree_opt is not None:
        if not git_repo_root:
            print(mesajlar.tr("err_worktree_not_git"), file=sys.stderr)
            sys.exit(1)
        if not git_base_sha:
            print(mesajlar.tr("err_worktree_no_head"), file=sys.stderr)
            sys.exit(1)
        try:
            wt_branch_requested = worktree.make_worktree_branch_name(
                git_repo_root, etiket, str(worktree_opt)
            )
        except ValueError as e:
            print(
                mesajlar.tr("err_worktree_invalid_branch", branch=str(e)),
                file=sys.stderr,
            )
            sys.exit(1)

    # 1. Görev metnini belirle
    if args.gorev_dosyalari:
        contents: list[str] = []
        for fpath in args.gorev_dosyalari:
            p = os.path.abspath(os.path.expanduser(fpath))
            if not os.path.exists(p):
                print(
                    mesajlar.tr("err_task_file_not_found", fpath=fpath),
                    file=sys.stderr,
                )
                sys.exit(1)
            if os.path.isdir(p):
                err_msg = (
                    "is a directory"
                    if mesajlar.get_lang() == "en"
                    else "bir dizin"
                )
                print(
                    mesajlar.tr(
                        "err_task_file_unreadable", fpath=fpath, err=err_msg
                    ),
                    file=sys.stderr,
                )
                sys.exit(1)
            try:
                with open(p, "r", encoding="utf-8") as f:
                    contents.append(f.read())
            except (OSError, UnicodeDecodeError) as e:
                err_msg = str(e).replace("\n", " ")
                print(
                    mesajlar.tr(
                        "err_task_file_unreadable", fpath=fpath, err=err_msg
                    ),
                    file=sys.stderr,
                )
                sys.exit(1)
        gorev_metni = "\n\n".join(contents)
    elif args.mesaj:
        gorev_metni = args.mesaj
    else:
        print(mesajlar.tr("err_task_input_required"), file=sys.stderr)
        sys.exit(1)

    if tpl_name:
        try:
            gorev_metni, tpl_info = sablon.apply_template(
                tpl_name, gorev_metni, project_root=tpl_project_root
            )
        except ValueError as e:
            print(str(e), file=sys.stderr)
            sys.exit(1)

    # 2. Canlı görev kontrolü (arşivleme izin denetiminden sonraya bırakılır)
    needs_archive = os.path.exists(task_dir)
    if needs_archive:
        meta = ortam.load_meta(task_dir)
        if meta and meta.get("durum") == "calisiyor":
            pid = meta.get("pid")
            if ortam.gorev_canli(meta):
                print(
                    mesajlar.tr("err_task_running", etiket=etiket, pid=pid),
                    file=sys.stderr,
                )
                sys.exit(3)

    # 3. İzin ön kontrolü (mevcut bitmiş görevi arşivlemeden önce!)
    handoff_wt = getattr(args, "_handoff_wt", None)
    handoff_exclude = (
        [str(handoff_wt["worktree_repo_root"])]
        if isinstance(handoff_wt, dict) and handoff_wt.get("worktree_repo_root")
        else None
    )
    session_settings: dict[str, Any] | None = None
    if gecici_izin:
        try:
            session_settings = izinler.build_session_settings(
                yaz_list,
                komut_list,
                settings_path,
                exclude_write_dirs=handoff_exclude,
            )
        except ValueError as e:
            print(str(e), file=sys.stderr)
            sys.exit(1)
    else:
        missing_permissions = izinler.check_permissions(
            yaz_list, komut_list, settings_path
        )
        if missing_permissions:
            if izin_ekle:
                try:
                    bak = izinler.add_permissions(
                        missing_permissions, settings_path
                    )
                except ValueError as e:
                    print(str(e), file=sys.stderr)
                    sys.exit(1)
                print(mesajlar.tr("permissions_added", bak=bak))
                for r in missing_permissions:
                    print(f"  + {r}")
            else:
                print(
                    mesajlar.tr("err_missing_permissions"),
                    file=sys.stderr,
                )
                for r in missing_permissions:
                    print(f"  {r}", file=sys.stderr)
                print(mesajlar.tr("hint_add_permissions"), file=sys.stderr)
                sys.exit(2)

    # Bitmiş veya ölü görev varsa şimdi arşivle
    if needs_archive:
        old_meta = ortam.load_meta(task_dir)
        if old_meta and old_meta.get("durum") == "calisiyor":
            old_meta["durum"] = "kayip"
            ortam.save_meta(task_dir, old_meta)
        ts = datetime.now().strftime("%Y%m%d-%H%M%S")
        archive_dir = f"{task_dir}.{ts}"
        i = 1
        while os.path.exists(archive_dir):
            archive_dir = f"{task_dir}.{ts}-{i}"
            i += 1
        shutil.move(task_dir, archive_dir)
        if old_meta and old_meta.get("conversation_id"):
            print(
                mesajlar.tr(
                    "hint_archived_use_devam",
                    etiket=etiket,
                    arsiv=os.path.basename(archive_dir),
                ),
                file=sys.stderr,
            )
        if (
            old_meta
            and old_meta.get("worktree_path")
            and old_meta.get("worktree_repo_root")
        ):
            old_wt = os.path.abspath(str(old_meta["worktree_path"]))
            abs_task = os.path.abspath(task_dir)
            if old_wt == os.path.join(abs_task, "worktree"):
                archived_wt = os.path.join(
                    os.path.abspath(archive_dir), "worktree"
                )
                old_meta["worktree_path"] = archived_wt
                old_meta["yaz"] = worktree.remap_paths_to_worktree(
                    [str(p) for p in (old_meta.get("yaz") or [])],
                    old_wt,
                    archived_wt,
                )
                old_meta["oku"] = worktree.remap_paths_to_worktree(
                    [str(p) for p in (old_meta.get("oku") or [])],
                    old_wt,
                    archived_wt,
                )
                ortam.save_meta(archive_dir, old_meta)
                worktree.repair_worktree(
                    str(old_meta["worktree_repo_root"]), archived_wt
                )
                # Aynı worktree'yi devralmış kardeş görevlerin yollarını da güncelle
                for sib in os.listdir(state_root):
                    sib_dir = os.path.join(state_root, sib)
                    if not os.path.isdir(sib_dir) or os.path.abspath(sib_dir) == os.path.abspath(archive_dir):
                        continue
                    sib_meta = ortam.load_meta(sib_dir)
                    if not sib_meta:
                        continue
                    sib_wt = str(sib_meta.get("worktree_path") or "")
                    if sib_wt and os.path.abspath(sib_wt) == old_wt:
                        sib_meta["worktree_path"] = archived_wt
                        sib_meta["yaz"] = worktree.remap_paths_to_worktree(
                            [str(p) for p in (sib_meta.get("yaz") or [])],
                            old_wt,
                            archived_wt,
                        )
                        sib_meta["oku"] = worktree.remap_paths_to_worktree(
                            [str(p) for p in (sib_meta.get("oku") or [])],
                            old_wt,
                            archived_wt,
                        )
                        ortam.save_meta(sib_dir, sib_meta)

    # 4. Dizin, isteğe bağlı worktree ve GEMINI.md hazırlığı
    os.makedirs(task_dir, exist_ok=True)
    wt_path: str | None = None
    wt_branch: str | None = None
    wt_repo_root: str | None = None
    handoff_checkpoints: list[dict[str, Any]] = []
    orijinal_yaz: list[str] = []
    effective_yaz_list = list(yaz_list)
    effective_oku_list = list(oku_list)
    if isinstance(handoff_wt, dict) and handoff_wt.get("worktree_path"):
        wt_path = str(handoff_wt["worktree_path"])
        wt_branch = str(handoff_wt.get("worktree_branch") or "") or None
        wt_repo_root = (
            str(handoff_wt.get("worktree_repo_root") or "") or git_repo_root
        )
        if wt_repo_root:
            git_repo_root = wt_repo_root
        if handoff_wt.get("git_base_sha"):
            git_base_sha = str(handoff_wt["git_base_sha"])
        orijinal_yaz = list(handoff_wt.get("orijinal_yaz") or [])
        handoff_checkpoints = list(handoff_wt.get("checkpoints") or [])
    elif worktree_opt is not None and git_repo_root and wt_branch_requested:
        try:
            wt_path, wt_branch = worktree.create_worktree(
                git_repo_root,
                os.path.join(task_dir, "worktree"),
                wt_branch_requested,
            )
        except (ValueError, RuntimeError) as e:
            shutil.rmtree(task_dir, ignore_errors=True)
            print(
                mesajlar.tr("err_worktree_create", err=e), file=sys.stderr
            )
            sys.exit(1)
        wt_repo_root = git_repo_root
        # Mevcut bir dal check-out edildiyse taban SHA o dalın HEAD'i olmalıdır.
        wt_head_sha = worktree.git_head_sha(wt_path)
        if wt_head_sha:
            git_base_sha = wt_head_sha
        orijinal_yaz = list(yaz_list)
        effective_yaz_list = worktree.remap_paths_to_worktree(
            yaz_list, git_repo_root, wt_path
        )
        effective_oku_list = worktree.remap_paths_to_worktree(
            oku_list, git_repo_root, wt_path
        )
        if not effective_yaz_list and not effective_oku_list:
            effective_oku_list = [wt_path]
        try:
            session_settings = izinler.build_session_settings(
                effective_yaz_list,
                komut_list,
                settings_path,
                exclude_write_dirs=[git_repo_root],
            )
        except ValueError as e:
            worktree.remove_worktree(
                git_repo_root, wt_path, branch_name=wt_branch, etiket=etiket
            )
            shutil.rmtree(task_dir, ignore_errors=True)
            print(str(e), file=sys.stderr)
            sys.exit(1)

    for aktif_etiket, yeni_d, aktif_d in ortam._find_parallel_write_overlaps(
        state_root, etiket, effective_yaz_list
    ):
        if aktif_etiket in deps_list:
            continue
        print(
            mesajlar.tr(
                "warn_parallel_write_overlap",
                dizin=yeni_d,
                aktif=aktif_etiket,
                aktif_dizin=aktif_d,
            ),
            file=sys.stderr,
        )

    calisma_dir = os.path.join(task_dir, "calisma")
    os.makedirs(calisma_dir, exist_ok=True)

    oturum_ayarlari_path: str | None = None
    if session_settings is not None:
        ortam._atomic_write_json(
            task_dir, "oturum_ayarlari.json", session_settings
        )
        oturum_ayarlari_path = os.path.join(task_dir, "oturum_ayarlari.json")

    serbest_cikti = bool(getattr(args, "serbest_cikti", False)) or bool(
        tpl_info and tpl_info.get("default_freeform")
    )
    rapor_sema_path: str | None = None
    if not serbest_cikti:
        ortam._atomic_write_json(
            task_dir, "rapor_sema.json", rapor.RAPOR_JSON_SCHEMA
        )
        rapor_sema_path = os.path.join(task_dir, "rapor_sema.json")

    env_kopru_raw = os.environ.get("AJAN_KOPRU", "").strip().lower()
    if kopru_flag:
        use_kopru = True
    elif kopru_yok_flag:
        use_kopru = False
    elif env_kopru_raw in ("0", "false", "no", "hayir"):
        use_kopru = False
    elif "kopru" in cfg:
        use_kopru = bool(cfg["kopru"])
    else:
        use_kopru = True
    script_path = ortam.get_cli_entrypoint()
    if use_kopru:
        baton_kopru.write_agy_bridge_plugin(
            calisma_dir,
            script_path,
            etiket,
            state_root,
            proje=git_repo_root or "",
        )
        peer_ctx = _build_peer_context_snapshot(
            state_root,
            baton_kopru.get_kopru_db_path(state_root),
            etiket,
            proje=git_repo_root or "",
        )
    else:
        peer_ctx = ""

    # 5. Sandbox belirleme: --sandbox yoksa ve komut yoksa daima sandbox
    use_sandbox = bool(args.sandbox or (len(komut_list) == 0))
    workspace_listing = (
        rapor.build_workspace_listing(effective_yaz_list + effective_oku_list)
        if use_sandbox and (effective_yaz_list or effective_oku_list)
        else ""
    )

    gemini_content = rapor.build_gemini_md(
        effective_yaz_list,
        [] if use_sandbox else komut_list,
        gorev_metni,
        oku_list=effective_oku_list,
        kopru=use_kopru,
        worktree_path=wt_path,
        worktree_branch=wt_branch,
        extra_rules=cfg_extra_rules,
        serbest_cikti=serbest_cikti,
        peer_context=peer_ctx,
        workspace_listing=workspace_listing,
    )
    gemini_path = os.path.join(task_dir, "GEMINI.md")
    with open(gemini_path, "w", encoding="utf-8") as gf:
        gf.write(gemini_content)

    calisma_gemini = os.path.join(calisma_dir, "GEMINI.md")
    try:
        if os.path.islink(calisma_gemini) or os.path.exists(calisma_gemini):
            os.remove(calisma_gemini)
        os.symlink(os.path.join("..", "GEMINI.md"), calisma_gemini)
    except Exception:
        shutil.copy2(gemini_path, calisma_gemini)

    use_sunucu = bool(
        getattr(args, "sunucu", False)
        or (cfg.get("sunucu") is True)
        or os.environ.get("AJAN_SUNUCU", "").strip().lower() in ("1", "true", "yes")
    )
    use_canli_girdi = bool(
        getattr(args, "canli_girdi", False)
        or os.environ.get("AJAN_CANLI_GIRDI", "").strip().lower()
        in ("1", "true", "yes")
    )

    initial_meta: dict[str, Any] = {
        "etiket": etiket,
        "model": args.model,
        "cozulmus_model": resolved_model_preview,
        "effort": args.effort,
        "yaz": effective_yaz_list,
        "oku": effective_oku_list,
        "orijinal_yaz": orijinal_yaz,
        "komut": komut_list,
        "sure": args.sure,
        "sandbox": use_sandbox,
        "sunucu": use_sunucu,
        "canli_girdi": use_canli_girdi,
        "gecici_izin": gecici_izin,
        "oturum_ayarlari": oturum_ayarlari_path,
        "serbest_cikti": serbest_cikti,
        "rapor_sema": rapor_sema_path,
        "kopru": use_kopru,
        "worktree_path": wt_path,
        "worktree_branch": wt_branch,
        "worktree_repo_root": wt_repo_root if wt_path else None,
        "git_repo_root": git_repo_root,
        "git_base_sha": git_base_sha,
        "git_dirty_before": git_dirty_before,
        "config_path": cfg_path,
        "dogrulama_komutu": cfg_verify_cmd,
        "hareketsiz_sure": hareketsiz_sure,
        "maks_token": maks_token,
        "sonra": deps_list,
        "sonra_bekleniyor": needs_dep_wait,
        "durum": "calisiyor",
        "baslangic_zamani": datetime.now().isoformat(),
        "pid": None,
        "bekci_pid": None,
        "tur": 1,
        "turler": [],
        "dogrulama": [],
        "son_adim": (
            mesajlar.tr("step_waiting_deps", deps=", ".join(deps_list))
            if needs_dep_wait
            else None
        ),
        "yazilan_dosyalar": [],
        "calistirilan_komutlar": [],
        "reddedilen_eylemler": [],
        "token_toplami": {
            "input_tokens": 0,
            "output_tokens": 0,
            "total_tokens": 0,
        },
        "sure_s": 0.0,
        "conversation_id": None,
        "hata": None,
    }
    devir_kaynak = getattr(args, "_devir_kaynak", None)
    if devir_kaynak:
        initial_meta["devir_kaynak"] = str(devir_kaynak)
    if yeniden_dene is not None:
        initial_meta["yeniden_dene"] = yeniden_dene
    meta_extra = getattr(args, "_meta_extra", None)
    if isinstance(meta_extra, dict):
        for k_ex, v_ex in meta_extra.items():
            if k_ex not in initial_meta:
                initial_meta[k_ex] = v_ex
    if handoff_checkpoints:
        initial_meta["checkpoints"] = handoff_checkpoints
        last_cp = handoff_checkpoints[-1]
        if isinstance(last_cp, dict) and last_cp.get("sha"):
            initial_meta["aktif_checkpoint_sha"] = str(last_cp["sha"])
    ortam.save_meta(task_dir, initial_meta)

    handoff_src_dir = getattr(args, "_handoff_src_dir", None)
    if handoff_src_dir and os.path.isdir(str(handoff_src_dir)):
        src_m = ortam.load_meta(str(handoff_src_dir))
        if src_m is not None:
            src_m["worktree_devredildi"] = etiket
            ortam.save_meta(str(handoff_src_dir), src_m)

    # İsteğe bağlı fail-open kota ön uyarısı (sıcak önbellek 0ms; canlı sorgu AJAN_KOTA_KONTROL/AJAN_KOTA_UYARI ile)
    q_thresh = kota.get_quota_warn_threshold()
    if q_thresh > 0:
        live_quota = (
            os.environ.get("AJAN_KOTA_KONTROL", "").strip().lower()
            in ("1", "true", "yes")
            or bool(os.environ.get("AJAN_KOTA_UYARI", "").strip())
        )
        q_info = kota.fetch_agy_quota(state_root, cache_only=not live_quota)
        q_5h = q_info.get("gemini_5h") if isinstance(q_info, dict) else None
        if q_5h is not None and float(q_5h) < q_thresh:
            print(
                mesajlar.tr("warn_low_quota", pct=round(float(q_5h) * 100.0)),
                file=sys.stderr,
            )

    # 6. Bekçi sürecini başlat
    bekci_proc = subprocess.Popen(
        [sys.executable, script_path, "_bekci", etiket],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        close_fds=True,
        **_platform.popen_detached_kwargs(),
    )
    # bekçi kendi meta yazımından önce okunursa da canlı görünsün; bekçinin yazdığı pid/baslangic_zamani korunur
    ortam._record_bekci_pid(task_dir, initial_meta, bekci_proc.pid)

    if args.bekle:
        wait_to = getattr(args, "_bekle_zaman_asimi", None)
        wait_quiet = bool(getattr(args, "_bekle_sessiz", False))
        code = wait_for_tasks(
            [etiket], zaman_asimi=wait_to, sessiz=wait_quiet
        )
        if getattr(args, "_bekle_return", False):
            return code
        sys.exit(code)
    else:
        if not getattr(args, "_sessiz_baslangic", False):
            print(mesajlar.tr("task_started_bg", etiket=etiket))
        if getattr(args, "_bekle_return", False):
            return 0
        sys.exit(0)


def _expand_user_path(raw: str) -> str:
    s = raw.strip()
    if s == "~":
        return _platform.get_home_dir()
    if s.startswith(("~/", "~\\")):
        return os.path.join(_platform.get_home_dir(), s[2:])
    return os.path.expanduser(s)


def calistir_devam(
    etiket: str,
    mesaj: str,
    bekle: bool = False,
    zaman_asimi: float | None = None,
    *,
    cikti: str | None = None,
    referanslar: list[str] | None = None,
    uzerine_yaz: bool = False,
) -> int:
    state_root = ortam.get_state_root()
    depth = baton_kopru.get_depth()
    max_depth = baton_kopru.get_max_depth()
    if depth >= max_depth:
        print(
            mesajlar.tr(
                "err_recursion_blocked", depth=depth, max_depth=max_depth
            ),
            file=sys.stderr,
        )
        return 1
    try:
        task_dir = ortam.validate_etiket(etiket, state_root)
    except ValueError as e:
        print(str(e), file=sys.stderr)
        return 1
    if not ortam._require_agy_binary():
        return 1
    if not os.path.exists(task_dir):
        print(mesajlar.tr("err_task_not_found", etiket=etiket), file=sys.stderr)
        return 1

    meta = ortam.load_meta(task_dir)
    if not meta:
        print(mesajlar.tr("err_meta_read", etiket=etiket), file=sys.stderr)
        return 1

    if meta.get("worktree_repo_root") and (
        meta.get("worktree_uygulandi")
        or not meta.get("worktree_path")
        or not os.path.isdir(str(meta.get("worktree_path")))
    ):
        print(
            mesajlar.tr("err_worktree_missing", etiket=etiket),
            file=sys.stderr,
        )
        return 1

    if meta.get("durum") == "calisiyor" and ortam.gorev_canli(meta):
        print(
            mesajlar.tr("err_task_not_finished", etiket=etiket),
            file=sys.stderr,
        )
        return 1

    conversation_id = meta.get("conversation_id")
    if not conversation_id:
        print(mesajlar.tr("err_no_conv_id", etiket=etiket), file=sys.stderr)
        return 1

    resolved_refs: list[str] = []
    if referanslar:
        seen_ref_keys: set[str] = set()
        for raw_ref in referanslar:
            r_str = str(raw_ref or "").strip()
            if not r_str:
                continue
            abs_ref = os.path.abspath(_expand_user_path(r_str))
            if not os.path.isfile(abs_ref):
                print(
                    mesajlar.tr("err_devam_ref_not_found", path=raw_ref),
                    file=sys.stderr,
                )
                return 1
            r_key = os.path.normcase(abs_ref)
            if r_key not in seen_ref_keys:
                seen_ref_keys.add(r_key)
                resolved_refs.append(abs_ref)

    resolved_tur_cikti: str | None = None
    if cikti is not None and str(cikti).strip():
        raw_c = str(cikti).strip()
        if "\x00" in raw_c:
            err_msg = (
                f"Error: Invalid output path: {cikti!r}"
                if mesajlar.get_lang() == "en"
                else f"Hata: Geçersiz çıktı yolu: {cikti!r}"
            )
            print(err_msg, file=sys.stderr)
            return 1
        has_trailing = raw_c.endswith("/") or raw_c.endswith(os.sep)
        abs_c = os.path.abspath(_expand_user_path(raw_c))
        if has_trailing and not abs_c.endswith(os.sep):
            abs_c = abs_c + os.sep
        resolved_tur_cikti = abs_c

    if resolved_refs:
        oku_list = [str(p) for p in (meta.get("oku") or []) if str(p).strip()]
        seen_oku = {os.path.normcase(os.path.abspath(p)) for p in oku_list}
        for ref_path in resolved_refs:
            ref_dir = os.path.dirname(ref_path)
            if ref_dir:
                ref_dir_key = os.path.normcase(os.path.abspath(ref_dir))
                if ref_dir_key not in seen_oku:
                    seen_oku.add(ref_dir_key)
                    oku_list.append(ref_dir)
        meta["oku"] = oku_list

    effective_mesaj = mesaj
    if resolved_refs:
        ref_bullets = "\n".join(f"- {p}" for p in resolved_refs)
        if meta.get("gorev_tipi") == "gorsel":
            if mesajlar.get_lang() == "en":
                ref_note = (
                    "Additional reference image(s) for this revision "
                    "(inspect with `read_file` and pass to `image-generator`):\n"
                    f"{ref_bullets}\n\n"
                )
            else:
                ref_note = (
                    "Bu revizyon için ek referans görsel(ler) "
                    "(`read_file` ile incele ve `image-generator` aracına aktar):\n"
                    f"{ref_bullets}\n\n"
                )
        else:
            if mesajlar.get_lang() == "en":
                ref_note = (
                    "Additional reference file(s) mounted read-only for this round "
                    "(inspect with `read_file`):\n"
                    f"{ref_bullets}\n\n"
                )
            else:
                ref_note = (
                    "Bu tur için salt-okunur eklenen ek referans dosya(lar) "
                    "(`read_file` ile incele):\n"
                    f"{ref_bullets}\n\n"
                )
        effective_mesaj = ref_note + mesaj

    g_cfg = meta.get("gorsel_ayarlar")
    if not isinstance(g_cfg, dict) and meta.get("gorev_tipi") == "gorsel":
        g_cfg = {}
        meta["gorsel_ayarlar"] = g_cfg
    if isinstance(g_cfg, dict):
        if not g_cfg.get("orijinal_cikti") and g_cfg.get("cikti"):
            g_cfg["orijinal_cikti"] = g_cfg["cikti"]
        g_cfg["tur_cikti"] = resolved_tur_cikti
        g_cfg["uzerine_yaz"] = bool(uzerine_yaz)
        if resolved_refs:
            existing_refs = [
                str(r) for r in (g_cfg.get("referanslar") or []) if str(r).strip()
            ]
            seen_g_refs = {
                os.path.normcase(os.path.abspath(r)) for r in existing_refs
            }
            for ref_path in resolved_refs:
                rk = os.path.normcase(ref_path)
                if rk not in seen_g_refs:
                    seen_g_refs.add(rk)
                    existing_refs.append(ref_path)
            g_cfg["referanslar"] = existing_refs

    current_tur = meta.get("tur", 1)
    turler = meta.get("turler", [])
    tur_entry: dict[str, Any] = {
        "tur": current_tur,
        "baslangic": meta.get("baslangic_zamani")
        or datetime.now().isoformat(),
        "sure_s": meta.get("sure_s", 0),
        "durum": ortam.effective_task_status(meta),
        "son_adim": meta.get("son_adim"),
        "yazilan_dosyalar": list(meta.get("yazilan_dosyalar", [])),
        "calistirilan_komutlar": list(
            meta.get("calistirilan_komutlar", [])
        ),
        "reddedilen_eylemler": list(meta.get("reddedilen_eylemler", [])),
    }
    if meta.get("takip_mesaji"):
        tur_entry["takip_mesaji"] = meta["takip_mesaji"]
    turler.append(tur_entry)
    meta["turler"] = turler
    meta["tur"] = current_tur + 1
    meta["durum"] = "calisiyor"
    meta["baslangic_zamani"] = datetime.now().isoformat()
    meta["sure_s"] = 0.0
    meta["takip_mesaji"] = effective_mesaj
    meta["hata"] = None
    meta["pid"] = None  # önceki turun agy pid'i ölü; yenisini bekçi yazar
    meta["bekci_pid"] = None
    ortam.save_meta(task_dir, meta)

    # Takip mesajı yalnız -p ile gönderilir (GEMINI.md şişirilmez); kayıt ayrı dosyada tutulur.
    takip_log_path = os.path.join(task_dir, "takip_gecmisi.md")
    with open(takip_log_path, "a", encoding="utf-8") as f:
        f.write(f"## Round {meta['tur']}\n{effective_mesaj}\n\n")

    script_path = ortam.get_cli_entrypoint()
    bekci_proc = subprocess.Popen(
        [sys.executable, script_path, "_bekci", etiket],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        close_fds=True,
        **_platform.popen_detached_kwargs(),
    )
    ortam._record_bekci_pid(task_dir, meta, bekci_proc.pid)

    if bekle:
        code = wait_for_tasks([etiket], zaman_asimi=zaman_asimi)
        if code == 0:
            done_meta = ortam.load_meta(task_dir) or {}
            if done_meta.get("gorev_tipi") == "gorsel" and isinstance(
                done_meta.get("gorsel_sonuc"), dict
            ):
                for line in gorsel.format_gorsel_summary(
                    done_meta["gorsel_sonuc"]
                ):
                    print(line)
        return code
    else:
        print(
            mesajlar.tr(
                "task_started_round", etiket=etiket, tur=meta["tur"]
            )
        )
        return 0


def cmd_devam(args: argparse.Namespace) -> None:
    code = calistir_devam(
        args.etiket,
        args.mesaj,
        bekle=args.bekle,
        cikti=getattr(args, "cikti", None),
        referanslar=list(getattr(args, "referans", None) or []),
        uzerine_yaz=bool(getattr(args, "uzerine_yaz", False)),
    )
    sys.exit(code)


def cmd_dogrula(args: argparse.Namespace) -> None:
    etiket = args.etiket
    komut = getattr(args, "test", None)
    state_root = ortam.get_state_root()
    task_dir = ortam.require_task_dir(etiket, state_root)
    if not os.path.exists(task_dir):
        print(mesajlar.tr("err_task_not_found", etiket=etiket), file=sys.stderr)
        sys.exit(1)

    meta = ortam.load_meta(task_dir)
    if not meta:
        print(mesajlar.tr("err_meta_read", etiket=etiket), file=sys.stderr)
        sys.exit(1)

    if not komut:
        komut = meta.get("dogrulama_komutu")
    if not komut:
        try:
            _, cfg = yapilandirma.find_project_config(
                [
                    str(meta.get("worktree_path") or ""),
                    str(meta.get("git_repo_root") or ""),
                    *[str(p) for p in (meta.get("yaz") or [])],
                ]
            )
            komut = cfg.get("dogrulama_komutu")
        except ValueError as e:
            print(mesajlar.tr("err_config_invalid", err=e), file=sys.stderr)
            sys.exit(1)
    if komut and not getattr(args, "test", None):
        print(
            mesajlar.tr("info_config_verify_cmd", cmd=komut), file=sys.stderr
        )
    if not komut:
        print(mesajlar.tr("err_verify_cmd_missing"), file=sys.stderr)
        sys.exit(1)

    # 1. ETIKET "bitti", "hata" ya da "kayip" durumunda olmalı (canlı çalışıyorsa önce bekle)
    if meta.get("durum") == "calisiyor" and ortam.gorev_canli(meta):
        print(
            mesajlar.tr("err_task_not_finished_verify", etiket=etiket),
            file=sys.stderr,
        )
        sys.exit(1)

    durum = ortam.effective_task_status(meta)
    if durum not in ("bitti", "hata", "kayip"):
        print(
            mesajlar.tr(
                "err_task_not_verifiable", etiket=etiket, durum=durum
            ),
            file=sys.stderr,
        )
        sys.exit(1)

    cwd = None
    if args.cwd:
        cwd = os.path.abspath(os.path.expanduser(args.cwd))
        if not os.path.isdir(cwd):
            print(
                mesajlar.tr("err_cwd_not_found", cwd=args.cwd), file=sys.stderr
            )
            sys.exit(1)
    elif meta.get("worktree_path") and os.path.isdir(
        str(meta["worktree_path"])
    ):
        cwd = str(meta["worktree_path"])

    max_duzeltme = max(0, args.tur)
    duzeltme_sayisi = 0
    deneme = 1
    son_cikti = ""
    while True:
        cikis, cikti = bekci.run_dogrulama_komut(
            komut, cwd=cwd, zaman_asimi=args.zaman_asimi
        )
        son_cikti = cikti
        if cikis == 0:
            ortam._append_dogrulama_record(task_dir, meta, deneme, komut, 0, "")
            print("DOGRULANDI")
            sys.exit(0)

        # Başarısızlık kaydı
        ozet = rapor.extract_dogrulama_ozet(cikti)
        ortam._append_dogrulama_record(
            task_dir, meta, deneme, komut, cikis, ozet
        )

        if duzeltme_sayisi >= max_duzeltme:
            break

        son = rapor.extract_dogrulama_kesit(cikti)
        if mesajlar.get_lang() == "en":
            mesaj = (
                f"Verification failed: {komut}\n"
                f"```\n{son}\n```\n"
                "Fix the root cause; do not relax tests. If a task or test assumption "
                "genuinely conflicts with the codebase, report it in acik_konular."
            )
        else:
            mesaj = (
                f"Doğrulama başarısız: {komut}\n"
                f"```\n{son}\n```\n"
                "Kök nedeni düzelt, testleri gevşetme. Görev veya test varsayımında "
                "gerçek bir çelişki görürsen uydurma yama yapma, acik_konular'da bildir."
            )

        duzeltme_sayisi += 1
        code = calistir_devam(etiket, mesaj, bekle=True)
        if code == 4:
            sys.exit(4)
        if code != 0:
            break

        meta_after = ortam.load_meta(task_dir)
        if meta_after:
            meta = meta_after
        else:
            break

        durum = ortam.effective_task_status(meta)
        if durum not in ("bitti", "hata", "kayip"):
            break

        deneme += 1

    if son_cikti.strip():
        print("\n".join(son_cikti.splitlines()[-20:]), file=sys.stderr)
    print(f"DOGRULANAMADI ({duzeltme_sayisi} tur)")
    sys.exit(1)


def cmd_durum(args: argparse.Namespace) -> None:
    state_root = ortam.get_state_root()
    sadece_aktif = bool(getattr(args, "aktif", False))
    son_limit = getattr(args, "son", None)
    tumu = bool(getattr(args, "tumu", False))
    etiketler: list[str] = []
    if args.etiket is not None:
        ortam.require_task_dir(args.etiket, state_root)
        etiketler = [args.etiket]
    else:
        if os.path.exists(state_root):
            for entry in sorted(os.listdir(state_root)):
                if not tumu and baton_kopru._ARCHIVE_SUFFIX_RE.search(entry):
                    continue
                tdir = os.path.join(state_root, entry)
                if os.path.isdir(tdir) and os.path.exists(
                    os.path.join(tdir, "meta.json")
                ):
                    etiketler.append(entry)

    items: list[dict[str, Any]] = []
    mtimes: dict[str, float] = {}
    kopru_db = baton_kopru.get_kopru_db_path(state_root)
    for etiket in etiketler:
        task_dir = os.path.join(state_root, etiket)
        meta = ortam.load_meta(task_dir)
        if not meta:
            continue

        durum = ortam.effective_task_status(meta)
        if sadece_aktif and durum != "calisiyor":
            continue
        try:
            mtimes[etiket] = os.path.getmtime(os.path.join(task_dir, "meta.json"))
        except OSError:
            mtimes[etiket] = 0.0

        sure, toplam_sure = ortam.get_live_duration_seconds(meta)
        tok_dict = meta.get("token_toplami")
        tokens = (
            int(tok_dict.get("total_tokens") or 0)
            if isinstance(tok_dict, dict)
            else 0
        )
        cache_read_tokens = (
            int(tok_dict.get("cache_read_tokens") or 0)
            if isinstance(tok_dict, dict)
            else 0
        )
        thinking_tokens = (
            int(tok_dict.get("thinking_tokens") or 0)
            if isinstance(tok_dict, dict)
            else 0
        )
        brut_tokens = tokens + cache_read_tokens
        yazilan_sayisi = len(meta.get("yazilan_dosyalar", []))
        son_adim = meta.get("son_adim") or "-"
        bekleyen_sorular = (
            baton_kopru.bekleyen_sorulari_getir(kopru_db, etiket=etiket)
            if durum == "calisiyor"
            else []
        )
        stalled = False
        idle_s = 0.0
        if bekleyen_sorular:
            son_adim = mesajlar.tr(
                "step_waiting_answer", soru_id=bekleyen_sorular[0]["id"]
            )
        elif durum == "calisiyor":
            stalled, idle_s = ortam.is_task_stalled(task_dir, meta)
            if stalled:
                son_adim = mesajlar.tr("step_stalled", sn=int(idle_s))
        raw_model = str(meta.get("model") or "").strip()
        resolved_model = str(meta.get("cozulmus_model") or "").strip()
        gorev_tipi = str(meta.get("gorev_tipi") or "").strip()
        base_model = raw_model or resolved_model or "-"
        if gorev_tipi == "gorsel":
            if base_model == "-":
                model = "nano-banana [gorsel]"
            elif "[gorsel]" not in base_model:
                model = f"{base_model} [gorsel]"
            else:
                model = base_model
        else:
            model = base_model
        tur = meta.get("tur", 1)

        dogrulama_sonucu = "-"
        dogrulama_list = meta.get("dogrulama")
        if isinstance(dogrulama_list, list) and dogrulama_list:
            son_dog = dogrulama_list[-1]
            if isinstance(son_dog, dict):
                cikis = son_dog.get("cikis")
                dogrulama_sonucu = "✓" if cikis == 0 else "✗"

        item_entry: dict[str, Any] = {
            "etiket": etiket,
            "model": model,
            "durum": durum,
            "dogrulama": dogrulama_sonucu,
            "tur": tur,
            "sure": sure,
            "toplam_sure": toplam_sure,
            "son_adim": son_adim,
            "yazilan_dosya_sayisi": yazilan_sayisi,
            "token": tokens,
            "cache_read_token": cache_read_tokens,
            "thinking_token": thinking_tokens,
            "brut_token": brut_tokens,
        }
        if resolved_model:
            item_entry["cozulmus_model"] = resolved_model
        if gorev_tipi:
            item_entry["gorev_tipi"] = gorev_tipi
        if meta.get("worktree_path"):
            item_entry["worktree_path"] = meta.get("worktree_path")
            item_entry["worktree_branch"] = meta.get("worktree_branch")
        if durum == "calisiyor":
            item_entry["takili"] = stalled
            item_entry["hareketsiz_s"] = idle_s
        if bekleyen_sorular:
            item_entry["bekleyen_soru"] = bekleyen_sorular[0]
        items.append(item_entry)

    if args.etiket is None and son_limit is not None and int(son_limit) > 0:
        items.sort(
            key=lambda it: (
                0 if it["durum"] == "calisiyor" else 1,
                -mtimes.get(str(it["etiket"]), 0.0),
            )
        )
        items = items[: int(son_limit)]

    if args.json:
        if args.etiket:
            print(
                json.dumps(
                    items[0] if items else {}, indent=2, ensure_ascii=False
                )
            )
        else:
            print(json.dumps(items, indent=2, ensure_ascii=False))
        return

    if not items:
        print(mesajlar.tr("no_registered_tasks"))
        return

    headers = list(
        mesajlar.MESSAGES.get(mesajlar.get_lang(), mesajlar.MESSAGES["tr"])[
            "headers"
        ]
    )
    rows: list[list[str]] = []
    for it in items:
        sure_val = it["sure"]
        sure_str = (
            f"{sure_val:.1f}s"
            if isinstance(sure_val, (int, float))
            else str(sure_val)
        )
        cache_val = int(it.get("cache_read_token") or 0)
        cache_str = (
            istatistik.format_compact_tokens(cache_val)
            if cache_val > 0
            else "-"
        )
        rows.append(
            [
                str(it["etiket"]),
                str(it["model"]),
                str(it["durum"]),
                str(it["dogrulama"]),
                str(it["tur"]),
                sure_str,
                str(it["son_adim"]),
                str(it["yazilan_dosya_sayisi"]),
                str(it["token"]),
                cache_str,
            ]
        )

    col_widths = [len(h) for h in headers]
    for row in rows:
        for idx, cell in enumerate(row):
            col_widths[idx] = max(col_widths[idx], len(cell))

    header_line = "  ".join(
        h.ljust(col_widths[i]) for i, h in enumerate(headers)
    )
    sep_line = "  ".join("-" * col_widths[i] for i in range(len(headers)))
    print(header_line)
    print(sep_line)
    for row in rows:
        print("  ".join(cell.ljust(col_widths[i]) for i, cell in enumerate(row)))

    if args.etiket and len(items) == 1:
        it0 = items[0]
        c_tok = int(it0.get("cache_read_token") or 0)
        th_tok = int(it0.get("thinking_token") or 0)
        if c_tok > 0 or th_tok > 0:
            net_s = istatistik.format_compact_tokens(int(it0.get("token") or 0))
            cache_s = istatistik.format_compact_tokens(c_tok)
            brut_s = istatistik.format_compact_tokens(
                int(it0.get("brut_token") or 0)
            )
            th_s = istatistik.format_compact_tokens(th_tok)
            if mesajlar.get_lang() == "en":
                print(
                    f"Token breakdown: uncached {net_s} + cache {cache_s} "
                    f"= gross {brut_s} | thinking: {th_s}"
                )
            else:
                print(
                    f"Token detayı: net {net_s} + önbellek {cache_s} "
                    f"= brüt {brut_s} | düşünme: {th_s}"
                )


def wait_for_tasks(
    target_etikets: list[str] | None,
    zaman_asimi: float | None = None,
    *,
    sessiz: bool = False,
) -> int:
    """
    Belirtilen görevler bitene kadar bekler.
    Her biri için tek satır özet yazar. Hepsi 'bitti' ise 0, aksi 1 döner.
    """
    state_root = ortam.get_state_root()
    if target_etikets:
        for etiket in target_etikets:
            try:
                ortam.validate_etiket(etiket, state_root)
            except ValueError as e:
                print(str(e), file=sys.stderr)
                return 1
    else:
        target_etikets = []
        if os.path.exists(state_root):
            for entry in sorted(os.listdir(state_root)):
                if istatistik._ARCHIVE_SUFFIX_RE.search(entry):
                    continue
                tdir = os.path.join(state_root, entry)
                meta = ortam.load_meta(tdir)
                if meta and meta.get("durum") == "calisiyor":
                    target_etikets.append(entry)

    if not target_etikets:
        return 0

    start_wait = time.time()
    finished: dict[str, str] = {}
    kopru_db = baton_kopru.get_kopru_db_path(state_root)

    while True:
        all_done = True
        for etiket in target_etikets:
            if etiket in finished:
                continue
            task_dir = os.path.join(state_root, etiket)
            meta = ortam.load_meta(task_dir)
            if not meta:
                finished[etiket] = "kayip"
                continue

            durum = meta.get("durum")
            if durum == "calisiyor":
                if not ortam.gorev_canli(meta):
                    meta_recheck = ortam.load_meta(task_dir)
                    if meta_recheck:
                        recheck_durum = meta_recheck.get("durum")
                        if recheck_durum != "calisiyor":
                            finished[etiket] = str(recheck_durum)
                        elif ortam.gorev_canli(meta_recheck):
                            all_done = False
                        else:
                            finished[etiket] = "kayip"
                    else:
                        finished[etiket] = "kayip"
                else:
                    bekleyen = baton_kopru.bekleyen_sorulari_getir(
                        kopru_db, etiket=etiket
                    )
                    if bekleyen:
                        q = bekleyen[0]
                        q_out = sys.stderr if sessiz else sys.stdout
                        print(
                            mesajlar.tr(
                                "wait_question",
                                etiket=etiket,
                                soru_id=q["id"],
                                soru=q["soru"],
                            ),
                            file=q_out,
                        )
                        if q.get("baglam"):
                            print(
                                mesajlar.tr(
                                    "wait_question_ctx", baglam=q["baglam"]
                                ),
                                file=q_out,
                            )
                        print(
                            mesajlar.tr(
                                "wait_question_hint",
                                etiket=etiket,
                                soru_id=q["id"],
                            ),
                            file=q_out,
                        )
                        return 4
                    all_done = False
            else:
                finished[etiket] = str(durum)

        if all_done:
            break

        if zaman_asimi is not None and (time.time() - start_wait) >= zaman_asimi:
            for etiket in target_etikets:
                if etiket not in finished:
                    finished[etiket] = "zaman_asimi"
            break

        elapsed_wait = time.time() - start_wait
        if elapsed_wait < 0.5:
            time.sleep(0.02)
        elif elapsed_wait < 2.0:
            time.sleep(0.05)
        else:
            time.sleep(0.2)

    all_bitti = True
    for etiket in target_etikets:
        task_dir = os.path.join(state_root, etiket)
        meta = ortam.load_meta(task_dir) or {}
        st = finished.get(etiket, "bilinmiyor")
        sure = meta.get("sure_s", 0.0)
        tur = meta.get("tur", 1)
        yazilan = len(meta.get("yazilan_dosyalar", []))
        hata = meta.get("hata")

        if st == "bitti":
            if not sessiz:
                print(
                    mesajlar.tr(
                        "wait_completed",
                        etiket=etiket,
                        tur=tur,
                        sure=sure,
                        yazilan=yazilan,
                    )
                )
        elif st == "hata":
            all_bitti = False
            if not sessiz:
                msg = f": {hata}" if hata else ""
                print(
                    mesajlar.tr(
                        "wait_error",
                        etiket=etiket,
                        msg=msg,
                        tur=tur,
                        sure=sure,
                    )
                )
                if rapor.is_invalid_model_error(task_dir, meta, durum=st):
                    print(mesajlar.tr("hint_invalid_model"))
        elif st == "kayip":
            all_bitti = False
            if not sessiz:
                print(mesajlar.tr("wait_lost", etiket=etiket))
        elif st == "iptal":
            all_bitti = False
            if not sessiz:
                print(mesajlar.tr("wait_cancelled", etiket=etiket))
        else:
            all_bitti = False
            if not sessiz:
                print(mesajlar.tr("wait_other", etiket=etiket, st=st, tur=tur))

    return 0 if all_bitti else 1


def cmd_bekle(args: argparse.Namespace) -> None:
    target_etikets = args.etiketler if args.etiketler else None
    code = wait_for_tasks(target_etikets, zaman_asimi=args.zaman_asimi)
    sys.exit(code)


def _build_peer_context_snapshot(
    state_root: str,
    db_path: str,
    etiket: str,
    *,
    proje: str = "",
    limit_chars: int = 1500,
) -> str:
    """Aktif kardeş görevler, proje kapsamlı pano ve okunmamış mesajlardan kısa bir ön bağlam üretir."""
    lines: list[str] = []
    if os.path.isdir(state_root):
        siblings: list[str] = []
        for name in sorted(os.listdir(state_root)):
            if name == etiket:
                continue
            tdir = os.path.join(state_root, name)
            if not os.path.isdir(tdir):
                continue
            meta = ortam.load_meta(tdir)
            if (
                not meta
                or meta.get("durum") != "calisiyor"
                or not ortam.gorev_canli(meta)
            ):
                continue
            yaz_scope = (
                ", ".join(str(p) for p in (meta.get("yaz") or [])) or "read-only"
            )
            siblings.append(f"  - {name}: {yaz_scope}")
        if siblings:
            lines.append(
                "Active sibling tasks:"
                if mesajlar.get_lang() == "en"
                else "Aktif kardeş görevler:"
            )
            lines.extend(siblings[:6])

    board_entries = baton_kopru.pano_oku(db_path, proje=proje)[:10]
    if board_entries:
        lines.append(
            "Shared board:" if mesajlar.get_lang() == "en" else "Ortak pano:"
        )
        for entry in board_entries:
            val = str(entry.get("deger") or "").replace("\n", " ")[:120]
            lines.append(f"  - {entry['anahtar']}: {val}")

    unread = baton_kopru.mesajlari_oku(
        db_path,
        alici=["gemini", f"gemini:{etiket}"],
        sadece_okunmamis=True,
        limit=5,
        okundu_isaretle=False,
        okuyucu=f"gemini:{etiket}",
    )
    if unread:
        lines.append(
            "Unread messages:"
            if mesajlar.get_lang() == "en"
            else "Okunmamış mesajlar:"
        )
        for msg in unread:
            body = str(msg.get("icerik") or "").replace("\n", " ")[:160]
            lines.append(f"  - {msg['gonderen']}: {body}")

    if not lines:
        return ""
    text = "\n".join(lines)
    if len(text) > limit_chars:
        text = text[: max(100, limit_chars - 3)].rstrip() + "..."
    return text


def _print_report_error_details(
    task_dir: str, meta: dict[str, Any] | None
) -> None:
    """Görev hata durumundaysa rapor çıktısına hata ve model ipucunu ekler."""
    if not meta or meta.get("durum") != "hata":
        return
    if meta.get("hata"):
        print(mesajlar.tr("report_error", err=meta["hata"]))
    if rapor.is_invalid_model_error(task_dir, meta):
        print(mesajlar.tr("hint_invalid_model"))


def cmd_rapor(args: argparse.Namespace) -> None:
    etiket = args.etiket
    state_root = ortam.get_state_root()
    task_dir = ortam.require_task_dir(etiket, state_root)
    if not os.path.exists(task_dir):
        print(mesajlar.tr("err_task_not_found", etiket=etiket), file=sys.stderr)
        sys.exit(1)

    if args.ham:
        yanit_path = os.path.join(task_dir, "yanit.md")
        if os.path.exists(yanit_path):
            with open(yanit_path, "r", encoding="utf-8") as f:
                print(f.read())
        else:
            print(mesajlar.tr("no_response_yet"))
        return

    meta = ortam.load_meta(task_dir)
    kopru_db = baton_kopru.get_kopru_db_path(state_root)
    kopru_sorulari = baton_kopru.sorulari_listele(
        kopru_db, etiket=etiket, sadece_bekleyen=False
    )
    kopru_mesajlari = baton_kopru.mesajlari_oku(
        kopru_db,
        kanal=etiket,
        sadece_okunmamis=False,
        limit=10,
        okundu_isaretle=False,
    )
    rapor_path = os.path.join(task_dir, "rapor.json")
    rapor_data: dict[str, Any] | None = None
    if os.path.exists(rapor_path):
        try:
            with open(rapor_path, "r", encoding="utf-8") as f:
                loaded_rapor = json.load(f)
                if isinstance(loaded_rapor, dict):
                    rapor_data = loaded_rapor
        except Exception as e:
            print(mesajlar.tr("err_report_read", err=e), file=sys.stderr)
            sys.exit(1)

    retry_info = (
        (rapor_data or {}).get("yeniden_deneme")
        or (meta.get("yeniden_deneme") if isinstance(meta, dict) else None)
    )

    def _print_retry_section(info: Any) -> None:
        if not isinstance(info, dict):
            return
        toplam = int(info.get("toplam") or 0)
        if toplam <= 0:
            return
        baton_n = int(info.get("baton_deneme") or 0)
        ic_n = int(info.get("ic_503_sayisi") or 0)
        print(mesajlar.tr("report_retries"))
        if mesajlar.get_lang() == "en":
            print(
                f"  - Baton auto-retries: {baton_n} | In-task/subagent 503 recoveries: {ic_n} (total: {toplam})"
            )
        else:
            print(
                f"  - Baton otomatik deneme: {baton_n} | Görev içi/alt-ajan 503: {ic_n} (toplam: {toplam})"
            )
        for neden in info.get("nedenler") or []:
            if str(neden or "").strip():
                print(f"  - {neden}")

    if getattr(args, "json", False):
        payload: dict[str, Any] = {
            "etiket": etiket,
            "durum": ortam.effective_task_status(meta) if meta else None,
            "tur": meta.get("tur", 1) if meta else None,
            "model": meta.get("model") if meta else None,
            "sure_s": meta.get("sure_s", 0.0) if meta else 0.0,
            "rapor": rapor_data,
            "reddedilen_eylemler": list(
                (rapor_data or {}).get("reddedilen_eylemler")
                or ((meta or {}).get("reddedilen_eylemler") or [])
            ),
            "hata": meta.get("hata") if meta else None,
            "worktree_path": meta.get("worktree_path") if meta else None,
            "worktree_branch": meta.get("worktree_branch") if meta else None,
            "kopru_sorulari": kopru_sorulari,
            "kopru_mesajlari": kopru_mesajlari,
        }
        if meta and meta.get("cozulmus_model"):
            payload["cozulmus_model"] = meta.get("cozulmus_model")
        if meta and meta.get("gorev_tipi"):
            payload["gorev_tipi"] = meta.get("gorev_tipi")
        if meta and meta.get("gorsel_sonuc") is not None:
            payload["gorsel_sonuc"] = meta.get("gorsel_sonuc")
        if isinstance(retry_info, dict):
            payload["yeniden_deneme"] = retry_info
        print(json.dumps(payload, indent=2, ensure_ascii=False))
        return

    if rapor_data is None:
        print(mesajlar.tr("no_report_yet"))
        _print_report_error_details(task_dir, meta)
        return

    if (
        meta
        and meta.get("serbest_cikti")
        and rapor_data.get("basarili") is None
    ):
        yanit_path = os.path.join(task_dir, "yanit.md")
        free_text = ""
        if os.path.isfile(yanit_path):
            with open(yanit_path, "r", encoding="utf-8") as f:
                free_text = f.read().strip()
        print(mesajlar.tr("report_title", etiket=etiket))
        if meta.get("worktree_path"):
            print(
                mesajlar.tr(
                    "report_worktree",
                    path=meta["worktree_path"],
                    branch=meta.get("worktree_branch") or "-",
                )
            )
        print()
        print(free_text or str(rapor_data.get("ozet", "-")))
        degisen = rapor_data.get("degisen_dosyalar", [])
        if degisen:
            print(mesajlar.tr("report_changed_files"))
            for d in degisen:
                print(f"  - {d}")
        reddedilen = rapor_data.get("reddedilen_eylemler") or meta.get(
            "reddedilen_eylemler"
        )
        if reddedilen:
            print(mesajlar.tr("report_denied_actions"))
            for act in reddedilen:
                print(f"  - {act}")
        if kopru_sorulari:
            print(mesajlar.tr("report_bridge_questions"))
            for q in kopru_sorulari:
                yanit_txt = f" -> {q['yanit']}" if q.get("yanit") else ""
                print(f"  - [{q['durum']}] {q['id']}: {q['soru']}{yanit_txt}")
        if kopru_mesajlari:
            print(mesajlar.tr("report_bridge_messages"))
            for m in kopru_mesajlari:
                konu_ek = f" [{m['konu']}]" if m.get("konu") else ""
                print(f"  - {m['gonderen']} -> {m['alici']}{konu_ek}: {m['icerik']}")
        _print_retry_section(retry_info)
        _print_report_error_details(task_dir, meta)
        return

    basarili_val = rapor_data.get("basarili")
    if basarili_val is True:
        basarili_str = mesajlar.tr("yes")
    elif basarili_val is False:
        basarili_str = mesajlar.tr("no")
    else:
        basarili_str = mesajlar.tr("not_specified")

    print(mesajlar.tr("report_title", etiket=etiket))
    print(mesajlar.tr("report_success", val=basarili_str))
    if meta and meta.get("worktree_path"):
        print(
            mesajlar.tr(
                "report_worktree",
                path=meta["worktree_path"],
                branch=meta.get("worktree_branch") or "-",
            )
        )
    print(mesajlar.tr("report_summary", ozet=rapor_data.get("ozet", "-")))

    degisen = rapor_data.get("degisen_dosyalar", [])
    print(mesajlar.tr("report_changed_files"))
    if degisen:
        for d in degisen:
            print(f"  - {d}")
    else:
        print(mesajlar.tr("none_item"))

    testler = rapor_data.get("calistirilan_testler", [])
    print(mesajlar.tr("report_tests"))
    if testler:
        for t in testler:
            print(f"  - {t}")
    else:
        print(mesajlar.tr("none_item"))

    acik = rapor_data.get("acik_konular", [])
    print(mesajlar.tr("report_open_issues"))
    if acik:
        for a in acik:
            print(f"  - {a}")
    else:
        print(mesajlar.tr("none_item"))

    tasarim = str(rapor_data.get("tasarim_notlari") or "").strip()
    if tasarim:
        print(mesajlar.tr("report_design_notes"))
        print(f"  {tasarim}")

    if isinstance(meta, dict) and isinstance(meta.get("gorsel_sonuc"), dict):
        g_lines = gorsel.format_gorsel_summary(meta["gorsel_sonuc"])
        if g_lines:
            print(mesajlar.tr("report_delivered_images"))
            for gl in g_lines:
                print(f"  {gl}")

    reddedilen = rapor_data.get("reddedilen_eylemler")
    if not reddedilen and isinstance(meta, dict):
        reddedilen = meta.get("reddedilen_eylemler")
    if reddedilen:
        print(mesajlar.tr("report_denied_actions"))
        for act in reddedilen:
            print(f"  - {act}")

    if kopru_sorulari:
        print(mesajlar.tr("report_bridge_questions"))
        for q in kopru_sorulari:
            yanit_txt = f" -> {q['yanit']}" if q.get("yanit") else ""
            print(f"  - [{q['durum']}] {q['id']}: {q['soru']}{yanit_txt}")

    if kopru_mesajlari:
        print(mesajlar.tr("report_bridge_messages"))
        for m in kopru_mesajlari:
            konu_ek = f" [{m['konu']}]" if m.get("konu") else ""
            print(f"  - {m['gonderen']} -> {m['alici']}{konu_ek}: {m['icerik']}")

    _print_retry_section(retry_info)
    _print_report_error_details(task_dir, meta)


def cmd_diff(args: argparse.Namespace) -> None:
    """Görevin worktree veya yazdığı dosyalarla sınırlı git diff çıktısını gösterir."""
    etiket = args.etiket
    state_root = ortam.get_state_root()
    task_dir = ortam.require_task_dir(etiket, state_root)
    if not os.path.exists(task_dir):
        print(mesajlar.tr("err_task_not_found", etiket=etiket), file=sys.stderr)
        sys.exit(1)
    meta = ortam.load_meta(task_dir)
    if not meta:
        print(mesajlar.tr("err_meta_read", etiket=etiket), file=sys.stderr)
        sys.exit(1)
    stat_only = bool(getattr(args, "stat", False))
    run_audit = bool(getattr(args, "denetle", False))
    diff_tur = getattr(args, "tur", None)
    if diff_tur is not None:
        result = worktree.collect_round_diff(
            meta, int(diff_tur), stat_only=stat_only and not run_audit
        )
        if result.get("error") == "checkpoint_not_found":
            print(
                mesajlar.tr(
                    "err_checkpoint_not_found", etiket=etiket, tur=diff_tur
                ),
                file=sys.stderr,
            )
            sys.exit(1)
    else:
        result = worktree.collect_task_diff(
            meta, task_dir, stat_only=stat_only and not run_audit
        )
    if result.get("error") == "not_git":
        print(mesajlar.tr("err_diff_not_git", etiket=etiket), file=sys.stderr)
        sys.exit(1)
    audit_res = (
        denetle.audit_task_diff(meta, result) if run_audit else None
    )
    if getattr(args, "json", False):
        if audit_res is not None:
            result["denetim"] = audit_res
        print(json.dumps(result, indent=2, ensure_ascii=False))
        sys.exit(0)
    if not result.get("has_changes"):
        print(mesajlar.tr("no_diff_changes", etiket=etiket))
        if audit_res is not None:
            print()
            print(denetle.format_audit(audit_res))
        sys.exit(0)
    if stat_only:
        if result.get("stat"):
            print(result["stat"])
        untracked = result.get("untracked") or []
        if untracked:
            print("Untracked:")
            for uf in untracked:
                print(f"  + {uf}")
    else:
        print(result.get("diff") or result.get("stat") or "")
    if audit_res is not None:
        print()
        print(denetle.format_audit(audit_res))


def cmd_geri_al(args: argparse.Namespace) -> None:
    """Görev worktree'sini belirtilen tur checkpoint'ine geri alır."""
    etiket = args.etiket
    tur = int(args.tur)
    state_root = ortam.get_state_root()
    task_dir = ortam.require_task_dir(etiket, state_root)
    if not os.path.exists(task_dir):
        print(mesajlar.tr("err_task_not_found", etiket=etiket), file=sys.stderr)
        sys.exit(1)
    meta = ortam.load_meta(task_dir)
    if not meta:
        print(mesajlar.tr("err_meta_read", etiket=etiket), file=sys.stderr)
        sys.exit(1)
    if meta.get("durum") == "calisiyor" and ortam.gorev_canli(meta):
        print(
            mesajlar.tr("err_rollback_running", etiket=etiket), file=sys.stderr
        )
        sys.exit(1)
    res = worktree.rollback_worktree_to_round(meta, tur)
    if not res.get("ok"):
        err = res.get("error")
        if err == "checkpoint_not_found":
            print(
                mesajlar.tr(
                    "err_checkpoint_not_found", etiket=etiket, tur=tur
                ),
                file=sys.stderr,
            )
        elif err == "no_worktree":
            print(
                mesajlar.tr("err_apply_no_worktree", etiket=etiket),
                file=sys.stderr,
            )
        else:
            print(
                mesajlar.tr("err_rollback_failed", detail=err),
                file=sys.stderr,
            )
        sys.exit(1)
    meta["aktif_checkpoint_sha"] = str(res.get("sha") or "")
    meta["checkpoints"] = [
        cp
        for cp in (meta.get("checkpoints") or [])
        if isinstance(cp, dict) and int(cp.get("tur", 0)) <= tur
    ]
    ortam.save_meta(task_dir, meta)
    if getattr(args, "json", False):
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return
    print(
        mesajlar.tr(
            "rollback_done",
            etiket=etiket,
            tur=tur,
            sha=str(res.get("sha") or "")[:8],
        )
    )


def _make_markdown_fence(text: str) -> str:
    runs = [len(m.group(0)) for m in re.finditer(r"`{3,}", text or "")]
    return "`" * (max(runs) + 1 if runs else 3)


def _run_claude_ultrareview(
    repo_root: str,
    *,
    base_ref: str = "",
    as_json: bool = False,
    timeout: float = 180.0,
) -> tuple[int, str, str]:
    """Run read-only `claude ultrareview --no-post` in repo_root."""
    cl_bin = baton_kopru.get_claude_binary()
    if not cl_bin or _platform.find_executable(cl_bin) is None:
        return (
            1,
            "",
            f"Error: claude binary not found: {cl_bin} (override with AJAN_CLAUDE).\n",
        )
    cmd = [*_platform.resolve_exec_cmd(cl_bin), "ultrareview", "--no-post"]
    if as_json:
        cmd.append("--json")
    if base_ref:
        cmd.append(base_ref)
    try:
        proc = subprocess.run(
            cmd,
            cwd=repo_root,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=max(10.0, float(timeout)),
        )
        return proc.returncode, proc.stdout or "", proc.stderr or ""
    except subprocess.TimeoutExpired:
        return 1, "", f"Error: claude ultrareview timed out ({timeout}s).\n"
    except OSError as e:
        return 1, "", f"Error: {e}\n"


def _load_rapor_json_payload(
    state_root: str, etiket: str
) -> dict[str, Any]:
    """Load the structured JSON payload matching `baton rapor <etiket> --json`."""
    task_dir = ortam.require_task_dir(etiket, state_root)
    meta = ortam.load_meta(task_dir)
    kopru_db = baton_kopru.get_kopru_db_path(state_root)
    kopru_sorulari = baton_kopru.sorulari_listele(
        kopru_db, etiket=etiket, sadece_bekleyen=False
    )
    kopru_mesajlari = baton_kopru.mesajlari_oku(
        kopru_db,
        kanal=etiket,
        sadece_okunmamis=False,
        limit=10,
        okundu_isaretle=False,
    )
    rapor_path = os.path.join(task_dir, "rapor.json")
    rapor_data: dict[str, Any] | None = None
    if os.path.exists(rapor_path):
        try:
            with open(rapor_path, "r", encoding="utf-8") as f:
                loaded_rapor = json.load(f)
                if isinstance(loaded_rapor, dict):
                    rapor_data = loaded_rapor
        except Exception:
            rapor_data = None
    return {
        "etiket": etiket,
        "durum": ortam.effective_task_status(meta) if meta else None,
        "tur": meta.get("tur", 1) if meta else None,
        "model": meta.get("model") if meta else None,
        "sure_s": meta.get("sure_s", 0.0) if meta else 0.0,
        "rapor": rapor_data,
        "reddedilen_eylemler": list(
            (rapor_data or {}).get("reddedilen_eylemler")
            or ((meta or {}).get("reddedilen_eylemler") or [])
        ),
        "hata": meta.get("hata") if meta else None,
        "worktree_path": meta.get("worktree_path") if meta else None,
        "worktree_branch": meta.get("worktree_branch") if meta else None,
        "kopru_sorulari": kopru_sorulari,
        "kopru_mesajlari": kopru_mesajlari,
    }


def cmd_incele(args: argparse.Namespace) -> None:
    """Mevcut git diff veya belirli bir baton görevinin diff'i için salt-okunur karşıt inceleme başlatır."""
    state_root = ortam.get_state_root()
    motor = str(getattr(args, "motor", "gemini") or "gemini").strip().lower()
    src_task = str(getattr(args, "gorev", "") or "").strip()
    base_ref = str(getattr(args, "base", "") or "").strip()
    as_json = bool(getattr(args, "json", False))
    ur_timeout = float(getattr(args, "zaman_asimi", None) or 180.0)

    if motor == "ultrareview":
        if src_task:
            src_dir = ortam.require_task_dir(src_task, state_root)
            if not os.path.exists(src_dir):
                print(
                    mesajlar.tr("err_task_not_found", etiket=src_task),
                    file=sys.stderr,
                )
                sys.exit(1)
            src_meta = ortam.load_meta(src_dir)
            if not src_meta:
                print(
                    mesajlar.tr("err_meta_read", etiket=src_task),
                    file=sys.stderr,
                )
                sys.exit(1)
            wt_path = str(src_meta.get("worktree_path") or "").strip()
            if not wt_path or not os.path.isdir(wt_path):
                print(
                    mesajlar.tr(
                        "err_ultrareview_needs_worktree", etiket=src_task
                    ),
                    file=sys.stderr,
                )
                sys.exit(1)
            eff_base = base_ref or str(src_meta.get("git_base_sha") or "")
            rc, out_t, err_t = _run_claude_ultrareview(
                wt_path,
                base_ref=eff_base,
                as_json=as_json,
                timeout=ur_timeout,
            )
        else:
            target_dir = os.path.abspath(
                os.path.expanduser(getattr(args, "dizin", "") or os.getcwd())
            )
            repo_root = worktree.find_git_root(target_dir)
            if not repo_root:
                print(mesajlar.tr("err_review_not_git"), file=sys.stderr)
                sys.exit(1)
            rc, out_t, err_t = _run_claude_ultrareview(
                repo_root,
                base_ref=base_ref,
                as_json=as_json,
                timeout=ur_timeout,
            )
        if out_t:
            sys.stdout.write(out_t)
        if err_t:
            sys.stderr.write(err_t)
        sys.exit(rc)

    src_base_sha = ""
    if src_task:
        src_dir = ortam.require_task_dir(src_task, state_root)
        if not os.path.exists(src_dir):
            print(mesajlar.tr("err_task_not_found", etiket=src_task), file=sys.stderr)
            sys.exit(1)
        src_meta = ortam.load_meta(src_dir)
        if not src_meta:
            print(mesajlar.tr("err_meta_read", etiket=src_task), file=sys.stderr)
            sys.exit(1)
        t_diff = worktree.collect_task_diff(src_meta, src_dir, stat_only=False)
        if t_diff.get("error") == "not_git":
            print(mesajlar.tr("err_diff_not_git", etiket=src_task), file=sys.stderr)
            sys.exit(1)
        has_src_wt = bool(
            src_meta.get("worktree_path")
            and os.path.isdir(str(src_meta.get("worktree_path")))
        )
        repo_root = str(
            src_meta.get("worktree_path")
            if has_src_wt
            else (t_diff.get("repo_root") or src_meta.get("git_repo_root") or "")
        )
        if has_src_wt:
            src_base_sha = str(src_meta.get("git_base_sha") or "")
        raw_d = str(t_diff.get("diff") or "")
        cap = 18000
        diff_info = {
            "has_changes": bool(t_diff.get("has_changes")),
            "stat": str(t_diff.get("stat") or ""),
            "diff": raw_d[:cap] if len(raw_d) > cap else raw_d,
            "untracked": list(t_diff.get("untracked") or []),
            "kirpildi": len(raw_d) > cap,
            "base_ref": f"task:{src_task}",
        }
    else:
        target_dir = os.path.abspath(
            os.path.expanduser(getattr(args, "dizin", "") or os.getcwd())
        )
        repo_root = worktree.find_git_root(target_dir)
        if not repo_root:
            print(mesajlar.tr("err_review_not_git"), file=sys.stderr)
            sys.exit(1)
        base_ref = str(getattr(args, "base", "") or "").strip()
        diff_info = worktree.collect_repo_diff(repo_root, base_ref=base_ref)
        if diff_info.get("error") == "invalid_ref":
            print(
                mesajlar.tr("err_review_invalid_ref", ref=base_ref),
                file=sys.stderr,
            )
            sys.exit(1)
    if not diff_info.get("has_changes"):
        if as_json:
            print(
                json.dumps(
                    {
                        "has_changes": False,
                        "base_ref": diff_info.get("base_ref") or "HEAD",
                    },
                    indent=2,
                    ensure_ascii=False,
                )
            )
        else:
            print(
                mesajlar.tr(
                    "review_no_changes", ref=diff_info.get("base_ref") or "HEAD"
                )
            )
        sys.exit(0)

    etiket = str(getattr(args, "etiket", "") or "").strip()
    if not etiket:
        base_tag = f"incele-{datetime.now().strftime('%Y%m%d-%H%M%S')}"
        etiket = base_tag
        idx = 2
        while os.path.exists(os.path.join(state_root, etiket)):
            etiket = f"{base_tag}-{idx}"
            idx += 1
    focus = str(getattr(args, "odak", "") or "").strip()
    stat_txt = str(diff_info.get("stat") or "")
    diff_txt = str(diff_info.get("diff") or "")
    untracked = list(diff_info.get("untracked") or [])
    stat_fence = _make_markdown_fence(stat_txt)
    diff_fence = _make_markdown_fence(diff_txt)
    trunc_note = (
        "\n[Diff truncated; read full files directly under the repo path.]\n"
        if diff_info.get("kirpildi")
        else ""
    )
    untracked_block = (
        "\nUntracked files:\n" + "\n".join(f"  - {u}" for u in untracked)
        if untracked
        else ""
    )
    if mesajlar.get_lang() == "en":
        focus_line = f"\nFocus area: {focus}\n" if focus else ""
        prompt = (
            f"Perform a skeptical, evidence-first read-only adversarial diff review for `{repo_root}` "
            f"(base: `{diff_info['base_ref']}`). Do not modify any files.{focus_line}\n"
            "Look for silent regressions, broken edge cases, relaxed tests (deleted assertions, "
            "widened tolerances, skips), scope creep, and security or secret issues.\n"
            "Rank findings by severity (HIGH/MEDIUM/LOW) with `file:line` evidence and separate "
            "unverified assumptions.\n\n"
            f"### diff --stat\n{stat_fence}\n{stat_txt}\n{stat_fence}{untracked_block}\n\n"
            f"### diff\n{diff_fence}diff\n{diff_txt}\n{diff_fence}{trunc_note}"
        )
    else:
        focus_line = f"\nOdak alanı: {focus}\n" if focus else ""
        prompt = (
            f"`{repo_root}` deposundaki değişiklikler (taban: `{diff_info['base_ref']}`) için "
            f"şüpheci, kanıt odaklı ve salt-okunur karşıt diff incelemesi yap. Hiçbir dosyayı değiştirme.{focus_line}\n"
            "Sessiz regresyon, eksik sınır durumu, test gevşetme (silinen assert, genişletilen eşik, skip), "
            "kapsam kayması ve güvenlik/gizli anahtar risklerini ara.\n"
            "Bulguları önem sırasına (YÜKSEK/ORTA/DÜŞÜK) göre `dosya:satır` kanıtıyla raporla ve "
            "doğrulanmamış varsayımları ayrı belirt.\n\n"
            f"### diff --stat\n{stat_fence}\n{stat_txt}\n{stat_fence}{untracked_block}\n\n"
            f"### diff\n{diff_fence}diff\n{diff_txt}\n{diff_fence}{trunc_note}"
        )

    show_report = bool(getattr(args, "rapor", False))
    dual_engine = motor in ("ikisi", "both")
    want_wait = bool(getattr(args, "bekle", False)) or show_report or dual_engine
    ns = argparse.Namespace(
        etiket=etiket,
        gorev_dosyalari=None,
        mesaj=prompt,
        model=getattr(args, "model", None),
        orkestra=False,
        effort=getattr(args, "effort", None),
        yaz=[],
        oku=[repo_root],
        komut=[],
        sure=getattr(args, "sure", None),
        sandbox=True,
        izin_ekle=False,
        gecici_izin=False,
        serbest_cikti=True,
        kopru=False,
        kopru_yok=bool(getattr(args, "kopru_yok", False)),
        worktree=None,
        worktree_yok=True,
        sonra=[],
        hareketsiz_sure=None,
        maks_token=getattr(args, "maks_token", None),
        bekle=want_wait,
        _bekle_zaman_asimi=getattr(args, "zaman_asimi", None),
        _bekle_return=show_report or dual_engine,
        _bekle_sessiz=as_json and (show_report or dual_engine),
    )
    code = cmd_baslat(ns)
    if show_report or dual_engine:
        if dual_engine and as_json:
            gemini_payload = _load_rapor_json_payload(state_root, etiket)
            ur_rc, ur_out, ur_err = _run_claude_ultrareview(
                repo_root,
                base_ref=base_ref or src_base_sha,
                as_json=True,
                timeout=ur_timeout,
            )
            ur_parsed: Any = None
            if ur_out.strip():
                try:
                    ur_parsed = json.loads(ur_out)
                except ValueError:
                    ur_parsed = ur_out.strip()
            combined = {
                "motor": motor,
                "etiket": etiket,
                "gemini": {
                    "cikis_kodu": int(code or 0),
                    **gemini_payload,
                },
                "ultrareview": {
                    "cikis_kodu": ur_rc,
                    "sonuc": ur_parsed,
                    "hata": ur_err.strip() or None,
                },
            }
            print(json.dumps(combined, indent=2, ensure_ascii=False))
            sys.exit(int(code or ur_rc))
        if as_json:
            cmd_rapor(argparse.Namespace(etiket=etiket, ham=False, json=True))
            sys.exit(int(code or 0))
        if code == 0:
            if dual_engine:
                print("=== Gemini Review ===")
            cmd_rapor(argparse.Namespace(etiket=etiket, ham=False, json=False))
        if dual_engine:
            print("\n=== Claude Ultrareview ===")
            ur_rc, ur_out, ur_err = _run_claude_ultrareview(
                repo_root,
                base_ref=base_ref or src_base_sha,
                as_json=False,
                timeout=ur_timeout,
            )
            if ur_out:
                sys.stdout.write(ur_out)
            if ur_err:
                sys.stderr.write(ur_err)
            sys.exit(int(code or ur_rc))
        sys.exit(int(code or 0))


def cmd_denetle(args: argparse.Namespace) -> None:
    """Görev diff'ini statik olarak denetler (test gevşetme, kapsam, silme, gizli anahtar)."""
    etiket = args.etiket
    state_root = ortam.get_state_root()
    task_dir = ortam.require_task_dir(etiket, state_root)
    if not os.path.exists(task_dir):
        print(mesajlar.tr("err_task_not_found", etiket=etiket), file=sys.stderr)
        sys.exit(1)
    meta = ortam.load_meta(task_dir)
    if not meta:
        print(mesajlar.tr("err_meta_read", etiket=etiket), file=sys.stderr)
        sys.exit(1)
    diff_res = worktree.collect_task_diff(meta, task_dir, stat_only=False)
    if diff_res.get("error") == "not_git":
        print(mesajlar.tr("err_diff_not_git", etiket=etiket), file=sys.stderr)
        sys.exit(1)
    audit_res = denetle.audit_task_diff(meta, diff_res)
    if getattr(args, "json", False):
        print(json.dumps(audit_res, indent=2, ensure_ascii=False))
    else:
        print(denetle.format_audit(audit_res))
    if getattr(args, "siki", False) and audit_res["uyari_sayisi"] > 0:
        sys.exit(1)


def cmd_uygula(args: argparse.Namespace) -> None:
    """Worktree görevindeki değişiklikleri ana depoya güvenli şekilde uygular."""
    etiket = args.etiket
    state_root = ortam.get_state_root()
    task_dir = ortam.require_task_dir(etiket, state_root)
    if not os.path.exists(task_dir):
        print(mesajlar.tr("err_task_not_found", etiket=etiket), file=sys.stderr)
        sys.exit(1)
    meta = ortam.load_meta(task_dir)
    if not meta:
        print(mesajlar.tr("err_meta_read", etiket=etiket), file=sys.stderr)
        sys.exit(1)
    if meta.get("durum") == "calisiyor" and ortam.gorev_canli(meta):
        print(
            mesajlar.tr("err_apply_running", etiket=etiket), file=sys.stderr
        )
        sys.exit(1)
    yontem = str(getattr(args, "yontem", "patch") or "patch")
    onizle = bool(getattr(args, "onizle", False))
    temizle = bool(getattr(args, "temizle", False))
    res = worktree.apply_worktree(
        meta, task_dir, yontem=yontem, onizle=onizle, temizle=temizle
    )
    if not res.get("ok"):
        err_key = str(res.get("error_key") or "err_apply_conflict")
        if err_key == "err_apply_dirty_repo":
            msg = mesajlar.tr(
                err_key, files=", ".join(res.get("dirty") or [])
            )
        elif err_key == "err_apply_conflict":
            msg = mesajlar.tr(err_key, detail=res.get("detail") or "")
        else:
            msg = mesajlar.tr(err_key, etiket=etiket)
        if getattr(args, "json", False):
            print(json.dumps({**res, "hata": msg}, indent=2, ensure_ascii=False))
        else:
            print(msg, file=sys.stderr)
        sys.exit(1)

    if not onizle and (not res.get("no_changes") or res.get("cleaned")):
        if not res.get("no_changes"):
            meta["worktree_uygulandi"] = True
        if res.get("cleaned"):
            meta["worktree_path"] = None
        ortam.save_meta(task_dir, meta)

    if getattr(args, "json", False):
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return
    if res.get("no_changes"):
        print(mesajlar.tr("apply_no_changes", etiket=etiket))
    elif onizle:
        print(
            mesajlar.tr(
                "apply_dry_run_ok",
                yontem=yontem,
                adet=len(res.get("files") or []),
            )
        )
        for fpath in res.get("files") or []:
            print(f"  - {fpath}")
    else:
        print(
            mesajlar.tr(
                "apply_done",
                yontem=yontem,
                etiket=etiket,
                adet=len(res.get("files") or []),
            )
        )


def cmd_istatistik(args: argparse.Namespace) -> None:
    """Son N gündeki görev başarı, süre, token, hata ve reddedilen eylem istatistiklerini gösterir."""
    state_root = ortam.get_state_root()
    gun = int(getattr(args, "gun", 30))
    stats = istatistik.collect_stats(state_root, gun=gun)
    if getattr(args, "json", False):
        print(json.dumps(stats, indent=2, ensure_ascii=False))
        return
    print(
        istatistik.format_stats(
            stats, show_errors=bool(getattr(args, "hatalar", False))
        )
    )


def cmd_izle(args: argparse.Namespace) -> None:
    tumu = bool(getattr(args, "tumu", False))
    etiket = getattr(args, "etiket", None)
    if (tumu and etiket is not None) or (not tumu and not etiket):
        print(mesajlar.tr("err_watch_args"), file=sys.stderr)
        sys.exit(1)
    state_root = ortam.get_state_root()
    if tumu:
        inc_claude = bool(
            getattr(args, "claude_ajanlari", False)
            or os.environ.get("AJAN_CLAUDE_AJANLARI", "").strip().lower()
            in ("1", "true", "yes")
        )
        istatistik.watch_all_tasks(
            state_root,
            aralik=float(getattr(args, "aralik", 1.0) or 1.0),
            tek_kare=bool(getattr(args, "tek_kare", False)),
            include_claude_agents=inc_claude,
        )
        return
    task_dir = ortam.require_task_dir(etiket, state_root)
    if not os.path.exists(task_dir):
        print(mesajlar.tr("err_task_not_found", etiket=etiket), file=sys.stderr)
        sys.exit(1)

    olaylar_path = os.path.join(task_dir, "olaylar.jsonl")
    print(mesajlar.tr("watching_events", etiket=etiket))

    waited = 0
    while not os.path.exists(olaylar_path) and waited < 50:
        if not ortam._is_izle_active(task_dir, etiket):
            break
        time.sleep(0.1)
        waited += 1

    if not os.path.exists(olaylar_path):
        print(mesajlar.tr("event_file_not_found"))
        return

    with open(olaylar_path, "r", encoding="utf-8") as f:
        try:
            while True:
                pos = f.tell()
                line = f.readline()
                if line:
                    if not line.endswith("\n"):
                        if not ortam._is_izle_active(task_dir, etiket):
                            break
                        f.seek(pos)
                        time.sleep(0.05)
                        continue
                    line_str = line.strip()
                    if not line_str:
                        continue
                    try:
                        ev = json.loads(line_str)
                        ev_type = ev.get("event")
                        ts = datetime.now().strftime("%H:%M:%S")
                        if ev_type == "init":
                            print(
                                f"[{ts}] BAŞLANGIÇ: Model={ev.get('init', {}).get('model')}"
                            )
                        elif ev_type == "step_update":
                            su = ev.get("step_update", {})
                            s_idx = su.get("step_index", 0)
                            t_name = su.get("tool_name")
                            if t_name:
                                t_info = su.get("tool_info", {})
                                params = (
                                    t_info.get("parameters", {})
                                    if isinstance(t_info, dict)
                                    else {}
                                )
                                detail = (
                                    rapor.extract_file_path(params)
                                    or rapor.extract_command(params)
                                    or ""
                                )
                                print(
                                    f"[{ts}] ADIM {s_idx}: {t_name} {detail}".strip()
                                )
                            elif su.get("step_type"):
                                print(
                                    f"[{ts}] ADIM {s_idx}: {su.get('step_type')}"
                                )
                        elif ev_type == "result":
                            res = ev.get("result", {})
                            print(
                                f"[{ts}] SONUÇ: {res.get('status')} ({res.get('duration_seconds')}s)"
                            )
                    except Exception:
                        pass
                else:
                    if not ortam._is_izle_active(task_dir, etiket):
                        break
                    time.sleep(0.2)
        except KeyboardInterrupt:
            print(mesajlar.tr("watching_stopped"))


def cmd_iptal(args: argparse.Namespace) -> None:
    etiket = args.etiket
    state_root = ortam.get_state_root()
    task_dir = ortam.require_task_dir(etiket, state_root)
    if not os.path.exists(task_dir):
        print(mesajlar.tr("err_task_not_found", etiket=etiket), file=sys.stderr)
        sys.exit(1)

    meta = ortam.load_meta(task_dir)
    if not meta:
        print(mesajlar.tr("err_meta_read", etiket=etiket), file=sys.stderr)
        sys.exit(1)

    if meta.get("durum") != "calisiyor" or not ortam.gorev_canli(meta):
        print(
            mesajlar.tr(
                "err_task_not_running",
                etiket=etiket,
                durum=meta.get("durum", "bilinmiyor"),
            ),
            file=sys.stderr,
        )
        sys.exit(1)

    pid = meta.get("pid")
    bekci_pid = meta.get("bekci_pid")

    # Önce meta'ya durum="iptal" yaz (bekçi yarışını önler)
    meta["durum"] = "iptal"
    ortam.save_meta(task_dir, meta)

    # SIGTERM gönder (önce agy süreç grubu, sonra bekçi)
    if pid and ortam.is_pid_alive(pid):
        _platform.terminate_pid_tree(pid, force=False, include_group=True)

    if bekci_pid and ortam.is_pid_alive(bekci_pid):
        _platform.terminate_pid_tree(
            bekci_pid, force=False, include_group=False
        )

    # 5 saniye boyunca sonlanmayı bekle (bekçi yeni pid yazdıysa onu da yakala)
    start_t = time.time()
    while time.time() - start_t < 5.0:
        cur_m = ortam.load_meta(task_dir)
        if cur_m and cur_m.get("pid") and cur_m.get("pid") != pid:
            pid = cur_m.get("pid")
            if pid and ortam.is_pid_alive(pid):
                _platform.terminate_pid_tree(
                    pid, force=False, include_group=True
                )
        pid_alive = bool(pid and ortam.is_pid_alive(pid))
        bekci_alive = bool(bekci_pid and ortam.is_pid_alive(bekci_pid))
        if not pid_alive and not bekci_alive:
            break
        time.sleep(0.05)
    else:
        cur_m = ortam.load_meta(task_dir)
        if cur_m and cur_m.get("pid"):
            pid = cur_m.get("pid")
        # Hala canlıysa zorla sonlandır (SIGKILL / taskkill /F)
        if pid and ortam.is_pid_alive(pid):
            _platform.terminate_pid_tree(pid, force=True, include_group=True)
        if bekci_pid and ortam.is_pid_alive(bekci_pid):
            _platform.terminate_pid_tree(
                bekci_pid, force=True, include_group=False
            )

    # Bekçi, ölmeden önce kendi sözlüğüyle "calisiyor" yazmış olabilir; iptali kalıcı yap.
    final_meta = ortam.load_meta(task_dir) or meta
    if final_meta.get("durum") != "iptal":
        final_meta["durum"] = "iptal"
        ortam.save_meta(task_dir, final_meta)
    baton_kopru.sorulari_iptal_et(
        baton_kopru.get_kopru_db_path(state_root), etiket
    )
    print(mesajlar.tr("task_cancelled", etiket=etiket))


def cmd_temizle(args: argparse.Namespace) -> None:
    gun = max(0, int(args.gun))
    state_root = ortam.get_state_root()
    if not os.path.exists(state_root):
        print(mesajlar.tr("no_tasks_to_clean"))
        return

    now = time.time()
    cutoff = now - (gun * 86400)
    cleaned = 0
    for entry in os.listdir(state_root):
        tdir = os.path.join(state_root, entry)
        if not os.path.isdir(tdir):
            continue
        meta = ortam.load_meta(tdir)
        if meta is None:
            continue
        if meta.get("durum") == "calisiyor" and ortam.gorev_canli(meta):
            continue

        try:
            mtime = os.path.getmtime(tdir)
            if mtime < cutoff:
                wt_here = str(meta.get("worktree_path") or "").strip()
                wt_abs = os.path.abspath(wt_here) if wt_here else ""
                devredilen = str(meta.get("worktree_devredildi") or "").strip()
                wt_referenced_elsewhere = bool(
                    devredilen
                    and os.path.isdir(os.path.join(state_root, devredilen))
                )
                if wt_abs and not wt_referenced_elsewhere:
                    for other in os.listdir(state_root):
                        if other == entry:
                            continue
                        odir = os.path.join(state_root, other)
                        if not os.path.isdir(odir):
                            continue
                        ometa = ortam.load_meta(odir)
                        if not ometa:
                            continue
                        owt = str(ometa.get("worktree_path") or "").strip()
                        if owt and os.path.normcase(os.path.abspath(owt)) == os.path.normcase(wt_abs):
                            wt_referenced_elsewhere = True
                            break
                wt_inside_tdir = bool(
                    wt_abs
                    and os.path.normcase(wt_abs)
                    == os.path.normcase(
                        os.path.join(os.path.abspath(tdir), "worktree")
                    )
                )
                if meta.get("durum") == "devredildi" and wt_referenced_elsewhere:
                    continue
                if (
                    wt_here
                    and meta.get("worktree_repo_root")
                    and not wt_referenced_elsewhere
                ):
                    worktree.remove_worktree(
                        str(meta["worktree_repo_root"]),
                        wt_here,
                        branch_name=str(meta.get("worktree_branch") or ""),
                        etiket=str(meta.get("etiket") or entry),
                    )
                cid = str(meta.get("conversation_id") or "").strip()
                keep_agy = bool(getattr(args, "agy_temizleme", False))
                if cid and not keep_agy:
                    try:
                        subprocess.run(
                            [
                                *_platform.resolve_exec_cmd(ortam.get_agy_binary()),
                                "conversations",
                                "clean",
                                cid,
                                "-y",
                            ],
                            capture_output=True,
                            timeout=5.0,
                        )
                    except Exception:
                        pass
                if wt_referenced_elsewhere and wt_inside_tdir:
                    # Devredilen worktree alt dizini başka görev tarafından kullanılıyor; üst dosyaları silip minimal işaretçi bırak.
                    for item in os.listdir(tdir):
                        if item in ("worktree", "meta.json"):
                            continue
                        p_item = os.path.join(tdir, item)
                        if os.path.isdir(p_item) and not os.path.islink(p_item):
                            shutil.rmtree(p_item)
                        else:
                            os.unlink(p_item)
                    ortam.save_meta(
                        tdir,
                        {
                            "etiket": str(meta.get("etiket") or entry),
                            "durum": "devredildi",
                            "worktree_path": wt_here,
                            "worktree_repo_root": meta.get("worktree_repo_root"),
                            "worktree_branch": meta.get("worktree_branch"),
                            "worktree_devredildi": devredilen or None,
                        },
                    )
                    if gun > 0:
                        old_t = mtime
                        os.utime(tdir, (old_t, old_t))
                else:
                    shutil.rmtree(tdir)
                media_cache_dir = os.path.join(state_root, ".medya_hazir", entry)
                if os.path.isdir(media_cache_dir):
                    shutil.rmtree(media_cache_dir, ignore_errors=True)
                print(mesajlar.tr("task_deleted", entry=entry))
                cleaned += 1
        except Exception:
            pass
    print(mesajlar.tr("tasks_cleaned", cleaned=cleaned))
    kopru_db = baton_kopru.get_kopru_db_path(state_root)
    db_cleaned = baton_kopru.kopru_temizle(kopru_db, gun=gun)
    if (
        db_cleaned["mesaj"]
        or db_cleaned["soru"]
        or db_cleaned.get("pano", 0)
    ):
        print(
            mesajlar.tr(
                "bridge_cleaned",
                mesaj=db_cleaned["mesaj"],
                soru=db_cleaned["soru"],
                pano=db_cleaned.get("pano", 0),
            )
        )


def cmd_sikistir(args: argparse.Namespace) -> None:
    """Bitmiş bir görevin agy oturumunu `agy conversations compact` ile sıkıştırır."""
    etiket = args.etiket
    state_root = ortam.get_state_root()
    task_dir = ortam.require_task_dir(etiket, state_root)
    if not os.path.exists(task_dir):
        print(mesajlar.tr("err_task_not_found", etiket=etiket), file=sys.stderr)
        sys.exit(1)
    meta = ortam.load_meta(task_dir)
    if not meta:
        print(mesajlar.tr("err_meta_read", etiket=etiket), file=sys.stderr)
        sys.exit(1)
    if meta.get("durum") == "calisiyor" and ortam.gorev_canli(meta):
        print(mesajlar.tr("err_task_not_finished", etiket=etiket), file=sys.stderr)
        sys.exit(1)
    cid = str(meta.get("conversation_id") or "").strip()
    if not cid:
        print(mesajlar.tr("err_no_conv_id", etiket=etiket), file=sys.stderr)
        sys.exit(1)
    if not ortam._require_agy_binary():
        sys.exit(1)
    try:
        proc = subprocess.run(
            [
                *_platform.resolve_exec_cmd(ortam.get_agy_binary()),
                "conversations",
                "compact",
                cid,
                "-y",
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=60.0,
        )
    except Exception as e:
        print(mesajlar.tr("err_compact_failed", detail=e), file=sys.stderr)
        sys.exit(1)
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or f"exit {proc.returncode}").strip()
        print(mesajlar.tr("err_compact_failed", detail=detail), file=sys.stderr)
        sys.exit(1)
    print(mesajlar.tr("compact_done", etiket=etiket, cid=cid))


def cmd_izin_kontrol(args: argparse.Namespace) -> None:
    settings_path = ortam.get_settings_path()
    yaz_list = [
        os.path.abspath(os.path.expanduser(p)) for p in (args.yaz or [])
    ]
    komut_list = [c.strip() for c in (args.komut or []) if c.strip()]

    missing = izinler.check_permissions(yaz_list, komut_list, settings_path)
    if missing:
        if getattr(args, "izin_ekle", False):
            try:
                bak = izinler.add_permissions(missing, settings_path)
            except ValueError as e:
                print(str(e), file=sys.stderr)
                sys.exit(1)
            print(mesajlar.tr("permissions_added", bak=bak))
            for r in missing:
                print(f"  + {r}")
            sys.exit(0)
        else:
            print(mesajlar.tr("missing_permissions_detected"), file=sys.stderr)
            for r in missing:
                print(f"  {r}", file=sys.stderr)
            sys.exit(2)
    else:
        print(mesajlar.tr("all_permissions_present"))
        sys.exit(0)


def cmd_modeller(args: argparse.Namespace) -> None:
    """Kullanılabilir modelleri, Gemini ailelerini ve takma adları listeler."""
    catalog = katalog.load_catalog(refresh=bool(getattr(args, "yenile", False)))
    models = catalog["models"]
    kaynak = catalog["kaynak"]

    fams = katalog.families(models)
    aliases = katalog.build_aliases(models)
    orchs = katalog.orchestrators(models)
    orch_aliases = katalog.build_orchestrator_aliases(models)
    orch_aliases_by_id: dict[str, list[str]] = {}
    for alias_name, target_id in orch_aliases.items():
        orch_aliases_by_id.setdefault(target_id, []).append(alias_name)
    varsayilan_id = katalog.default_model(models=models)
    m_def = katalog.GEMINI_MODEL_RE.fullmatch(varsayilan_id)
    varsayilan_aile = m_def.group(2) if m_def else None

    ordered_family_names = [a for a in katalog.PREFERRED_FAMILIES if a in fams] + [
        a for a in fams if a not in katalog.PREFERRED_FAMILIES
    ]

    if getattr(args, "json", False):
        aileler_json: dict[str, dict[str, Any]] = {}
        for aile in ordered_family_names:
            info = fams[aile]
            aileler_json[aile] = {
                "surum": ".".join(str(x) for x in info["surum"])
                if info["surum"]
                else "",
                "seviyeler": dict(info["seviyeler"]),
            }
        orkestra_json = {
            "takma_adlar": orch_aliases,
            "modeller": [
                {
                    "id": o["id"],
                    "ad": o["ad"],
                    "sonek": o["sonek"],
                    "takma_adlar": list(orch_aliases_by_id.get(o["id"], [])),
                }
                for o in orchs
            ],
        }
        payload = {
            "kaynak": kaynak,
            "varsayilan": varsayilan_id,
            "varsayilan_aile": varsayilan_aile,
            "takma_adlar": aliases,
            "aileler": aileler_json,
            "orkestra": orkestra_json,
            "modeller": models,
        }
        print(json.dumps(payload, indent=2, ensure_ascii=False))
        return

    kaynak_label = mesajlar.tr(f"models_source_{kaynak}")
    varsayilan_disp = (
        f"{varsayilan_id} ({varsayilan_aile})"
        if varsayilan_aile
        else varsayilan_id
    )
    print(
        mesajlar.tr(
            "models_header",
            kaynak=kaynak_label,
            adet=len(models),
            varsayilan=varsayilan_disp,
        )
    )

    aliases_by_id: dict[str, list[str]] = {}
    for alias_name, target_id in aliases.items():
        aliases_by_id.setdefault(target_id, []).append(alias_name)

    print()
    print(mesajlar.tr("models_gemini_families"))
    if ordered_family_names:
        for aile in ordered_family_names:
            info = fams[aile]
            surum_str = ".".join(str(x) for x in info["surum"])
            is_def_fam = (
                varsayilan_aile == aile
                and varsayilan_id in info["seviyeler"].values()
            )
            fam_suffix = (
                f" * {mesajlar.tr('models_default_tag')}" if is_def_fam else ""
            )
            ver_suffix = f" (v{surum_str})" if surum_str else ""
            print(f"  {aile}{ver_suffix}{fam_suffix}")
            for lvl in katalog.LEVEL_ORDER:
                mid = info["seviyeler"].get(lvl)
                if not mid:
                    continue
                al_list = aliases_by_id.get(mid, [])
                al_str = f"  [{', '.join(al_list)}]" if al_list else ""
                mark = " *" if mid == varsayilan_id else ""
                print(f"    {lvl:<6}  {mid}{al_str}{mark}")
    else:
        print(mesajlar.tr("models_none_gemini"))

    orch_ids = {o["id"] for o in orchs}
    if orchs:
        print()
        print(mesajlar.tr("models_orchestrators"))
        for o in orchs:
            al_list = orch_aliases_by_id.get(o["id"], [])
            al_str = f"  [{', '.join(al_list)}]" if al_list else ""
            mark = (
                f" * {mesajlar.tr('models_default_tag')}"
                if o["id"] == varsayilan_id
                else ""
            )
            print(f"  {o['id']}  ({o['ad']}){al_str}{mark}")

    other_gemini = [
        m
        for m in models
        if m["id"].startswith("gemini-")
        and not katalog.GEMINI_MODEL_RE.fullmatch(m["id"])
        and m["id"] not in orch_ids
    ]
    if other_gemini:
        print()
        print(mesajlar.tr("models_other_gemini"))
        for m in other_gemini:
            mark = (
                f" * {mesajlar.tr('models_default_tag')}"
                if m["id"] == varsayilan_id
                else ""
            )
            print(f"  {m['id']}  ({m['ad']}){mark}")

    non_gemini = [m for m in models if not m["id"].startswith("gemini-")]
    if non_gemini:
        print()
        print(mesajlar.tr("models_non_gemini", adet=len(non_gemini)))
        names = [
            f"{m['id']} *" if m["id"] == varsayilan_id else m["id"]
            for m in non_gemini
        ]
        print("  " + ", ".join(names))


def cmd_yanitla(args: argparse.Namespace) -> None:
    """Çalışan görevden gelen canlı soruyu yanıtlar."""
    state_root = ortam.get_state_root()
    etiket = args.etiket
    ortam.require_task_dir(etiket, state_root)
    db_path = baton_kopru.get_kopru_db_path(state_root)
    sonuc = baton_kopru.soru_yanitla(
        db_path,
        yanit=args.mesaj,
        soru_id=getattr(args, "soru_id", "") or "",
        etiket=etiket,
        yanitlayan="claude",
    )
    if sonuc is None:
        print(
            mesajlar.tr("err_no_pending_question", etiket=etiket),
            file=sys.stderr,
        )
        sys.exit(1)
    print(mesajlar.tr("answer_sent", etiket=etiket, soru_id=sonuc["id"]))


def cmd_mesaj(args: argparse.Namespace) -> None:
    """Ortak mesaj otobüsü (gonder / oku)."""
    state_root = ortam.get_state_root()
    db_path = baton_kopru.get_kopru_db_path(state_root)
    sub = args.mesaj_command
    if sub in ("gonder", "send"):
        res = baton_kopru.mesaj_gonder(
            db_path,
            gonderen=getattr(args, "kimden", "") or "claude",
            alici=args.alici,
            icerik=args.mesaj,
            kanal=getattr(args, "kanal", "") or "genel",
            konu=getattr(args, "konu", "") or "",
        )
        print(
            mesajlar.tr(
                "msg_sent",
                id=res["id"],
                gonderen=res["gonderen"],
                alici=res["alici"],
                kanal=res["kanal"],
            )
        )
    elif sub in ("oku", "read"):
        items = baton_kopru.mesajlari_oku(
            db_path,
            kanal=getattr(args, "kanal", "") or "",
            alici=getattr(args, "alici", "") or "",
            sadece_okunmamis=not bool(getattr(args, "tumu", False)),
            limit=int(getattr(args, "limit", 20) or 20),
            okundu_isaretle=not bool(getattr(args, "isaretleme", False)),
        )
        if getattr(args, "json", False):
            print(json.dumps(items, indent=2, ensure_ascii=False))
            return
        if not items:
            print(mesajlar.tr("no_messages"))
            return
        for it in items:
            konu_ek = f" [{it['konu']}]" if it["konu"] else ""
            print(
                f"#{it['id']} {it['zaman']} ({it['kanal']}) "
                f"{it['gonderen']} -> {it['alici']}{konu_ek}: {it['icerik']}"
            )


def _normalize_cli_proje(raw_proje: str) -> str:
    val = (raw_proje or "").strip()
    if not val:
        return ""
    norm = baton_kopru._normalize_proje(val)
    if norm and os.path.exists(norm):
        return worktree.find_git_root(norm) or norm
    return norm


def cmd_pano(args: argparse.Namespace) -> None:
    """Ortak koordinasyon panosu (yaz / oku / sil)."""
    state_root = ortam.get_state_root()
    db_path = baton_kopru.get_kopru_db_path(state_root)
    sub = args.pano_command
    proje_norm = _normalize_cli_proje(getattr(args, "proje", "") or "")
    if sub in ("yaz", "set"):
        try:
            res = baton_kopru.pano_yaz(
                db_path,
                anahtar=args.anahtar,
                deger=args.deger,
                yazar=getattr(args, "yazar", "") or "claude",
                proje=proje_norm,
            )
        except ValueError as e:
            print(str(e), file=sys.stderr)
            sys.exit(1)
        print(mesajlar.tr("board_written", anahtar=res["anahtar"]))
    elif sub in ("oku", "get"):
        items = baton_kopru.pano_oku(
            db_path,
            anahtar=getattr(args, "anahtar", "") or "",
            proje=proje_norm,
        )
        if getattr(args, "json", False):
            print(json.dumps(items, indent=2, ensure_ascii=False))
            return
        if not items:
            print(mesajlar.tr("board_empty"))
            return
        for it in items:
            proje_ek = (
                f" [{os.path.basename(it['proje'].rstrip('/')) or it['proje']}]"
                if it.get("proje")
                else ""
            )
            print(
                f"{it['anahtar']}{proje_ek} ({it['yazar']}, {it['guncelleme']}): {it['deger']}"
            )
    elif sub in ("sil", "del", "rm", "delete"):
        try:
            res = baton_kopru.pano_sil(
                db_path, anahtar=args.anahtar, proje=proje_norm
            )
        except ValueError as e:
            print(str(e), file=sys.stderr)
            sys.exit(1)
        if res["silindi"]:
            print(mesajlar.tr("board_deleted", anahtar=res["anahtar"]))
        else:
            print(
                mesajlar.tr("board_not_found", anahtar=res["anahtar"]),
                file=sys.stderr,
            )
            sys.exit(1)


def cmd_hooks(args: argparse.Namespace) -> None:
    """Claude Code yaşam döngüsü kancalarını yönetir (install|status|remove)."""
    sub = args.hooks_command
    scope = getattr(args, "scope", "project") or "project"
    proj_dir = getattr(args, "dizin", None) or None
    try:
        settings_path = hooks.resolve_settings_path(scope, project_dir=proj_dir)
    except ValueError as e:
        print(str(e), file=sys.stderr)
        sys.exit(1)

    as_json = bool(getattr(args, "json", False))
    try:
        if sub in ("install", "kur"):
            res = hooks.install_hooks(settings_path)
            if as_json:
                print(json.dumps(res, indent=2, ensure_ascii=False))
                return
            print(
                mesajlar.tr(
                    "hooks_installed",
                    path=res["path"],
                    events=", ".join(res["installed"]),
                )
            )
        elif sub in ("status", "durum"):
            res = hooks.status_hooks(settings_path)
            if as_json:
                print(json.dumps(res, indent=2, ensure_ascii=False))
                return
            if res["all_installed"]:
                print(
                    mesajlar.tr(
                        "hooks_status_ok",
                        path=res["path"],
                        events=", ".join(res["installed"]),
                    )
                )
            else:
                print(
                    mesajlar.tr(
                        "hooks_status_missing",
                        path=res["path"],
                        missing=", ".join(res["missing"]),
                    )
                )
        elif sub in ("remove", "kaldir"):
            res = hooks.remove_hooks(settings_path)
            if as_json:
                print(json.dumps(res, indent=2, ensure_ascii=False))
                return
            print(
                mesajlar.tr(
                    "hooks_removed",
                    path=res["path"],
                    removed=res["removed"],
                )
            )
    except ValueError as e:
        if as_json:
            print(json.dumps({"ok": False, "hata": str(e)}, indent=2, ensure_ascii=False))
        else:
            print(str(e), file=sys.stderr)
        sys.exit(1)


def cmd_hook_internal(args: argparse.Namespace) -> None:
    """Dahili `_hook <event>` işleyicisi."""
    code, out_txt, err_txt = hooks.run_hook_event(
        args.event, etiket=getattr(args, "etiket", "") or ""
    )
    if out_txt:
        sys.stdout.write(out_txt)
        sys.stdout.flush()
    if err_txt:
        sys.stderr.write(err_txt)
        sys.stderr.flush()
    sys.exit(code)


def cmd_sunucu(args: argparse.Namespace) -> None:
    """Paylaşımlı yerel `agy server` yaşam döngüsünü yönetir."""
    if not ortam._require_agy_binary():
        sys.exit(1)
    sub_map = {
        "baslat": "start",
        "start": "start",
        "durum": "status",
        "status": "status",
        "durdur": "stop",
        "stop": "stop",
        "yeniden-baslat": "restart",
        "restart": "restart",
    }
    raw_sub = getattr(args, "sunucu_command", "durum") or "durum"
    agy_sub = sub_map.get(raw_sub, "status")
    as_json = bool(getattr(args, "json", False))
    try:
        proc = subprocess.run(
            [
                *_platform.resolve_exec_cmd(ortam.get_agy_binary()),
                "server",
                agy_sub,
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15.0,
        )
    except Exception as e:
        if as_json:
            print(json.dumps({"ok": False, "alt_komut": agy_sub, "hata": str(e)}, indent=2, ensure_ascii=False))
        else:
            print(str(e), file=sys.stderr)
        sys.exit(1)
    out_txt = (proc.stdout or "").strip()
    err_txt = (proc.stderr or "").strip()
    if as_json:
        print(
            json.dumps(
                {
                    "ok": proc.returncode == 0,
                    "alt_komut": agy_sub,
                    "cikis_kodu": proc.returncode,
                    "cikti": out_txt,
                    "hata": err_txt or None,
                },
                indent=2,
                ensure_ascii=False,
            )
        )
        sys.exit(0 if proc.returncode == 0 else proc.returncode)
    if out_txt:
        print(out_txt)
    if err_txt:
        print(err_txt, file=sys.stderr)
    sys.exit(proc.returncode)


def cmd_yonlendir(args: argparse.Namespace) -> None:
    """Çalışan bir Gemini görevine tur-içi yönlendirme mesajı (konu=yonlendir) gönderir."""
    state_root = ortam.get_state_root()
    etiket = args.etiket
    task_dir = ortam.require_task_dir(etiket, state_root)
    if not os.path.exists(task_dir):
        print(mesajlar.tr("err_task_not_found", etiket=etiket), file=sys.stderr)
        sys.exit(1)
    meta = ortam.load_meta(task_dir)
    if not meta:
        print(mesajlar.tr("err_meta_read", etiket=etiket), file=sys.stderr)
        sys.exit(1)
    if meta.get("durum") != "calisiyor" or not ortam.gorev_canli(meta):
        print(
            mesajlar.tr(
                "err_task_not_running",
                etiket=etiket,
                durum=ortam.effective_task_status(meta),
            ),
            file=sys.stderr,
        )
        sys.exit(1)
    db_path = baton_kopru.get_kopru_db_path(state_root)
    res = baton_kopru.mesaj_gonder(
        db_path,
        gonderen="claude",
        alici=f"gemini:{etiket}",
        icerik=args.mesaj,
        kanal=etiket,
        konu="yonlendir",
    )
    print(mesajlar.tr("steer_sent", etiket=etiket, id=res["id"]))


def cmd_toplu(args: argparse.Namespace) -> None:
    """Bildirimsel paralel DAG görev planını (.json/.toml) doğrular ve çalıştırır."""
    state_root = ortam.get_state_root()
    raw_c = getattr(args, "es_zamanli", 3)
    concurrency = 3 if raw_c is None else int(raw_c)
    if concurrency < 1:
        print("Error: --es-zamanli/--concurrency must be >= 1.", file=sys.stderr)
        sys.exit(1)
    dry_run = bool(getattr(args, "onizle", False))
    as_json = bool(getattr(args, "json", False))
    use_server = bool(
        getattr(args, "sunucu", False)
        or os.environ.get("AJAN_SUNUCU", "").strip().lower() in ("1", "true", "yes")
    )
    res = toplu.run_batch_plan(
        args.plan,
        state_root=state_root,
        concurrency=concurrency,
        dry_run=dry_run,
        use_server=use_server,
    )
    if as_json:
        print(json.dumps(res, indent=2, ensure_ascii=False))
        sys.exit(0 if res.get("ok") else 1)

    if res.get("hatalar"):
        for err in res["hatalar"]:
            print(err, file=sys.stderr)
        sys.exit(1)

    if dry_run:
        waves = res.get("dalgalar") or []
        print(
            mesajlar.tr(
                "toplu_dry_run_header",
                toplam=res.get("toplam", 0),
                dalga_sayisi=len(waves),
            )
        )
        for idx, w in enumerate(waves, 1):
            print(f"  Wave {idx}: {', '.join(w)}")
        sys.exit(0)

    status_lbl = "OK" if res.get("ok") else "FAIL"
    print(mesajlar.tr("toplu_done_header", durum=status_lbl))
    for tag, info in (res.get("sonuclar") or {}).items():
        mark = "OK" if info.get("basarili") else "FAIL"
        print(f"  [{mark}] {tag}: {info.get('durum')} (files={len(info.get('dosyalar') or [])})")
    conflicts = res.get("dosya_cakismalari") or {}
    if conflicts:
        print(mesajlar.tr("toplu_conflicts"))
        for rel, tags in conflicts.items():
            print(f"  ! {rel}: {', '.join(tags)}")
    sys.exit(0 if res.get("ok") else 1)


def cmd_claude(args: argparse.Namespace) -> None:
    """Ters yön: başsız salt-okunur Claude danışmanlığı (Gemini -> Claude)."""
    state_root = ortam.get_state_root()
    db_path = baton_kopru.get_kopru_db_path(state_root)
    raw_to = getattr(args, "zaman_asimi", None)
    eff_to = (
        float(raw_to) if raw_to is not None else baton_kopru.DEFAULT_CLAUDE_TIMEOUT
    )
    sonuc = baton_kopru.claude_danis_calistir(
        soru=args.mesaj,
        baglam=getattr(args, "baglam", "") or "",
        calisma_dizini=getattr(args, "dizin", "") or "",
        model=getattr(args, "model", "") or "",
        effort=getattr(args, "effort", "") or "",
        oturum_id=getattr(args, "oturum_id", "") or "",
        zaman_asimi=eff_to,
        db_path=db_path,
        max_budget_usd=getattr(args, "max_budget_usd", None),
        fallback_model=getattr(args, "fallback_model", "") or "",
        oturum_kaydet=bool(getattr(args, "oturum_kaydet", False)),
    )
    if getattr(args, "json", False):
        print(json.dumps(sonuc, indent=2, ensure_ascii=False))
        sys.exit(0 if sonuc.get("basarili") else 1)
    if not sonuc.get("basarili"):
        print(sonuc.get("hata") or "Hata", file=sys.stderr)
        sys.exit(1)
    print(sonuc.get("yanit") or "")


def _extract_task_section_from_gemini_md(task_dir: str) -> str:
    gmd_path = os.path.join(task_dir, "GEMINI.md")
    if not os.path.isfile(gmd_path):
        return ""
    try:
        with open(gmd_path, "r", encoding="utf-8") as f:
            txt = f.read()
    except OSError:
        return ""
    for marker in ("\n## Görev\n", "\n## Task\n", "## Görev\n", "## Task\n"):
        idx = txt.find(marker)
        if idx != -1:
            return txt[idx + len(marker) :].strip()
    return txt.strip()


def _pick_handoff_tag(state_root: str, src_tag: str, requested: str) -> str:
    if requested.strip():
        return requested.strip()
    suffix = "-devir"
    base = src_tag[: max(1, 64 - len(suffix))] + suffix
    if not os.path.exists(os.path.join(state_root, base)):
        return base
    i = 2
    while True:
        extra = f"-devir-{i}"
        cand = src_tag[: max(1, 64 - len(extra))] + extra
        if not os.path.exists(os.path.join(state_root, cand)):
            return cand
        i += 1


def cmd_aktar(args: argparse.Namespace) -> None:
    """Bitmiş/hatalı/kota-dışı bir görevi temiz bağlamla yeni bir oturuma veya modele devreder."""
    etiket = args.etiket
    state_root = ortam.get_state_root()
    src_dir = ortam.require_task_dir(etiket, state_root)
    if not os.path.exists(src_dir):
        print(mesajlar.tr("err_task_not_found", etiket=etiket), file=sys.stderr)
        sys.exit(1)
    src_meta = ortam.load_meta(src_dir)
    if not src_meta:
        print(mesajlar.tr("err_meta_read", etiket=etiket), file=sys.stderr)
        sys.exit(1)
    if src_meta.get("durum") == "calisiyor" and ortam.gorev_canli(src_meta):
        print(
            mesajlar.tr("err_handoff_running", etiket=etiket), file=sys.stderr
        )
        sys.exit(1)

    new_tag = _pick_handoff_tag(
        state_root, etiket, str(getattr(args, "yeni_etiket", "") or "")
    )
    if new_tag == etiket:
        print(
            mesajlar.tr("err_handoff_same_tag", etiket=etiket),
            file=sys.stderr,
        )
        sys.exit(1)
    ortam.require_task_dir(new_tag, state_root)

    src_rapor: dict[str, Any] = {}
    rapor_path = os.path.join(src_dir, "rapor.json")
    if os.path.isfile(rapor_path):
        try:
            with open(rapor_path, "r", encoding="utf-8") as rf:
                loaded = json.load(rf)
            if isinstance(loaded, dict):
                src_rapor = loaded
        except Exception:
            pass

    orig_goal = _extract_task_section_from_gemini_md(src_dir)
    src_status = ortam.effective_task_status(src_meta)
    src_err = str(src_meta.get("hata") or "").strip()
    src_rounds = int(src_meta.get("tur", 1))
    written = list(src_meta.get("yazilan_dosyalar") or [])
    if not written and isinstance(src_rapor.get("degisen_dosyalar"), list):
        written = [str(x) for x in src_rapor["degisen_dosyalar"]]
    open_issues = [str(x) for x in (src_rapor.get("acik_konular") or [])]
    prior_summary = str(src_rapor.get("ozet") or "").strip()
    prior_tests = [str(x) for x in (src_rapor.get("calistirilan_testler") or [])]
    prior_design = str(src_rapor.get("tasarim_notlari") or "").strip()
    followups_tail = ""
    takip_path = os.path.join(src_dir, "takip_gecmisi.md")
    if os.path.isfile(takip_path):
        try:
            with open(takip_path, "r", encoding="utf-8") as tf:
                t_lines = tf.read().splitlines()
            if t_lines:
                followups_tail = "\n".join(t_lines[-25:]).strip()
        except OSError:
            pass
    diff_stat = ""
    if src_meta.get("worktree_path") or src_meta.get("git_repo_root"):
        d_info = worktree.collect_task_diff(src_meta, src_dir, stat_only=True)
        if not d_info.get("error"):
            diff_stat = str(d_info.get("stat") or "").strip()

    extra_note = str(getattr(args, "mesaj", "") or "").strip()
    is_en = mesajlar.get_lang() == "en"
    parts = [
        (
            f"Session handoff from task `{etiket}` (status: `{src_status}`, rounds: {src_rounds}"
            + (f", error: {src_err}" if src_err else "")
            + ")."
        )
        if is_en
        else (
            f"`{etiket}` görevinden oturum devri (durum: `{src_status}`, tur: {src_rounds}"
            + (f", hata: {src_err}" if src_err else "")
            + ")."
        )
    ]
    if prior_summary:
        lbl = "Previous summary" if is_en else "Önceki özet"
        parts.append(f"{lbl}:\n{prior_summary[:600]}")
    if written:
        lbl = "Changed / written files" if is_en else "Değişen / yazılan dosyalar"
        parts.append(f"{lbl}:\n" + "\n".join(f"- {f}" for f in written[:30]))
    if diff_stat:
        parts.append(f"diff --stat:\n```\n{diff_stat}\n```")
    if prior_tests:
        lbl = "Executed tests" if is_en else "Çalıştırılan testler"
        parts.append(f"{lbl}:\n" + "\n".join(f"- {t}" for t in prior_tests[:15]))
    if prior_design:
        lbl = "Design notes" if is_en else "Tasarım notları"
        parts.append(f"{lbl}:\n{prior_design[:400]}")
    if open_issues:
        lbl = "Open issues" if is_en else "Açık konular"
        parts.append(f"{lbl}:\n" + "\n".join(f"- {a}" for a in open_issues[:20]))
    if followups_tail:
        lbl = "Recent follow-ups" if is_en else "Son takip mesajları"
        parts.append(f"{lbl}:\n{followups_tail}")
    if extra_note:
        lbl = "Additional instruction" if is_en else "Ek not"
        parts.append(f"{lbl}:\n{extra_note}")
    if orig_goal:
        lbl = "Original goal" if is_en else "Özgün görev"
        parts.append(f"{lbl}:\n{orig_goal}")
    handoff_prompt = "\n\n".join(parts)

    src_wt = str(src_meta.get("worktree_path") or "")
    has_live_wt = bool(src_wt and os.path.isdir(src_wt))
    handoff_wt: dict[str, Any] | None = None
    handoff_src_dir: str | None = None
    if has_live_wt:
        yaz_list = list(src_meta.get("yaz") or [])
        oku_list = list(src_meta.get("oku") or [])
        handoff_wt = {
            "worktree_path": src_wt,
            "worktree_branch": src_meta.get("worktree_branch"),
            "worktree_repo_root": src_meta.get("worktree_repo_root")
            or src_meta.get("git_repo_root"),
            "orijinal_yaz": list(src_meta.get("orijinal_yaz") or []),
            "git_base_sha": src_meta.get("git_base_sha"),
            "checkpoints": list(src_meta.get("checkpoints") or []),
        }
        handoff_src_dir = src_dir
    elif src_meta.get("worktree_repo_root"):
        repo_root_str = str(src_meta["worktree_repo_root"])
        yaz_list = list(src_meta.get("orijinal_yaz") or [])
        raw_oku = [
            str(p)
            for p in (src_meta.get("oku") or [])
            if isinstance(p, str) and p.strip()
        ]
        candidate_wt_roots: list[str] = []
        if src_wt:
            candidate_wt_roots.append(src_wt)
        default_wt = os.path.join(os.path.abspath(src_dir), "worktree")
        if default_wt not in candidate_wt_roots:
            candidate_wt_roots.append(default_wt)
        remapped_oku = raw_oku
        for wt_root in candidate_wt_roots:
            remapped_oku = worktree.remap_paths_to_worktree(
                remapped_oku, wt_root, repo_root_str
            )
        real_state = os.path.realpath(state_root)
        cleaned_oku: list[str] = []
        for p in remapped_oku:
            abs_p = os.path.abspath(os.path.expanduser(p))
            real_p = os.path.realpath(abs_p)
            if not os.path.exists(abs_p):
                try:
                    in_state = os.path.normcase(
                        os.path.commonpath([real_state, real_p])
                    ) == os.path.normcase(real_state)
                except ValueError:
                    in_state = False
                if in_state:
                    rel_parts = os.path.relpath(real_p, real_state).split(os.sep)
                    if len(rel_parts) >= 2 and rel_parts[1] == "worktree":
                        sub_parts = rel_parts[2:]
                        remapped_cand = (
                            os.path.join(repo_root_str, *sub_parts)
                            if sub_parts
                            else repo_root_str
                        )
                        if os.path.exists(remapped_cand):
                            abs_p = os.path.abspath(remapped_cand)
                        else:
                            continue
                    else:
                        continue
            if abs_p not in cleaned_oku:
                cleaned_oku.append(abs_p)
        oku_list = cleaned_oku
    else:
        yaz_list = list(src_meta.get("yaz") or [])
        oku_list = list(src_meta.get("oku") or [])
    gecici_izin = bool(src_meta.get("gecici_izin") or has_live_wt)
    force_readonly = not yaz_list and not oku_list

    ns = argparse.Namespace(
        etiket=new_tag,
        gorev_dosyalari=None,
        mesaj=handoff_prompt,
        model=getattr(args, "model", None),
        orkestra=False,
        effort=getattr(args, "effort", None),
        yaz=yaz_list,
        oku=oku_list,
        komut=list(src_meta.get("komut") or []),
        sure=getattr(args, "sure", None) or src_meta.get("sure"),
        sandbox=bool(src_meta.get("sandbox", len(src_meta.get("komut") or []) == 0)),
        izin_ekle=False,
        gecici_izin=gecici_izin,
        serbest_cikti=bool(src_meta.get("serbest_cikti", False)),
        kopru=bool(src_meta.get("kopru", True)),
        kopru_yok=not bool(src_meta.get("kopru", True)),
        worktree=None,
        worktree_yok=True,
        sonra=[],
        hareketsiz_sure=src_meta.get("hareketsiz_sure"),
        maks_token=(
            getattr(args, "maks_token", None)
            if getattr(args, "maks_token", None) is not None
            else src_meta.get("maks_token")
        ),
        bekle=bool(getattr(args, "bekle", False)),
        _devir_kaynak=etiket,
        _handoff_wt=handoff_wt,
        _handoff_src_dir=handoff_src_dir,
        _force_readonly=force_readonly,
    )
    cmd_baslat(ns)


def _run_gorsel_compare(args: argparse.Namespace) -> None:
    """Birden çok görsel istemini paralel yarıştırır ve yan yana karşılaştırma görseli üretir."""
    etiket = args.etiket
    state_root = ortam.get_state_root()
    try:
        ortam.validate_etiket(etiket, state_root)
    except ValueError as e:
        print(str(e), file=sys.stderr)
        sys.exit(1)

    secenekler = list(getattr(args, "secenek", None) or [])
    try:
        cfg = gorsel.prepare_kiyasla_configs(
            etiket,
            secenekler=secenekler,
            cikti=getattr(args, "cikti", None),
            karsilastirma=getattr(args, "karsilastirma", None),
            referanslar=list(getattr(args, "referans", None) or []),
            oran=getattr(args, "oran", None),
            seffaf=bool(getattr(args, "seffaf", False)),
            stil=getattr(args, "stil", None),
            hedef_format=str(getattr(args, "format", "otomatik") or "otomatik"),
        )
    except ValueError as e:
        print(str(e), file=sys.stderr)
        sys.exit(1)

    for variant in cfg["varyantlar"]:
        try:
            ortam.validate_etiket(variant["etiket"], state_root)
        except ValueError as e:
            print(str(e), file=sys.stderr)
            sys.exit(1)

    as_json = bool(getattr(args, "json", False))
    sub_tags: list[str] = []
    for variant in cfg["varyantlar"]:
        sub_tag = variant["etiket"]
        prepared = variant["prepared"]
        ns = argparse.Namespace(
            etiket=sub_tag,
            gorev_dosyalari=None,
            mesaj=prepared["brief"],
            sablon=None,
            model=getattr(args, "model", None),
            orkestra=False,
            effort=getattr(args, "effort", None),
            yaz=[],
            oku=list(prepared["oku_dirs"]),
            komut=[],
            sure=getattr(args, "sure", None),
            sandbox=True,
            izin_ekle=False,
            gecici_izin=False,
            serbest_cikti=False,
            kopru=False,
            kopru_yok=bool(getattr(args, "kopru_yok", False)),
            worktree=None,
            worktree_yok=True,
            sonra=[],
            hareketsiz_sure=getattr(args, "hareketsiz_sure", None),
            maks_token=getattr(args, "maks_token", None),
            yeniden_dene=getattr(args, "yeniden_dene", None),
            sunucu=bool(getattr(args, "sunucu", False)),
            canli_girdi=False,
            bekle=False,
            _force_readonly=True,
            _sessiz_baslangic=as_json,
            _bekle_return=True,
            _meta_extra={
                "gorev_tipi": "gorsel",
                "gorsel_ayarlar": prepared["gorsel_ayarlar"],
                "kiyas_grubu": etiket,
                "kiyas_harf": variant["harf"],
            },
        )
        cmd_baslat(ns)
        sub_tags.append(sub_tag)

    wait_code = wait_for_tasks(
        sub_tags,
        zaman_asimi=getattr(args, "zaman_asimi", None),
        sessiz=as_json,
    )

    entries: list[dict[str, Any]] = []
    varyant_ozet: list[dict[str, Any]] = []
    all_delivered = True
    for variant in cfg["varyantlar"]:
        sub_tag = variant["etiket"]
        sub_meta = ortam.load_meta(os.path.join(state_root, sub_tag)) or {}
        durum = ortam.effective_task_status(sub_meta) if sub_meta else "kayip"
        gs = (
            sub_meta.get("gorsel_sonuc")
            if isinstance(sub_meta.get("gorsel_sonuc"), dict)
            else {}
        )
        delivered = (
            gs.get("teslim_edilen")
            if isinstance(gs.get("teslim_edilen"), list)
            else []
        )
        first = delivered[0] if delivered and isinstance(delivered[0], dict) else None
        if durum == "bitti" and first and first.get("yol"):
            entry = {
                "etiket": variant["harf"],
                "baslik": variant["prompt"],
                "prompt": variant["prompt"],
                "yol": first["yol"],
                "format": first.get("format"),
                "genislik": first.get("genislik"),
                "yukseklik": first.get("yukseklik"),
                "hata": None,
            }
        else:
            all_delivered = False
            err_txt = (
                gs.get("hata")
                or sub_meta.get("hata")
                or (
                    "Image not generated"
                    if mesajlar.get_lang() == "en"
                    else "Görsel üretilemedi"
                )
            )
            entry = {
                "etiket": variant["harf"],
                "baslik": variant["prompt"],
                "prompt": variant["prompt"],
                "yol": None,
                "format": None,
                "genislik": None,
                "yukseklik": None,
                "hata": str(err_txt),
            }
        entries.append(entry)
        varyant_ozet.append(
            {
                "harf": variant["harf"],
                "etiket": sub_tag,
                "prompt": variant["prompt"],
                "durum": durum,
                "yol": entry["yol"],
                "hata": entry["hata"],
                "model": sub_meta.get("cozulmus_model") or sub_meta.get("model"),
                "yeniden_deneme": sub_meta.get("yeniden_deneme"),
            }
        )

    sheet = gorsel.build_comparison_sheet(
        entries,
        cfg["karsilastirma_yol"],
        title=etiket,
    )
    if as_json:
        print(
            json.dumps(
                {
                    "etiket": etiket,
                    "karsilastirma": sheet,
                    "varyantlar": varyant_ozet,
                },
                indent=2,
                ensure_ascii=False,
            )
        )
    else:
        for line in gorsel.format_compare_summary(sheet):
            print(line)

    sys.exit(0 if (wait_code == 0 and all_delivered) else 1)


def cmd_kiyasla(args: argparse.Namespace) -> None:
    """Birden çok görsel istemini paralel yarıştırır ve yan yana karşılaştırma görseli üretir."""
    _run_gorsel_compare(args)


def cmd_gorsel(args: argparse.Namespace) -> None:
    """Nano Banana (image-generator) ile salt-okunur sandbox içinde görsel üretir veya düzenler."""
    secenekler = list(getattr(args, "secenek", None) or [])
    mesaj = getattr(args, "mesaj", None)
    if secenekler and mesaj:
        print(mesajlar.tr("err_gorsel_prompt_or_secenek"), file=sys.stderr)
        sys.exit(1)
    if secenekler:
        _run_gorsel_compare(args)
        return
    if not mesaj or not str(mesaj).strip():
        print(mesajlar.tr("err_gorsel_prompt_or_secenek"), file=sys.stderr)
        sys.exit(1)

    etiket = args.etiket
    state_root = ortam.get_state_root()
    try:
        ortam.validate_etiket(etiket, state_root)
    except ValueError as e:
        print(str(e), file=sys.stderr)
        sys.exit(1)

    try:
        prepared = gorsel.prepare_gorsel_config(
            etiket,
            prompt=str(mesaj),
            cikti=getattr(args, "cikti", None),
            referanslar=list(getattr(args, "referans", None) or []),
            oran=getattr(args, "oran", None),
            seffaf=bool(getattr(args, "seffaf", False)),
            stil=getattr(args, "stil", None),
            adet=int(getattr(args, "adet", 1)),
            hedef_format=str(getattr(args, "format", "otomatik") or "otomatik"),
        )
    except ValueError as e:
        print(str(e), file=sys.stderr)
        sys.exit(1)

    as_json = bool(getattr(args, "json", False))
    show_report = bool(getattr(args, "rapor", False))
    want_wait = bool(getattr(args, "bekle", False)) or show_report or as_json
    ns = argparse.Namespace(
        etiket=etiket,
        gorev_dosyalari=None,
        mesaj=prepared["brief"],
        sablon=None,
        model=getattr(args, "model", None),
        orkestra=False,
        effort=getattr(args, "effort", None),
        yaz=[],
        oku=list(prepared["oku_dirs"]),
        komut=[],
        sure=getattr(args, "sure", None),
        sandbox=True,
        izin_ekle=False,
        gecici_izin=False,
        serbest_cikti=False,
        kopru=False,
        kopru_yok=bool(getattr(args, "kopru_yok", False)),
        worktree=None,
        worktree_yok=True,
        sonra=[],
        hareketsiz_sure=getattr(args, "hareketsiz_sure", None),
        maks_token=getattr(args, "maks_token", None),
        yeniden_dene=getattr(args, "yeniden_dene", None),
        sunucu=bool(getattr(args, "sunucu", False)),
        canli_girdi=False,
        bekle=want_wait,
        _force_readonly=True,
        _meta_extra={
            "gorev_tipi": "gorsel",
            "gorsel_ayarlar": prepared["gorsel_ayarlar"],
        },
        _bekle_zaman_asimi=getattr(args, "zaman_asimi", None),
        _bekle_return=want_wait,
        _bekle_sessiz=as_json and want_wait,
    )
    code = cmd_baslat(ns)
    if not want_wait:
        return
    if as_json:
        cmd_rapor(argparse.Namespace(etiket=etiket, ham=False, json=True))
        sys.exit(int(code or 0))
    task_dir = os.path.join(state_root, etiket)
    meta = ortam.load_meta(task_dir) or {}
    if show_report:
        cmd_rapor(argparse.Namespace(etiket=etiket, ham=False, json=False))
    elif isinstance(meta.get("gorsel_sonuc"), dict):
        for line in gorsel.format_gorsel_summary(meta["gorsel_sonuc"]):
            print(line)
    sys.exit(int(code or 0))


def cmd_medya(args: argparse.Namespace) -> None:
    """Video, ses, PDF/Office belge, e-tablo veya görselleri yerel çoklu ortamla salt-okunur analiz eder."""
    etiket = args.etiket
    state_root = ortam.get_state_root()
    try:
        ortam.validate_etiket(etiket, state_root)
    except ValueError as e:
        print(str(e), file=sys.stderr)
        sys.exit(1)

    staging_dir = os.path.join(state_root, ".medya_hazir", etiket)
    try:
        prepared = medya.prepare_medya_config(
            dosyalar=list(getattr(args, "dosyalar", None) or []),
            prompt=getattr(args, "mesaj", None),
            zaman=getattr(args, "zaman", None),
            sayfa=getattr(args, "sayfa", None),
            fps=getattr(args, "fps", None),
            cozunurluk=getattr(args, "cozunurluk", None),
            transkript=bool(getattr(args, "transkript", False)),
            formuller=bool(getattr(args, "formuller", False)),
            sayfa_adi=getattr(args, "sayfa_adi", None),
            serbest_cikti=not bool(getattr(args, "yapilandirilmis", False)),
            staging_dir=staging_dir,
        )
    except ValueError as e:
        print(str(e), file=sys.stderr)
        sys.exit(1)

    as_json = bool(getattr(args, "json", False))
    if not as_json:
        for notice in prepared.get("uyarilar") or []:
            print(notice, file=sys.stderr)
    show_report = bool(getattr(args, "rapor", False))
    want_wait = bool(getattr(args, "bekle", False)) or show_report or as_json
    ns = argparse.Namespace(
        etiket=etiket,
        gorev_dosyalari=None,
        mesaj=prepared["brief"],
        sablon=None,
        model=getattr(args, "model", None),
        orkestra=False,
        effort=getattr(args, "effort", None),
        yaz=[],
        oku=list(prepared["oku_dirs"]),
        komut=[],
        sure=getattr(args, "sure", None),
        sandbox=True,
        izin_ekle=False,
        gecici_izin=False,
        serbest_cikti=bool(prepared["serbest_cikti"]),
        kopru=False,
        kopru_yok=bool(getattr(args, "kopru_yok", False)),
        worktree=None,
        worktree_yok=True,
        sonra=[],
        hareketsiz_sure=getattr(args, "hareketsiz_sure", None),
        maks_token=getattr(args, "maks_token", None),
        yeniden_dene=getattr(args, "yeniden_dene", None),
        sunucu=bool(getattr(args, "sunucu", False)),
        canli_girdi=False,
        bekle=want_wait,
        _force_readonly=True,
        _meta_extra={
            "gorev_tipi": "medya",
            "medya_ayarlar": prepared["medya_ayarlar"],
        },
        _bekle_zaman_asimi=getattr(args, "zaman_asimi", None),
        _bekle_return=show_report or as_json,
        _bekle_sessiz=as_json and (show_report or as_json),
    )
    code = cmd_baslat(ns)
    if show_report or as_json:
        if as_json:
            cmd_rapor(argparse.Namespace(etiket=etiket, ham=False, json=True))
        elif code == 0:
            cmd_rapor(argparse.Namespace(etiket=etiket, ham=False, json=False))
        sys.exit(int(code or 0))


def cmd_ses(args: argparse.Namespace) -> None:
    """Ses dosyalarını (.mp3/.wav/.m4a/.aac/.ogg/.opus/.flac) salt-okunur yerel olarak dinler."""
    etiket = args.etiket
    state_root = ortam.get_state_root()
    try:
        ortam.validate_etiket(etiket, state_root)
    except ValueError as e:
        print(str(e), file=sys.stderr)
        sys.exit(1)

    if getattr(args, "transkript_yok", False):
        transkript_opt: bool | None = False
    elif getattr(args, "transkript", False):
        transkript_opt = True
    else:
        transkript_opt = None

    staging_dir = os.path.join(state_root, ".medya_hazir", etiket)
    try:
        prepared = medya.prepare_ses_config(
            dosyalar=list(getattr(args, "dosyalar", None) or []),
            prompt=getattr(args, "mesaj", None),
            zaman=getattr(args, "zaman", None),
            transkript=transkript_opt,
            serbest_cikti=not bool(getattr(args, "yapilandirilmis", False)),
            staging_dir=staging_dir,
        )
    except ValueError as e:
        print(str(e), file=sys.stderr)
        sys.exit(1)

    as_json = bool(getattr(args, "json", False))
    if not as_json:
        for notice in prepared.get("uyarilar") or []:
            print(notice, file=sys.stderr)
    show_report = bool(getattr(args, "rapor", False))
    want_wait = bool(getattr(args, "bekle", False)) or show_report or as_json
    ns = argparse.Namespace(
        etiket=etiket,
        gorev_dosyalari=None,
        mesaj=prepared["brief"],
        sablon=None,
        model=getattr(args, "model", None),
        orkestra=False,
        effort=getattr(args, "effort", None),
        yaz=[],
        oku=list(prepared["oku_dirs"]),
        komut=[],
        sure=getattr(args, "sure", None),
        sandbox=True,
        izin_ekle=False,
        gecici_izin=False,
        serbest_cikti=bool(prepared["serbest_cikti"]),
        kopru=False,
        kopru_yok=bool(getattr(args, "kopru_yok", False)),
        worktree=None,
        worktree_yok=True,
        sonra=[],
        hareketsiz_sure=getattr(args, "hareketsiz_sure", None),
        maks_token=getattr(args, "maks_token", None),
        yeniden_dene=getattr(args, "yeniden_dene", None),
        sunucu=bool(getattr(args, "sunucu", False)),
        canli_girdi=False,
        bekle=want_wait,
        _force_readonly=True,
        _meta_extra={
            "gorev_tipi": "ses",
            "medya_ayarlar": prepared["medya_ayarlar"],
        },
        _bekle_zaman_asimi=getattr(args, "zaman_asimi", None),
        _bekle_return=show_report or as_json,
        _bekle_sessiz=as_json and (show_report or as_json),
    )
    code = cmd_baslat(ns)
    if show_report or as_json:
        if as_json:
            cmd_rapor(argparse.Namespace(etiket=etiket, ham=False, json=True))
        elif code == 0:
            cmd_rapor(argparse.Namespace(etiket=etiket, ham=False, json=False))
        sys.exit(int(code or 0))


def cmd_arastir(args: argparse.Namespace) -> None:
    """Web araması ve isteğe bağlı yerel kod bağlamıyla kaynaklı salt-okunur araştırma yapar."""
    etiket = args.etiket
    state_root = ortam.get_state_root()
    try:
        ortam.validate_etiket(etiket, state_root)
    except ValueError as e:
        print(str(e), file=sys.stderr)
        sys.exit(1)

    try:
        prepared = arastir.prepare_arastir_config(
            konu=str(getattr(args, "mesaj", "") or ""),
            oku_dirs=list(getattr(args, "oku", None) or []),
            alanlar=list(getattr(args, "alan", None) or []),
            odak=getattr(args, "odak", None),
            derinlik=str(getattr(args, "derinlik", "standart") or "standart"),
            serbest_cikti=not bool(getattr(args, "yapilandirilmis", False)),
        )
    except ValueError as e:
        print(str(e), file=sys.stderr)
        sys.exit(1)

    as_json = bool(getattr(args, "json", False))
    show_report = bool(getattr(args, "rapor", False))
    want_wait = bool(getattr(args, "bekle", False)) or show_report or as_json
    ns = argparse.Namespace(
        etiket=etiket,
        gorev_dosyalari=None,
        mesaj=prepared["brief"],
        sablon=None,
        model=getattr(args, "model", None),
        orkestra=False,
        effort=getattr(args, "effort", None),
        yaz=[],
        oku=list(prepared["oku_dirs"]),
        komut=[],
        sure=getattr(args, "sure", None),
        sandbox=True,
        izin_ekle=False,
        gecici_izin=False,
        serbest_cikti=bool(prepared["serbest_cikti"]),
        kopru=False,
        kopru_yok=bool(getattr(args, "kopru_yok", False)),
        worktree=None,
        worktree_yok=True,
        sonra=[],
        hareketsiz_sure=getattr(args, "hareketsiz_sure", None),
        maks_token=getattr(args, "maks_token", None),
        yeniden_dene=getattr(args, "yeniden_dene", None),
        sunucu=bool(getattr(args, "sunucu", False)),
        canli_girdi=False,
        bekle=want_wait,
        _force_readonly=True,
        _meta_extra={
            "gorev_tipi": "arastir",
            "arastir_ayarlar": prepared["arastir_ayarlar"],
        },
        _bekle_zaman_asimi=getattr(args, "zaman_asimi", None),
        _bekle_return=show_report or as_json,
        _bekle_sessiz=as_json and (show_report or as_json),
    )
    code = cmd_baslat(ns)
    if show_report or as_json:
        if as_json:
            cmd_rapor(argparse.Namespace(etiket=etiket, ham=False, json=True))
        elif code == 0:
            cmd_rapor(argparse.Namespace(etiket=etiket, ham=False, json=False))
        sys.exit(int(code or 0))


def cmd_surum(args: argparse.Namespace) -> None:
    """Mevcut Baton sürümünü gösterir ve isteğe bağlı güncelleme denetimi yapar."""
    state_root = ortam.get_state_root()
    force_check = bool(getattr(args, "kontrol", False))
    as_json = bool(getattr(args, "json", False))
    info = guncelleme.check_for_update(
        state_root,
        current_version=baton.__version__,
        force=force_check,
        cache_only=not force_check,
    )
    if as_json:
        print(json.dumps(info, indent=2, ensure_ascii=False))
        return
    print(f"baton {info['current_version']}")
    notice = guncelleme.format_update_notice(info)
    if notice:
        print(notice)
    elif force_check:
        if info.get("latest_version"):
            print(
                mesajlar.tr(
                    "surum_up_to_date", latest=info["latest_version"]
                )
            )
        else:
            print(mesajlar.tr("surum_check_offline"))


def cmd_mcp(args: argparse.Namespace) -> None:
    """Stdio JSON-RPC 2.0 MCP sunucusunu başlatır."""
    state_root = ortam.get_state_root()
    db_path = baton_kopru.get_kopru_db_path(state_root)
    baton_kopru.run_mcp_server(
        db_path=db_path,
        rol=getattr(args, "rol", "hepsi") or "hepsi",
        etiket=getattr(args, "etiket", "") or "",
        state_root=state_root,
        channel=bool(getattr(args, "channel", False)),
    )


def main() -> None:
    if os.name == "nt":
        for _stream in (sys.stdout, sys.stderr):
            reconf = getattr(_stream, "reconfigure", None)
            if callable(reconf):
                try:
                    reconf(encoding="utf-8", errors="replace")
                except Exception:
                    pass

    parser = argparse.ArgumentParser(
        description=mesajlar.tr("help_desc"), prog="baton"
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    # 1. baslat
    p_baslat = subparsers.add_parser(
        "baslat",
        aliases=["start"],
        help=mesajlar.tr("help_cmd_baslat"),
        description=mesajlar.tr("help_cmd_baslat"),
    )
    p_baslat.add_argument("etiket", help=mesajlar.tr("help_arg_etiket"))
    g_input = p_baslat.add_mutually_exclusive_group(required=True)
    g_input.add_argument(
        "-g",
        "--gorev-dosyalari",
        "--task-files",
        action="extend",
        nargs="+",
        help=mesajlar.tr("help_arg_gorev_dosyalari"),
    )
    g_input.add_argument(
        "-m", "--mesaj", "--message", help=mesajlar.tr("help_arg_mesaj")
    )
    p_baslat.add_argument(
        "--sablon",
        "--template",
        dest="sablon",
        default=None,
        help=mesajlar.tr("help_arg_baslat_sablon"),
    )
    p_baslat.add_argument(
        "--model",
        default=None,
        help=mesajlar.tr("help_arg_model"),
    )
    p_baslat.add_argument(
        "--orkestra",
        "--orchestrate",
        dest="orkestra",
        action="store_true",
        help=mesajlar.tr("help_arg_orkestra"),
    )
    p_baslat.add_argument(
        "--effort",
        choices=["none", "low", "medium", "high", "xhigh", "max"],
        help=mesajlar.tr("help_arg_effort"),
    )
    p_baslat.add_argument(
        "--yaz",
        "--write",
        action="append",
        default=[],
        help=mesajlar.tr("help_arg_yaz"),
    )
    p_baslat.add_argument(
        "--oku",
        "--read",
        action="append",
        default=[],
        help=mesajlar.tr("help_arg_oku"),
    )
    p_baslat.add_argument(
        "--komut",
        "--allow-cmd",
        action="append",
        default=[],
        help=mesajlar.tr("help_arg_komut"),
    )
    p_baslat.add_argument(
        "--sure", "--max-time", help=mesajlar.tr("help_arg_sure")
    )
    p_baslat.add_argument(
        "--sandbox", action="store_true", help=mesajlar.tr("help_arg_sandbox")
    )
    p_baslat.add_argument(
        "--izin-ekle",
        "--add-perms",
        action="store_true",
        help=mesajlar.tr("help_arg_izin_ekle"),
    )
    p_baslat.add_argument(
        "--gecici-izin",
        "--session-perms",
        dest="gecici_izin",
        action="store_true",
        help=mesajlar.tr("help_arg_gecici_izin"),
    )
    p_baslat.add_argument(
        "--serbest-cikti",
        "--freeform",
        dest="serbest_cikti",
        action="store_true",
        help=mesajlar.tr("help_arg_serbest_cikti"),
    )
    p_baslat.add_argument(
        "--kopru",
        "--bridge",
        dest="kopru",
        action="store_true",
        help=mesajlar.tr("help_arg_kopru"),
    )
    p_baslat.add_argument(
        "--kopru-yok",
        "--no-bridge",
        dest="kopru_yok",
        action="store_true",
        help=mesajlar.tr("help_arg_kopru_yok"),
    )
    p_baslat.add_argument(
        "--worktree",
        nargs="?",
        const=worktree.WORKTREE_AUTO,
        default=None,
        help=mesajlar.tr("help_arg_worktree"),
    )
    p_baslat.add_argument(
        "--worktree-yok",
        "--no-worktree",
        dest="worktree_yok",
        action="store_true",
        help=mesajlar.tr("help_arg_worktree_yok"),
    )
    p_baslat.add_argument(
        "--sonra",
        "--after",
        dest="sonra",
        action="append",
        default=[],
        help=mesajlar.tr("help_arg_sonra"),
    )
    p_baslat.add_argument(
        "--hareketsiz-sure",
        "--idle-timeout",
        dest="hareketsiz_sure",
        type=float,
        default=None,
        help=mesajlar.tr("help_arg_hareketsiz_sure"),
    )
    p_baslat.add_argument(
        "--maks-token",
        "--max-tokens",
        dest="maks_token",
        type=int,
        default=None,
        help=mesajlar.tr("help_arg_maks_token"),
    )
    p_baslat.add_argument(
        "--yeniden-dene",
        "--retries",
        dest="yeniden_dene",
        type=int,
        default=None,
        help=mesajlar.tr("help_arg_yeniden_dene"),
    )
    p_baslat.add_argument(
        "--sunucu",
        "--server",
        dest="sunucu",
        action="store_true",
        help=mesajlar.tr("help_arg_sunucu"),
    )
    p_baslat.add_argument(
        "--canli-girdi",
        "--stream-input",
        dest="canli_girdi",
        action="store_true",
        help=mesajlar.tr("help_arg_canli_girdi"),
    )
    p_baslat.add_argument(
        "--bekle", "--wait", action="store_true", help=mesajlar.tr("help_arg_bekle")
    )

    # 2. devam
    p_devam = subparsers.add_parser(
        "devam",
        aliases=["continue"],
        help=mesajlar.tr("help_cmd_devam"),
        description=mesajlar.tr("help_cmd_devam"),
    )
    p_devam.add_argument("etiket", help=mesajlar.tr("help_arg_etiket"))
    p_devam.add_argument(
        "-m",
        "--mesaj",
        "--message",
        required=True,
        help=mesajlar.tr("help_arg_takip_mesaj"),
    )
    p_devam.add_argument(
        "-o",
        "--cikti",
        "--output",
        dest="cikti",
        default=None,
        help=mesajlar.tr("help_arg_devam_cikti"),
    )
    p_devam.add_argument(
        "--referans",
        "--ref",
        "--reference",
        dest="referans",
        action="append",
        default=[],
        help=mesajlar.tr("help_arg_devam_referans"),
    )
    p_devam.add_argument(
        "--uzerine-yaz",
        "--overwrite",
        dest="uzerine_yaz",
        action="store_true",
        help=mesajlar.tr("help_arg_devam_uzerine_yaz"),
    )
    p_devam.add_argument(
        "--bekle", "--wait", action="store_true", help=mesajlar.tr("help_arg_bekle")
    )

    # 3. durum
    p_durum = subparsers.add_parser(
        "durum",
        aliases=["status"],
        help=mesajlar.tr("help_cmd_durum"),
        description=mesajlar.tr("help_cmd_durum"),
    )
    p_durum.add_argument("etiket", nargs="?", help=mesajlar.tr("help_arg_etiket"))
    p_durum.add_argument(
        "--aktif",
        "--active",
        dest="aktif",
        action="store_true",
        help=mesajlar.tr("help_arg_durum_aktif"),
    )
    p_durum.add_argument(
        "--son",
        "--limit",
        dest="son",
        type=int,
        default=None,
        help=mesajlar.tr("help_arg_durum_son"),
    )
    p_durum.add_argument(
        "--tumu",
        "--all",
        dest="tumu",
        action="store_true",
        help=mesajlar.tr("help_arg_durum_tumu"),
    )
    p_durum.add_argument(
        "--json", action="store_true", help=mesajlar.tr("help_arg_json")
    )

    # 4. bekle
    p_bekle = subparsers.add_parser(
        "bekle",
        aliases=["wait"],
        help=mesajlar.tr("help_cmd_bekle"),
        description=mesajlar.tr("help_cmd_bekle"),
    )
    p_bekle.add_argument(
        "etiketler", nargs="*", help=mesajlar.tr("help_arg_etiketler")
    )
    p_bekle.add_argument(
        "--zaman-asimi",
        "--timeout",
        type=float,
        help=mesajlar.tr("help_arg_zaman_asimi"),
    )

    # 5. rapor
    p_rapor = subparsers.add_parser(
        "rapor",
        aliases=["report"],
        help=mesajlar.tr("help_cmd_rapor"),
        description=mesajlar.tr("help_cmd_rapor"),
    )
    p_rapor.add_argument("etiket", help=mesajlar.tr("help_arg_etiket"))
    p_rapor.add_argument(
        "--ham", "--raw", action="store_true", help=mesajlar.tr("help_arg_ham")
    )
    p_rapor.add_argument(
        "--json", action="store_true", help=mesajlar.tr("help_arg_json")
    )

    # 6. izle
    p_izle = subparsers.add_parser(
        "izle",
        aliases=["watch"],
        help=mesajlar.tr("help_cmd_izle"),
        description=mesajlar.tr("help_cmd_izle"),
    )
    p_izle.add_argument(
        "etiket", nargs="?", default=None, help=mesajlar.tr("help_arg_etiket")
    )
    p_izle.add_argument(
        "--tumu",
        "--all",
        dest="tumu",
        action="store_true",
        help=mesajlar.tr("help_arg_watch_all"),
    )
    p_izle.add_argument(
        "--aralik",
        "--interval",
        dest="aralik",
        type=float,
        default=1.0,
        help=mesajlar.tr("help_arg_watch_interval"),
    )
    p_izle.add_argument(
        "--tek-kare",
        "--once",
        dest="tek_kare",
        action="store_true",
        help=mesajlar.tr("help_arg_watch_once"),
    )
    p_izle.add_argument(
        "--claude-ajanlari",
        "--with-claude",
        dest="claude_ajanlari",
        action="store_true",
        help=mesajlar.tr("help_arg_watch_claude"),
    )

    # 6b. diff
    p_diff = subparsers.add_parser(
        "diff",
        help=mesajlar.tr("help_cmd_diff"),
        description=mesajlar.tr("help_cmd_diff"),
    )
    p_diff.add_argument("etiket", help=mesajlar.tr("help_arg_etiket"))
    p_diff.add_argument(
        "--tur",
        "--round",
        dest="tur",
        type=int,
        default=None,
        help=mesajlar.tr("help_arg_diff_tur"),
    )
    p_diff.add_argument(
        "--stat", action="store_true", help=mesajlar.tr("help_arg_stat")
    )
    p_diff.add_argument(
        "--denetle",
        "--audit",
        dest="denetle",
        action="store_true",
        help=mesajlar.tr("help_arg_denetle_flag"),
    )
    p_diff.add_argument(
        "--json", action="store_true", help=mesajlar.tr("help_arg_json")
    )

    # 6b2. denetle
    p_denetle = subparsers.add_parser(
        "denetle",
        aliases=["audit"],
        help=mesajlar.tr("help_cmd_denetle"),
        description=mesajlar.tr("help_cmd_denetle"),
    )
    p_denetle.add_argument("etiket", help=mesajlar.tr("help_arg_etiket"))
    p_denetle.add_argument(
        "--siki",
        "--strict",
        dest="siki",
        action="store_true",
        help=mesajlar.tr("help_arg_siki"),
    )
    p_denetle.add_argument(
        "--json", action="store_true", help=mesajlar.tr("help_arg_json")
    )

    # 6b2b. geri-al
    p_geri_al = subparsers.add_parser(
        "geri-al",
        aliases=["rollback"],
        help=mesajlar.tr("help_cmd_geri_al"),
        description=mesajlar.tr("help_cmd_geri_al"),
    )
    p_geri_al.add_argument("etiket", help=mesajlar.tr("help_arg_etiket"))
    p_geri_al.add_argument(
        "--tur",
        "--round",
        dest="tur",
        type=int,
        required=True,
        help=mesajlar.tr("help_arg_diff_tur"),
    )
    p_geri_al.add_argument(
        "--json", action="store_true", help=mesajlar.tr("help_arg_json")
    )

    # 6b2c. incele
    p_incele = subparsers.add_parser(
        "incele",
        aliases=["review"],
        help=mesajlar.tr("help_cmd_incele"),
        description=mesajlar.tr("help_cmd_incele"),
    )
    p_incele.add_argument(
        "--base", default="", help=mesajlar.tr("help_arg_review_base")
    )
    p_incele.add_argument(
        "--gorev",
        "--task",
        dest="gorev",
        default="",
        help=mesajlar.tr("help_arg_review_task"),
    )
    p_incele.add_argument(
        "--etiket",
        "--tag",
        dest="etiket",
        default="",
        help=mesajlar.tr("help_arg_review_tag"),
    )
    p_incele.add_argument(
        "--odak",
        "--focus",
        dest="odak",
        default="",
        help=mesajlar.tr("help_arg_review_focus"),
    )
    p_incele.add_argument("--dizin", "--dir", dest="dizin", default="")
    p_incele.add_argument("--model", default=None)
    p_incele.add_argument(
        "--effort",
        choices=["none", "low", "medium", "high", "xhigh", "max"],
        default=None,
    )
    p_incele.add_argument("--sure", "--max-time", dest="sure", default=None)
    p_incele.add_argument(
        "--maks-token",
        "--max-tokens",
        dest="maks_token",
        type=int,
        default=None,
        help=mesajlar.tr("help_arg_maks_token"),
    )
    p_incele.add_argument(
        "--zaman-asimi",
        "--timeout",
        dest="zaman_asimi",
        type=float,
        default=None,
        help=mesajlar.tr("help_arg_zaman_asimi"),
    )
    p_incele.add_argument(
        "--rapor",
        "--show-report",
        dest="rapor",
        action="store_true",
        help=mesajlar.tr("help_arg_review_report"),
    )
    p_incele.add_argument(
        "--kopru-yok",
        "--no-bridge",
        dest="kopru_yok",
        action="store_true",
        help=mesajlar.tr("help_arg_kopru_yok"),
    )
    p_incele.add_argument(
        "--motor",
        "--engine",
        dest="motor",
        choices=["gemini", "ultrareview", "ikisi", "both"],
        default="gemini",
        help=mesajlar.tr("help_arg_review_engine"),
    )
    p_incele.add_argument(
        "--json", action="store_true", help=mesajlar.tr("help_arg_json")
    )
    p_incele.add_argument(
        "--bekle", "--wait", action="store_true", help=mesajlar.tr("help_arg_bekle")
    )

    # 6b3. uygula
    p_uygula = subparsers.add_parser(
        "uygula",
        aliases=["apply"],
        help=mesajlar.tr("help_cmd_uygula"),
        description=mesajlar.tr("help_cmd_uygula"),
    )
    p_uygula.add_argument("etiket", help=mesajlar.tr("help_arg_etiket"))
    p_uygula.add_argument(
        "--yontem",
        "--method",
        dest="yontem",
        choices=["patch", "merge", "squash"],
        default="patch",
        help=mesajlar.tr("help_arg_apply_method"),
    )
    p_uygula.add_argument(
        "--onizle",
        "--dry-run",
        dest="onizle",
        action="store_true",
        help=mesajlar.tr("help_arg_apply_dry_run"),
    )
    p_uygula.add_argument(
        "--temizle",
        "--cleanup",
        dest="temizle",
        action="store_true",
        help=mesajlar.tr("help_arg_apply_cleanup"),
    )
    p_uygula.add_argument(
        "--json", action="store_true", help=mesajlar.tr("help_arg_json")
    )

    # 6c. istatistik
    p_stats = subparsers.add_parser(
        "istatistik",
        aliases=["stats"],
        help=mesajlar.tr("help_cmd_istatistik"),
        description=mesajlar.tr("help_cmd_istatistik"),
    )
    p_stats.add_argument(
        "--gun",
        "--days",
        dest="gun",
        type=int,
        default=30,
        help=mesajlar.tr("help_arg_stats_gun"),
    )
    p_stats.add_argument(
        "--hatalar",
        "--errors",
        dest="hatalar",
        action="store_true",
        help=mesajlar.tr("help_arg_stats_errors"),
    )
    p_stats.add_argument(
        "--json", action="store_true", help=mesajlar.tr("help_arg_json")
    )

    # 7. iptal
    p_iptal = subparsers.add_parser(
        "iptal",
        aliases=["cancel"],
        help=mesajlar.tr("help_cmd_iptal"),
        description=mesajlar.tr("help_cmd_iptal"),
    )
    p_iptal.add_argument("etiket", help=mesajlar.tr("help_arg_etiket"))

    # 8. temizle
    p_temizle = subparsers.add_parser(
        "temizle",
        aliases=["clean"],
        help=mesajlar.tr("help_cmd_temizle"),
        description=mesajlar.tr("help_cmd_temizle"),
    )
    p_temizle.add_argument(
        "--gun",
        "--days",
        type=int,
        default=7,
        help=mesajlar.tr("help_arg_gun"),
    )
    p_temizle.add_argument(
        "--agy-temizleme",
        "--keep-agy-sessions",
        dest="agy_temizleme",
        action="store_true",
        help=mesajlar.tr("help_arg_keep_agy_sessions"),
    )

    # 8b. sikistir
    p_sikistir = subparsers.add_parser(
        "sikistir",
        aliases=["compact"],
        help=mesajlar.tr("help_cmd_sikistir"),
        description=mesajlar.tr("help_cmd_sikistir"),
    )
    p_sikistir.add_argument("etiket", help=mesajlar.tr("help_arg_etiket"))

    # 9. izin
    p_izin = subparsers.add_parser(
        "izin",
        aliases=["perms"],
        help=mesajlar.tr("help_cmd_izin"),
        description=mesajlar.tr("help_cmd_izin"),
    )
    izin_sub = p_izin.add_subparsers(dest="izin_command", required=True)
    p_izin_kontrol = izin_sub.add_parser(
        "kontrol",
        aliases=["check"],
        help=mesajlar.tr("help_cmd_izin_kontrol"),
        description=mesajlar.tr("help_cmd_izin_kontrol"),
    )
    p_izin_kontrol.add_argument(
        "--yaz",
        "--write",
        action="append",
        default=[],
        help=mesajlar.tr("help_arg_izin_yaz"),
    )
    p_izin_kontrol.add_argument(
        "--komut",
        "--allow-cmd",
        action="append",
        default=[],
        help=mesajlar.tr("help_arg_izin_komut"),
    )
    p_izin_kontrol.add_argument(
        "--izin-ekle",
        "--add-perms",
        action="store_true",
        help=mesajlar.tr("help_arg_izin_ekle_kisa"),
    )

    # 10. dogrula
    p_dogrula = subparsers.add_parser(
        "dogrula",
        aliases=["verify"],
        help=mesajlar.tr("help_cmd_dogrula"),
        description=mesajlar.tr("help_cmd_dogrula"),
    )
    p_dogrula.add_argument("etiket", help=mesajlar.tr("help_arg_etiket"))
    p_dogrula.add_argument(
        "--test", default=None, help=mesajlar.tr("help_arg_test")
    )
    p_dogrula.add_argument(
        "--tur",
        "--rounds",
        type=int,
        default=3,
        help=mesajlar.tr("help_arg_tur"),
    )
    p_dogrula.add_argument("--cwd", help=mesajlar.tr("help_arg_cwd"))
    p_dogrula.add_argument(
        "--zaman-asimi",
        "--timeout",
        type=float,
        help=mesajlar.tr("help_arg_dogrula_zaman_asimi"),
    )

    # 11. modeller
    p_modeller = subparsers.add_parser(
        "modeller",
        aliases=["models"],
        help=mesajlar.tr("help_cmd_modeller"),
        description=mesajlar.tr("help_cmd_modeller"),
    )
    p_modeller.add_argument(
        "--yenile",
        "--refresh",
        action="store_true",
        help=mesajlar.tr("help_arg_yenile"),
    )
    p_modeller.add_argument(
        "--json", action="store_true", help=mesajlar.tr("help_arg_json")
    )

    # 12. yanitla
    p_yanitla = subparsers.add_parser(
        "yanitla",
        aliases=["answer", "reply"],
        help=mesajlar.tr("help_cmd_yanitla"),
        description=mesajlar.tr("help_cmd_yanitla"),
    )
    p_yanitla.add_argument("etiket", help=mesajlar.tr("help_arg_etiket"))
    p_yanitla.add_argument(
        "-m", "--mesaj", "--message", required=True, help=mesajlar.tr("help_arg_mesaj")
    )
    p_yanitla.add_argument(
        "--soru-id", "--question-id", dest="soru_id", default=""
    )

    # 13. mesaj
    p_mesaj = subparsers.add_parser(
        "mesaj",
        aliases=["msg"],
        help=mesajlar.tr("help_cmd_mesaj"),
        description=mesajlar.tr("help_cmd_mesaj"),
    )
    mesaj_sub = p_mesaj.add_subparsers(dest="mesaj_command", required=True)
    p_mesaj_gonder = mesaj_sub.add_parser(
        "gonder",
        aliases=["send"],
        help=mesajlar.tr("help_cmd_mesaj_gonder"),
        description=mesajlar.tr("help_cmd_mesaj_gonder"),
    )
    p_mesaj_gonder.add_argument("--alici", "--to", dest="alici", required=True)
    p_mesaj_gonder.add_argument(
        "-m", "--mesaj", "--message", required=True, help=mesajlar.tr("help_arg_mesaj")
    )
    p_mesaj_gonder.add_argument(
        "--kanal", "--channel", dest="kanal", default="genel"
    )
    p_mesaj_gonder.add_argument("--konu", "--subject", dest="konu", default="")
    p_mesaj_gonder.add_argument(
        "--kimden", "--from", dest="kimden", default="claude"
    )

    p_mesaj_oku = mesaj_sub.add_parser(
        "oku",
        aliases=["read"],
        help=mesajlar.tr("help_cmd_mesaj_oku"),
        description=mesajlar.tr("help_cmd_mesaj_oku"),
    )
    p_mesaj_oku.add_argument("--kanal", "--channel", dest="kanal", default="")
    p_mesaj_oku.add_argument("--alici", "--to", dest="alici", default="")
    p_mesaj_oku.add_argument(
        "--tumu", "--all", dest="tumu", action="store_true"
    )
    p_mesaj_oku.add_argument(
        "--isaretleme", "--peek", dest="isaretleme", action="store_true"
    )
    p_mesaj_oku.add_argument("--limit", type=int, default=20)
    p_mesaj_oku.add_argument(
        "--json", action="store_true", help=mesajlar.tr("help_arg_json")
    )

    # 14. pano
    p_pano = subparsers.add_parser(
        "pano",
        aliases=["board"],
        help=mesajlar.tr("help_cmd_pano"),
        description=mesajlar.tr("help_cmd_pano"),
    )
    pano_sub = p_pano.add_subparsers(dest="pano_command", required=True)
    p_pano_yaz = pano_sub.add_parser(
        "yaz",
        aliases=["set"],
        help=mesajlar.tr("help_cmd_pano_yaz"),
        description=mesajlar.tr("help_cmd_pano_yaz"),
    )
    p_pano_yaz.add_argument("anahtar")
    p_pano_yaz.add_argument("deger")
    p_pano_yaz.add_argument("--yazar", "--author", dest="yazar", default="claude")
    p_pano_yaz.add_argument(
        "--proje",
        "--project",
        dest="proje",
        default="",
        help=mesajlar.tr("help_arg_pano_proje"),
    )

    p_pano_oku = pano_sub.add_parser(
        "oku",
        aliases=["get"],
        help=mesajlar.tr("help_cmd_pano_oku"),
        description=mesajlar.tr("help_cmd_pano_oku"),
    )
    p_pano_oku.add_argument("anahtar", nargs="?", default="")
    p_pano_oku.add_argument(
        "--proje",
        "--project",
        dest="proje",
        default="",
        help=mesajlar.tr("help_arg_pano_proje"),
    )
    p_pano_oku.add_argument(
        "--json", action="store_true", help=mesajlar.tr("help_arg_json")
    )

    p_pano_sil = pano_sub.add_parser(
        "sil",
        aliases=["del", "rm", "delete"],
        help=mesajlar.tr("help_cmd_pano_sil"),
        description=mesajlar.tr("help_cmd_pano_sil"),
    )
    p_pano_sil.add_argument("anahtar")
    p_pano_sil.add_argument(
        "--proje",
        "--project",
        dest="proje",
        default="",
        help=mesajlar.tr("help_arg_pano_proje"),
    )

    # 15. claude (ters yön salt-okunur danışmanlık)
    p_claude = subparsers.add_parser(
        "claude",
        help=mesajlar.tr("help_cmd_claude"),
        description=mesajlar.tr("help_cmd_claude"),
    )
    p_claude.add_argument(
        "-m", "--mesaj", "--message", required=True, help=mesajlar.tr("help_arg_mesaj")
    )
    p_claude.add_argument("--baglam", "--context", dest="baglam", default="")
    p_claude.add_argument("--dizin", "--dir", dest="dizin", default="")
    p_claude.add_argument("--model", default="")
    p_claude.add_argument("--effort", default="")
    p_claude.add_argument(
        "--oturum-id", "--session-id", dest="oturum_id", default=""
    )
    p_claude.add_argument(
        "--zaman-asimi",
        "--timeout",
        dest="zaman_asimi",
        type=float,
        default=None,
    )
    p_claude.add_argument(
        "--max-budget-usd",
        dest="max_budget_usd",
        type=float,
        default=None,
        help=mesajlar.tr("help_arg_max_budget_usd"),
    )
    p_claude.add_argument(
        "--fallback-model",
        dest="fallback_model",
        default="",
        help=mesajlar.tr("help_arg_fallback_model"),
    )
    p_claude.add_argument(
        "--oturum-kaydet",
        "--persist-session",
        dest="oturum_kaydet",
        action="store_true",
        help=mesajlar.tr("help_arg_persist_session"),
    )
    p_claude.add_argument(
        "--json", action="store_true", help=mesajlar.tr("help_arg_json")
    )

    # 16. mcp (stdio MCP sunucusu)
    p_mcp = subparsers.add_parser(
        "mcp",
        help=mesajlar.tr("help_cmd_mcp"),
        description=mesajlar.tr("help_cmd_mcp"),
    )
    p_mcp.add_argument(
        "--rol",
        "--role",
        dest="rol",
        choices=["gemini", "claude", "hepsi"],
        default="hepsi",
    )
    p_mcp.add_argument("--etiket", "--tag", dest="etiket", default="")
    p_mcp.add_argument(
        "--channel",
        action="store_true",
        help=mesajlar.tr("help_arg_mcp_channel"),
    )

    # 16b. aktar (handoff / quota rescue)
    p_aktar = subparsers.add_parser(
        "aktar",
        aliases=["handoff", "transfer"],
        help=mesajlar.tr("help_cmd_aktar"),
        description=mesajlar.tr("help_cmd_aktar"),
    )
    p_aktar.add_argument("etiket", help=mesajlar.tr("help_arg_etiket"))
    p_aktar.add_argument(
        "--yeni-etiket",
        "--new-tag",
        dest="yeni_etiket",
        default="",
        help=mesajlar.tr("help_arg_new_tag"),
    )
    p_aktar.add_argument("--model", default=None)
    p_aktar.add_argument(
        "--effort",
        choices=["none", "low", "medium", "high", "xhigh", "max"],
        default=None,
    )
    p_aktar.add_argument("--sure", "--max-time", dest="sure", default=None)
    p_aktar.add_argument(
        "--maks-token",
        "--max-tokens",
        dest="maks_token",
        type=int,
        default=None,
        help=mesajlar.tr("help_arg_maks_token"),
    )
    p_aktar.add_argument(
        "-m",
        "--mesaj",
        "--message",
        dest="mesaj",
        default="",
        help=mesajlar.tr("help_arg_handoff_note"),
    )
    p_aktar.add_argument(
        "--bekle", "--wait", action="store_true", help=mesajlar.tr("help_arg_bekle")
    )

    # 17. doktor
    p_doktor = subparsers.add_parser(
        "doktor",
        aliases=["doctor"],
        help=mesajlar.tr("help_cmd_doktor"),
        description=mesajlar.tr("help_cmd_doktor"),
    )
    p_doktor.add_argument(
        "--duzelt",
        "--fix",
        dest="duzelt",
        action="store_true",
        help=mesajlar.tr("help_arg_doktor_duzelt"),
    )
    p_doktor.add_argument(
        "--onizle",
        "--dry-run",
        dest="onizle",
        action="store_true",
        help=mesajlar.tr("help_arg_doktor_onizle"),
    )
    p_doktor.add_argument(
        "--eski-kurallari-temizle",
        "--clean-legacy-rules",
        dest="eski_kurallari_temizle",
        action="store_true",
        help=mesajlar.tr("help_arg_doktor_eski_kurallar"),
    )
    p_doktor.add_argument(
        "--json", action="store_true", help=mesajlar.tr("help_arg_json")
    )

    # 18. hooks (directory-safe Claude Code hooks manager)
    p_hooks = subparsers.add_parser(
        "hooks",
        help=mesajlar.tr("help_cmd_hooks"),
        description=mesajlar.tr("help_cmd_hooks"),
    )
    hooks_sub = p_hooks.add_subparsers(dest="hooks_command", required=True)
    for h_name, h_aliases, h_help in (
        ("install", ["kur"], "help_cmd_hooks_install"),
        ("status", ["durum"], "help_cmd_hooks_status"),
        ("remove", ["kaldir"], "help_cmd_hooks_remove"),
    ):
        hp = hooks_sub.add_parser(
            h_name,
            aliases=h_aliases,
            help=mesajlar.tr(h_help),
            description=mesajlar.tr(h_help),
        )
        hp.add_argument(
            "--scope",
            choices=["project", "user"],
            default="project",
            help=mesajlar.tr("help_arg_hooks_scope"),
        )
        hp.add_argument(
            "--dizin",
            "--dir",
            dest="dizin",
            default="",
            help=mesajlar.tr("help_arg_hooks_dir"),
        )
        hp.add_argument(
            "--json", action="store_true", help=mesajlar.tr("help_arg_json")
        )

    # 19. toplu / batch (declarative DAG runner)
    p_toplu = subparsers.add_parser(
        "toplu",
        aliases=["batch"],
        help=mesajlar.tr("help_cmd_toplu"),
        description=mesajlar.tr("help_cmd_toplu"),
    )
    p_toplu.add_argument("plan", help=mesajlar.tr("help_arg_toplu_plan"))
    p_toplu.add_argument(
        "--es-zamanli",
        "--concurrency",
        dest="es_zamanli",
        type=int,
        default=3,
        help=mesajlar.tr("help_arg_toplu_concurrency"),
    )
    p_toplu.add_argument(
        "--onizle",
        "--dry-run",
        dest="onizle",
        action="store_true",
        help=mesajlar.tr("help_arg_toplu_dry_run"),
    )
    p_toplu.add_argument(
        "--sunucu",
        "--server",
        dest="sunucu",
        action="store_true",
        help=mesajlar.tr("help_arg_sunucu"),
    )
    p_toplu.add_argument(
        "--json", action="store_true", help=mesajlar.tr("help_arg_json")
    )

    # 20. sunucu / server (shared local agy server manager)
    p_sunucu = subparsers.add_parser(
        "sunucu",
        aliases=["server"],
        help=mesajlar.tr("help_cmd_sunucu"),
        description=mesajlar.tr("help_cmd_sunucu"),
    )
    sunucu_sub = p_sunucu.add_subparsers(dest="sunucu_command", required=True)
    for s_name, s_aliases in (
        ("baslat", ["start"]),
        ("durum", ["status"]),
        ("durdur", ["stop"]),
        ("yeniden-baslat", ["restart"]),
    ):
        sp = sunucu_sub.add_parser(s_name, aliases=s_aliases)
        sp.add_argument(
            "--json", action="store_true", help=mesajlar.tr("help_arg_json")
        )

    # 21. yonlendir / steer (mid-turn steering message)
    p_yonlendir = subparsers.add_parser(
        "yonlendir",
        aliases=["steer"],
        help=mesajlar.tr("help_cmd_yonlendir"),
        description=mesajlar.tr("help_cmd_yonlendir"),
    )
    p_yonlendir.add_argument("etiket", help=mesajlar.tr("help_arg_etiket"))
    p_yonlendir.add_argument(
        "-m", "--mesaj", "--message", required=True, help=mesajlar.tr("help_arg_mesaj")
    )

    # 22. kur / setup (zero-friction cross-platform onboarding)
    p_kur = subparsers.add_parser(
        "kur",
        aliases=["setup"],
        help=mesajlar.tr("help_cmd_kur"),
        description=mesajlar.tr("help_cmd_kur"),
    )
    p_kur.add_argument(
        "--onizle",
        "--dry-run",
        dest="onizle",
        action="store_true",
        help=mesajlar.tr("help_arg_kur_onizle"),
    )
    p_kur.add_argument(
        "--hooks",
        choices=["user", "project"],
        default=None,
        help=mesajlar.tr("help_arg_kur_hooks"),
    )
    p_kur.add_argument(
        "--config",
        "--init-config",
        dest="config",
        action="store_true",
        help=mesajlar.tr("help_arg_kur_config"),
    )
    p_kur.add_argument(
        "--dizin",
        "--dir",
        dest="dizin",
        default=None,
        help=mesajlar.tr("help_arg_kur_dizin"),
    )
    p_kur.add_argument(
        "--json", action="store_true", help=mesajlar.tr("help_arg_json")
    )

    # 23. gecmis / history (filterable task history & search)
    p_gecmis = subparsers.add_parser(
        "gecmis",
        aliases=["history"],
        help=mesajlar.tr("help_cmd_gecmis"),
        description=mesajlar.tr("help_cmd_gecmis"),
    )
    p_gecmis.add_argument(
        "--gun",
        "--days",
        dest="gun",
        type=int,
        default=30,
        help=mesajlar.tr("help_arg_stats_gun"),
    )
    p_gecmis.add_argument(
        "--durum",
        "--status",
        dest="durum",
        default=None,
        help=mesajlar.tr("help_arg_gecmis_durum"),
    )
    p_gecmis.add_argument(
        "--model",
        default=None,
        help=mesajlar.tr("help_arg_gecmis_model"),
    )
    p_gecmis.add_argument(
        "--ara",
        "--search",
        dest="ara",
        default=None,
        help=mesajlar.tr("help_arg_gecmis_ara"),
    )
    p_gecmis.add_argument(
        "--cok-turlu",
        "--multi-turn",
        dest="cok_turlu",
        action="store_true",
        help=mesajlar.tr("help_arg_gecmis_cok_turlu"),
    )
    p_gecmis.add_argument(
        "--tumu",
        "--all",
        dest="tumu",
        action="store_true",
        help=mesajlar.tr("help_arg_durum_tumu"),
    )
    p_gecmis.add_argument(
        "--son",
        "--last",
        dest="son",
        type=int,
        default=None,
        help=mesajlar.tr("help_arg_durum_son"),
    )
    p_gecmis.add_argument(
        "--json", action="store_true", help=mesajlar.tr("help_arg_json")
    )

    # 24. disari-aktar / export (structured & anonymized telemetry export)
    p_export = subparsers.add_parser(
        "disari-aktar",
        aliases=["export"],
        help=mesajlar.tr("help_cmd_disari_aktar"),
        description=mesajlar.tr("help_cmd_disari_aktar"),
    )
    p_export.add_argument(
        "--format",
        choices=["json", "csv", "md"],
        default="json",
        help=mesajlar.tr("help_arg_export_format"),
    )
    p_export.add_argument(
        "--gun",
        "--days",
        dest="gun",
        type=int,
        default=30,
        help=mesajlar.tr("help_arg_stats_gun"),
    )
    p_export.add_argument(
        "--tumu",
        "--all",
        dest="tumu",
        action="store_true",
        help=mesajlar.tr("help_arg_durum_tumu"),
    )
    p_export.add_argument(
        "--anonim",
        "--anonymize",
        dest="anonim",
        action="store_true",
        help=mesajlar.tr("help_arg_export_anonim"),
    )
    p_export.add_argument(
        "-o",
        "--cikti",
        "--output",
        dest="cikti",
        default=None,
        help=mesajlar.tr("help_arg_export_cikti"),
    )

    # 25. sablon / templates (built-in & project-local task templates)
    p_sablon = subparsers.add_parser(
        "sablon",
        aliases=["templates", "template"],
        help=mesajlar.tr("help_cmd_sablon"),
        description=mesajlar.tr("help_cmd_sablon"),
    )
    sablon_sub = p_sablon.add_subparsers(dest="sablon_command", required=True)
    p_sab_list = sablon_sub.add_parser(
        "liste",
        aliases=["list"],
        help=mesajlar.tr("help_cmd_sablon_liste"),
    )
    p_sab_list.add_argument(
        "--dizin",
        "--dir",
        dest="dizin",
        default=None,
        help=mesajlar.tr("help_arg_kur_dizin"),
    )
    p_sab_list.add_argument(
        "--json", action="store_true", help=mesajlar.tr("help_arg_json")
    )
    p_sab_show = sablon_sub.add_parser(
        "goster",
        aliases=["show"],
        help=mesajlar.tr("help_cmd_sablon_goster"),
    )
    p_sab_show.add_argument("ad", help=mesajlar.tr("help_arg_sablon_ad"))
    p_sab_show.add_argument(
        "--dizin",
        "--dir",
        dest="dizin",
        default=None,
        help=mesajlar.tr("help_arg_kur_dizin"),
    )
    p_sab_show.add_argument(
        "--json", action="store_true", help=mesajlar.tr("help_arg_json")
    )

    # 26. gorsel / image (Nano Banana image generation & editing)
    p_gorsel = subparsers.add_parser(
        "gorsel",
        aliases=["image", "img"],
        help=mesajlar.tr("help_cmd_gorsel"),
        description=mesajlar.tr("help_cmd_gorsel"),
    )
    p_gorsel.add_argument("etiket", help=mesajlar.tr("help_arg_etiket"))
    p_gorsel.add_argument(
        "-m",
        "--mesaj",
        "--message",
        dest="mesaj",
        default=None,
        help=mesajlar.tr("help_arg_mesaj"),
    )
    p_gorsel.add_argument(
        "--secenek",
        "--variant",
        "--option",
        dest="secenek",
        action="append",
        default=[],
        help=mesajlar.tr("help_arg_gorsel_secenek"),
    )
    p_gorsel.add_argument(
        "--karsilastirma",
        "--compare-out",
        dest="karsilastirma",
        default=None,
        help=mesajlar.tr("help_arg_gorsel_karsilastirma"),
    )
    p_gorsel.add_argument(
        "-o",
        "--cikti",
        "--output",
        dest="cikti",
        default=None,
        help=mesajlar.tr("help_arg_gorsel_cikti"),
    )
    p_gorsel.add_argument(
        "--referans",
        "--ref",
        "--reference",
        dest="referans",
        action="append",
        default=[],
        help=mesajlar.tr("help_arg_gorsel_referans"),
    )
    p_gorsel.add_argument(
        "--oran",
        "--ratio",
        "--aspect-ratio",
        dest="oran",
        default=None,
        help=mesajlar.tr("help_arg_gorsel_oran"),
    )
    p_gorsel.add_argument(
        "--seffaf",
        "--transparent",
        dest="seffaf",
        action="store_true",
        help=mesajlar.tr("help_arg_gorsel_seffaf"),
    )
    p_gorsel.add_argument(
        "--stil",
        "--style",
        dest="stil",
        default=None,
        help=mesajlar.tr("help_arg_gorsel_stil"),
    )
    p_gorsel.add_argument(
        "--adet",
        "--count",
        dest="adet",
        type=int,
        default=1,
        help=mesajlar.tr("help_arg_gorsel_adet"),
    )
    p_gorsel.add_argument(
        "--format",
        dest="format",
        choices=["otomatik", "auto", "png", "jpeg", "jpg", "webp"],
        default="otomatik",
        help=mesajlar.tr("help_arg_gorsel_format"),
    )
    p_gorsel.add_argument(
        "--model", default=None, help=mesajlar.tr("help_arg_model")
    )
    p_gorsel.add_argument(
        "--effort",
        choices=["none", "low", "medium", "high", "xhigh", "max"],
        default=None,
        help=mesajlar.tr("help_arg_effort"),
    )
    p_gorsel.add_argument(
        "--sure", "--max-time", dest="sure", help=mesajlar.tr("help_arg_sure")
    )
    p_gorsel.add_argument(
        "--hareketsiz-sure",
        "--idle-timeout",
        dest="hareketsiz_sure",
        type=float,
        default=None,
        help=mesajlar.tr("help_arg_hareketsiz_sure"),
    )
    p_gorsel.add_argument(
        "--maks-token",
        "--max-tokens",
        dest="maks_token",
        type=int,
        default=None,
        help=mesajlar.tr("help_arg_maks_token"),
    )
    p_gorsel.add_argument(
        "--yeniden-dene",
        "--retries",
        dest="yeniden_dene",
        type=int,
        default=None,
        help=mesajlar.tr("help_arg_yeniden_dene"),
    )
    p_gorsel.add_argument(
        "--sunucu",
        "--server",
        dest="sunucu",
        action="store_true",
        help=mesajlar.tr("help_arg_sunucu"),
    )
    p_gorsel.add_argument(
        "--kopru-yok",
        "--no-bridge",
        dest="kopru_yok",
        action="store_true",
        help=mesajlar.tr("help_arg_kopru_yok"),
    )
    p_gorsel.add_argument(
        "--zaman-asimi",
        "--timeout",
        dest="zaman_asimi",
        type=float,
        default=None,
        help=mesajlar.tr("help_arg_zaman_asimi"),
    )
    p_gorsel.add_argument(
        "--rapor",
        "--report",
        dest="rapor",
        action="store_true",
        help=mesajlar.tr("help_cmd_rapor"),
    )
    p_gorsel.add_argument(
        "--json", action="store_true", help=mesajlar.tr("help_arg_json")
    )
    p_gorsel.add_argument(
        "--bekle", "--wait", action="store_true", help=mesajlar.tr("help_arg_bekle")
    )

    # 26b. kiyasla / compare (side-by-side image A/B comparison)
    p_kiyasla = subparsers.add_parser(
        "kiyasla",
        aliases=["compare"],
        help=mesajlar.tr("help_cmd_kiyasla"),
        description=mesajlar.tr("help_cmd_kiyasla"),
    )
    p_kiyasla.add_argument("etiket", help=mesajlar.tr("help_arg_etiket"))
    p_kiyasla.add_argument(
        "-s",
        "--secenek",
        "--variant",
        "--option",
        dest="secenek",
        action="append",
        required=True,
        help=mesajlar.tr("help_arg_gorsel_secenek"),
    )
    p_kiyasla.add_argument(
        "-o",
        "--cikti",
        "--output",
        dest="cikti",
        default=None,
        help=mesajlar.tr("help_arg_gorsel_cikti"),
    )
    p_kiyasla.add_argument(
        "--karsilastirma",
        "--compare-out",
        dest="karsilastirma",
        default=None,
        help=mesajlar.tr("help_arg_gorsel_karsilastirma"),
    )
    p_kiyasla.add_argument(
        "--referans",
        "--ref",
        "--reference",
        dest="referans",
        action="append",
        default=[],
        help=mesajlar.tr("help_arg_gorsel_referans"),
    )
    p_kiyasla.add_argument(
        "--oran",
        "--ratio",
        "--aspect-ratio",
        dest="oran",
        default=None,
        help=mesajlar.tr("help_arg_gorsel_oran"),
    )
    p_kiyasla.add_argument(
        "--seffaf",
        "--transparent",
        dest="seffaf",
        action="store_true",
        help=mesajlar.tr("help_arg_gorsel_seffaf"),
    )
    p_kiyasla.add_argument(
        "--stil",
        "--style",
        dest="stil",
        default=None,
        help=mesajlar.tr("help_arg_gorsel_stil"),
    )
    p_kiyasla.add_argument(
        "--format",
        dest="format",
        choices=["otomatik", "auto", "png", "jpeg", "jpg", "webp"],
        default="otomatik",
        help=mesajlar.tr("help_arg_gorsel_format"),
    )
    p_kiyasla.add_argument(
        "--model", default=None, help=mesajlar.tr("help_arg_model")
    )
    p_kiyasla.add_argument(
        "--effort",
        choices=["none", "low", "medium", "high", "xhigh", "max"],
        default=None,
        help=mesajlar.tr("help_arg_effort"),
    )
    p_kiyasla.add_argument(
        "--sure", "--max-time", dest="sure", help=mesajlar.tr("help_arg_sure")
    )
    p_kiyasla.add_argument(
        "--hareketsiz-sure",
        "--idle-timeout",
        dest="hareketsiz_sure",
        type=float,
        default=None,
        help=mesajlar.tr("help_arg_hareketsiz_sure"),
    )
    p_kiyasla.add_argument(
        "--maks-token",
        "--max-tokens",
        dest="maks_token",
        type=int,
        default=None,
        help=mesajlar.tr("help_arg_maks_token"),
    )
    p_kiyasla.add_argument(
        "--yeniden-dene",
        "--retries",
        dest="yeniden_dene",
        type=int,
        default=None,
        help=mesajlar.tr("help_arg_yeniden_dene"),
    )
    p_kiyasla.add_argument(
        "--sunucu",
        "--server",
        dest="sunucu",
        action="store_true",
        help=mesajlar.tr("help_arg_sunucu"),
    )
    p_kiyasla.add_argument(
        "--kopru-yok",
        "--no-bridge",
        dest="kopru_yok",
        action="store_true",
        help=mesajlar.tr("help_arg_kopru_yok"),
    )
    p_kiyasla.add_argument(
        "--zaman-asimi",
        "--timeout",
        dest="zaman_asimi",
        type=float,
        default=None,
        help=mesajlar.tr("help_arg_zaman_asimi"),
    )
    p_kiyasla.add_argument(
        "--json", action="store_true", help=mesajlar.tr("help_arg_json")
    )
    p_kiyasla.add_argument(
        "--bekle", "--wait", action="store_true", help=mesajlar.tr("help_arg_bekle")
    )

    # 27. medya / media (native multimodal analysis)
    p_medya = subparsers.add_parser(
        "medya",
        aliases=["media"],
        help=mesajlar.tr("help_cmd_medya"),
        description=mesajlar.tr("help_cmd_medya"),
    )
    p_medya.add_argument("etiket", help=mesajlar.tr("help_arg_etiket"))
    p_medya.add_argument(
        "-f",
        "--dosya",
        "--file",
        dest="dosyalar",
        action="append",
        required=True,
        help=mesajlar.tr("help_arg_medya_dosya"),
    )
    p_medya.add_argument(
        "-m",
        "--mesaj",
        "--message",
        dest="mesaj",
        default=None,
        help=mesajlar.tr("help_arg_mesaj"),
    )
    p_medya.add_argument(
        "--zaman",
        "--range",
        dest="zaman",
        default=None,
        help=mesajlar.tr("help_arg_medya_zaman"),
    )
    p_medya.add_argument(
        "--sayfa",
        "--pages",
        dest="sayfa",
        default=None,
        help=mesajlar.tr("help_arg_medya_sayfa"),
    )
    p_medya.add_argument(
        "--fps",
        dest="fps",
        type=float,
        default=None,
        help=mesajlar.tr("help_arg_medya_fps"),
    )
    p_medya.add_argument(
        "--cozunurluk",
        "--resolution",
        dest="cozunurluk",
        default=None,
        help=mesajlar.tr("help_arg_medya_cozunurluk"),
    )
    p_medya.add_argument(
        "--transkript",
        "--transcript",
        dest="transkript",
        action="store_true",
        help=mesajlar.tr("help_arg_medya_transkript"),
    )
    p_medya.add_argument(
        "--formuller",
        "--formulas",
        dest="formuller",
        action="store_true",
        help=mesajlar.tr("help_arg_medya_formuller"),
    )
    p_medya.add_argument(
        "--sayfa-adi",
        "--sheet",
        dest="sayfa_adi",
        default=None,
        help=mesajlar.tr("help_arg_medya_sayfa_adi"),
    )
    p_medya.add_argument(
        "--yapilandirilmis",
        "--structured",
        dest="yapilandirilmis",
        action="store_true",
        help=mesajlar.tr("help_arg_yapilandirilmis"),
    )
    p_medya.add_argument(
        "--model", default=None, help=mesajlar.tr("help_arg_model")
    )
    p_medya.add_argument(
        "--effort",
        choices=["none", "low", "medium", "high", "xhigh", "max"],
        default=None,
        help=mesajlar.tr("help_arg_effort"),
    )
    p_medya.add_argument(
        "--sure", "--max-time", dest="sure", help=mesajlar.tr("help_arg_sure")
    )
    p_medya.add_argument(
        "--hareketsiz-sure",
        "--idle-timeout",
        dest="hareketsiz_sure",
        type=float,
        default=None,
        help=mesajlar.tr("help_arg_hareketsiz_sure"),
    )
    p_medya.add_argument(
        "--maks-token",
        "--max-tokens",
        dest="maks_token",
        type=int,
        default=None,
        help=mesajlar.tr("help_arg_maks_token"),
    )
    p_medya.add_argument(
        "--yeniden-dene",
        "--retries",
        dest="yeniden_dene",
        type=int,
        default=None,
        help=mesajlar.tr("help_arg_yeniden_dene"),
    )
    p_medya.add_argument(
        "--sunucu",
        "--server",
        dest="sunucu",
        action="store_true",
        help=mesajlar.tr("help_arg_sunucu"),
    )
    p_medya.add_argument(
        "--kopru-yok",
        "--no-bridge",
        dest="kopru_yok",
        action="store_true",
        help=mesajlar.tr("help_arg_kopru_yok"),
    )
    p_medya.add_argument(
        "--zaman-asimi",
        "--timeout",
        dest="zaman_asimi",
        type=float,
        default=None,
        help=mesajlar.tr("help_arg_zaman_asimi"),
    )
    p_medya.add_argument(
        "--rapor",
        "--report",
        dest="rapor",
        action="store_true",
        help=mesajlar.tr("help_cmd_rapor"),
    )
    p_medya.add_argument(
        "--json", action="store_true", help=mesajlar.tr("help_arg_json")
    )
    p_medya.add_argument(
        "--bekle", "--wait", action="store_true", help=mesajlar.tr("help_arg_bekle")
    )

    # 27b. ses / audio (audio-focused shortcut over native multimodal AudioOptions)
    p_ses = subparsers.add_parser(
        "ses",
        aliases=["audio", "dinle", "listen"],
        help=mesajlar.tr("help_cmd_ses"),
        description=mesajlar.tr("help_cmd_ses"),
    )
    p_ses.add_argument("etiket", help=mesajlar.tr("help_arg_etiket"))
    p_ses.add_argument(
        "-f",
        "--dosya",
        "--file",
        dest="dosyalar",
        action="append",
        required=True,
        help=mesajlar.tr("help_arg_ses_dosya"),
    )
    p_ses.add_argument(
        "-m",
        "--mesaj",
        "--message",
        dest="mesaj",
        default=None,
        help=mesajlar.tr("help_arg_mesaj"),
    )
    p_ses.add_argument(
        "--zaman",
        "--range",
        dest="zaman",
        default=None,
        help=mesajlar.tr("help_arg_medya_zaman"),
    )
    p_ses.add_argument(
        "--transkript",
        "--transcript",
        dest="transkript",
        action="store_true",
        help=mesajlar.tr("help_arg_medya_transkript"),
    )
    p_ses.add_argument(
        "--transkript-yok",
        "--no-transcript",
        dest="transkript_yok",
        action="store_true",
        help=mesajlar.tr("help_arg_ses_transkript_yok"),
    )
    p_ses.add_argument(
        "--yapilandirilmis",
        "--structured",
        dest="yapilandirilmis",
        action="store_true",
        help=mesajlar.tr("help_arg_yapilandirilmis"),
    )
    p_ses.add_argument(
        "--model", default=None, help=mesajlar.tr("help_arg_model")
    )
    p_ses.add_argument(
        "--effort",
        choices=["none", "low", "medium", "high", "xhigh", "max"],
        default=None,
        help=mesajlar.tr("help_arg_effort"),
    )
    p_ses.add_argument(
        "--sure", "--max-time", dest="sure", help=mesajlar.tr("help_arg_sure")
    )
    p_ses.add_argument(
        "--hareketsiz-sure",
        "--idle-timeout",
        dest="hareketsiz_sure",
        type=float,
        default=None,
        help=mesajlar.tr("help_arg_hareketsiz_sure"),
    )
    p_ses.add_argument(
        "--maks-token",
        "--max-tokens",
        dest="maks_token",
        type=int,
        default=None,
        help=mesajlar.tr("help_arg_maks_token"),
    )
    p_ses.add_argument(
        "--yeniden-dene",
        "--retries",
        dest="yeniden_dene",
        type=int,
        default=None,
        help=mesajlar.tr("help_arg_yeniden_dene"),
    )
    p_ses.add_argument(
        "--sunucu",
        "--server",
        dest="sunucu",
        action="store_true",
        help=mesajlar.tr("help_arg_sunucu"),
    )
    p_ses.add_argument(
        "--kopru-yok",
        "--no-bridge",
        dest="kopru_yok",
        action="store_true",
        help=mesajlar.tr("help_arg_kopru_yok"),
    )
    p_ses.add_argument(
        "--zaman-asimi",
        "--timeout",
        dest="zaman_asimi",
        type=float,
        default=None,
        help=mesajlar.tr("help_arg_zaman_asimi"),
    )
    p_ses.add_argument(
        "--rapor",
        "--report",
        dest="rapor",
        action="store_true",
        help=mesajlar.tr("help_cmd_rapor"),
    )
    p_ses.add_argument(
        "--json", action="store_true", help=mesajlar.tr("help_arg_json")
    )
    p_ses.add_argument(
        "--bekle", "--wait", action="store_true", help=mesajlar.tr("help_arg_bekle")
    )

    # 28. arastir / research (grounded web + codebase deep research)
    p_arastir = subparsers.add_parser(
        "arastir",
        aliases=["research"],
        help=mesajlar.tr("help_cmd_arastir"),
        description=mesajlar.tr("help_cmd_arastir"),
    )
    p_arastir.add_argument("etiket", help=mesajlar.tr("help_arg_etiket"))
    p_arastir.add_argument(
        "-m",
        "--mesaj",
        "--message",
        dest="mesaj",
        required=True,
        help=mesajlar.tr("help_arg_mesaj"),
    )
    p_arastir.add_argument(
        "--oku",
        "--read",
        dest="oku",
        action="append",
        default=[],
        help=mesajlar.tr("help_arg_oku"),
    )
    p_arastir.add_argument(
        "--alan",
        "--domain",
        dest="alan",
        action="append",
        default=[],
        help=mesajlar.tr("help_arg_arastir_alan"),
    )
    p_arastir.add_argument(
        "--odak",
        "--focus",
        dest="odak",
        default=None,
        help=mesajlar.tr("help_arg_arastir_odak"),
    )
    p_arastir.add_argument(
        "--derinlik",
        "--depth",
        dest="derinlik",
        default="standart",
        help=mesajlar.tr("help_arg_arastir_derinlik"),
    )
    p_arastir.add_argument(
        "--yapilandirilmis",
        "--structured",
        dest="yapilandirilmis",
        action="store_true",
        help=mesajlar.tr("help_arg_yapilandirilmis"),
    )
    p_arastir.add_argument(
        "--model", default=None, help=mesajlar.tr("help_arg_model")
    )
    p_arastir.add_argument(
        "--effort",
        choices=["none", "low", "medium", "high", "xhigh", "max"],
        default=None,
        help=mesajlar.tr("help_arg_effort"),
    )
    p_arastir.add_argument(
        "--sure", "--max-time", dest="sure", help=mesajlar.tr("help_arg_sure")
    )
    p_arastir.add_argument(
        "--hareketsiz-sure",
        "--idle-timeout",
        dest="hareketsiz_sure",
        type=float,
        default=None,
        help=mesajlar.tr("help_arg_hareketsiz_sure"),
    )
    p_arastir.add_argument(
        "--maks-token",
        "--max-tokens",
        dest="maks_token",
        type=int,
        default=None,
        help=mesajlar.tr("help_arg_maks_token"),
    )
    p_arastir.add_argument(
        "--yeniden-dene",
        "--retries",
        dest="yeniden_dene",
        type=int,
        default=None,
        help=mesajlar.tr("help_arg_yeniden_dene"),
    )
    p_arastir.add_argument(
        "--sunucu",
        "--server",
        dest="sunucu",
        action="store_true",
        help=mesajlar.tr("help_arg_sunucu"),
    )
    p_arastir.add_argument(
        "--kopru-yok",
        "--no-bridge",
        dest="kopru_yok",
        action="store_true",
        help=mesajlar.tr("help_arg_kopru_yok"),
    )
    p_arastir.add_argument(
        "--zaman-asimi",
        "--timeout",
        dest="zaman_asimi",
        type=float,
        default=None,
        help=mesajlar.tr("help_arg_zaman_asimi"),
    )
    p_arastir.add_argument(
        "--rapor",
        "--report",
        dest="rapor",
        action="store_true",
        help=mesajlar.tr("help_cmd_rapor"),
    )
    p_arastir.add_argument(
        "--json", action="store_true", help=mesajlar.tr("help_arg_json")
    )
    p_arastir.add_argument(
        "--bekle", "--wait", action="store_true", help=mesajlar.tr("help_arg_bekle")
    )

    # 29. surum / version (version info & optional update check)
    p_surum = subparsers.add_parser(
        "surum",
        aliases=["version"],
        help=mesajlar.tr("help_cmd_surum"),
        description=mesajlar.tr("help_cmd_surum"),
    )
    p_surum.add_argument(
        "--kontrol",
        "--check",
        dest="kontrol",
        action="store_true",
        help=mesajlar.tr("help_arg_surum_kontrol"),
    )
    p_surum.add_argument(
        "--json", action="store_true", help=mesajlar.tr("help_arg_json")
    )

    # Dahili bekçi, kanca ve arka plan sürüm kontrol işleyicisi
    p_bekci = subparsers.add_parser("_bekci", help=argparse.SUPPRESS)
    p_bekci.add_argument("etiket", help=mesajlar.tr("help_arg_etiket"))

    subparsers.add_parser("_surum_kontrol", help=argparse.SUPPRESS)

    p_hook_int = subparsers.add_parser("_hook", help=argparse.SUPPRESS)
    p_hook_int.add_argument(
        "event",
        choices=[
            "session-start",
            "subagent-stop",
            "post-bash",
            "gemini-pre-write",
            "gemini-stop",
        ],
    )
    p_hook_int.add_argument("--etiket", "--tag", dest="etiket", default="")
    p_hook_int.add_argument("--baton-managed", action="store_true", default=False)

    args = parser.parse_args()

    command_handlers = {
        "baslat": cmd_baslat,
        "start": cmd_baslat,
        "devam": cmd_devam,
        "continue": cmd_devam,
        "dogrula": cmd_dogrula,
        "verify": cmd_dogrula,
        "durum": cmd_durum,
        "status": cmd_durum,
        "bekle": cmd_bekle,
        "wait": cmd_bekle,
        "rapor": cmd_rapor,
        "report": cmd_rapor,
        "diff": cmd_diff,
        "denetle": cmd_denetle,
        "audit": cmd_denetle,
        "geri-al": cmd_geri_al,
        "rollback": cmd_geri_al,
        "incele": cmd_incele,
        "review": cmd_incele,
        "uygula": cmd_uygula,
        "apply": cmd_uygula,
        "istatistik": cmd_istatistik,
        "stats": cmd_istatistik,
        "izle": cmd_izle,
        "watch": cmd_izle,
        "iptal": cmd_iptal,
        "cancel": cmd_iptal,
        "temizle": cmd_temizle,
        "clean": cmd_temizle,
        "sikistir": cmd_sikistir,
        "compact": cmd_sikistir,
        "modeller": cmd_modeller,
        "models": cmd_modeller,
        "yanitla": cmd_yanitla,
        "answer": cmd_yanitla,
        "reply": cmd_yanitla,
        "mesaj": cmd_mesaj,
        "msg": cmd_mesaj,
        "pano": cmd_pano,
        "board": cmd_pano,
        "claude": cmd_claude,
        "mcp": cmd_mcp,
        "aktar": cmd_aktar,
        "handoff": cmd_aktar,
        "transfer": cmd_aktar,
        "doktor": doktor.cmd_doktor,
        "doctor": doktor.cmd_doktor,
        "hooks": cmd_hooks,
        "toplu": cmd_toplu,
        "batch": cmd_toplu,
        "sunucu": cmd_sunucu,
        "server": cmd_sunucu,
        "yonlendir": cmd_yonlendir,
        "steer": cmd_yonlendir,
        "kur": kur.cmd_kur,
        "setup": kur.cmd_kur,
        "gecmis": gecmis.cmd_gecmis,
        "history": gecmis.cmd_gecmis,
        "disari-aktar": gecmis.cmd_disari_aktar,
        "export": gecmis.cmd_disari_aktar,
        "sablon": sablon.cmd_sablon,
        "templates": sablon.cmd_sablon,
        "template": sablon.cmd_sablon,
        "gorsel": cmd_gorsel,
        "image": cmd_gorsel,
        "img": cmd_gorsel,
        "kiyasla": cmd_kiyasla,
        "compare": cmd_kiyasla,
        "medya": cmd_medya,
        "media": cmd_medya,
        "ses": cmd_ses,
        "audio": cmd_ses,
        "dinle": cmd_ses,
        "listen": cmd_ses,
        "arastir": cmd_arastir,
        "research": cmd_arastir,
        "surum": cmd_surum,
        "version": cmd_surum,
    }
    passive_update_cmds = frozenset(
        {
            "durum",
            "status",
            "istatistik",
            "stats",
            "gecmis",
            "history",
            "modeller",
            "models",
            "baslat",
            "start",
            "sablon",
            "templates",
            "template",
        }
    )

    def _maybe_print_update_notice() -> None:
        if args.command not in passive_update_cmds:
            return
        if getattr(args, "json", False):
            return
        force_env = os.environ.get("AJAN_GUNCELLEME_ZORLA", "").strip().lower() in (
            "1",
            "true",
            "yes",
        )
        if not force_env:
            try:
                if not sys.stderr.isatty():
                    return
            except Exception:
                return
        try:
            notice = guncelleme.maybe_notify_or_refresh(
                ortam.get_state_root(),
                current_version=baton.__version__,
            )
            if notice:
                print(notice, file=sys.stderr)
        except Exception:
            pass

    if args.command in command_handlers:
        try:
            command_handlers[args.command](args)
        finally:
            _maybe_print_update_notice()
    elif args.command in ("izin", "perms"):
        if args.izin_command in ("kontrol", "check"):
            cmd_izin_kontrol(args)
    elif args.command == "_bekci":
        bekci.run_bekci(args.etiket)
    elif args.command == "_surum_kontrol":
        try:
            guncelleme.check_for_update(
                ortam.get_state_root(),
                current_version=baton.__version__,
                force=True,
            )
        except Exception:
            pass
    elif args.command == "_hook":
        cmd_hook_internal(args)
