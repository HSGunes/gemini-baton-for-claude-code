"""Built-in bilingual task templates and project-local .baton/templates support."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from typing import Any

from baton import _platform, mesajlar

_TEMPLATE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,47}$")
_PLACEHOLDER_RE = re.compile(r"\{\{\s*(?:GOREV|TASK)\s*\}\}")
_FRONTMATTER_LINE_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_-]*)\s*:\s*(.*)$")
_FRONTMATTER_KEYS = frozenset(
    {
        "aciklama",
        "description",
        "default_readonly",
        "readonly",
        "default_freeform",
        "freeform",
    }
)

_BUILTIN_ORDER: tuple[str, ...] = (
    "incele",
    "hata-avla",
    "test-yaz",
    "belge",
    "gorsel",
    "medya",
    "arastir",
    "web-qa",
)

_BUILTIN_TEMPLATES: dict[str, dict[str, Any]] = {
    "incele": {
        "takma_ad": ["review"],
        "default_readonly": True,
        "default_freeform": True,
        "aciklama": {
            "tr": "Şüpheci, kanıt odaklı salt-okunur kod/mimari incelemesi",
            "en": "Skeptical, evidence-first read-only code/architecture review",
        },
        "icerik": {
            "tr": (
                "# Görev Şablonu: Şüpheci Kod ve Mimari İncelemesi\n"
                "\n"
                "## Amaç\n"
                "İlgili kod, değişiklik veya mimariyi şüpheci ve kanıt odaklı biçimde incele; "
                "gerçek riskleri, sessiz hataları, sınır durumlarını ve tasarım çelişkilerini ortaya çıkar.\n"
                "\n"
                "## Kapsam ve Sınırlar\n"
                "- Bu görev **salt-okunurdur**: hiçbir dosyayı değiştirme, yama üretme veya "
                "hazır düzeltme kodu dikte etme.\n"
                "- Amaç çözüm reçetesi yazmak değil, bulguları ve riskleri net biçimde belgelemektir.\n"
                "\n"
                "## Çıktı ve Kanıt Standartları\n"
                "- Her bulguyu mutlaka `dosya:satır` kanıtına ve gözlemlenen davranışa dayandır; "
                "spekülatif iddiaları doğrudan gözlemlerden ayır.\n"
                "- Bulguları önem düzeyine göre sırala (**KRİTİK / YÜKSEK / ORTA / DÜŞÜK**).\n"
                "- Kod, belgeler, testler veya gereksinimler arasındaki çelişkileri ve "
                "doğrulanmamış varsayımları ayrı bir bölümde listele.\n"
                "- İncelenen ancak sorun bulunmayan kritik alanları kısaca belirterek kapsamı şeffaf tut."
            ),
            "en": (
                "# Task Template: Skeptical Code & Architecture Review\n"
                "\n"
                "## Goal\n"
                "Conduct a skeptical, evidence-first read-only review of the target code, changes, "
                "or architecture to surface real risks, silent defects, edge cases, and design contradictions.\n"
                "\n"
                "## Scope & Boundaries\n"
                "- This task is **read-only**: do not modify any files, apply patches, or "
                "prescribe fixed implementation recipes.\n"
                "- Focus on clear diagnosis, impact, and evidence rather than dictating fixes.\n"
                "\n"
                "## Output & Evidence Standards\n"
                "- Anchor every finding with concrete `file:line` evidence and observed behavior; "
                "clearly separate verified facts from unverified assumptions.\n"
                "- Rank findings by severity (**CRITICAL / HIGH / MEDIUM / LOW**).\n"
                "- Call out contradictions between code, tests, docs, or stated assumptions "
                "in a dedicated section.\n"
                "- Briefly note key areas checked where no issues were found so review coverage is transparent."
            ),
        },
    },
    "hata-avla": {
        "takma_ad": ["bugfix"],
        "default_readonly": False,
        "default_freeform": False,
        "aciklama": {
            "tr": "Kök neden odaklı minimal hata düzeltmesi ve regresyon testi",
            "en": "Root-cause minimal bugfix with focused regression test",
        },
        "icerik": {
            "tr": (
                "# Görev Şablonu: Kök Neden Odaklı Hata Düzeltmesi\n"
                "\n"
                "## Amaç\n"
                "Belirtilen hatanın belirtisini değil gerçek kök nedenini belirle, mevcut genel "
                "sözleşmeleri koruyan minimal ve temiz bir düzeltme uygula ve hatayı kalıcı olarak "
                "kilitleyen odaklı bir regresyon testi ekle.\n"
                "\n"
                "## Kalite İlkeleri ve Sınırlar\n"
                "- Mümkünse önce hatayı mevcut veya yeni bir yeniden üretim testiyle doğrula, "
                "ardından kök nedeni kaynağında gider.\n"
                "- Değişikliği yalnızca bu hatayla doğrudan ilgili kapsamda tut; ilgisiz yeniden "
                "düzenleme yapma ve genel API/CLI sözleşmelerini bozma.\n"
                "- Mevcut testlerdeki doğrulamaları (assertion) asla gevşetme, silme veya atlama.\n"
                "- Çelişen varsayımları, kapsam dışı yan riskleri veya doğrulanamayan senaryoları "
                "rapordaki `acik_konular` alanına açıkça yaz."
            ),
            "en": (
                "# Task Template: Root-Cause Bugfix\n"
                "\n"
                "## Goal\n"
                "Identify and fix the true root cause of the reported bug—not just its surface "
                "symptom—with a minimal, clean change that preserves existing public contracts, "
                "backed by a focused regression test.\n"
                "\n"
                "## Quality Bar & Boundaries\n"
                "- Reproduce or confirm the root cause before editing, then address the underlying "
                "defect cleanly.\n"
                "- Keep edits strictly scoped to the bug; avoid unrelated refactors and preserve "
                "public API/CLI contracts.\n"
                "- Never weaken, delete, or skip existing test assertions to make checks pass.\n"
                "- Report any conflicting assumptions, out-of-scope risks, or unverified edge cases "
                "explicitly in `acik_konular`."
            ),
        },
    },
    "test-yaz": {
        "takma_ad": ["tests"],
        "default_readonly": False,
        "default_freeform": False,
        "aciklama": {
            "tr": "Sınır durumları ve hata yolları için test kapsamı genişletme",
            "en": "Expand test coverage for edge cases and failure paths",
        },
        "icerik": {
            "tr": (
                "# Görev Şablonu: Test Kapsamı Genişletme\n"
                "\n"
                "## Amaç\n"
                "İlgili modül veya akışta test edilmemiş sınır durumlarını, hata yollarını, "
                "geçersiz girdileri ve kritik sözleşmeleri kapsayan güvenilir ve yalıtılmış testler ekle.\n"
                "\n"
                "## Kalite İlkeleri ve Sınırlar\n"
                "- Testlerin odak noktası yüksek değerli, gerçek davranış doğrulamaları olsun; "
                "yalnızca satır dolduran kırılgan veya yüzeysel testler yazma.\n"
                "- Gerçek bir üretim hatası kanıtlanmadıkça üretim kodunun davranışını değiştirme; "
                "gerçek bir hata bulursan bunu kanıtıyla birlikte `acik_konular` içinde raporla.\n"
                "- Mevcut testlerdeki hiçbir doğrulamayı (assertion), eşik değerini veya beklentiyi gevşetme.\n"
                "- Eklenen testlerin deterministik, dış ortamdan yalıtılmış ve tekrarlanabilir "
                "çalıştığını doğrula."
            ),
            "en": (
                "# Task Template: Test Coverage Expansion\n"
                "\n"
                "## Goal\n"
                "Add reliable, isolated tests targeting uncovered edge cases, failure paths, "
                "invalid inputs, and critical contracts in the target area.\n"
                "\n"
                "## Quality Bar & Boundaries\n"
                "- Focus on high-signal behavioral assertions rather than brittle "
                "implementation-coupled or superficial coverage padding.\n"
                "- Do not modify production behavior unless a real bug is found; if you uncover "
                "a production defect, document it with evidence in `acik_konular`.\n"
                "- Never relax, weaken, or remove existing test assertions.\n"
                "- Verify that all new and existing tests run deterministically and cleanly in isolation."
            ),
        },
    },
    "belge": {
        "takma_ad": ["docs"],
        "default_readonly": False,
        "default_freeform": False,
        "aciklama": {
            "tr": "Kaynak kodla birebir doğrulanmış belge senkronizasyonu",
            "en": "Source-verified documentation accuracy sync",
        },
        "icerik": {
            "tr": (
                "# Görev Şablonu: Belge Doğruluk Senkronizasyonu\n"
                "\n"
                "## Amaç\n"
                "Belgeleri gerçek kaynak kod, CLI bayrakları, dosya yolları, varsayılan değerler "
                "ve çalışma zamanı davranışıyla birebir uyumlu hâle getir.\n"
                "\n"
                "## Kalite İlkeleri ve Sınırlar\n"
                "- Herhangi bir belgeyi düzenlemeden önce belgede geçen her bayrağı, alt komutu, "
                "dosya yolunu, yapılandırma anahtarını ve davranışı doğrudan kaynak koddan doğrula.\n"
                "- Tahmine veya hafızaya dayalı belgeleme yapma; yalnızca kodda gerçekten mevcut "
                "olan özellikleri yaz.\n"
                "- Doğrulanamayan iddiaları, belirsiz davranışları veya kaynak kod ile belgeler "
                "arasındaki şüpheli tutarsızlıkları `acik_konular` listesine kaydet.\n"
                "- Belgenin mevcut dilini, tonunu ve yapısını koruyarak gereksiz yeniden yazımlardan kaçın."
            ),
            "en": (
                "# Task Template: Documentation Accuracy Sync\n"
                "\n"
                "## Goal\n"
                "Bring documentation into exact alignment with the actual source code, CLI flags, "
                "file paths, defaults, and runtime behavior.\n"
                "\n"
                "## Quality Bar & Boundaries\n"
                "- Verify every flag, subcommand, path, config key, and behavioral claim directly "
                "against source code before editing documentation.\n"
                "- Document only what actually exists in code—never guess or carry forward stale claims.\n"
                "- List any unverified claims, ambiguities, or discrepancies between code and docs "
                "in `acik_konular`.\n"
                "- Preserve the existing language, structure, and concise tone of the docs without "
                "unnecessary rewrites."
            ),
        },
    },
    "gorsel": {
        "takma_ad": ["image"],
        "default_readonly": True,
        "default_freeform": False,
        "aciklama": {
            "tr": "Nano Banana ile görsel üretimi ve referans tabanlı düzenleme",
            "en": "Nano Banana image generation and reference-based visual editing",
        },
        "icerik": {
            "tr": (
                "# Görev Şablonu: Nano Banana Görsel Üretimi ve Düzenleme\n"
                "\n"
                "## Amaç\n"
                "İstenen görsel varlığı sıfırdan üret veya verilen referans görselleri temel alarak "
                "düzenle; çıktıyı görsel olarak kendin doğrula ve kesin dosya yollarını raporla.\n"
                "\n"
                "## Kapsam ve Sınırlar\n"
                "- Görsel üretimi ve düzenleme için yalnızca Nano Banana (`image-generator` alt ajanı) "
                "kullan; **hiçbir kabuk (shell) komutu çalıştırma**.\n"
                "- Referans görsel verildiyse önce `read_file` ile incele; istenen stil, renk paleti, "
                "kompozisyon ve koruma kurallarını üretim brifine eksiksiz aktar.\n"
                "- Proje kaynak kodlarını veya ilgisiz dosyaları kesinlikle değiştirme.\n"
                "\n"
                "## Kalite ve Çıktı Standartları\n"
                "- Üretilen veya düzenlenen her görseli teslim etmeden önce `read_file` ile görsel "
                "olarak kendin doğrula (kompozisyon, okunaklılık/metin doğruluğu, kadraj, şeffaflık/"
                "arka plan, bozulma ve brife sadakat); kusur varsa `image-generator` ile yinele.\n"
                "- Kaydedilen tüm görsellerin **kesin dosya yollarını** raporun `degisen_dosyalar` "
                "alanında eksiksiz döndür; kalan görsel sınırlamaları veya pürüzleri `acik_konular` "
                "içinde belirt."
            ),
            "en": (
                "# Task Template: Nano Banana Image Generation & Editing\n"
                "\n"
                "## Goal\n"
                "Generate the requested visual asset or perform reference-based image editing using "
                "Nano Banana, visually self-verify the output, and return exact saved file paths.\n"
                "\n"
                "## Scope & Boundaries\n"
                "- Use the Nano Banana `image-generator` subagent for all image creation and editing; "
                "run **zero shell commands**.\n"
                "- When reference images are provided, inspect them first with `read_file` and carry "
                "their style, palette, composition, and preservation constraints faithfully into the brief.\n"
                "- Do not modify project source files or unrelated workspace files.\n"
                "\n"
                "## Quality & Output Standards\n"
                "- Visually self-verify every generated or edited image with `read_file` before "
                "finishing (composition, legibility/text accuracy, framing, transparency/background, "
                "artifacts, and fidelity to the brief); iterate via `image-generator` if defects remain.\n"
                "- Return the **exact saved file paths** of all produced images in `degisen_dosyalar`, "
                "and note any remaining visual caveats or constraints in `acik_konular`."
            ),
        },
    },
    "medya": {
        "takma_ad": ["media"],
        "default_readonly": True,
        "default_freeform": True,
        "aciklama": {
            "tr": "Video, ses, PDF/Office belgeleri, tablo ve görseller için yerel çok-kipli analiz",
            "en": "Native multimodal analysis of video, audio, documents, spreadsheets, and images",
        },
        "icerik": {
            "tr": (
                "# Görev Şablonu: Yerel Çok-Kipli Medya Analizi\n"
                "\n"
                "## Amaç\n"
                "Hedef video (`.mp4`/`.webm`), ses (`.mp3`/`.wav`/`.m4a`/`.ogg`/`.flac`), belge "
                "(`.pdf`/`.docx`/`.pptx`), hesap tablosu (`.xlsx`/`.ods`) ve görsel dosyalarını "
                "yerel çok-kipli okuma yetenekleriyle inceleyerek sorulan sorulara kanıta dayalı yanıt ver.\n"
                "\n"
                "## Kapsam ve Sınırlar\n"
                "- Bu görev **salt-okunurdur**: hiçbir kaynak veya medya dosyasını değiştirme.\n"
                "- Dosyaları doğrudan `read_file` aracının yerel çok-kipli seçenekleriyle (`VideoOptions`, "
                "`AudioOptions`, `DocumentOptions`, `SpreadsheetOptions`, `ImageOptions`) incele.\n"
                "- Uzun video/ses kayıtlarında veya çok sayfalı belgelerde önce genel/transkript ya da "
                "düşük FPS geçişi yap, ardından kritik zaman aralıklarına, sayfalara veya hücre "
                "aralıklarına odaklan; görmediğin bölümleri tahmin etme.\n"
                "\n"
                "## Çıktı ve Kanıt Standartları\n"
                "- Her bulguyu kesin referanslara bağla: video/ses için **zaman damgası** (`MM:SS`), "
                "PDF/DOCX/PPTX için **sayfa/slayt numarası**, hesap tabloları için **sayfa adı ve "
                "hücre/aralık** (`Sayfa1!B4:D12`), görseller için somut görsel bölge.\n"
                "- Doğrudan gözlemlenen olguları çıkarımlardan ayır; incelenen aralıkları şeffaf biçimde "
                "belirt ve okunaksız, kesik veya doğrulanamayan kısımları açıkça işaretle."
            ),
            "en": (
                "# Task Template: Native Multimodal Media Analysis\n"
                "\n"
                "## Goal\n"
                "Analyze the target video (`.mp4`/`.webm`), audio (`.mp3`/`.wav`/`.m4a`/`.ogg`/`.flac`), "
                "documents (`.pdf`/`.docx`/`.pptx`), spreadsheets (`.xlsx`/`.ods`), and images natively "
                "to deliver accurate, evidence-backed answers.\n"
                "\n"
                "## Scope & Boundaries\n"
                "- This task is **read-only**: do not modify any repository or media files.\n"
                "- Inspect target files directly using `read_file`'s native multimodal options "
                "(`VideoOptions`, `AudioOptions`, `DocumentOptions`, `SpreadsheetOptions`, `ImageOptions`).\n"
                "- For long video/audio or large documents, inspect systematically in windows (e.g., "
                "transcript/low-FPS overview first, then focused segments, page ranges, or sheet cells); "
                "never guess unseen sections.\n"
                "\n"
                "## Output & Evidence Standards\n"
                "- Anchor every observation concretely: **timestamps** (`MM:SS`) for video/audio, "
                "**page/slide numbers** for PDF/DOCX/PPTX, **sheet and cell/range references** "
                "(e.g., `Sheet1!B4:D12`) for spreadsheets, and specific visual regions for images.\n"
                "- Separate directly observed facts from inferences, state which ranges/pages/sheets "
                "were inspected, and explicitly flag illegible, occluded, or unverified parts."
            ),
        },
    },
    "arastir": {
        "takma_ad": ["research"],
        "default_readonly": True,
        "default_freeform": True,
        "aciklama": {
            "tr": "Web ve kod tabanı kaynaklı, atıflı salt-okunur araştırma",
            "en": "Grounded web and codebase read-only research with citations",
        },
        "icerik": {
            "tr": (
                "# Görev Şablonu: Web ve Kod Tabanı Araştırması\n"
                "\n"
                "## Amaç\n"
                "Güncel web kaynaklarını ve yerel kod tabanını birlikte tarayarak teknik soruları "
                "yanıtla, seçenekleri ve sürümler arası farkları karşılaştır, doğrulanmış bir sentez sun.\n"
                "\n"
                "## Kapsam ve Sınırlar\n"
                "- Bu görev **salt-okunurdur**: hiçbir dosyayı düzenleme, oluşturma veya silme.\n"
                "- Dış kaynaklar için `search_web` ve `read_url_content`, geniş kod tabanı veya "
                "belge taramaları için yerel okuma araçlarıyla birlikte `research` alt ajanını kullan.\n"
                "- Hafızaya veya güncel olmayan varsayımlara değil; resmi belgelere, sürüm notlarına "
                "ve doğrudan okunan kaynak koda dayan.\n"
                "\n"
                "## Çıktı ve Kanıt Standartları\n"
                "- Her dış kaynak iddiasını doğrudan **URL** ile, her kod tabanı gözlemini kesin "
                "`dosya:satır` (`file:line`) atfıyla destekle.\n"
                "- Bulguları, ödünleşimleri ve sürüm/uyumluluk ayrıntılarını yapılandırılmış biçimde "
                "sun; çelişen kaynakları, belirsizlikleri ve doğrulanamayan noktaları ayrı bir bölümde belirt."
            ),
            "en": (
                "# Task Template: Grounded Web & Codebase Research\n"
                "\n"
                "## Goal\n"
                "Investigate the topic across authoritative web sources and the local codebase to "
                "answer technical questions, compare trade-offs, verify current behavior, and synthesize "
                "clear, actionable findings.\n"
                "\n"
                "## Scope & Boundaries\n"
                "- This task is **read-only**: do not edit, create, or delete any files.\n"
                "- Use `search_web` and `read_url_content` for live web verification, and combine "
                "local code inspection with the `research` subagent for broad codebase or docs surveys.\n"
                "- Ground every claim in primary sources (official docs, release notes, actual source "
                "code) rather than stale memory or unverified assumptions.\n"
                "\n"
                "## Output & Evidence Standards\n"
                "- Back every external claim with a direct **URL** citation and every codebase finding "
                "with exact `file:line` references.\n"
                "- Present structured findings, trade-offs, and version/compatibility details clearly; "
                "isolate conflicting sources, unknowns, or unverified claims in a dedicated section."
            ),
        },
    },
    "web-qa": {
        "takma_ad": ["browser"],
        "default_readonly": True,
        "default_freeform": True,
        "aciklama": {
            "tr": "Tarayıcı tabanlı etkileşimli UI testi, görsel denetim, konsol ve ağ hatası incelemesi",
            "en": "Interactive browser UI playtest, visual inspection, console & network audit",
        },
        "icerik": {
            "tr": (
                "# Görev Şablonu: Etkileşimli Tarayıcı UI ve Ağ Denetimi (Web QA)\n"
                "\n"
                "## Amaç\n"
                "Hedef web uygulamasında etkileşimli kullanıcı akışlarını test et, arayüzü görsel "
                "olarak denetle, tarayıcı konsol günlüklerini ve ağ isteklerini inceleyerek işlevsel, "
                "görsel veya çalışma zamanı hatalarını ortaya çıkar.\n"
                "\n"
                "## Kapsam ve Sınırlar\n"
                "- Kod tabanı açısından bu görev **salt-okunurdur**: hiçbir kaynak kodu veya "
                "yapılandırma dosyasını düzenleme.\n"
                "- Antigravity'nin yerleşik tarayıcı araçlarını (`open_browser_url`, "
                "`capture_browser_screenshot`, `capture_browser_console_logs`, "
                "`browser_list_network_requests`, `browser_subagent`) kullanarak sayfalarda gezin, "
                "etkileşim kur, ekran görüntüsü al ve konsol/ağ telemetrisini topla.\n"
                "- Kapsam içi akışları, düzen/duyarlılık durumlarını ve hata senaryolarını test et.\n"
                "\n"
                "## Çıktı ve Kanıt Standartları\n"
                "- Bulguları önem düzeyine göre sırala (**KRİTİK / YÜKSEK / ORTA / DÜŞÜK**).\n"
                "- Her bulguyu somut kanıtla destekle: tam URL/rota, yeniden üretim adımları, "
                "beklenen ve gözlemlenen davranış, ekran görüntüsü/görsel ayrıntılar, konsol hata "
                "metni ve başarısız ağ isteği durum/URL bilgisi (`4xx`/`5xx`, CORS, yüklenmeyen varlıklar).\n"
                "- Sorunsuz geçen sayfaları/akışları kısaca özetle; erişilemeyen veya doğrulanamayan "
                "alanları ayrı bölümde bildir."
            ),
            "en": (
                "# Task Template: Interactive Browser UI & Network QA\n"
                "\n"
                "## Goal\n"
                "Run an interactive browser UI playtest on the target web app—exercising user flows, "
                "performing visual inspection, and auditing browser console logs and network requests "
                "to uncover functional, layout, or runtime defects.\n"
                "\n"
                "## Scope & Boundaries\n"
                "- This task is **read-only** for source code: do not edit any code or config files.\n"
                "- Use Antigravity's built-in browser tools (`open_browser_url`, "
                "`capture_browser_screenshot`, `capture_browser_console_logs`, "
                "`browser_list_network_requests`, `browser_subagent`) to navigate, interact, capture "
                "screenshots, and inspect console and network activity.\n"
                "- Test core flows, layout/visual states, and error handling within the requested scope.\n"
                "\n"
                "## Output & Evidence Standards\n"
                "- Rank findings by severity (**CRITICAL / HIGH / MEDIUM / LOW**).\n"
                "- Anchor every finding with concrete evidence: exact URL/route, reproduction steps, "
                "expected vs. observed behavior, screenshot/visual details, console error output, and "
                "failing network request status/URL (`4xx`/`5xx`, CORS, failed assets).\n"
                "- Briefly note tested pages/flows that passed cleanly and separate any blocked or "
                "unverified areas."
            ),
        },
    },
}

_BUILTIN_ALIAS_MAP: dict[str, str] = {}
for _canonical_name, _spec in _BUILTIN_TEMPLATES.items():
    _BUILTIN_ALIAS_MAP[_canonical_name.lower()] = _canonical_name
    for _alias in _spec["takma_ad"]:
        _BUILTIN_ALIAS_MAP[_alias.lower()] = _canonical_name


def _resolve_lang(lang: str | None = None) -> str:
    """Resolve active language ('en' or 'tr')."""
    if lang is not None and str(lang).strip():
        return "en" if str(lang).strip().lower() == "en" else "tr"
    return mesajlar.get_lang()


def _validate_template_name(name: str, *, lang: str | None = None) -> str:
    """Validate template name against strict regex and traversal rules."""
    eff_lang = _resolve_lang(lang)
    if not isinstance(name, str):
        msg = (
            f"Invalid template name: {name!r}"
            if eff_lang == "en"
            else f"Geçersiz şablon adı: {name!r}"
        )
        raise ValueError(msg)
    if "\n" in name or "\r" in name or "\x00" in name:
        msg = (
            f"Invalid template name: '{name}'"
            if eff_lang == "en"
            else f"Geçersiz şablon adı: '{name}'"
        )
        raise ValueError(msg)
    cleaned = name.strip()
    if (
        not cleaned
        or ".." in cleaned
        or "/" in cleaned
        or "\\" in cleaned
        or not _TEMPLATE_NAME_RE.fullmatch(cleaned)
    ):
        if eff_lang == "en":
            raise ValueError(
                f"Invalid template name: '{name}'. Use only [A-Za-z0-9._-] "
                "(1-48 chars, starting with letter/digit, no '..' or path separators)."
            )
        raise ValueError(
            f"Geçersiz şablon adı: '{name}'. Yalnız [A-Za-z0-9._-] "
            "(1-48 karakter, harf/rakam ile başlamalı, '..' veya yol ayırıcı içeremez)."
        )
    return cleaned


def _is_fs_root(path: str) -> bool:
    return os.path.dirname(path) == path


def _same_path(a: str, b: str) -> bool:
    return os.path.normcase(a) == os.path.normcase(b)


def _expand_user(path: str) -> str:
    if path == "~":
        return _platform.get_home_dir()
    if path.startswith("~/") or (os.sep != "/" and path.startswith(f"~{os.sep}")):
        return os.path.join(_platform.get_home_dir(), path[2:])
    return os.path.expanduser(path)


def _path_covers(parent: str, child: str) -> bool:
    """Return True if resolved parent covers resolved child."""
    try:
        parent_real = os.path.normcase(os.path.realpath(os.path.abspath(parent)))
        child_real = os.path.normcase(os.path.realpath(os.path.abspath(child)))
        return os.path.commonpath([parent_real, child_real]) == parent_real
    except (ValueError, OSError):
        return False


def _is_owned_by_current_user(path: str) -> bool:
    if not hasattr(os, "getuid"):
        return True
    try:
        return os.stat(path).st_uid == os.getuid()
    except OSError:
        return False


def _nearest_existing_dir(path: str) -> str | None:
    """Walk up from path until an existing directory is found."""
    cur = os.path.abspath(_expand_user(path))
    while True:
        if os.path.isdir(cur):
            return cur
        if os.path.exists(cur):
            cur = os.path.dirname(cur)
            continue
        parent = os.path.dirname(cur)
        if parent == cur:
            return None
        cur = parent


def _find_git_root_safe(start_real: str, home_real: str) -> str | None:
    """Find enclosing git root (.git dir/file) without climbing to / or $HOME."""
    cur = start_real
    while True:
        if _is_fs_root(cur) or _same_path(cur, home_real):
            return None
        git_marker = os.path.join(cur, ".git")
        if os.path.exists(git_marker) and _is_owned_by_current_user(git_marker):
            return cur
        parent = os.path.dirname(cur)
        if parent == cur:
            return None
        cur = parent


def _iter_project_template_dirs(project_root: str | None = None) -> list[tuple[str, str]]:
    """Return (boundary_dir, templates_dir) pairs from closest up to safe boundary.

    Follows the same safe boundary pattern as baton/yapilandirma.py and never
    climbs into `/` or `$HOME`.
    """
    start_raw = (
        project_root
        if isinstance(project_root, str) and project_root.strip()
        else os.getcwd()
    )
    cur = _nearest_existing_dir(start_raw)
    if not cur:
        return []
    cur_real = os.path.realpath(cur)
    home_real = os.path.realpath(_platform.get_home_dir())

    if _is_fs_root(cur_real) or _same_path(cur_real, home_real):
        return []

    git_root = _find_git_root_safe(cur_real, home_real)
    found: list[tuple[str, str]] = []

    if git_root is not None:
        stop_dir: str | None = git_root
        stop_before_home = False
    elif _path_covers(home_real, cur_real):
        stop_dir = None
        stop_before_home = True
    else:
        # Outside git and outside $HOME: inspect only cur_real, never climb to /tmp or /.
        tdir = os.path.join(cur_real, ".baton", "templates")
        if os.path.isdir(tdir) and _is_owned_by_current_user(tdir):
            found.append((cur_real, tdir))
        return found

    walk = cur_real
    while True:
        if _is_fs_root(walk) or _same_path(walk, home_real):
            break
        tdir = os.path.join(walk, ".baton", "templates")
        if os.path.isdir(tdir) and _is_owned_by_current_user(tdir):
            found.append((walk, tdir))
        if stop_dir is not None and _same_path(walk, stop_dir):
            break
        parent = os.path.dirname(walk)
        if parent == walk:
            break
        if stop_before_home and _same_path(parent, home_real):
            break
        walk = parent

    return found


def _parse_bool_value(raw: str) -> bool | None:
    low = raw.strip().lower()
    if low in ("true", "1", "yes", "evet"):
        return True
    if low in ("false", "0", "no", "hayir", "hayır"):
        return False
    return None


def _parse_frontmatter(raw_text: str) -> tuple[dict[str, Any], str]:
    """Parse optional simple key/value frontmatter if all keys are known."""
    lines = raw_text.splitlines()
    if len(lines) < 3 or lines[0].strip() != "---":
        return {}, raw_text
    end_idx: int | None = None
    for idx in range(1, len(lines)):
        if lines[idx].strip() == "---":
            end_idx = idx
            break
    if end_idx is None:
        return {}, raw_text

    parsed: dict[str, Any] = {}
    for line in lines[1:end_idx]:
        stripped = line.strip()
        if not stripped:
            continue
        m = _FRONTMATTER_LINE_RE.match(stripped)
        if not m:
            return {}, raw_text
        key = m.group(1).strip().lower()
        val = m.group(2).strip()
        if key not in _FRONTMATTER_KEYS:
            return {}, raw_text
        if key in ("aciklama", "description"):
            if (val.startswith('"') and val.endswith('"')) or (
                val.startswith("'") and val.endswith("'")
            ):
                val = val[1:-1]
            parsed["aciklama"] = val
        elif key in ("default_readonly", "readonly"):
            bval = _parse_bool_value(val)
            if bval is None:
                return {}, raw_text
            parsed["default_readonly"] = bval
        elif key in ("default_freeform", "freeform"):
            bval = _parse_bool_value(val)
            if bval is None:
                return {}, raw_text
            parsed["default_freeform"] = bval

    body = "\n".join(lines[end_idx + 1 :]).lstrip("\n")
    return parsed, body


def _extract_description(body: str, lang: str) -> str:
    """Derive a concise one-line description from markdown template content."""
    for raw_line in body.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        cleaned = re.sub(r"^#+\s*", "", line).strip()
        if cleaned:
            if len(cleaned) > 120:
                return cleaned[:117].rstrip() + "..."
            return cleaned
    return "Project template" if lang == "en" else "Proje şablonu"


def _discover_project_templates(
    project_root: str | None = None,
    *,
    lang: str,
) -> dict[str, dict[str, Any]]:
    """Discover project-local .baton/templates/*.md files keyed by resolved name.

    Closer directories take precedence over outer directories; files matching a
    built-in canonical name or alias override that built-in canonical name.
    """
    discovered: dict[str, dict[str, Any]] = {}
    for boundary_dir, tdir in _iter_project_template_dirs(project_root):
        try:
            entries = sorted(os.listdir(tdir))
        except OSError:
            continue

        # Process canonical built-in stems before aliases so canonical filename wins if both exist.
        def _sort_key(fname: str) -> tuple[int, str]:
            stem = fname[:-3] if fname.endswith(".md") else fname
            is_builtin_canonical = stem.lower() in _BUILTIN_TEMPLATES
            return (0 if is_builtin_canonical else 1, fname)

        for fname in sorted(entries, key=_sort_key):
            if not fname.endswith(".md"):
                continue
            stem = fname[:-3]
            if not stem or ".." in stem or not _TEMPLATE_NAME_RE.fullmatch(stem):
                continue
            fpath = os.path.join(tdir, fname)
            if not os.path.isfile(fpath) or not _is_owned_by_current_user(fpath):
                continue
            if not _path_covers(boundary_dir, fpath):
                continue
            try:
                with open(fpath, "r", encoding="utf-8") as fh:
                    raw_text = fh.read()
            except (OSError, UnicodeDecodeError):
                continue

            builtin_canonical = _BUILTIN_ALIAS_MAP.get(stem.lower())
            resolved_name = builtin_canonical or stem
            if resolved_name in discovered:
                continue

            meta_fm, body = _parse_frontmatter(raw_text)
            if builtin_canonical is not None:
                base_spec = _BUILTIN_TEMPLATES[builtin_canonical]
                takma_ad = list(base_spec["takma_ad"])
                def_ro = bool(base_spec["default_readonly"])
                def_ff = bool(base_spec["default_freeform"])
            else:
                takma_ad = []
                def_ro = False
                def_ff = False

            aciklama = str(meta_fm.get("aciklama") or "").strip() or _extract_description(
                body, lang
            )
            default_readonly = bool(meta_fm.get("default_readonly", def_ro))
            default_freeform = bool(meta_fm.get("default_freeform", def_ff))

            discovered[resolved_name] = {
                "ad": resolved_name,
                "takma_ad": takma_ad,
                "kaynak": "proje",
                "aciklama": aciklama,
                "icerik": body.rstrip(),
                "default_readonly": default_readonly,
                "default_freeform": default_freeform,
                "yol": os.path.abspath(fpath),
            }
    return discovered


def _build_catalog(
    project_root: str | None = None,
    lang: str | None = None,
) -> tuple[str, list[dict[str, Any]], dict[str, dict[str, Any]]]:
    """Build merged built-in + project template catalog and lookup map."""
    eff_lang = _resolve_lang(lang)
    proj_map = _discover_project_templates(project_root, lang=eff_lang)

    ordered: list[dict[str, Any]] = []
    by_name: dict[str, dict[str, Any]] = {}

    for cname in _BUILTIN_ORDER:
        if cname in proj_map:
            entry = proj_map[cname]
        else:
            spec = _BUILTIN_TEMPLATES[cname]
            entry = {
                "ad": cname,
                "takma_ad": list(spec["takma_ad"]),
                "kaynak": "yerlesik",
                "aciklama": spec["aciklama"][eff_lang],
                "icerik": spec["icerik"][eff_lang],
                "default_readonly": bool(spec["default_readonly"]),
                "default_freeform": bool(spec["default_freeform"]),
                "yol": None,
            }
        ordered.append(entry)
        by_name[cname] = entry

    for pname in sorted(k for k in proj_map if k not in _BUILTIN_TEMPLATES):
        entry = proj_map[pname]
        ordered.append(entry)
        by_name[pname] = entry

    return eff_lang, ordered, by_name


def list_templates(
    project_root: str | None = None,
    lang: str | None = None,
) -> list[dict[str, Any]]:
    """List built-in and project-local task templates (project overrides built-in)."""
    _, ordered, _ = _build_catalog(project_root=project_root, lang=lang)
    return [
        {
            "ad": item["ad"],
            "takma_ad": list(item["takma_ad"]),
            "kaynak": item["kaynak"],
            "aciklama": item["aciklama"],
            "default_readonly": bool(item["default_readonly"]),
            "default_freeform": bool(item["default_freeform"]),
            "yol": item["yol"],
        }
        for item in ordered
    ]


def load_template(
    name: str,
    project_root: str | None = None,
    lang: str | None = None,
) -> dict[str, Any]:
    """Load a built-in or project-local template by canonical name or alias."""
    eff_lang = _resolve_lang(lang)
    cleaned = _validate_template_name(name, lang=eff_lang)
    _, ordered, by_name = _build_catalog(project_root=project_root, lang=eff_lang)

    entry = by_name.get(cleaned)
    if entry is None:
        canonical = _BUILTIN_ALIAS_MAP.get(cleaned.lower())
        if canonical is not None:
            entry = by_name.get(canonical)

    if entry is None:
        available_parts: list[str] = []
        for item in ordered:
            aliases = item["takma_ad"]
            if aliases:
                available_parts.append(f"{item['ad']} ({', '.join(aliases)})")
            else:
                available_parts.append(item["ad"])
        avail_str = ", ".join(available_parts)
        if eff_lang == "en":
            raise ValueError(
                f"Unknown template: '{cleaned}'. Available templates: {avail_str}"
            )
        raise ValueError(
            f"Bilinmeyen şablon: '{cleaned}'. Kullanılabilir şablonlar: {avail_str}"
        )

    return {
        "ad": entry["ad"],
        "takma_ad": list(entry["takma_ad"]),
        "kaynak": entry["kaynak"],
        "aciklama": entry["aciklama"],
        "icerik": entry["icerik"],
        "default_readonly": bool(entry["default_readonly"]),
        "default_freeform": bool(entry["default_freeform"]),
        "yol": entry["yol"],
    }


def apply_template(
    name: str,
    task_text: str,
    project_root: str | None = None,
    lang: str | None = None,
) -> tuple[str, dict[str, Any]]:
    """Combine template body with task_text using placeholders or a details section."""
    eff_lang = _resolve_lang(lang)
    tpl = load_template(name, project_root=project_root, lang=eff_lang)
    body = tpl["icerik"]
    cleaned_task = (task_text or "").strip()

    if _PLACEHOLDER_RE.search(body):
        combined = _PLACEHOLDER_RE.sub(lambda _: cleaned_task, body).rstrip()
    elif cleaned_task:
        heading = "## Task Details" if eff_lang == "en" else "## Görev Ayrıntısı"
        combined = f"{body.rstrip()}\n\n{heading}\n{cleaned_task}"
    else:
        combined = body.rstrip()

    return combined, tpl


def _format_mode_label(item: dict[str, Any], lang: str) -> str:
    tags: list[str] = []
    if item.get("default_readonly"):
        tags.append("readonly" if lang == "en" else "salt-okunur")
    if item.get("default_freeform"):
        tags.append("freeform" if lang == "en" else "serbest")
    if not tags:
        return "standard" if lang == "en" else "standart"
    return ", ".join(tags)


def _format_source_label(kaynak: str, lang: str) -> str:
    if lang == "en":
        return "project" if kaynak == "proje" else "builtin"
    return kaynak


def _print_template_table(items: list[dict[str, Any]], lang: str) -> None:
    headers = (
        ["NAME", "ALIASES", "SOURCE", "MODE", "DESCRIPTION"]
        if lang == "en"
        else ["AD", "TAKMA AD", "KAYNAK", "MOD", "AÇIKLAMA"]
    )
    rows: list[list[str]] = []
    for item in items:
        aliases = ", ".join(item.get("takma_ad") or []) or "-"
        rows.append(
            [
                str(item.get("ad") or ""),
                aliases,
                _format_source_label(str(item.get("kaynak") or "yerlesik"), lang),
                _format_mode_label(item, lang),
                str(item.get("aciklama") or ""),
            ]
        )

    widths = [len(h) for h in headers]
    for row in rows:
        for idx, cell in enumerate(row):
            if idx < len(widths) - 1:
                widths[idx] = max(widths[idx], len(cell))

    def _fmt(cols: list[str]) -> str:
        padded = [
            cols[i].ljust(widths[i]) if i < len(cols) - 1 else cols[i]
            for i in range(len(cols))
        ]
        return "  ".join(padded).rstrip()

    print(_fmt(headers))
    print(_fmt(["-" * w for w in widths]))
    for row in rows:
        print(_fmt(row))


def cmd_sablon(args: argparse.Namespace) -> None:
    """CLI handler for `baton sablon` / `baton templates` (liste|goster)."""
    sub = (
        getattr(args, "sablon_command", None)
        or getattr(args, "subcommand", None)
        or "liste"
    )
    as_json = bool(getattr(args, "json", False))
    dizin = getattr(args, "dizin", None) or getattr(args, "dir", None) or None
    project_root = str(dizin).strip() if isinstance(dizin, str) and dizin.strip() else None
    lang = _resolve_lang(getattr(args, "lang", None))

    if sub in ("liste", "list"):
        items = list_templates(project_root=project_root, lang=lang)
        if as_json:
            print(json.dumps(items, indent=2, ensure_ascii=False))
            return
        _print_template_table(items, lang=lang)
        return

    if sub in ("goster", "show"):
        raw_name = getattr(args, "ad", None)
        if raw_name is None:
            raw_name = getattr(args, "name", "")
        try:
            tpl = load_template(
                str(raw_name), project_root=project_root, lang=lang
            )
        except ValueError as e:
            prefix = "Error: " if lang == "en" else "Hata: "
            print(f"{prefix}{e}", file=sys.stderr)
            sys.exit(1)
        if as_json:
            print(json.dumps(tpl, indent=2, ensure_ascii=False))
            return
        print(tpl["icerik"])
        return

    err_msg = (
        f"Error: Unknown templates subcommand: '{sub}' (use liste/list or goster/show)."
        if lang == "en"
        else f"Hata: Bilinmeyen şablon alt komutu: '{sub}' (liste/list veya goster/show kullanın)."
    )
    print(err_msg, file=sys.stderr)
    sys.exit(1)
