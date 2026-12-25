"""Grounded web & codebase deep research helpers (baton arastir / research)."""

from __future__ import annotations

import os
import re
from typing import Any

from baton import _platform, mesajlar

DEPTH_ALIASES: dict[str, str] = {
    "hizli": "hizli",
    "quick": "hizli",
    "fast": "hizli",
    "standart": "standart",
    "standard": "standart",
    "derin": "derin",
    "deep": "derin",
}

_DOMAIN_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.-]*\.[A-Za-z]{2,}$")
_HTTP_SCHEME_RE = re.compile(r"^https?://", re.IGNORECASE)

_DEPTH_LABELS: dict[str, dict[str, str]] = {
    "tr": {
        "hizli": "hızlı",
        "standart": "standart",
        "derin": "derin",
    },
    "en": {
        "hizli": "quick",
        "standart": "standard",
        "derin": "deep",
    },
}


def _resolve_lang(lang: str | None = None) -> str:
    """Resolve active language ('en' or 'tr')."""
    if lang is not None and str(lang).strip():
        return "en" if str(lang).strip().lower() == "en" else "tr"
    return mesajlar.get_lang()


def _expand_user(path: str) -> str:
    if path == "~":
        return _platform.get_home_dir()
    if path.startswith("~/") or (os.sep != "/" and path.startswith(f"~{os.sep}")):
        return os.path.join(_platform.get_home_dir(), path[2:])
    return os.path.expanduser(path)


def _normalize_depth(raw: str | None, *, lang: str) -> str:
    """Normalize research depth alias to canonical hizli|standart|derin."""
    if not isinstance(raw, str) or not raw.strip():
        msg = (
            f"Invalid research depth: {raw!r}. Expected one of: quick/fast/hizli, standard/standart, deep/derin."
            if lang == "en"
            else f"Geçersiz araştırma derinliği: {raw!r}. Beklenen: hizli/quick/fast, standart/standard veya derin/deep."
        )
        raise ValueError(msg)
    key = raw.strip().lower()
    if key == "hızlı":
        return "hizli"
    canonical = DEPTH_ALIASES.get(key)
    if canonical is None:
        msg = (
            f"Invalid research depth '{raw}'. Expected one of: quick/fast/hizli, standard/standart, deep/derin."
            if lang == "en"
            else f"Geçersiz araştırma derinliği '{raw}'. Beklenen: hizli/quick/fast, standart/standard veya derin/deep."
        )
        raise ValueError(msg)
    return canonical


def normalize_domain(raw: str) -> str:
    """Strip optional http(s) scheme and path, validate domain syntax, and lowercase."""
    lang = _resolve_lang()
    if not isinstance(raw, str):
        msg = (
            f"Invalid domain: {raw!r}"
            if lang == "en"
            else f"Geçersiz alan adı: {raw!r}"
        )
        raise ValueError(msg)

    cleaned = raw.strip()
    if not cleaned or "\x00" in cleaned or any(ch.isspace() for ch in cleaned):
        msg = (
            f"Invalid domain '{raw}': must be a valid hostname without spaces."
            if lang == "en"
            else f"Geçersiz alan adı '{raw}': boşluk içermeyen geçerli bir alan adı olmalıdır."
        )
        raise ValueError(msg)

    if "://" in cleaned:
        if not _HTTP_SCHEME_RE.match(cleaned):
            msg = (
                f"Invalid domain '{raw}': only http:// or https:// schemes are allowed."
                if lang == "en"
                else f"Geçersiz alan adı '{raw}': yalnızca http:// veya https:// şeması desteklenir."
            )
            raise ValueError(msg)
        cleaned = _HTTP_SCHEME_RE.sub("", cleaned, count=1)

    host = re.split(r"[/?#]", cleaned, maxsplit=1)[0].lower()
    if (
        not host
        or len(host) > 253
        or ".." in host
        or not _DOMAIN_RE.fullmatch(host)
    ):
        msg = (
            f"Invalid domain '{raw}': expected a valid hostname like 'docs.python.org'."
            if lang == "en"
            else f"Geçersiz alan adı '{raw}': 'docs.python.org' biçiminde geçerli bir alan adı bekleniyor."
        )
        raise ValueError(msg)

    labels = host.split(".")
    if any(
        not label
        or len(label) > 63
        or label.startswith("-")
        or label.endswith("-")
        for label in labels
    ):
        msg = (
            f"Invalid domain '{raw}': hostname labels cannot start or end with '-'."
            if lang == "en"
            else f"Geçersiz alan adı '{raw}': alan adı parçaları '-' ile başlayamaz veya bitemez."
        )
        raise ValueError(msg)

    return host


