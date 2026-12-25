"""Passive static diff auditor (baton denetle / baton diff --denetle)."""

from __future__ import annotations

import os
import re
from typing import Any

from baton import izinler, mesajlar

_ASSERT_RE = re.compile(
    r"\b(?:assert\b|assert[A-Z][A-Za-z0-9_]*\s*\(|"
    r"assert_[a-z0-9_]+\s*\(|pytest\.raises\s*\(|expect\s*\()"
)
_SKIP_RE = re.compile(
    r"(?:pytest\.mark\.(?:skip|xfail)|unittest\.skip|"
    r"\b(?:pytest|unittest|test|it|describe)\.skip\s*\(|\bxit\s*\(|\bxdescribe\s*\()"
)
_SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("AWS key", re.compile(r"(?:^|[^A-Za-z0-9_])(AKIA[0-9A-Z]{16})")),
    ("GitHub token", re.compile(r"(?:^|[^A-Za-z0-9_])(gh[pousr]_[A-Za-z0-9]{20,})")),
    ("GitHub PAT", re.compile(r"(?:^|[^A-Za-z0-9_])(github_pat_[A-Za-z0-9_]{30,})")),
    ("Google API key", re.compile(r"(?:^|[^A-Za-z0-9_])(AIza[0-9A-Za-z_-]{35})")),
    (
        "API key",
        re.compile(
            r"(?:^|[^A-Za-z0-9_-])("
            r"sk-(?:ant|proj|live|test)-[A-Za-z0-9_-]{16,}"
            r"|sk-(?=[A-Za-z0-9_-]*[A-Z0-9])[A-Za-z0-9_-]{20,}"
            r")"
        ),
    ),
    ("API key", re.compile(r"(?:^|[^A-Za-z0-9_])(sk_live_[A-Za-z0-9]{16,})")),
    (
        "Private key",
        re.compile(r"(-----BEGIN (?:RSA |EC |OPENSSH |ENCRYPTED )?PRIVATE KEY-----)"),
    ),
)
_PLACEHOLDER_WORDS = ("example", "dummy", "placeholder", "fake_", "your_")


def _is_test_file(rel_path: str) -> bool:
    norm = rel_path.replace("\\", "/")
    base = os.path.basename(norm)
    dirs = set(norm.split("/")[:-1])
    return (
        base.startswith("test_")
        or base.endswith(("_test.py", "_test.go", "_test.rs"))
        or ".test." in base
        or ".spec." in base
        or bool(dirs & {"tests", "test", "__tests__"})
    )


def _mask_secret(label: str, matched: str) -> str:
    if label == "Private key":
        return "PRIVATE KEY"
    if len(matched) <= 8:
        return "***"
    return f"{matched[:4]}...{matched[-2:]}"


def _parse_unified_diff(diff_text: str) -> list[dict[str, Any]]:
    files: list[dict[str, Any]] = []
    cur: dict[str, Any] | None = None
    cur_hunk: dict[str, list[str]] | None = None

    for line in (diff_text or "").splitlines():
        if line.startswith("diff --git "):
            if cur is not None:
                files.append(cur)
            b_path = ""
            m_hdr = re.match(r'^diff --git "?a/(.+?)"? "?b/(.+?)"?$', line)
            if m_hdr:
                b_path = m_hdr.group(2)
            cur = {
                "path": b_path,
                "deleted": False,
                "added_count": 0,
                "hunks": [],
            }
            cur_hunk = None
            continue
        if cur is None:
            continue
        if line.startswith("@@ "):
            cur_hunk = {"removed": [], "added": []}
            cur["hunks"].append(cur_hunk)
        elif cur_hunk is not None:
            if line.startswith("+"):
                cur_hunk["added"].append(line[1:])
                cur["added_count"] += 1
            elif line.startswith("-"):
                cur_hunk["removed"].append(line[1:])
        elif line.startswith("deleted file mode "):
            cur["deleted"] = True
        elif line.startswith("--- "):
            src = line[4:].strip().strip('"')
            if src.startswith("a/") and not cur["path"]:
                cur["path"] = src[2:]
        elif line.startswith("+++ "):
            target = line[4:].strip().strip('"')
            if target == "/dev/null":
                cur["deleted"] = True
            elif target.startswith("b/"):
                cur["path"] = target[2:]
            elif target and not target.startswith("/"):
                cur["path"] = target

    if cur is not None:
        files.append(cur)
    return files


