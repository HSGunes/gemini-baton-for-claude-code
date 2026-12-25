"""Task briefing generation, report parsing, tool extraction, and error helpers."""

from __future__ import annotations

import json
import os
import re
from typing import Any

from baton import mesajlar, ortam

_IDLE_WAIT_RE = re.compile(r"^root agent idle;\s*waiting\b", re.IGNORECASE)

RAPOR_KEYS = frozenset(
    {
        "ozet",
        "summary",
        "degisen_dosyalar",
        "changed_files",
        "basarili",
        "success",
        "acik_konular",
        "open_issues",
    }
)

RAPOR_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "ozet": {
            "type": "string",
            "description": "Concise summary of the completed work and key outcome.",
        },
        "degisen_dosyalar": {
            "type": "array",
            "items": {"type": "string"},
            "description": "List of created or modified file paths.",
        },
        "calistirilan_testler": {
            "type": "array",
            "items": {"type": "string"},
            "description": "Executed commands/tests with brief results.",
        },
        "acik_konular": {
            "type": "array",
            "items": {"type": "string"},
            "description": "Open issues, assumptions, blockers, or follow-ups.",
        },
        "basarili": {
            "type": "boolean",
            "description": "True if the task goal succeeded; false if blocked or failed.",
        },
        "tasarim_notlari": {
            "type": "string",
            "description": "Optional brief design notes or tradeoffs.",
        },
    },
    "required": [
        "ozet",
        "degisen_dosyalar",
        "calistirilan_testler",
        "acik_konular",
        "basarili",
    ],
}


def extract_file_path(params: dict[str, Any]) -> str | None:
    """
    Araç parametrelerinden dosya yolunu çıkarır.
    Sırasıyla Path, TargetFile, AbsolutePath, path, file_path anahtarlarını,
    bulunamazsa '/' ile başlayan string değerleri dener.
    """
    if not isinstance(params, dict):
        return None
    keys = ["Path", "TargetFile", "AbsolutePath", "path", "file_path"]
    for k in keys:
        if k in params:
            v = params[k]
            if isinstance(v, str) and v.strip():
                return v.strip()
    for v in params.values():
        if isinstance(v, str) and v.strip().startswith("/"):
            return v.strip()
    return None


def extract_command(params: dict[str, Any]) -> str | None:
    """Araç parametrelerinden komut satırını çıkarır."""
    if not isinstance(params, dict):
        return None
    keys = ["CommandLine", "command", "cmd", "command_line"]
    for k in keys:
        if k in params:
            v = params[k]
            if isinstance(v, str) and v.strip():
                return v.strip()
    return None


def is_write_tool(tool_name: str | None) -> bool:
    """Aracın dosya yazma/değiştirme aracı olup olmadığını belirler."""
    if not tool_name:
        return False
    n = tool_name.lower()
    return any(
        kw in n for kw in ("write", "edit", "replace", "create", "save", "patch")
    )


def is_command_tool(tool_name: str | None) -> bool:
    """Aracın komut çalıştırma aracı olup olmadığını belirler."""
    if not tool_name:
        return False
    n = tool_name.lower()
    return any(kw in n for kw in ("command", "shell", "bash", "exec"))


_LISTING_SKIP_DIRS = frozenset(
    {
        ".git",
        ".ajan",
        ".agents",
        "node_modules",
        "__pycache__",
        ".venv",
        "venv",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        "dist",
        "build",
        ".tox",
    }
)


_EXTRA_SCAN_CAP = 200