def _depth_guidance(derinlik: str, lang: str) -> str:
    if lang == "en":
        if derinlik == "hizli":
            return (
                "- **Depth (`quick`)**: Deliver a concise, high-signal synthesis grounded in "
                "the most authoritative primary sources. Prioritize key facts, current defaults, "
                "and direct answers over exhaustive side explorations."
            )
        if derinlik == "derin":
            return (
                "- **Depth (`deep`)**: Conduct an exhaustive multi-source investigation. "
                "Cross-check primary documentation, specifications, release notes/changelogs, "
                "and real-world edge cases; call out version-specific differences, breaking "
                "changes, subtle failure modes, and conflicting sources explicitly."
            )
        return (
            "- **Depth (`standard`)**: Provide a balanced, evidence-backed synthesis covering "
            "core mechanics, practical tradeoffs, alternatives, and version/compatibility notes "
            "verified across authoritative sources."
        )

    if derinlik == "hizli":
        return (
            "- **Derinlik (`hızlı`)**: En yetkin birincil kaynaklara dayanan öz, yüksek sinyalli "
            "bir sentez sun. Uzun yan incelemeler yerine doğrudan yanıt, temel bulgular ve güncel "
            "varsayılanlara odaklan."
        )
    if derinlik == "derin":
        return (
            "- **Derinlik (`derin`)**: Çok kaynaklı ve kapsamlı bir inceleme yürüt. Birincil "
            "belgeleri, teknik şartnameleri, sürüm notlarını/değişiklik kayıtlarını ve gerçek "
            "sınır durumlarını çapraz doğrula; sürüme özgü farkları, kırıcı değişiklikleri, "
            "gizli hata modlarını ve kaynaklar arası çelişkileri açıkça raporla."
        )
    return (
        "- **Derinlik (`standart`)**: Yetkin kaynaklarla doğrulanmış temel çalışma ilkelerini, "
        "pratik ödünleşimleri (tradeoffs), alternatifleri ve sürüm/uyumluluk notlarını kapsayan "
        "dengeli ve kanıta dayalı bir analiz sun."
    )