def audit_task_diff(
    meta: dict[str, Any], diff_result: dict[str, Any]
) -> dict[str, Any]:
    """Inspect a collected task diff for relaxed tests, scope violations, deletions, and secrets."""
    bulgular: list[dict[str, Any]] = []
    changed_files: list[str] = list(diff_result.get("files") or [])
    repo_root = str(diff_result.get("repo_root") or "")
    is_worktree = bool(diff_result.get("is_worktree"))

    # 1. Kapsam dışı veya salt-okunur ihlali
    allowed_raw = (
        meta.get("yaz")
        if is_worktree
        else (meta.get("orijinal_yaz") or meta.get("yaz"))
    )
    allowed_dirs = [
        os.path.realpath(os.path.abspath(os.path.expanduser(d)))
        for d in (allowed_raw or [])
        if isinstance(d, str) and d.strip()
    ]
    if changed_files:
        if not allowed_dirs:
            for rel in changed_files:
                bulgular.append(
                    {
                        "tur": "salt_okunur_ihlali",
                        "seviye": "yuksek",
                        "dosya": rel,
                        "mesaj": f"Read-only task modified file: {rel}"
                        if mesajlar.get_lang() == "en"
                        else f"Salt-okunur görev dosya değiştirdi: {rel}",
                    }
                )
        elif repo_root:
            real_root = os.path.realpath(repo_root)
            for rel in changed_files:
                real_file = os.path.realpath(os.path.join(real_root, rel))
                if not any(
                    izinler.path_covers(adir, real_file)
                    for adir in allowed_dirs
                ):
                    bulgular.append(
                        {
                            "tur": "kapsam_disi",
                            "seviye": "yuksek",
                            "dosya": rel,
                            "mesaj": f"File outside --yaz scope: {rel}"
                            if mesajlar.get_lang() == "en"
                            else f"--yaz kapsamı dışındaki dosya: {rel}",
                        }
                    )

    parsed_files = _parse_unified_diff(str(diff_result.get("diff") or ""))
    is_en = mesajlar.get_lang() == "en"

    for fentry in parsed_files:
        rel = fentry["path"]
        if fentry["deleted"]:
            bulgular.append(
                {
                    "tur": "silinen_dosya",
                    "seviye": "uyari",
                    "dosya": rel,
                    "mesaj": f"Deleted file: {rel}"
                    if is_en
                    else f"Silinen dosya: {rel}",
                }
            )
        if fentry["added_count"] > 500:
            bulgular.append(
                {
                    "tur": "buyuk_degisiklik",
                    "seviye": "bilgi",
                    "dosya": rel,
                    "mesaj": f"Large addition ({fentry['added_count']} lines): {rel}"
                    if is_en
                    else f"Büyük ekleme ({fentry['added_count']} satır): {rel}",
                }
            )

        is_test = _is_test_file(rel)
        total_rem_asserts = 0
        total_add_asserts = 0
        for hunk in fentry["hunks"]:
            total_rem_asserts += sum(
                1 for ln in hunk["removed"] if _ASSERT_RE.search(ln)
            )
            total_add_asserts += sum(
                1 for ln in hunk["added"] if _ASSERT_RE.search(ln)
            )
            for ln in hunk["added"]:
                if is_test and _SKIP_RE.search(ln):
                    bulgular.append(
                        {
                            "tur": "test_gevsetme",
                            "seviye": "uyari",
                            "dosya": rel,
                            "mesaj": (
                                f"Added skip/xfail marker in {rel}: {ln.strip()[:80]}"
                                if is_en
                                else f"{rel} içinde skip/xfail eklendi: {ln.strip()[:80]}"
                            ),
                        }
                    )
                for label, pat in _SECRET_PATTERNS:
                    m = pat.search(ln)
                    if m:
                        tok = m.group(1)
                        tok_low = tok.lower()
                        if any(pw in tok_low for pw in _PLACEHOLDER_WORDS):
                            continue
                        masked = _mask_secret(label, tok)
                        bulgular.append(
                            {
                                "tur": "olasi_gizli_anahtar",
                                "seviye": "yuksek",
                                "dosya": rel,
                                "mesaj": (
                                    f"Possible {label} ({masked}) in {rel}"
                                    if is_en
                                    else f"Olası {label} ({masked}): {rel}"
                                ),
                            }
                        )
        if is_test and total_rem_asserts > total_add_asserts:
            diff_cnt = total_rem_asserts - total_add_asserts
            bulgular.append(
                {
                    "tur": "test_gevsetme",
                    "seviye": "uyari",
                    "dosya": rel,
                    "mesaj": (
                        f"Net -{diff_cnt} assertion(s) removed in {rel}"
                        if is_en
                        else f"{rel} içinde net {diff_cnt} assert satırı silindi"
                    ),
                }
            )

    if len(changed_files) > 20:
        bulgular.append(
            {
                "tur": "buyuk_degisiklik",
                "seviye": "bilgi",
                "dosya": "*",
                "mesaj": (
                    f"Many files changed ({len(changed_files)})"
                    if is_en
                    else f"Çok fazla dosya değişti ({len(changed_files)})"
                ),
            }
        )

    uyari_sayisi = sum(
        1 for b in bulgular if b["seviye"] in ("yuksek", "uyari")
    )
    return {
        "etiket": meta.get("etiket"),
        "temiz": uyari_sayisi == 0,
        "uyari_sayisi": uyari_sayisi,
        "bulgular": bulgular,
        "dosyalar": changed_files,
    }


def format_audit(audit: dict[str, Any]) -> str:
    """Format audit result as a concise TR or EN report."""
    etiket = audit.get("etiket") or "-"
    bulgular = audit.get("bulgular") or []
    lines = [mesajlar.tr("audit_title", etiket=etiket)]
    if not bulgular:
        lines.append(mesajlar.tr("audit_clean"))
        return "\n".join(lines)
    for b in bulgular:
        sev = str(b.get("seviye") or "bilgi").upper()
        lines.append(f"  [{sev}] {b.get('tur')}: {b.get('mesaj')}")
    return "\n".join(lines)