def build_workspace_listing(
    dirs: list[str], *, max_files: int = 80, max_depth: int = 3
) -> str:
    """Sandbox/salt-okunur görevler için izinli dizinlerin sınırlı dosya listesini üretir."""
    cap = max(1, int(max_files))
    depth_cap = max(1, int(max_depth))
    seen_roots: set[str] = set()
    valid_roots: list[str] = []
    for raw in dirs:
        if not isinstance(raw, str) or not raw.strip():
            continue
        abs_root = os.path.abspath(os.path.expanduser(raw.strip()))
        real_root = os.path.realpath(abs_root)
        if real_root in seen_roots or not os.path.isdir(abs_root):
            continue
        seen_roots.add(real_root)
        valid_roots.append(abs_root)

    if not valid_roots:
        return ""

    is_en = mesajlar.get_lang() == "en"
    sections: list[str] = []
    remaining = cap

    for idx, abs_root in enumerate(valid_roots):
        if remaining <= 0:
            break
        dirs_left = len(valid_roots) - idx
        dir_budget = min(remaining, max(1, remaining // dirs_left))

        found: list[str] = []
        extra_count = 0
        extra_capped = False
        pruned_dirs = 0
        for cur_root, dirnames, filenames in os.walk(abs_root, followlinks=False):
            rel_dir = os.path.relpath(cur_root, abs_root)
            depth = 0 if rel_dir == "." else rel_dir.count(os.sep) + 1
            visible_dirs = sorted(
                d
                for d in dirnames
                if d not in _LISTING_SKIP_DIRS and not d.startswith(".")
            )
            if depth >= depth_cap:
                pruned_dirs += len(visible_dirs)
                dirnames[:] = []
            else:
                dirnames[:] = visible_dirs
            for fn in sorted(filenames):
                if fn.startswith("."):
                    continue
                rel_p = fn if rel_dir == "." else os.path.join(rel_dir, fn)
                rel_p = rel_p.replace(os.sep, "/")
                if len(found) < dir_budget:
                    found.append(rel_p)
                else:
                    extra_count += 1
                    if extra_count >= _EXTRA_SCAN_CAP:
                        extra_capped = True
                        dirnames[:] = []
                        break
            if extra_capped:
                break

        if not found and pruned_dirs == 0:
            continue
        remaining -= len(found)
        total_cnt = len(found) + extra_count
        plus = "+" if extra_capped else ""
        lbl = (
            f"{total_cnt}{plus} files"
            if is_en
            else f"{total_cnt}{plus} dosya"
        )
        block_lines = [f"- `{abs_root}` ({lbl}):"]
        for rel_p in found:
            block_lines.append(f"  - `{rel_p}`")
        if extra_count > 0:
            more_lbl = (
                f"... (+{extra_count}{plus} more)"
                if is_en
                else f"... (+{extra_count}{plus} dosya daha)"
            )
            block_lines.append(f"  - {more_lbl}")
        if pruned_dirs > 0:
            prune_lbl = (
                f"... ({pruned_dirs} deeper subdirs omitted; max_depth={depth_cap})"
                if is_en
                else f"... ({pruned_dirs} daha derin alt dizin atlandı; max_depth={depth_cap})"
            )
            block_lines.append(f"  - {prune_lbl}")
        sections.append("\n".join(block_lines))

    return "\n".join(sections)


def build_gemini_md(
    yaz_list: list[str],
    komut_list: list[str],
    gorev_metni: str,
    *,
    oku_list: list[str] | None = None,
    kopru: bool = False,
    worktree_path: str | None = None,
    worktree_branch: str | None = None,
    extra_rules: str | None = None,
    serbest_cikti: bool = False,
    peer_context: str = "",
    workspace_listing: str = "",
) -> str:
    """GEMINI.md için sabit ajan çerçevesini ve görev metnini birleştirir."""
    rule_lines: list[str] = []
    for src in (extra_rules or "", ortam.get_extra_rules()):
        for ln in src.splitlines():
            clean = ln.strip()
            if clean and clean not in rule_lines:
                rule_lines.append(clean)
    extra_line = "".join(f"- {ln}\n" for ln in rule_lines)
    peer_clean = (peer_context or "").strip()
    listing_clean = (workspace_listing or "").strip()
    clean_oku = [p.strip() for p in (oku_list or []) if isinstance(p, str) and p.strip()]
    has_dirs = bool(yaz_list or clean_oku)

    if mesajlar.get_lang() == "en":
        if yaz_list:
            yaz_line = (
                f"- Write scope: {', '.join(yaz_list)} "
                "(if another in-scope file is needed, explain why in the report)."
            )
        else:
            yaz_line = "- Write permission: none (read-only; do not create or edit files)."

        oku_line = (
            f"- Read scope: {', '.join(clean_oku)}.\n"
            if clean_oku and not listing_clean
            else ""
        )

        if komut_list:
            komut_line = f"- Allowed commands (prefix): {', '.join(komut_list)}."
        else:
            komut_line = (
                "- Allowed commands: none (sandbox); do not run shell commands, "
                "verify by reading code."
            )

        worktree_line = (
            f"- Isolated git worktree: {worktree_path} (branch: {worktree_branch or '-'}); "
            "make all edits inside this worktree, not the main checkout.\n"
            if worktree_path
            else ""
        )

        if kopru and has_dirs:
            kopru_line = (
                "- Peer bridge (MCP: baton_bridge): Use only when genuinely needed (skip routine "
                "board/status checks); call claude_sor on critical ambiguity or dizin_listele for deeper dirs.\n"
            )
        elif kopru:
            kopru_line = (
                "- Peer bridge (MCP: baton_bridge): Use only when genuinely needed (skip routine "
                "board/status checks); call claude_sor on critical ambiguity.\n"
            )
        else:
            kopru_line = ""

        json_line = (
            ""
            if serbest_cikti
            else '- End with JSON: {"ozet":"...","degisen_dosyalar":[...],'
            '"calistirilan_testler":["cmd: res"],"acik_konular":[...],"basarili":true|false}\n'
        )
        peer_block = f"\n## Peer Context\n{peer_clean}\n" if peer_clean else ""
        listing_block = (
            f"\n## Workspace Files\n{listing_clean}\n" if listing_clean else ""
        )

        return (
            "# Frame\n"
            f"{yaz_line}\n"
            f"{oku_line}"
            f"{komut_line}\n"
            f"{worktree_line}"
            "- Do not delete unrequested files; do not relax tests; "
            "do not use external memory/vault tools and ignore unrelated global personal rules.\n"
            "- Read code first and choose a clean design. "
            "Report codebase conflicts in acik_konular instead of hacking around them (basarili: false if blocked).\n"
            f"{kopru_line}"
            f"{extra_line}"
            f"{json_line}"
            f"{peer_block}"
            f"{listing_block}\n"
            f"## Task\n{gorev_metni}\n"
        )

    if yaz_list:
        yaz_line = (
            f"- Yazma sınırı: {', '.join(yaz_list)} "
            "(kapsam içi zorunlu ek dosya olursa raporda gerekçelendir)."
        )
    else:
        yaz_line = "- Yazma izni yok (salt okunur): dosya oluşturma veya değiştirme."

    oku_line = (
        f"- Okuma kapsamı: {', '.join(clean_oku)}.\n"
        if clean_oku and not listing_clean
        else ""
    )

    if komut_list:
        komut_line = f"- İzinli komutlar (önek): {', '.join(komut_list)}."
    else:
        komut_line = (
            "- İzinli komut yok (sandbox): terminal deneme, kodu okuyarak doğrula."
        )

    worktree_line = (
        f"- Yalıtılmış git worktree: {worktree_path} (dal: {worktree_branch or '-'}); "
        "tüm düzenlemeleri ana depo yerine bu worktree içinde yap.\n"
        if worktree_path
        else ""
    )

    if kopru and has_dirs:
        kopru_line = (
            "- Ortak köprü (MCP: baton_bridge): Yalnız gerektiğinde kullan (rutin pano/durum "
            "sorgusu yapma); kritik belirsizlikte claude_sor, derin klasör gerekirse dizin_listele çağır.\n"
        )
    elif kopru:
        kopru_line = (
            "- Ortak köprü (MCP: baton_bridge): Yalnız gerektiğinde kullan (rutin pano/durum "
            "sorgusu yapma); kritik belirsizlikte claude_sor çağır.\n"
        )
    else:
        kopru_line = ""

    json_line = (
        ""
        if serbest_cikti
        else '- Yanıt sonunda JSON: {"ozet":"...","degisen_dosyalar":[...],'
        '"calistirilan_testler":["komut: sonuç"],"acik_konular":[...],"basarili":true|false}\n'
    )
    peer_block = f"\n## Ortak Bağlam\n{peer_clean}\n" if peer_clean else ""
    listing_block = (
        f"\n## Kapsam Dosyaları\n{listing_clean}\n" if listing_clean else ""
    )

    return (
        "# Çerçeve\n"
        f"{yaz_line}\n"
        f"{oku_line}"
        f"{komut_line}\n"
        f"{worktree_line}"
        "- İstenmeyen dosya silme; mevcut testleri gevşetme; "
        "harici hafıza/vault kullanma ve görev dışı global kişisel kuralları yok say.\n"
        "- Önce kodu incele, temiz tasarla. "
        "Çelişki/engel görürsen yama yapma, acik_konular'da bildir (tamamlanamıyorsa basarili: false).\n"
        f"{kopru_line}"
        f"{extra_line}"
        f"{json_line}"
        f"{peer_block}"
        f"{listing_block}\n"
        f"## Görev\n{gorev_metni}\n"
    )


def _paths_match(existing: str, candidate: str) -> bool:
    if existing == candidate:
        return True
    e_norm = re.sub(r"^(?:\./)+", "", existing.replace("\\", "/"))
    c_norm = re.sub(r"^(?:\./)+", "", candidate.replace("\\", "/"))
    if e_norm == c_norm:
        return True
    try:
        if os.path.realpath(existing) == os.path.realpath(candidate):
            return True
    except OSError:
        pass
    if e_norm and c_norm:
        if "/" in e_norm and c_norm.endswith("/" + e_norm):
            return True
        if "/" in c_norm and e_norm.endswith("/" + c_norm):
            return True
    return False


def _merge_observed_files(
    reported: list[str], observed: list[str]
) -> list[str]:
    merged = list(reported)
    for obs in observed:
        if not obs:
            continue
        if any(_paths_match(str(r), obs) for r in merged):
            continue
        merged.append(obs)
    return merged


def extract_rapor(
    response_text: str,
    yazilan_dosyalar: list[str],
    calistirilan_komutlar: list[str],
    structured_output: dict[str, Any] | None = None,
    reconcile_observed: bool = False,
) -> dict[str, Any]:
    """
    Yanıttaki JSON bloğunu veya yapısal çıktıyı ayrıştırarak rapor sözlüğü üretir.
    Bulamazsa yazilan_dosyalar ve yanıttan türetir ('basarili': None).
    """
    parsed: dict[str, Any] | None = None
    if isinstance(structured_output, dict) and any(
        k in RAPOR_KEYS for k in structured_output
    ):
        parsed = structured_output

    if parsed is None:
        matches = list(
            re.finditer(r"```(?:json)?\s*(\{.*?\})\s*```", response_text, re.DOTALL)
        )
        if matches:
            for m in reversed(matches):
                try:
                    candidate = json.loads(m.group(1))
                    if isinstance(candidate, dict) and any(
                        k in RAPOR_KEYS for k in candidate
                    ):
                        parsed = candidate
                        break
                except Exception:
                    continue

    if parsed is None:
        stripped = (response_text or "").strip()
        if stripped.startswith("{") and stripped.endswith("}"):
            try:
                candidate = json.loads(stripped)
                if isinstance(candidate, dict) and any(
                    k in RAPOR_KEYS for k in candidate
                ):
                    parsed = candidate
            except Exception:
                pass

    if parsed is None:
        # Kod bloğu dışında çıplak JSON dene
        raw_match = re.search(
            r'(\{\s*"(?:ozet|summary)"\s*:.*?\})\s*$', response_text, re.DOTALL
        )
        if raw_match:
            try:
                candidate = json.loads(raw_match.group(1))
                if isinstance(candidate, dict) and any(
                    k in RAPOR_KEYS for k in candidate
                ):
                    parsed = candidate
            except Exception:
                pass

    if parsed is not None:
        ozet_val = parsed.get("ozet")
        if ozet_val is None:
            ozet_val = parsed.get("summary", "")

        degisen_val = parsed.get("degisen_dosyalar")
        if degisen_val is None:
            degisen_val = parsed.get("changed_files")
        if degisen_val is None or (
            isinstance(degisen_val, list)
            and len(degisen_val) == 0
            and yazilan_dosyalar
        ):
            degisen_val = list(yazilan_dosyalar)
        elif reconcile_observed and isinstance(degisen_val, list) and yazilan_dosyalar:
            degisen_val = _merge_observed_files(
                [str(x) for x in degisen_val],
                [str(x) for x in yazilan_dosyalar],
            )

        testler_val = parsed.get("calistirilan_testler")
        if testler_val is None:
            testler_val = parsed.get("calistirilan_komutlar") or parsed.get(
                "executed_tests", list(calistirilan_komutlar)
            )

        acik_val = parsed.get("acik_konular")
        if acik_val is None:
            acik_val = parsed.get("open_issues", [])

        basarili_val = parsed.get("basarili")
        if basarili_val is None and "success" in parsed:
            basarili_val = parsed["success"]
        if basarili_val is None and "basarili" not in parsed:
            basarili_val = True

        result_dict: dict[str, Any] = {
            "ozet": ozet_val,
            "degisen_dosyalar": degisen_val,
            "calistirilan_testler": testler_val,
            "acik_konular": acik_val,
            "basarili": basarili_val,
        }
        tasarim_val = parsed.get("tasarim_notlari")
        if isinstance(tasarim_val, str) and tasarim_val.strip():
            result_dict["tasarim_notlari"] = tasarim_val.strip()
        return result_dict

    return {
        "ozet": response_text.strip()[:300] if response_text else "",
        "degisen_dosyalar": list(yazilan_dosyalar),
        "calistirilan_testler": list(calistirilan_komutlar),
        "acik_konular": [],
        "basarili": None,
    }


def _is_benign_stderr_status(line: str) -> bool:
    """agy'nin stderr'e yazdığı hata dışı durum satırlarını (ör. arka plan bekleme) tanır."""
    return bool(_IDLE_WAIT_RE.match(line.strip()))


def get_last_error_from_log(hata_path: str) -> str | None:
    """hata.log içindeki son ERROR veya hata satırını bulur."""
    if not os.path.isfile(hata_path):
        return None
    try:
        with open(hata_path, "r", encoding="utf-8", errors="replace") as f:
            lines = [
                line.strip()
                for line in f
                if line.strip() and not _is_benign_stderr_status(line)
            ]
        for line in reversed(lines):
            if "ERROR" in line.upper() or "HATA" in line.upper():
                return line
        return lines[-1] if lines else None
    except Exception:
        return None


def extract_result_error(res: Any, ev: Any = None) -> str:
    """result olayındaki error alanını düz metin olarak çıkarır."""
    raw = res.get("error") if isinstance(res, dict) else None
    if raw is None and isinstance(ev, dict):
        raw = ev.get("error")
    if raw is None:
        return ""
    if isinstance(raw, dict):
        msg = (
            raw.get("message")
            or raw.get("error")
            or json.dumps(raw, ensure_ascii=False)
        )
        return str(msg).strip()
    return str(raw).strip()


def extract_denied_actions(res: Any, ev: Any = None) -> list[str]:
    """result olayındaki denied_actions listesini tekrarsız metin listesi olarak çıkarır."""
    raw = res.get("denied_actions") if isinstance(res, dict) else None
    if raw is None and isinstance(ev, dict):
        raw = ev.get("denied_actions")
    if not isinstance(raw, list):
        return []
    out: list[str] = []
    for item in raw:
        text = ""
        if isinstance(item, str):
            text = item.strip()
        elif isinstance(item, dict):
            parts: list[str] = []
            for key in (
                "action",
                "display_name",
                "tool",
                "tool_name",
                "command",
                "path",
            ):
                val = item.get(key)
                if isinstance(val, str) and val.strip():
                    parts.append(val.strip())
            reason = item.get("reason") or item.get("message")
            reason_str = reason.strip() if isinstance(reason, str) else ""
            if parts and reason_str:
                text = f"{' '.join(parts)} ({reason_str})"
            elif parts:
                text = " ".join(parts)
            elif reason_str:
                text = reason_str
            else:
                text = json.dumps(item, ensure_ascii=False)
        elif item is not None:
            text = str(item).strip()
        if text and text not in out:
            out.append(text)
    return out


def is_invalid_model_error(
    task_dir: str, meta: dict[str, Any] | None, durum: str | None = None
) -> bool:
    """Görevin geçersiz model nedeniyle hata verip vermediğini kontrol eder."""
    effective_durum = (
        durum if durum is not None else (meta.get("durum") if meta else None)
    )
    if effective_durum != "hata":
        return False
    hata_str = str(meta.get("hata") or "") if meta else ""
    if "invalid model" in hata_str.lower():
        return True
    hata_path = os.path.join(task_dir, "hata.log")
    if os.path.isfile(hata_path):
        try:
            with open(hata_path, "r", encoding="utf-8", errors="replace") as f:
                if "invalid model" in f.read().lower():
                    return True
        except OSError:
            pass
    return False


def extract_dogrulama_ozet(cikti: str, limit: int = 5) -> str:
    """Doğrulama komutu çıktısından ilk FAILED/Error satırlarını özet olarak çıkarır."""
    if not cikti:
        return ""
    eslesenler: list[str] = []
    for line in cikti.splitlines():
        line_clean = line.strip()
        if not line_clean:
            continue
        l_upper = line_clean.upper()
        if "FAILED" in l_upper or "ERROR" in l_upper or "FAIL" in l_upper:
            eslesenler.append(line_clean)
            if len(eslesenler) >= limit:
                break
    if eslesenler:
        return "\n".join(eslesenler)
    lines = [ln.strip() for ln in cikti.splitlines() if ln.strip()]
    return lines[-1] if lines else ""


def extract_dogrulama_kesit(cikti: str) -> str:
    """
    Doğrulama çıktısından hem ilk hata bağlamını (FAILED/ERROR/AssertionError/Traceback)
    hem de son özet satırlarını koruyan kompakt kesit döner.
    """
    lines = (cikti or "").splitlines()
    if len(lines) <= 45:
        return "\n".join(lines)
    markers = ("FAILED", "ERROR", "ASSERTIONERROR", "TRACEBACK")
    first_idx: int | None = None
    for idx, line in enumerate(lines):
        upper = line.upper()
        if any(m in upper for m in markers):
            first_idx = idx
            break
    tail_start = len(lines) - 30
    if first_idx is not None and first_idx < tail_start:
        head_start = max(0, first_idx - 2)
        head_end = min(tail_start, first_idx + 13)
        head = lines[head_start:head_end]
        return "\n".join([*head, "...", *lines[tail_start:]])
    return "\n".join(lines[-40:])


def _decode_output(val: str | bytes | None) -> str:
    """subprocess çıktısını str'ye dönüştürür (bytes ise UTF-8 çözer)."""
    if val is None:
        return ""
    if isinstance(val, bytes):
        return val.decode("utf-8", errors="replace")
    return str(val)