def build_research_brief(
    topic: str,
    *,
    oku_dirs: list[str] | None = None,
    alanlar: list[str] | None = None,
    odak: str | None = None,
    derinlik: str = "standart",
    lang: str | None = None,
) -> str:
    """Build a bilingual (TR/EN) read-only grounded web & codebase research brief."""
    eff_lang = _resolve_lang(lang)
    if not isinstance(topic, str) or not topic.strip():
        msg = (
            "Research topic cannot be empty."
            if eff_lang == "en"
            else "Araştırma konusu boş olamaz."
        )
        raise ValueError(msg)

    clean_topic = topic.strip()
    norm_depth = _normalize_depth(derinlik, lang=eff_lang)
    clean_odak = (odak or "").strip() or None
    dirs = [str(d).strip() for d in (oku_dirs or []) if str(d).strip()]
    domains = [str(d).strip() for d in (alanlar or []) if str(d).strip()]

    depth_label = _DEPTH_LABELS[eff_lang][norm_depth]
    depth_rule = _depth_guidance(norm_depth, eff_lang)

    if eff_lang == "en":
        sections = [
            f"# Grounded Research Task ({depth_label})",
            f"## Research Topic\n{clean_topic}",
        ]
        if clean_odak:
            sections.append(f"## Primary Focus\n{clean_odak}")
        if domains:
            domain_list = "\n".join(f"- `{d}`" for d in domains)
            sections.append(
                "## Preferred Source Domains\n"
                "Prioritize primary documentation and authoritative pages from these domains:\n"
                + domain_list
            )
        if dirs:
            dir_list = "\n".join(f"- `{d}`" for d in dirs)
            sections.append(
                "## Local Codebase / Reference Paths\n"
                "Cross-check web findings against the actual local files in these paths and "
                "anchor every local observation with `file:line` citations:\n"
                + dir_list
            )

        method_lines = [
            "- Use Antigravity's native web research tools (`search_web` / `read_url_content`) "
            "to verify claims directly against live primary sources.",
            "- For broad multi-angle synthesis or large codebase surveys, you may delegate "
            "read-only exploration to the `research` subagent.",
            depth_rule,
        ]
        if dirs:
            method_lines.append(
                "- Compare external documentation/best practices directly against the local "
                "implementation and flag any version mismatches, gaps, or discrepancies with "
                "`file:line` references."
            )
        if domains:
            method_lines.append(
                f"- Restrict or prioritize searches toward preferred domains "
                f"({', '.join(domains)}) while noting if essential evidence comes from elsewhere."
            )

        sections.append("## Research Methodology\n" + "\n".join(method_lines))
        sections.append(
            "## Scope, Citations & Evidence Standards\n"
            "- **Read-only task**: Make ZERO file modifications (do not edit, create, or delete files).\n"
            "- **Direct URL citations**: Cite exact source URLs for every external factual claim.\n"
            "- **Version & date sensitivity**: Explicitly note software versions, release dates, "
            "deprecations, and time-sensitive details so conclusions do not silently go stale.\n"
            "- **Verified facts vs. unverified claims**: Clearly distinguish directly verified "
            "facts from unverified claims, community anecdotes, or inferences; state unknowns "
            "openly rather than speculating."
        )
    else:
        sections = [
            f"# Kanıtlı Araştırma Görevi ({depth_label})",
            f"## Araştırma Konusu\n{clean_topic}",
        ]
        if clean_odak:
            sections.append(f"## Öncelikli Odak\n{clean_odak}")
        if domains:
            domain_list = "\n".join(f"- `{d}`" for d in domains)
            sections.append(
                "## Öncelikli Kaynak Alan Adları\n"
                "Aşağıdaki alan adlarındaki birincil belge ve yetkin kaynaklara öncelik ver:\n"
                + domain_list
            )
        if dirs:
            dir_list = "\n".join(f"- `{d}`" for d in dirs)
            sections.append(
                "## Yerel Kod Tabanı / Referans Yolları\n"
                "Web bulgularını aşağıdaki yerel dosyalarla çapraz doğrula ve her yerel "
                "gözlemi `dosya:satır` (`file:line`) referansıyla belgele:\n"
                + dir_list
            )

        method_lines = [
            "- İddiaları canlı birincil kaynaklardan doğrulamak için Antigravity'nin yerleşik "
            "web araştırma araçlarını (`search_web` / `read_url_content`) kullan.",
            "- Geniş çok açılı sentez veya kapsamlı kod tabanı taraması gerektiğinde salt-okunur "
            "keşif için `research` alt ajanından yararlanabilirsin.",
            depth_rule,
        ]
        if dirs:
            method_lines.append(
                "- Dış belgeleri ve en iyi pratikleri yerel kod/yapılandırma ile doğrudan "
                "karşılaştır; sürüm uyuşmazlıklarını, eksikleri veya çelişkileri `dosya:satır` "
                "referanslarıyla belirt."
            )
        if domains:
            method_lines.append(
                f"- Aramalarda öncelikli alan adlarını ({', '.join(domains)}) öne çıkar; "
                "kritik kanıt başka bir kaynaktan geliyorsa bunu açıkça not et."
            )

        sections.append("## Araştırma Yöntemi\n" + "\n".join(method_lines))
        sections.append(
            "## Kapsam, Atıf ve Kanıt Standartları\n"
            "- **Salt-okunur görev**: SIFIR dosya değişikliği yap (hiçbir dosyayı düzenleme, "
            "oluşturma veya silme).\n"
            "- **Doğrudan URL atıfları**: Her dış olgusal iddia için doğrudan kaynak URL'si ver.\n"
            "- **Sürüm ve tarih duyarlılığı**: Yazılım sürümlerini, yayın tarihlerini, "
            "kullanımdan kaldırma (deprecation) notlarını ve zamana duyarlı ayrıntıları açıkça belirt.\n"
            "- **Doğrulanmış olgular ile doğrulanmamış iddiaları ayır**: Birincil kaynakla "
            "doğrulanan olguları doğrulanmamış iddialardan, topluluk yorumlarından veya "
            "çıkarımlardan net biçimde ayır; belirsiz kalan noktaları tahmin etmeden açıkça yaz."
        )

    return "\n\n".join(sections)


def prepare_arastir_config(
    *,
    konu: str,
    oku_dirs: list[str] | None = None,
    alanlar: list[str] | None = None,
    odak: str | None = None,
    derinlik: str = "standart",
    serbest_cikti: bool = True,
    lang: str | None = None,
) -> dict[str, Any]:
    """Validate research options and return ready-to-run Baton task config."""
    eff_lang = _resolve_lang(lang)
    if not isinstance(konu, str) or not konu.strip():
        msg = (
            "Research topic cannot be empty."
            if eff_lang == "en"
            else "Araştırma konusu boş olamaz."
        )
        raise ValueError(msg)

    if odak is not None and not isinstance(odak, str):
        msg = (
            f"Invalid focus value: {odak!r}"
            if eff_lang == "en"
            else f"Geçersiz odak değeri: {odak!r}"
        )
        raise ValueError(msg)

    clean_konu = konu.strip()
    norm_depth = _normalize_depth(derinlik, lang=eff_lang)
    norm_odak = (odak or "").strip() or None

    if alanlar is not None and not isinstance(alanlar, (list, tuple)):
        msg = (
            f"Invalid domains list: {alanlar!r}"
            if eff_lang == "en"
            else f"Geçersiz alan adları listesi: {alanlar!r}"
        )
        raise ValueError(msg)

    if oku_dirs is not None and not isinstance(oku_dirs, (list, tuple)):
        msg = (
            f"Invalid read paths list: {oku_dirs!r}"
            if eff_lang == "en"
            else f"Geçersiz okuma yolları listesi: {oku_dirs!r}"
        )
        raise ValueError(msg)

    norm_domains: list[str] = []
    seen_domains: set[str] = set()
    for raw_domain in alanlar or []:
        dom = normalize_domain(raw_domain)
        if dom not in seen_domains:
            seen_domains.add(dom)
            norm_domains.append(dom)

    norm_oku: list[str] = []
    seen_oku: set[str] = set()
    for raw_dir in oku_dirs or []:
        if not isinstance(raw_dir, str) or not raw_dir.strip() or "\x00" in raw_dir:
            msg = (
                f"Invalid read path: {raw_dir!r}"
                if eff_lang == "en"
                else f"Geçersiz okuma yolu: {raw_dir!r}"
            )
            raise ValueError(msg)
        abs_path = os.path.abspath(_expand_user(raw_dir.strip()))
        if not os.path.exists(abs_path):
            msg = (
                f"Read path does not exist: {abs_path}"
                if eff_lang == "en"
                else f"Okuma yolu bulunamadı: {abs_path}"
            )
            raise ValueError(msg)
        key = os.path.normcase(abs_path)
        if key not in seen_oku:
            seen_oku.add(key)
            norm_oku.append(abs_path)

    brief = build_research_brief(
        clean_konu,
        oku_dirs=norm_oku,
        alanlar=norm_domains,
        odak=norm_odak,
        derinlik=norm_depth,
        lang=eff_lang,
    )

    return {
        "brief": brief,
        "oku_dirs": norm_oku,
        "serbest_cikti": bool(serbest_cikti),
        "arastir_ayarlar": {
            "konu": clean_konu,
            "alanlar": norm_domains,
            "odak": norm_odak,
            "derinlik": norm_depth,
        },
    }
