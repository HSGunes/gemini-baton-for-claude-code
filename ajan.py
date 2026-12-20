#!/usr/bin/env python3
"""
ajan - Gemini (agy CLI) üzerinde alt ajan orkestrasyon aracı.
Python 3.10+, yalnızca standart kütüphane.
"""

from __future__ import annotations

import argparse
from datetime import datetime
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any

import baton_kopru

# Kalite sırası elle belirlenir, isimden tahmin edilmez.
PREFERRED_FAMILIES: list[str] = ["neon", "carbon", "hydrogen", "argon", "flash"]

LEVEL_ORDER: tuple[str, ...] = ("xhigh", "high", "medium", "low")

# Geriye dönük uyum için eski sabit takma adlar
LEGACY_ALIASES: dict[str, str] = {
    "flash": "gemini-3.8-flash-high",
    "flash-orta": "gemini-3.8-flash-medium",
    "argon": "gemini-4-argon-high",
    "argon-orta": "gemini-4-argon-medium",
    "neon": "gemini-4-neon-xhigh",
    "neon-high": "gemini-4-neon-high",
    "neon-orta": "gemini-4-neon-medium",
    "hydrogen": "gemini-4-hydrogen-xhigh",
    "hydrogen-high": "gemini-4-hydrogen-high",
    "hydrogen-orta": "gemini-4-hydrogen-medium",
}

MODEL_ALIASES: dict[str, str] = dict(LEGACY_ALIASES)

DEFAULT_MODEL = "gemini-4-neon-xhigh"

BUILTIN_MODELS: list[dict[str, str]] = [
    {"id": "gemini-4-neon-xhigh", "ad": "Gemini 4 Neon (XHigh)"},
    {"id": "gemini-4-neon-high", "ad": "Gemini 4 Neon (High)"},
    {"id": "gemini-4-neon-medium", "ad": "Gemini 4 Neon (Medium)"},
    {"id": "gemini-4-neon-low", "ad": "Gemini 4 Neon (Low)"},
    {"id": "gemini-4-carbon-high", "ad": "Gemini 4 Carbon (High)"},
    {"id": "gemini-4-carbon-medium", "ad": "Gemini 4 Carbon (Medium)"},
    {"id": "gemini-4-carbon-low", "ad": "Gemini 4 Carbon (Low)"},
    {"id": "gemini-4-hydrogen-xhigh", "ad": "Gemini 4 Hydrogen (XHigh)"},
    {"id": "gemini-4-hydrogen-high", "ad": "Gemini 4 Hydrogen (High)"},
    {"id": "gemini-4-hydrogen-medium", "ad": "Gemini 4 Hydrogen (Medium)"},
    {"id": "gemini-4-argon-high", "ad": "Gemini 4 Argon (High)"},
    {"id": "gemini-4-argon-medium", "ad": "Gemini 4 Argon (Medium)"},
    {"id": "gemini-3.8-flash-high", "ad": "Gemini 3.8 Flash (High)"},
    {"id": "gemini-3.8-flash-medium", "ad": "Gemini 3.8 Flash (Medium)"},
    {"id": "gemini-pro-orchestrator-neon", "ad": "Orchestrator (Neon)"},
    {"id": "gemini-pro-orchestrator", "ad": "Orchestrator (Carbon)"},
    {"id": "gemini-pro-orchestrator-argon", "ad": "Orchestrator (Argon)"},
    {"id": "gemini-pro-orchestrator-g1-pro", "ad": "Orchestrator (Argon)"},
]

MODELS_CACHE_FILENAME = "models_cache.json"
MODELS_CACHE_TTL = 24 * 3600
_CATALOG_MEMO_TTL = 60.0
_CATALOG_MEMO: dict[tuple[str, str], tuple[float, dict[str, Any]]] = {}

MODEL_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]*$")
GEMINI_MODEL_RE = re.compile(
    r"^gemini-(\d+(?:\.\d+)*)-([a-z][a-z0-9]*)-(xhigh|high|medium|low)$"
)
ORCHESTRATOR_RE = re.compile(
    r"^gemini-pro-orchestrator(?:-([a-z0-9][a-z0-9.-]*))?$"
)
_ORCH_PAREN_RE = re.compile(r"\(([A-Za-z0-9][A-Za-z0-9._ -]*)\)\s*$")
_ANSI_ESCAPE_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
_IDLE_WAIT_RE = re.compile(r"^root agent idle;\s*waiting\b", re.IGNORECASE)

ETIKET_RE = re.compile(r"[A-Za-z0-9._-]{1,64}")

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
        "ozet": {"type": "string"},
        "degisen_dosyalar": {"type": "array", "items": {"type": "string"}},
        "calistirilan_testler": {"type": "array", "items": {"type": "string"}},
        "acik_konular": {"type": "array", "items": {"type": "string"}},
        "basarili": {"type": "boolean"},
    },
    "required": [
        "ozet",
        "degisen_dosyalar",
        "calistirilan_testler",
        "acik_konular",
        "basarili",
    ],
}


def get_lang() -> str:
    """Etkin dili döner ('en' veya 'tr')."""
    return "en" if os.environ.get("AJAN_DIL", "").strip().lower() == "en" else "tr"


MESSAGES: dict[str, dict[str, Any]] = {
    "tr": {
        "err_task_file_not_found": "Hata: Görev dosyası bulunamadı: {fpath}",
        "err_task_file_unreadable": "Hata: Görev dosyası okunamadı: {fpath} ({err})",
        "err_agy_not_found": "Hata: agy bulunamadı: {agy}. Antigravity CLI kurulu mu / PATH'te mi? Alternatif: AJAN_AGY ortam değişkeni.",
        "err_task_input_required": "Hata: Görev için -g/--gorev-dosyalari veya -m/--mesaj gereklidir.",
        "err_orkestra_ve_model": "Hata: --orkestra ve --model birlikte kullanılamaz. Belirli bir orkestratör için --model orkestra-<ek> kullanın.",
        "err_izin_bayraklari_cakisiyor": "Hata: --izin-ekle ve --gecici-izin birlikte kullanılamaz.",
        "err_kopru_bayraklari_cakisiyor": "Hata: --kopru ve --kopru-yok birlikte kullanılamaz.",
        "warn_parallel_write_overlap": "Uyarı: '{dizin}' yazma dizini çalışan '{aktif}' göreviyle örtüşüyor ({aktif_dizin}); aynı dosyalarda paralel çakışma olabilir.",
        "err_recursion_blocked": "Hata: Özyineleme engellendi (BATON_DEPTH={depth} >= {max_depth}). Alt ajan yeni görev başlatamaz.",
        "err_task_running": "Hata: '{etiket}' etiketli görev şu anda canlı çalışıyor (PID: {pid}).",
        "err_task_not_running": "Hata: '{etiket}' etiketli görev çalışmıyor (durum: {durum}).",
        "err_invalid_etiket": "Hata: Geçersiz görev etiketi: '{etiket}'. Yalnız [A-Za-z0-9._-] karakterleri (1-64) kullanın; '.' veya '..' olamaz.",
        "err_invalid_etiket_path": "Hata: Geçersiz görev dizini ('{etiket}'): durum dizini dışında olamaz.",
        "err_task_not_found": "Hata: Görev bulunamadı: {etiket}",
        "err_meta_read": "Hata: Görev meta dosyası okunamadı: {etiket}",
        "err_task_not_finished": "Hata: Görev '{etiket}' henüz bitmemiş. Devam ettirilemez.",
        "err_task_not_finished_verify": "Hata: Görev '{etiket}' henüz bitmemiş (canlı çalışıyor). Doğrulama için önce bitmesini bekleyin.",
        "err_task_not_verifiable": "Hata: Görev '{etiket}' doğrulanabilir durumda değil ({durum}). 'bitti', 'hata' ya da 'kayip' durumunda olmalı.",
        "step_waiting_bg": "arka plan görevi bekleniyor",
        "step_waiting_answer": "SORU BEKLİYOR ({soru_id})",
        "pointer_prompt_turn1": "GEMINI.md içindeki görevi tamamla.",
        "pointer_prompt_followup": "Takip görevini tamamla.",
        "err_no_conv_id": "Hata: '{etiket}' görevinde conversation_id bulunamadı.",
        "err_missing_permissions": "Hata: settings.json dosyasında eksik izinler var:",
        "hint_add_permissions": "\nİzinleri otomatik eklemek için '--izin-ekle' bayrağını kullanın. Yalnız bu görev için '--gecici-izin' kullanabilirsiniz.",
        "permissions_added": "İzinler settings.json'a eklendi (Yedek: {bak}):",
        "task_started_bg": "Görev '{etiket}' arka planda başlatıldı.",
        "task_started_round": "Görev '{etiket}' (Tur {tur}) başlatıldı.",
        "no_registered_tasks": "Kayıtlı görev bulunamadı.",
        "no_tasks_to_clean": "Temizlenecek görev bulunamadı.",
        "task_deleted": "Silindi: {entry}",
        "tasks_cleaned": "Toplam {cleaned} eski görev temizlendi.",
        "bridge_cleaned": "Köprü veritabanından {mesaj} eski mesaj ve {soru} kapalı soru temizlendi.",
        "task_cancelled": "Görev '{etiket}' iptal edildi.",
        "all_permissions_present": "Tüm izinler mevcut.",
        "missing_permissions_detected": "Eksik izinler tespit edildi. settings.json dosyasına eklenmesi gereken kurallar:",
        "no_response_yet": "Henüz yanıt oluşturulmamış.",
        "no_report_yet": "Henüz rapor oluşturulmamış.",
        "err_report_read": "Hata: Rapor dosyası okunamadı: {err}",
        "err_cwd_not_found": "Hata: Çalışma dizini bulunamadı: {cwd}",
        "err_settings_parse": "Hata: {path} geçerli JSON değil, dokunulmadı ({err}). Dosyayı düzeltip tekrar deneyin.",
        "err_settings_write": "Hata: {path} yazılamadı ({err}).",
        "verify_timeout": "Zaman aşımı ({timeout}s) aşıldı.",
        "err_verify_cmd_exec": "Komut çalıştırılamadı: {err}",
        "watching_events": "[{etiket}] Olay akışı izleniyor (Çıkmak için Ctrl+C)...",
        "watching_stopped": "\nİzleme durduruldu.",
        "event_file_not_found": "Olay dosyası bulunamadı.",
        "err_watch_lost": "[{etiket}] süreç kayıp (görev süreci sonlandı veya yanıt vermiyor).",
        "report_title": "=== Görev Raporu: {etiket} ===",
        "report_success": "Başarılı: {val}",
        "report_summary": "\nÖzet:\n  {ozet}",
        "report_changed_files": "\nDeğişen / Yazılan Dosyalar:",
        "report_tests": "\nÇalıştırılan Testler / Komutlar:",
        "report_open_issues": "\nAçık Konular:",
        "report_denied_actions": "\nReddedilen Eylemler (İzin):",
        "report_bridge_questions": "\nKöprü Soruları:",
        "report_bridge_messages": "\nKöprü Mesajları:",
        "report_error": "\nHata:\n  {err}",
        "hint_invalid_model": "Kullanılabilir modelleri görmek için: agy models; farklı model için --model (katalog ve takma adlar: baton modeller)",
        "hint_new_family": "Yeni Gemini ailesi: {aile}. Denemek için: --model {aile} ya da AJAN_MODEL={aile}",
        "hint_new_families": "Yeni Gemini aileleri: {aileler}. Denemek için: --model {ornek} ya da AJAN_MODEL={ornek}",
        "models_source_agy": "agy",
        "models_source_onbellek": "önbellek",
        "models_source_yerlesik": "yerleşik",
        "models_header": "Kaynak: {kaynak} ({adet} model) | Varsayılan: {varsayilan}",
        "models_gemini_families": "Gemini aileleri:",
        "models_orchestrators": "Orkestratör:",
        "models_default_tag": "(varsayılan)",
        "models_other_gemini": "Diğer Gemini modelleri (tam kimlikle kullanılır):",
        "models_non_gemini": "Gemini dışı modeller ({adet}; tam kimlikle kullanılır):",
        "models_none_gemini": "  (Yok)",
        "none_item": "  - Yok",
        "yes": "Evet",
        "no": "Hayır",
        "not_specified": "Belirtilmedi",
        "wait_completed": "[{etiket}] bitti (tur: {tur}, süre: {sure:.1f}s, yazılan: {yazilan} dosya)",
        "wait_error": "[{etiket}] hata{msg} (tur: {tur}, süre: {sure:.1f}s)",
        "wait_lost": "[{etiket}] kayip (süreç yanıt vermiyor veya sonlandı)",
        "wait_cancelled": "[{etiket}] iptal edildi",
        "wait_other": "[{etiket}] {st} (tur: {tur})",
        "wait_question": "[{etiket}] SORU ({soru_id}): {soru}",
        "wait_question_ctx": "  Bağlam: {baglam}",
        "wait_question_hint": '  Yanıtlamak için: baton yanitla {etiket} --soru-id {soru_id} -m "<yanıt>"',
        "answer_sent": "[{etiket}] Soru yanıtlandı ({soru_id}).",
        "err_no_pending_question": "Hata: '{etiket}' için bekleyen eşleşen soru bulunamadı.",
        "msg_sent": "Mesaj gönderildi (#{id}: {gonderen} -> {alici}, kanal={kanal}).",
        "no_messages": "Mesaj bulunamadı.",
        "board_written": "Pano güncellendi: {anahtar}",
        "board_empty": "Pano boş.",
        "headers": [
            "ETİKET",
            "MODEL",
            "DURUM",
            "DOGRULAMA",
            "TUR",
            "SÜRE",
            "SON ADIM",
            "DOSYA",
            "TOKEN",
        ],
        "help_desc": "ajan - Gemini (agy CLI) alt ajan yöneticisi",
        "help_cmd_baslat": "Yeni bir ajan görevi başlat",
        "help_cmd_devam": "Mevcut göreve yeni turla devam et",
        "help_cmd_durum": "Görev durumlarını görüntüle",
        "help_cmd_bekle": "Görevlerin bitmesini bekle",
        "help_cmd_rapor": "Görev raporunu veya ham yanıtı göster",
        "help_cmd_izle": "Görev olay akışını canlı takip et",
        "help_cmd_iptal": "Çalışan bir görevi iptal et",
        "help_cmd_temizle": "Eski görevleri temizle",
        "help_cmd_izin": "İzin yönetimi",
        "help_cmd_izin_kontrol": "İzinleri denetle",
        "help_cmd_dogrula": "Otomatik test ve düzeltme döngüsü ile görevi doğrula",
        "help_cmd_modeller": "Kullanılabilir modelleri ve takma adları listele",
        "help_cmd_doktor": "Kurulum, izin ve MCP köprü sağlığını denetle",
        "help_cmd_yanitla": "Çalışan görevden gelen canlı soruyu yanıtla",
        "help_cmd_mesaj": "Claude ve Gemini arasında ortak mesaj otobüsü",
        "help_cmd_mesaj_gonder": "Ortak mesaj otobüsüne mesaj gönder",
        "help_cmd_mesaj_oku": "Ortak mesaj otobüsünden mesajları oku",
        "help_cmd_pano": "Ortak koordinasyon panosu (anahtar/değer)",
        "help_cmd_pano_yaz": "Panoya kayıt yaz veya güncelle",
        "help_cmd_pano_oku": "Panodan kayıt oku",
        "help_cmd_claude": "Salt-okunur başsız Claude'a (sonnet, plan modu) danış",
        "help_cmd_mcp": "Claude/Gemini haberleşme köprüsü için stdio MCP sunucusunu çalıştır",
        "help_arg_etiket": "Görev etiketi",
        "help_arg_gorev_dosyalari": "Görev metnini içeren dosyalar",
        "help_arg_mesaj": "Görev metni",
        "help_arg_model": "Model: takma ad (ör. neon, hydrogen, flash-orta; liste: baton modeller) veya tam kimlik. Varsayılan: otomatik",
        "help_arg_orkestra": "Orkestratör modeli kullan (--model orkestra eşdeğeri; --model ile birlikte verilemez)",
        "help_arg_yenile": "Model önbelleğini yok sayarak agy üzerinden zorla yenile",
        "help_arg_effort": "Düşünme eforu",
        "help_arg_yaz": "Yazma izni verilecek dizin (--add-dir eklenir)",
        "help_arg_oku": "Okuma izni verilecek dizin (--add-dir eklenir)",
        "help_arg_komut": "Çalıştırılabilecek komut öneki",
        "help_arg_sure": "Maksimum süre (ör. 30m, 1h, 1800s)",
        "help_arg_sandbox": "Sandbox modunu etkinleştir",
        "help_arg_izin_ekle": "Eksik izinleri settings.json'a otomatik ekle",
        "help_arg_gecici_izin": "Eksik izinleri settings.json'a yazmadan yalnız bu görev oturumu için uygula (agy --settings)",
        "help_arg_serbest_cikti": "Yapısal JSON şema zorlamasını kapat (serbest Markdown yanıtı için)",
        "help_arg_kopru": "Görev-kapsamlı canlı MCP haberleşme köprüsünü etkinleştir (varsayılan: açık)",
        "help_arg_kopru_yok": "Görev-kapsamlı canlı MCP köprüsünü kapat",
        "help_arg_bekle": "Görev bitene kadar bekle",
        "help_arg_takip_mesaj": "Takip mesajı",
        "help_arg_json": "JSON formatında çıktı ver",
        "help_arg_etiketler": "Beklenecek görev etiketleri",
        "help_arg_zaman_asimi": "Zaman aşımı süresi (saniye)",
        "help_arg_ham": "Ham yanıtı (yanit.md) göster",
        "help_arg_gun": "Kaç günden eski görevlerin temizleneceği (varsayılan: 7)",
        "help_arg_izin_yaz": "Yazma izni dizini",
        "help_arg_izin_komut": "Komut öneki",
        "help_arg_izin_ekle_kisa": "Eksik izinleri otomatik ekle",
        "help_arg_test": "Çalıştırılacak doğrulama komutu",
        "help_arg_tur": "Maksimum düzeltme turu sayısı; test en fazla N+1 kez çalıştırılır (varsayılan: 3)",
        "help_arg_cwd": "Komutun çalıştırılacağı dizin",
        "help_arg_dogrula_zaman_asimi": "Komut zaman aşımı süresi (saniye)",
    },
    "en": {
        "err_task_file_not_found": "Error: Task file not found: {fpath}",
        "err_task_file_unreadable": "Error: Could not read task file: {fpath} ({err})",
        "err_agy_not_found": "Error: agy not found: {agy}. Is Antigravity CLI installed and in PATH? Alternative: AJAN_AGY environment variable.",
        "err_task_input_required": "Error: Either -g/--gorev-dosyalari or -m/--mesaj is required for task.",
        "err_orkestra_ve_model": "Error: --orkestra and --model cannot be used together. For a specific orchestrator, use --model orkestra-<suffix>.",
        "err_izin_bayraklari_cakisiyor": "Error: --izin-ekle (--add-perms) and --gecici-izin (--session-perms) cannot be used together.",
        "err_kopru_bayraklari_cakisiyor": "Error: --kopru (--bridge) and --kopru-yok (--no-bridge) cannot be used together.",
        "warn_parallel_write_overlap": "Warning: write directory '{dizin}' overlaps with running task '{aktif}' ({aktif_dizin}); parallel edits to the same files may conflict.",
        "err_recursion_blocked": "Error: Recursion blocked (BATON_DEPTH={depth} >= {max_depth}). A delegated sub-agent cannot launch another task.",
        "err_task_running": "Error: Task '{etiket}' is currently running (PID: {pid}).",
        "err_task_not_running": "Error: Task '{etiket}' is not running (status: {durum}).",
        "err_invalid_etiket": "Error: Invalid task tag: '{etiket}'. Only [A-Za-z0-9._-] characters (1-64) allowed; cannot be '.' or '..'.",
        "err_invalid_etiket_path": "Error: Invalid task directory ('{etiket}'): must stay inside state root.",
        "err_task_not_found": "Error: Task not found: {etiket}",
        "err_meta_read": "Error: Could not read task meta file: {etiket}",
        "err_task_not_finished": "Error: Task '{etiket}' is not finished yet. Cannot continue.",
        "err_task_not_finished_verify": "Error: Task '{etiket}' is not finished yet (currently running). Wait for completion before verification.",
        "err_task_not_verifiable": "Error: Task '{etiket}' is not in a verifiable state ({durum}). Status must be 'bitti', 'hata', or 'kayip'.",
        "step_waiting_bg": "waiting for background task",
        "step_waiting_answer": "WAITING ANSWER ({soru_id})",
        "pointer_prompt_turn1": "Complete the task described in your GEMINI.md.",
        "pointer_prompt_followup": "Complete the follow-up task.",
        "err_no_conv_id": "Error: conversation_id not found in task '{etiket}'.",
        "err_missing_permissions": "Error: Missing permissions in settings.json:",
        "hint_add_permissions": "\nUse '--izin-ekle' flag to automatically add permissions. Or use '--gecici-izin' ('--session-perms') for this task only.",
        "permissions_added": "Permissions added to settings.json (Backup: {bak}):",
        "task_started_bg": "Task '{etiket}' started in the background.",
        "task_started_round": "Task '{etiket}' (Round {tur}) started.",
        "no_registered_tasks": "No registered tasks found.",
        "no_tasks_to_clean": "No tasks to clean.",
        "task_deleted": "Deleted: {entry}",
        "tasks_cleaned": "Total {cleaned} old tasks cleaned.",
        "bridge_cleaned": "Cleaned {mesaj} old messages and {soru} closed questions from bridge DB.",
        "task_cancelled": "Task '{etiket}' cancelled.",
        "all_permissions_present": "All permissions present.",
        "missing_permissions_detected": "Missing permissions detected. Rules that need to be added to settings.json:",
        "no_response_yet": "No response generated yet.",
        "no_report_yet": "No report generated yet.",
        "err_report_read": "Error: Could not read report file: {err}",
        "err_cwd_not_found": "Error: Working directory not found: {cwd}",
        "err_settings_parse": "Error: {path} is not valid JSON; left untouched ({err}). Fix the file and retry.",
        "err_settings_write": "Error: Could not write {path} ({err}).",
        "verify_timeout": "Timeout ({timeout}s) exceeded.",
        "err_verify_cmd_exec": "Failed to run command: {err}",
        "watching_events": "[{etiket}] Watching event stream (Ctrl+C to exit)...",
        "watching_stopped": "\nWatching stopped.",
        "event_file_not_found": "Event file not found.",
        "err_watch_lost": "[{etiket}] process lost (task process terminated or not responding).",
        "report_title": "=== Task Report: {etiket} ===",
        "report_success": "Successful: {val}",
        "report_summary": "\nSummary:\n  {ozet}",
        "report_changed_files": "\nChanged / Written Files:",
        "report_tests": "\nExecuted Tests / Commands:",
        "report_open_issues": "\nOpen Issues:",
        "report_denied_actions": "\nDenied Actions (Permissions):",
        "report_bridge_questions": "\nBridge Questions:",
        "report_bridge_messages": "\nBridge Messages:",
        "report_error": "\nError:\n  {err}",
        "hint_invalid_model": "Run 'agy models' to list available models; choose one with --model (or 'baton modeller' / 'baton models')",
        "hint_new_family": "New Gemini family: {aile}. Try with: --model {aile} or AJAN_MODEL={aile}",
        "hint_new_families": "New Gemini families: {aileler}. Try with: --model {ornek} or AJAN_MODEL={ornek}",
        "models_source_agy": "agy",
        "models_source_onbellek": "cache",
        "models_source_yerlesik": "builtin",
        "models_header": "Source: {kaynak} ({adet} models) | Default: {varsayilan}",
        "models_gemini_families": "Gemini families:",
        "models_orchestrators": "Orchestrators:",
        "models_default_tag": "(default)",
        "models_other_gemini": "Other Gemini models (use full ID):",
        "models_non_gemini": "Non-Gemini models ({adet}; use full ID):",
        "models_none_gemini": "  (None)",
        "none_item": "  - None",
        "yes": "Yes",
        "no": "No",
        "not_specified": "Not specified",
        "wait_completed": "[{etiket}] completed (round: {tur}, duration: {sure:.1f}s, written: {yazilan} files)",
        "wait_error": "[{etiket}] error{msg} (round: {tur}, duration: {sure:.1f}s)",
        "wait_lost": "[{etiket}] lost (process not responding or terminated)",
        "wait_cancelled": "[{etiket}] cancelled",
        "wait_other": "[{etiket}] {st} (round: {tur})",
        "wait_question": "[{etiket}] QUESTION ({soru_id}): {soru}",
        "wait_question_ctx": "  Context: {baglam}",
        "wait_question_hint": '  Reply with: baton yanitla {etiket} --soru-id {soru_id} -m "<answer>"',
        "answer_sent": "[{etiket}] Question answered ({soru_id}).",
        "err_no_pending_question": "Error: No matching pending question found for '{etiket}'.",
        "msg_sent": "Message sent (#{id}: {gonderen} -> {alici}, channel={kanal}).",
        "no_messages": "No messages found.",
        "board_written": "Board updated: {anahtar}",
        "board_empty": "Board is empty.",
        "headers": [
            "TAG",
            "MODEL",
            "STATUS",
            "VERIFY",
            "ROUND",
            "DURATION",
            "LAST STEP",
            "FILES",
            "TOKENS",
        ],
        "help_desc": "ajan - Gemini (agy CLI) sub-agent manager",
        "help_cmd_baslat": "Start a new agent task",
        "help_cmd_devam": "Continue an existing task with a new round",
        "help_cmd_durum": "Show task statuses",
        "help_cmd_bekle": "Wait for tasks to finish",
        "help_cmd_rapor": "Show task report or raw response",
        "help_cmd_izle": "Stream task events live",
        "help_cmd_iptal": "Cancel a running task",
        "help_cmd_temizle": "Clean up old tasks",
        "help_cmd_izin": "Permission management",
        "help_cmd_izin_kontrol": "Check permissions",
        "help_cmd_dogrula": "Verify a task with an automated test-and-fix loop",
        "help_cmd_modeller": "List available models and aliases",
        "help_cmd_doktor": "Check installation, permissions, and MCP bridge health",
        "help_cmd_yanitla": "Answer a live question from a running task",
        "help_cmd_mesaj": "Shared message bus between Claude and Gemini",
        "help_cmd_mesaj_gonder": "Send a message to the shared bus",
        "help_cmd_mesaj_oku": "Read messages from the shared bus",
        "help_cmd_pano": "Shared coordination board (key/value)",
        "help_cmd_pano_yaz": "Write or update a board entry",
        "help_cmd_pano_oku": "Read board entries",
        "help_cmd_claude": "Consult headless read-only Claude (sonnet, plan mode)",
        "help_cmd_mcp": "Run stdio MCP server for the Claude/Gemini bridge",
        "help_arg_etiket": "Task tag",
        "help_arg_gorev_dosyalari": "Files containing the task description",
        "help_arg_mesaj": "Task description text",
        "help_arg_model": "Model: alias (e.g. neon, hydrogen, flash-orta; list: baton models) or full ID. Default: automatic",
        "help_arg_orkestra": "Use the orchestrator model (equivalent to --model orkestra; cannot be combined with --model)",
        "help_arg_yenile": "Bypass cache and force refresh from agy",
        "help_arg_effort": "Thinking effort level",
        "help_arg_yaz": "Directory with write permission (added via --add-dir)",
        "help_arg_oku": "Directory with read permission (added via --add-dir)",
        "help_arg_komut": "Allowed command prefix",
        "help_arg_sure": "Maximum duration (e.g. 30m, 1h, 1800s)",
        "help_arg_sandbox": "Enable sandbox mode",
        "help_arg_izin_ekle": "Automatically add missing permissions to settings.json",
        "help_arg_gecici_izin": "Grant missing permissions for this task session only via agy --settings without modifying settings.json",
        "help_arg_serbest_cikti": "Disable structured JSON schema enforcement (for free-form Markdown responses)",
        "help_arg_kopru": "Enable task-scoped live MCP bridge (default: enabled)",
        "help_arg_kopru_yok": "Disable task-scoped live MCP bridge",
        "help_arg_bekle": "Wait until the task finishes",
        "help_arg_takip_mesaj": "Follow-up message",
        "help_arg_json": "Output in JSON format",
        "help_arg_etiketler": "Task tags to wait for",
        "help_arg_zaman_asimi": "Timeout duration (seconds)",
        "help_arg_ham": "Show raw response (yanit.md)",
        "help_arg_gun": "Remove tasks older than this many days (default: 7)",
        "help_arg_izin_yaz": "Write permission directory",
        "help_arg_izin_komut": "Command prefix",
        "help_arg_izin_ekle_kisa": "Automatically add missing permissions",
        "help_arg_test": "Verification command to run",
        "help_arg_tur": "Maximum fix rounds; test runs at most N+1 times (default: 3)",
        "help_arg_cwd": "Working directory for the command",
        "help_arg_dogrula_zaman_asimi": "Command timeout duration (seconds)",
    },
}


def tr(key: str, **kwargs: Any) -> str:
    """Anahtar ve değişkenlere göre yerelleştirilmiş metni döner."""
    lang = get_lang()
    template = MESSAGES.get(lang, MESSAGES["tr"]).get(
        key, MESSAGES["tr"].get(key, "")
    )
    if kwargs:
        return template.format(**kwargs)
    return str(template)


def get_state_root() -> str:
    """Durum dizini kökünü döner ($AJAN_DIZIN, $XDG_STATE_HOME/ajan veya ~/.local/state/ajan)."""
    if "AJAN_DIZIN" in os.environ:
        return os.path.abspath(os.path.expanduser(os.environ["AJAN_DIZIN"]))
    xdg_state = os.environ.get("XDG_STATE_HOME")
    if xdg_state:
        return os.path.abspath(os.path.join(os.path.expanduser(xdg_state), "ajan"))
    return os.path.abspath(os.path.expanduser("~/.local/state/ajan"))


def get_settings_path() -> str:
    """Gemini settings.json yolunu döner ($AJAN_AYAR veya varsayılan ~/.gemini/antigravity-cli/settings.json)."""
    return os.path.abspath(
        os.path.expanduser(
            os.environ.get(
                "AJAN_AYAR",
                os.path.expanduser("~/.gemini/antigravity-cli/settings.json"),
            )
        )
    )


def get_agy_binary() -> str:
    """agy çalıştırılabilir ikilisinin yolunu döner ($AJAN_AGY veya agy)."""
    return os.environ.get("AJAN_AGY", "agy")


def get_extra_rules() -> str:
    """İsteğe bağlı ek ajan kurallarını döner ($AJAN_EK_KURAL veya $AJAN_EXTRA_RULES)."""
    return (
        os.environ.get("AJAN_EK_KURAL")
        or os.environ.get("AJAN_EXTRA_RULES")
        or ""
    ).strip()


def _atomic_write_json(target_dir: str, filename: str, data: Any) -> None:
    """JSON verisini benzersiz geçici dosya üzerinden atomik olarak yazar."""
    os.makedirs(target_dir, exist_ok=True)
    target_path = os.path.join(target_dir, filename)
    fd, tmp_path = tempfile.mkstemp(
        prefix=f"{filename}.{os.getpid()}.", suffix=".tmp", dir=target_dir
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, target_path)
    except Exception:
        try:
            if os.path.exists(tmp_path):
                os.unlink(tmp_path)
        except OSError:
            pass
        raise


def parse_models_output(text: str) -> list[dict[str, str]]:
    """`agy models` çıktısını (kimlik<TAB>ad) ayrıştırır; sırayı korur, tekrarları atar."""
    seen: set[str] = set()
    result: list[dict[str, str]] = []
    for raw_line in (text or "").splitlines():
        clean_line = _ANSI_ESCAPE_RE.sub("", raw_line)
        if "\t" not in clean_line:
            continue
        raw_id, raw_ad = clean_line.split("\t", 1)
        model_id = raw_id.strip()
        model_ad = raw_ad.strip()
        if (
            not model_id
            or not model_ad
            or not MODEL_ID_RE.fullmatch(model_id)
            or not any(ch.isalpha() for ch in model_id)
        ):
            continue
        if model_id in seen:
            continue
        seen.add(model_id)
        result.append({"id": model_id, "ad": model_ad})
    return result


def fetch_models_from_agy(timeout: float = 20) -> list[dict[str, str]] | None:
    """`agy models` komutunu çalıştırıp model listesini döner; herhangi bir hatada None."""
    try:
        proc = subprocess.run(
            [get_agy_binary(), "models"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
    except Exception:
        return None
    if proc.returncode != 0:
        return None
    combined = "\n".join(part for part in (proc.stdout, proc.stderr) if part)
    models = parse_models_output(combined)
    return models if models else None


def _parse_version_tuple(version_str: str) -> tuple[int, ...]:
    """Sürüm dizesini sayısal karşılaştırma için tamsayı demetine çevirir."""
    return tuple(int(part) for part in version_str.split("."))


def families(models: list[dict[str, str]]) -> dict[str, dict[str, Any]]:
    """Gemini modellerini ailelere gruplar; aynı ailede en yüksek sürüm kazanır."""
    grouped: dict[str, dict[tuple[int, ...], dict[str, str]]] = {}
    for item in models:
        mid = item.get("id", "") if isinstance(item, dict) else ""
        match = GEMINI_MODEL_RE.fullmatch(mid)
        if not match:
            continue
        ver_str, aile, seviye = match.groups()
        ver_tuple = _parse_version_tuple(ver_str)
        by_ver = grouped.setdefault(aile, {})
        levels = by_ver.setdefault(ver_tuple, {})
        if seviye not in levels:
            levels[seviye] = mid

    result: dict[str, dict[str, Any]] = {}
    for aile, by_ver in grouped.items():
        best_ver = max(by_ver.keys())
        best_levels = by_ver[best_ver]
        ordered_levels = {
            lvl: best_levels[lvl] for lvl in LEVEL_ORDER if lvl in best_levels
        }
        result[aile] = {"surum": best_ver, "seviyeler": ordered_levels}
    return result


def build_aliases(models: list[dict[str, str]]) -> dict[str, str]:
    """Katalogdaki Gemini ailelerinden dinamik takma ad sözlüğü üretir."""
    aliases: dict[str, str] = {}
    for aile, info in families(models).items():
        seviyeler: dict[str, str] = info["seviyeler"]
        for lvl in LEVEL_ORDER:
            if lvl in seviyeler:
                aliases[aile] = seviyeler[lvl]
                break
        if "high" in seviyeler:
            aliases[f"{aile}-high"] = seviyeler["high"]
        if "medium" in seviyeler:
            aliases[f"{aile}-orta"] = seviyeler["medium"]
        if "low" in seviyeler:
            aliases[f"{aile}-low"] = seviyeler["low"]
    return aliases


def orchestrators(models: list[dict[str, str]]) -> list[dict[str, str]]:
    """Katalogdaki orkestratör modellerini sırayı koruyarak ve tekrarsız döner."""
    seen: set[str] = set()
    result: list[dict[str, str]] = []
    for item in models:
        if not isinstance(item, dict):
            continue
        mid = item.get("id", "")
        if not isinstance(mid, str):
            continue
        match = ORCHESTRATOR_RE.fullmatch(mid)
        if not match or mid in seen:
            continue
        seen.add(mid)
        ad = item.get("ad", "")
        ad_str = ad if isinstance(ad, str) else ""
        sonek = match.group(1)
        if sonek is None:
            m_ad = _ORCH_PAREN_RE.search(ad_str)
            if m_ad:
                sonek = re.sub(
                    r"[^a-z0-9.-]+", "-", m_ad.group(1).strip().lower()
                ).strip("-")
            else:
                sonek = ""
        result.append(
            {
                "id": mid,
                "ad": ad_str,
                "sonek": sonek,
            }
        )
    return result


def build_orchestrator_aliases(models: list[dict[str, str]]) -> dict[str, str]:
    """Katalogdaki orkestratör modelleri için takma ad sözlüğü üretir."""
    orchs = orchestrators(models)
    if not orchs:
        return {}
    default_orch = next(
        (o for o in orchs if o["sonek"] == "neon"),
        orchs[0],
    )
    aliases: dict[str, str] = {
        "orkestra": default_orch["id"],
        "orchestrator": default_orch["id"],
    }
    for orch in orchs:
        sonek = orch["sonek"]
        mid = orch["id"]
        if sonek:
            aliases[f"orkestra-{sonek}"] = mid
            aliases[f"orchestrator-{sonek}"] = mid
        if sonek == "g1-pro":
            aliases.setdefault("orkestra-argon", mid)
            aliases.setdefault("orchestrator-argon", mid)
    return aliases


def _read_models_cache(cache_path: str) -> dict[str, Any] | None:
    """Önbellek dosyasını okur; yoksa veya bozuksa None döner."""
    if not os.path.isfile(cache_path):
        return None
    try:
        with open(cache_path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception:
        return None
    if not isinstance(data, dict):
        return None
    fetched_at = data.get("fetched_at")
    raw_models = data.get("models")
    if (
        isinstance(fetched_at, bool)
        or not isinstance(fetched_at, (int, float))
        or not isinstance(raw_models, list)
        or not raw_models
    ):
        return None
    cleaned: list[dict[str, str]] = []
    for item in raw_models:
        if (
            isinstance(item, dict)
            and isinstance(item.get("id"), str)
            and item["id"].strip()
            and isinstance(item.get("ad"), str)
        ):
            cleaned.append({"id": item["id"], "ad": item["ad"]})
    if not cleaned:
        return None
    return {"fetched_at": float(fetched_at), "models": cleaned}


def load_catalog(refresh: bool = False) -> dict[str, Any]:
    """Model kataloğunu yükler (taze önbellek -> agy -> bayat önbellek -> yerleşik)."""
    state_root = get_state_root()
    agy_bin = get_agy_binary()
    memo_key = (state_root, agy_bin)
    now = time.time()

    if not refresh:
        memo_entry = _CATALOG_MEMO.get(memo_key)
        if memo_entry is not None:
            memo_ts, memo_val = memo_entry
            if (now - memo_ts) < _CATALOG_MEMO_TTL:
                return {
                    **memo_val,
                    "models": [dict(m) for m in memo_val["models"]],
                }

    cache_path = os.path.join(state_root, MODELS_CACHE_FILENAME)
    prev_cache = _read_models_cache(cache_path)

    if (
        not refresh
        and prev_cache is not None
        and (now - prev_cache["fetched_at"]) < MODELS_CACHE_TTL
    ):
        result: dict[str, Any] = {
            "models": prev_cache["models"],
            "kaynak": "onbellek",
            "fetched_at": prev_cache["fetched_at"],
        }
        _CATALOG_MEMO[memo_key] = (
            now,
            {**result, "models": [dict(m) for m in result["models"]]},
        )
        return result

    fetched = fetch_models_from_agy()
    if fetched:
        fetched_now = time.time()
        if prev_cache is not None:
            old_fams = set(families(prev_cache["models"]).keys())
            new_fams = families(fetched)
            added = [aile for aile in new_fams if aile not in old_fams]
            if len(added) == 1:
                print(tr("hint_new_family", aile=added[0]), file=sys.stderr)
            elif len(added) > 1:
                print(
                    tr(
                        "hint_new_families",
                        aileler=", ".join(added),
                        ornek=added[0],
                    ),
                    file=sys.stderr,
                )

        cache_payload = {"fetched_at": fetched_now, "models": fetched}
        try:
            _atomic_write_json(state_root, MODELS_CACHE_FILENAME, cache_payload)
        except OSError:
            pass

        result = {
            "models": fetched,
            "kaynak": "agy",
            "fetched_at": fetched_now,
        }
        _CATALOG_MEMO[memo_key] = (
            fetched_now,
            {**result, "models": [dict(m) for m in result["models"]]},
        )
        return result

    if prev_cache is not None:
        result = {
            "models": prev_cache["models"],
            "kaynak": "onbellek",
            "fetched_at": prev_cache["fetched_at"],
        }
        _CATALOG_MEMO[memo_key] = (
            now,
            {**result, "models": [dict(m) for m in result["models"]]},
        )
        return result

    result = {
        "models": [dict(m) for m in BUILTIN_MODELS],
        "kaynak": "yerlesik",
        "fetched_at": None,
    }
    _CATALOG_MEMO[memo_key] = (
        now,
        {**result, "models": [dict(m) for m in result["models"]]},
    )
    return result


def resolve_alias(
    name: str,
    models: list[dict[str, str]] | None = None,
    *,
    prefer_existing_for_legacy: bool = False,
) -> str:
    """Boş olmayan model takma adını veya tam kimliği çözümler."""
    cleaned = name.strip()
    if not cleaned:
        return DEFAULT_MODEL
    if cleaned in LEGACY_ALIASES and not prefer_existing_for_legacy:
        return LEGACY_ALIASES[cleaned]
    if models is None:
        models = load_catalog()["models"]
    orch_aliases = build_orchestrator_aliases(models)
    if cleaned in orch_aliases:
        return orch_aliases[cleaned]
    dynamic = build_aliases(models)
    if cleaned in LEGACY_ALIASES:
        legacy_target = LEGACY_ALIASES[cleaned]
        catalog_ids = {
            m["id"] for m in models if isinstance(m, dict) and "id" in m
        }
        if legacy_target in catalog_ids:
            return legacy_target
        if cleaned in dynamic:
            return dynamic[cleaned]
        return legacy_target
    if cleaned in dynamic:
        return dynamic[cleaned]
    return cleaned


def default_model(models: list[dict[str, str]] | None = None) -> str:
    """Otomatik varsayılan model kimliğini belirler (AJAN_MODEL > tercih sırası > DEFAULT_MODEL)."""
    env_model = os.environ.get("AJAN_MODEL", "").strip()
    if env_model:
        return resolve_alias(env_model, models=models)
    if models is None:
        models = load_catalog()["models"]
    fams = families(models)
    for aile in PREFERRED_FAMILIES:
        if aile in fams:
            return resolve_alias(
                aile, models=models, prefer_existing_for_legacy=True
            )
    return DEFAULT_MODEL


def resolve_model(model_name: str | None) -> str:
    """Model takma adını tam model kimliğine çözümler."""
    cleaned = model_name.strip() if isinstance(model_name, str) else ""
    if not cleaned:
        return default_model()
    return resolve_alias(cleaned)


def path_covers(parent: str, child: str) -> bool:
    """parent dizininin child yolunu kapsayıp kapsamadığını kontrol eder."""
    parent_abs = os.path.abspath(parent)
    child_abs = os.path.abspath(child)
    if parent_abs == child_abs:
        return True
    try:
        rel = os.path.relpath(child_abs, parent_abs)
        return rel != "." and not rel.startswith("..") and not os.path.isabs(rel)
    except ValueError:
        return False


def check_permissions(
    yaz_dirs: list[str], komut_list: list[str], settings_path: str
) -> list[str]:
    """
    settings.json dosyasını denetler, eksik izin kurallarını döner.
    write_file kuralı dizin ve alt yollarını kapsar.
    command kuralı birebir eşleşmelidir.
    """
    allow_rules: list[str] = []
    if os.path.isfile(settings_path):
        try:
            with open(settings_path, "r", encoding="utf-8") as f:
                data = json.load(f)
                allow_rules = (
                    data.get("permissions", {}).get("allow", [])
                    if isinstance(data, dict)
                    else []
                )
        except Exception:
            allow_rules = []

    missing: list[str] = []

    # Yazma dizinleri kontrolü
    for d in yaz_dirs:
        abs_d = os.path.abspath(os.path.expanduser(d))
        covered = False
        for rule in allow_rules:
            if rule.startswith("write_file(") and rule.endswith(")"):
                rule_p = os.path.abspath(
                    os.path.expanduser(rule[len("write_file(") : -1].strip())
                )
                if path_covers(rule_p, abs_d):
                    covered = True
                    break
        if not covered:
            missing.append(f"write_file({abs_d})")

    # Komut önekleri kontrolü
    for cmd in komut_list:
        cmd_str = cmd.strip()
        cmd_rule = f"command({cmd_str})"
        if cmd_rule not in allow_rules:
            missing.append(cmd_rule)

    return missing


def add_permissions(missing_rules: list[str], settings_path: str) -> str:
    """
    Eksik kuralları settings.json dosyasına atomik olarak ekler.
    Öncesinde settings.json.bak-<zaman> yedeği oluşturur.
    """
    settings_dir = os.path.dirname(os.path.abspath(settings_path))
    try:
        os.makedirs(settings_dir, exist_ok=True)
    except OSError as e:
        raise ValueError(
            tr("err_settings_write", path=settings_path, err=e)
        ) from e

    data: dict[str, Any] = {}

    backup_path = ""
    if os.path.isfile(settings_path):
        # Önce ayrıştır: okunamayan dosya asla ezilmez (kullanıcının diğer ayarları kaybolur).
        try:
            with open(settings_path, "r", encoding="utf-8") as f:
                loaded = json.load(f)
        except (OSError, ValueError) as e:
            raise ValueError(tr("err_settings_parse", path=settings_path, err=e)) from e
        if not isinstance(loaded, dict):
            raise ValueError(
                tr("err_settings_parse", path=settings_path, err="root is not an object")
            )
        data = loaded
        ts = datetime.now().strftime("%Y%m%d-%H%M%S")
        backup_path = f"{settings_path}.bak-{ts}"
        i = 1
        while os.path.exists(backup_path):
            backup_path = f"{settings_path}.bak-{ts}-{i}"
            i += 1
        try:
            shutil.copy2(settings_path, backup_path)
        except OSError as e:
            raise ValueError(
                tr("err_settings_write", path=settings_path, err=e)
            ) from e

    if "permissions" not in data or not isinstance(data["permissions"], dict):
        data["permissions"] = {}
    if "allow" not in data["permissions"] or not isinstance(
        data["permissions"]["allow"], list
    ):
        data["permissions"]["allow"] = []

    for rule in missing_rules:
        if rule not in data["permissions"]["allow"]:
            data["permissions"]["allow"].append(rule)

    tmp_path = ""
    try:
        fd, tmp_path = tempfile.mkstemp(
            prefix=f"settings.json.{os.getpid()}.",
            suffix=".tmp",
            dir=settings_dir,
        )
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, settings_path)
    except OSError as e:
        if tmp_path:
            try:
                if os.path.exists(tmp_path):
                    os.unlink(tmp_path)
            except OSError:
                pass
        raise ValueError(
            tr("err_settings_write", path=settings_path, err=e)
        ) from e
    except Exception:
        if tmp_path:
            try:
                if os.path.exists(tmp_path):
                    os.unlink(tmp_path)
            except OSError:
                pass
        raise

    return backup_path


def build_session_settings(
    yaz_dirs: list[str], komut_list: list[str], settings_path: str
) -> dict[str, Any]:
    """
    settings.json'a dokunmadan, mevcut allow kurallarını görevin eksik izinleriyle
    birleştirip agy --settings için oturumluk ayar sözlüğü üretir.
    """
    allow_rules: list[str] = []
    if os.path.isfile(settings_path):
        try:
            with open(settings_path, "r", encoding="utf-8") as f:
                loaded = json.load(f)
        except (OSError, ValueError) as e:
            raise ValueError(
                tr("err_settings_parse", path=settings_path, err=e)
            ) from e
        if not isinstance(loaded, dict):
            raise ValueError(
                tr(
                    "err_settings_parse",
                    path=settings_path,
                    err="root is not an object",
                )
            )
        raw_allow = loaded.get("permissions", {}).get("allow", [])
        if isinstance(raw_allow, list):
            allow_rules = [r for r in raw_allow if isinstance(r, str)]

    missing = check_permissions(yaz_dirs, komut_list, settings_path)
    merged = list(allow_rules)
    for rule in missing:
        if rule not in merged:
            merged.append(rule)
    return {"permissions": {"allow": merged}}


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


def is_pid_alive(pid: int | None) -> bool:
    """Verilen PID'nin canlı olup olmadığını kontrol eder."""
    if not pid or pid <= 0:
        return False
    try:
        wpid, _ = os.waitpid(pid, os.WNOHANG)
        if wpid == pid:
            return False
    except ChildProcessError:
        pass
    except OSError:
        pass

    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False

    stat_path = f"/proc/{pid}/stat"
    try:
        with open(stat_path, "r", encoding="utf-8", errors="replace") as f:
            stat_data = f.read()
        rparen = stat_data.rfind(")")
        if rparen != -1:
            after = stat_data[rparen + 1 :].lstrip()
            if after and after[0] in ("Z", "X"):
                return False
    except OSError:
        pass
    return True


def gorev_canli(meta: dict[str, Any] | None) -> bool:
    """Görev süreci canlı mı: bekçi (agy'yi başlatan) VEYA agy canlıysa.

    baslat meta'yı yazıp bekçiyi başlatır; agy pid'i bekçi tarafından birkaç an sonra yazılır.
    Yalnız pid'e bakmak bu arada görevi "kayip" sayıyordu (yarış).
    """
    if not meta:
        return False
    return is_pid_alive(meta.get("bekci_pid")) or is_pid_alive(meta.get("pid"))


def effective_task_status(meta: dict[str, Any]) -> str:
    """Görevin etkin durumunu döner; süreci ölü 'calisiyor' görevi 'kayip' sayılır."""
    durum = str(meta.get("durum") or "bilinmiyor")
    if durum == "calisiyor" and not gorev_canli(meta):
        return "kayip"
    return durum


def validate_etiket(etiket: str, state_root: str | None = None) -> str:
    """Görev etiketini doğrular ve state_root içindeki güvenli task_dir yolunu döner."""
    if (
        not isinstance(etiket, str)
        or not etiket
        or etiket in (".", "..")
        or not ETIKET_RE.fullmatch(etiket)
    ):
        raise ValueError(tr("err_invalid_etiket", etiket=etiket))
    root = state_root if state_root is not None else get_state_root()
    real_root = os.path.realpath(root)
    task_dir = os.path.join(root, etiket)
    real_task = os.path.realpath(task_dir)
    try:
        common = os.path.commonpath([real_root, real_task])
    except ValueError as e:
        raise ValueError(tr("err_invalid_etiket_path", etiket=etiket)) from e
    if common != real_root or real_task == real_root:
        raise ValueError(tr("err_invalid_etiket_path", etiket=etiket))
    return task_dir


def require_task_dir(etiket: str, state_root: str | None = None) -> str:
    """Etiketi doğrular; geçersizse hatayı stderr'e yazıp çıkış 1 verir."""
    try:
        return validate_etiket(etiket, state_root)
    except ValueError as e:
        print(str(e), file=sys.stderr)
        sys.exit(1)


def _record_bekci_pid(
    task_dir: str, fallback_meta: dict[str, Any], bekci_pid: int
) -> None:
    """Bekçi başlatıldıktan sonra meta.json'u yeniden okuyup yalnız bekci_pid'i günceller."""
    latest_meta = load_meta(task_dir) or dict(fallback_meta)
    if latest_meta.get("bekci_pid") != bekci_pid:
        latest_meta["bekci_pid"] = bekci_pid
        save_meta(task_dir, latest_meta)


def _append_dogrulama_record(
    task_dir: str,
    meta: dict[str, Any],
    deneme: int,
    komut: str,
    cikis: int,
    ozet: str,
) -> None:
    """Doğrulama sonucunu meta['dogrulama'] listesine ekleyip kaydeder."""
    record = {
        "tur": deneme,
        "komut": komut,
        "cikis": cikis,
        "ozet": ozet,
        "zaman": datetime.now().isoformat(),
    }
    dogrulama_list = meta.get("dogrulama")
    if not isinstance(dogrulama_list, list):
        dogrulama_list = []
    dogrulama_list.append(record)
    meta["dogrulama"] = dogrulama_list
    save_meta(task_dir, meta)


def _is_izle_active(task_dir: str, etiket: str) -> bool:
    """İzlenen görevin hâlâ çalışıp çalışmadığını denetler; kayıpsa çıkış 1 verir."""
    meta = load_meta(task_dir)
    if meta is None:
        print(tr("err_watch_lost", etiket=etiket), file=sys.stderr)
        sys.exit(1)
    if meta.get("durum") != "calisiyor":
        return False
    if not gorev_canli(meta):
        meta_recheck = load_meta(task_dir)
        if meta_recheck and meta_recheck.get("durum") != "calisiyor":
            return False
        if meta_recheck and gorev_canli(meta_recheck):
            return True
        print(tr("err_watch_lost", etiket=etiket), file=sys.stderr)
        sys.exit(1)
    return True


def save_meta(task_dir: str, meta: dict[str, Any]) -> None:
    """meta.json dosyasını benzersiz geçici dosya üzerinden atomik olarak yazar."""
    _atomic_write_json(task_dir, "meta.json", meta)


def load_meta(task_dir: str) -> dict[str, Any] | None:
    """meta.json dosyasını yükler."""
    meta_path = os.path.join(task_dir, "meta.json")
    if not os.path.isfile(meta_path):
        return None
    try:
        with open(meta_path, "r", encoding="utf-8") as f:
            data = json.load(f)
            return data if isinstance(data, dict) else None
    except Exception:
        return None


def build_gemini_md(
    yaz_list: list[str],
    komut_list: list[str],
    gorev_metni: str,
    *,
    kopru: bool = False,
) -> str:
    """GEMINI.md için sabit ajan çerçevesini ve görev metnini birleştirir."""
    extra = get_extra_rules()
    extra_line = f"- {extra}\n" if extra else ""

    if get_lang() == "en":
        if yaz_list:
            yaz_line = (
                f"- Write scope: {', '.join(yaz_list)} "
                "(if another in-scope file is needed, explain why in the report)."
            )
        else:
            yaz_line = "- Write permission: none (read-only; do not create or edit files)."

        if komut_list:
            komut_line = f"- Allowed commands (prefix): {', '.join(komut_list)}."
        else:
            komut_line = (
                "- Allowed commands: none (sandbox); do not run shell commands, "
                "verify by reading code."
            )

        kopru_line = (
            "- Peer bridge (MCP: baton_bridge): Check pano_oku/mesajlari_oku at start; "
            "share interface/design updates via pano_yaz/mesaj_gonder; call claude_sor "
            "instead of guessing on critical ambiguity.\n"
            if kopru
            else ""
        )

        return (
            "# Frame\n"
            f"{yaz_line}\n"
            f"{komut_line}\n"
            "- Do not delete unrequested files; do not relax tests; "
            "do not use external memory/vault tools and ignore unrelated global personal rules.\n"
            "- Read the code first and choose a clean design. If the task conflicts with the codebase, "
            "report it in acik_konular instead of hacking around it (basarili: false if blocked).\n"
            f"{kopru_line}"
            f"{extra_line}"
            '- End with ```json ... ```: {"ozet":"...","degisen_dosyalar":[...],'
            '"calistirilan_testler":["cmd: res"],"acik_konular":[...],"basarili":true|false}\n\n'
            f"## Task\n{gorev_metni}\n"
        )

    if yaz_list:
        yaz_line = (
            f"- Yazma sınırı: {', '.join(yaz_list)} "
            "(kapsam içi zorunlu ek dosya olursa raporda gerekçelendir)."
        )
    else:
        yaz_line = "- Yazma izni yok (salt okunur): dosya oluşturma veya değiştirme."

    if komut_list:
        komut_line = f"- İzinli komutlar (önek): {', '.join(komut_list)}."
    else:
        komut_line = (
            "- İzinli komut yok (sandbox): terminal deneme, kodu okuyarak doğrula."
        )

    kopru_line = (
        "- Ortak köprü (MCP: baton_bridge): Başlarken pano_oku/mesajlari_oku ile ortağın "
        "notlarına bak; önemli tasarım/arayüz değişikliğinde pano_yaz/mesaj_gonder ile "
        "haber ver; kritik belirsizlikte uydurmak yerine claude_sor ile danış.\n"
        if kopru
        else ""
    )

    return (
        "# Çerçeve\n"
        f"{yaz_line}\n"
        f"{komut_line}\n"
        "- İstenmeyen dosya silme; mevcut testleri gevşetme; "
        "harici hafıza/vault kullanma ve görev dışı global kişisel kuralları yok say.\n"
        "- Önce kodu incele, iç tasarımı temiz kur. Görevde çelişki veya engel görürsen "
        "uydurma yama yapma, acik_konular'da bildir (tamamlanamıyorsa basarili: false).\n"
        f"{kopru_line}"
        f"{extra_line}"
        '- Yanıt sonunda ```json ... ```: {"ozet":"...","degisen_dosyalar":[...],'
        '"calistirilan_testler":["komut: sonuç"],"acik_konular":[...],"basarili":true|false}\n\n'
        f"## Görev\n{gorev_metni}\n"
    )


def extract_rapor(
    response_text: str,
    yazilan_dosyalar: list[str],
    calistirilan_komutlar: list[str],
    structured_output: dict[str, Any] | None = None,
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
            degisen_val = parsed.get("changed_files", list(yazilan_dosyalar))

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

        return {
            "ozet": ozet_val,
            "degisen_dosyalar": degisen_val,
            "calistirilan_testler": testler_val,
            "acik_konular": acik_val,
            "basarili": basarili_val,
        }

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
        with open(hata_path, "r", encoding="utf-8") as f:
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
            for key in ("action", "tool", "tool_name", "command", "path"):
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
    """
    Doğrulama komutu çıktısından ilk FAILED/Error satırlarını özet olarak çıkarır.
    """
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
    lines = [l.strip() for l in cikti.splitlines() if l.strip()]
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


def run_dogrulama_komut(
    komut: str,
    cwd: str | None = None,
    zaman_asimi: float | None = None,
) -> tuple[int, str]:
    """
    Doğrulama komutunu çalıştırır ve (çıkış_kodu, birleşik_çıktı) döner.
    """
    try:
        proc = subprocess.run(
            komut,
            shell=True,
            cwd=cwd,
            timeout=zaman_asimi,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        return proc.returncode, proc.stdout or ""
    except subprocess.TimeoutExpired as e:
        out = _decode_output(e.stdout)
        err = _decode_output(e.stderr)
        if err:
            out = f"{out.rstrip(chr(10))}\n{err}" if out else err
        note = tr("verify_timeout", timeout=zaman_asimi)
        out = f"{out.rstrip(chr(10))}\n{note}" if out else note
        return 124, out
    except Exception as e:
        return 1, tr("err_verify_cmd_exec", err=e)


# ---------------------------------------------------------------------------
# Bekçi Süreci
# ---------------------------------------------------------------------------
def run_bekci(etiket: str) -> None:
    """
    Arka planda çalışan bekçi süreç (`ajan _bekci ETIKET`).
    agy sürecini yönetir, stream-json çıktısını okur ve meta.json'u günceller.
    """
    state_root = get_state_root()
    task_dir = require_task_dir(etiket, state_root)
    meta = load_meta(task_dir)
    if not meta:
        sys.exit(1)

    calisma_dir = os.path.join(task_dir, "calisma")
    os.makedirs(calisma_dir, exist_ok=True)

    olaylar_path = os.path.join(task_dir, "olaylar.jsonl")
    hata_path = os.path.join(task_dir, "hata.log")
    yanit_path = os.path.join(task_dir, "yanit.md")
    rapor_path = os.path.join(task_dir, "rapor.json")

    start_time = time.time()
    meta["baslangic_zamani"] = datetime.now().isoformat()
    meta["bekci_pid"] = os.getpid()
    save_meta(task_dir, meta)

    agy_bin = get_agy_binary()

    tur = meta.get("tur", 1)
    if tur == 1:
        pointer_prompt = tr("pointer_prompt_turn1")
    else:
        followup = meta.get("takip_mesaji", "")
        pointer_prompt = followup or tr("pointer_prompt_followup")

    cmd = [
        agy_bin,
        "-p",
        pointer_prompt,
        "--output-format",
        "stream-json",
        "--disable-slash-commands",
    ]

    model_id = resolve_model(meta.get("model"))
    cmd.extend(["--model", model_id])

    if meta.get("effort"):
        cmd.extend(["--effort", str(meta["effort"])])

    # --add-dir listesi
    add_dirs: list[str] = []
    for d in meta.get("yaz", []) + meta.get("oku", []):
        abs_d = os.path.abspath(os.path.expanduser(d))
        if abs_d not in add_dirs:
            add_dirs.append(abs_d)
    for d in add_dirs:
        cmd.extend(["--add-dir", d])

    if meta.get("conversation_id"):
        cmd.extend(["--conversation", str(meta["conversation_id"])])

    if meta.get("sure"):
        cmd.extend(["--print-timeout", str(meta["sure"])])

    if meta.get("sandbox"):
        cmd.append("--sandbox")

    oturum_ayarlari = meta.get("oturum_ayarlari")
    if oturum_ayarlari and os.path.isfile(str(oturum_ayarlari)):
        cmd.extend(["--settings", str(oturum_ayarlari)])

    if not meta.get("serbest_cikti"):
        rapor_sema = meta.get("rapor_sema")
        if rapor_sema and os.path.isfile(str(rapor_sema)):
            cmd.extend(["--json-schema", str(rapor_sema)])

    child_env = dict(os.environ)
    child_env["BATON_DEPTH"] = str(baton_kopru.get_depth() + 1)

    agy_proc: subprocess.Popen[str] | None = None
    try:
        agy_proc = subprocess.Popen(
            cmd,
            cwd=calisma_dir,
            env=child_env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
            start_new_session=True,
        )
    except Exception as e:
        with open(hata_path, "a", encoding="utf-8") as hf:
            hf.write(f"ERROR: agy başlatılamadı: {e}\n")
        meta["durum"] = "hata"
        meta["hata"] = f"agy başlatılamadı: {e}"
        meta["sure_s"] = round(time.time() - start_time, 2)
        prev_total = sum(
            float(t.get("sure_s", 0.0)) for t in meta.get("turler", [])
        )
        meta["toplam_sure_s"] = round(prev_total + meta["sure_s"], 2)
        save_meta(task_dir, meta)

        default_rapor = {
            "ozet": "",
            "degisen_dosyalar": [],
            "calistirilan_testler": [],
            "acik_konular": [],
            "basarili": False,
        }
        with open(rapor_path, "w", encoding="utf-8") as rf:
            json.dump(default_rapor, rf, indent=2, ensure_ascii=False)
        with open(yanit_path, "w", encoding="utf-8") as yf:
            yf.write("")
        sys.exit(1)

    meta_lock = threading.Lock()
    with meta_lock:
        meta["pid"] = agy_proc.pid
        save_meta(task_dir, meta)

    hata_file = open(hata_path, "a", encoding="utf-8")
    olaylar_file = open(olaylar_path, "a", encoding="utf-8")

    def read_stderr():
        assert agy_proc is not None
        assert agy_proc.stderr is not None
        for err_line in iter(agy_proc.stderr.readline, ""):
            hata_file.write(err_line)
            hata_file.flush()
            if _is_benign_stderr_status(err_line):
                with meta_lock:
                    meta["son_adim"] = tr("step_waiting_bg")
                    save_meta(task_dir, meta)

    stderr_thread = threading.Thread(target=read_stderr, daemon=True)
    stderr_thread.start()

    final_response = ""
    structured_output: dict[str, Any] | None = None
    result_status = None
    result_duration = None
    result_error = ""

    yazilan_dosyalar: list[str] = list(meta.get("yazilan_dosyalar", []))
    calistirilan_komutlar: list[str] = list(meta.get("calistirilan_komutlar", []))
    reddedilen_eylemler: list[str] = list(meta.get("reddedilen_eylemler", []))

    assert agy_proc.stdout is not None
    for line in iter(agy_proc.stdout.readline, ""):
        olaylar_file.write(line)
        olaylar_file.flush()

        line_str = line.strip()
        if not line_str:
            continue

        try:
            ev = json.loads(line_str)
        except Exception:
            continue

        event_type = ev.get("event")

        if event_type == "init":
            cid = ev.get("conversation_id")
            if cid:
                with meta_lock:
                    meta["conversation_id"] = cid
                    save_meta(task_dir, meta)

        elif event_type == "step_update":
            su = ev.get("step_update", {})
            cid = su.get("conversation_id")
            step_index = su.get("step_index", 0)
            tool_name = su.get("tool_name")
            tool_info = su.get("tool_info", {})
            params = (
                tool_info.get("parameters", {})
                if isinstance(tool_info, dict)
                else {}
            )
            usage = su.get("usage")

            with meta_lock:
                if cid and not meta.get("conversation_id"):
                    meta["conversation_id"] = cid

                if tool_name:
                    if is_write_tool(tool_name):
                        p = extract_file_path(params)
                        if p and p not in yazilan_dosyalar:
                            yazilan_dosyalar.append(p)
                            meta["yazilan_dosyalar"] = yazilan_dosyalar
                        detail = os.path.basename(p) if p else ""
                        meta["son_adim"] = f"{tool_name} {detail}".strip()
                    elif is_command_tool(tool_name):
                        cmd_str = extract_command(params)
                        if cmd_str and cmd_str not in calistirilan_komutlar:
                            calistirilan_komutlar.append(cmd_str)
                            meta["calistirilan_komutlar"] = calistirilan_komutlar
                        detail = cmd_str.split()[0] if cmd_str else ""
                        meta["son_adim"] = f"{tool_name} {detail}".strip()
                    elif "mcp" in tool_name.lower():
                        mcp_tool = (
                            params.get("ToolName") or params.get("tool_name")
                            if isinstance(params, dict)
                            else None
                        )
                        meta["son_adim"] = (
                            f"mcp {str(mcp_tool).strip()}"
                            if mcp_tool and str(mcp_tool).strip()
                            else tool_name
                        )
                    else:
                        p = extract_file_path(params)
                        detail = os.path.basename(p) if p else ""
                        meta["son_adim"] = f"{tool_name} {detail}".strip()
                elif su.get("step_type"):
                    meta["son_adim"] = str(su.get("step_type"))
                else:
                    meta["son_adim"] = f"adım {step_index}"

                if isinstance(usage, dict):
                    for k in ["input_tokens", "output_tokens", "total_tokens"]:
                        if k in usage and usage[k] is not None:
                            meta["token_toplami"][k] = max(
                                meta["token_toplami"].get(k, 0), int(usage[k])
                            )

                save_meta(task_dir, meta)

        elif event_type == "result":
            res = ev.get("result", {})
            cid = res.get("conversation_id")
            result_status = res.get("status")
            extracted_err = extract_result_error(res, ev)
            if extracted_err:
                result_error = extracted_err
            final_response = res.get("response", "") or ""
            raw_so = res.get("structured_output")
            if isinstance(raw_so, dict):
                structured_output = raw_so
            result_duration = res.get("duration_seconds")
            usage = res.get("usage")
            denied = extract_denied_actions(res, ev)
            with meta_lock:
                if cid:
                    meta["conversation_id"] = cid
                if denied:
                    for act in denied:
                        if act not in reddedilen_eylemler:
                            reddedilen_eylemler.append(act)
                    meta["reddedilen_eylemler"] = reddedilen_eylemler
                if isinstance(usage, dict):
                    for k in ["input_tokens", "output_tokens", "total_tokens"]:
                        if k in usage and usage[k] is not None:
                            meta["token_toplami"][k] = max(
                                meta["token_toplami"].get(k, 0), int(usage[k])
                            )

    agy_proc.wait()
    stderr_thread.join(timeout=2.0)
    hata_file.close()
    olaylar_file.close()

    if not final_response.strip() and structured_output:
        final_response = json.dumps(structured_output, ensure_ascii=False)

    # İptal kontrolü (dışarıdan iptal edilmiş olabilir)
    latest_meta = load_meta(task_dir)
    if latest_meta and latest_meta.get("durum") == "iptal":
        meta["durum"] = "iptal"
    else:
        if result_status == "SUCCESS" and final_response.strip():
            meta["durum"] = "bitti"
        else:
            meta["durum"] = "hata"
            if result_error:
                try:
                    needs_nl = (
                        os.path.isfile(hata_path)
                        and os.path.getsize(hata_path) > 0
                    )
                    if needs_nl:
                        with open(hata_path, "rb") as hf_check:
                            hf_check.seek(-1, os.SEEK_END)
                            needs_nl = hf_check.read(1) != b"\n"
                    with open(hata_path, "a", encoding="utf-8") as hf:
                        if needs_nl:
                            hf.write("\n")
                        hf.write(result_error + "\n")
                except OSError:
                    pass
            first_err_line = next(
                (ln.strip() for ln in result_error.splitlines() if ln.strip()),
                "",
            )
            last_err = get_last_error_from_log(hata_path)
            if result_status and result_status != "SUCCESS":
                if first_err_line:
                    meta["hata"] = f"{result_status}: {first_err_line}"
                else:
                    meta["hata"] = str(result_status)
            elif first_err_line:
                meta["hata"] = first_err_line
            elif last_err:
                meta["hata"] = last_err
            elif agy_proc.returncode not in (0, None):
                meta["hata"] = f"agy çıkış kodu: {agy_proc.returncode}"
            elif not final_response.strip():
                meta["hata"] = "Boş yanıt döndü"
            else:
                meta["hata"] = "Bilinmeyen hata"

    elapsed = round(time.time() - start_time, 2)
    tur = meta.get("tur", 1)
    if tur > 1:
        meta["sure_s"] = elapsed
    else:
        meta["sure_s"] = (
            float(result_duration) if result_duration is not None else elapsed
        )

    prev_total = sum(
        float(t.get("sure_s", 0.0)) for t in meta.get("turler", [])
    )
    meta["toplam_sure_s"] = round(prev_total + meta["sure_s"], 2)

    with open(yanit_path, "w", encoding="utf-8") as yf:
        yf.write(final_response)

    rapor = extract_rapor(
        final_response,
        yazilan_dosyalar,
        calistirilan_komutlar,
        structured_output=structured_output,
    )
    if reddedilen_eylemler:
        rapor["reddedilen_eylemler"] = list(reddedilen_eylemler)
    if meta["durum"] == "hata" and rapor.get("basarili") is None:
        rapor["basarili"] = False

    with open(rapor_path, "w", encoding="utf-8") as rf:
        json.dump(rapor, rf, indent=2, ensure_ascii=False)
        rf.write("\n")

    save_meta(task_dir, meta)
    baton_kopru.sorulari_iptal_et(
        baton_kopru.get_kopru_db_path(state_root), etiket
    )


# ---------------------------------------------------------------------------
# Komut Yöneticileri
# ---------------------------------------------------------------------------
def _require_agy_binary() -> bool:
    """agy ikilisinin erişilebilir ve çalıştırılabilir olduğunu doğrular."""
    agy_bin = get_agy_binary()
    if not agy_bin or shutil.which(agy_bin) is None:
        print(tr("err_agy_not_found", agy=agy_bin), file=sys.stderr)
        return False
    return True


def _find_parallel_write_overlaps(
    state_root: str, current_etiket: str, yaz_list: list[str]
) -> list[tuple[str, str, str]]:
    """Diğer canlı görevlerle yazma dizini örtüşmelerini döner."""
    if not yaz_list or not os.path.isdir(state_root):
        return []
    overlaps: list[tuple[str, str, str]] = []
    for entry in sorted(os.listdir(state_root)):
        if entry == current_etiket:
            continue
        tdir = os.path.join(state_root, entry)
        if not os.path.isdir(tdir):
            continue
        meta = load_meta(tdir)
        if not meta or meta.get("durum") != "calisiyor" or not gorev_canli(meta):
            continue
        active_yaz = meta.get("yaz", [])
        if not isinstance(active_yaz, list):
            continue
        for yeni_d in yaz_list:
            for aktif_d in active_yaz:
                if not isinstance(aktif_d, str) or not aktif_d:
                    continue
                if path_covers(aktif_d, yeni_d) or path_covers(yeni_d, aktif_d):
                    overlaps.append((entry, yeni_d, aktif_d))
                    break
    return overlaps


def cmd_baslat(args: argparse.Namespace) -> None:
    etiket = args.etiket
    state_root = get_state_root()
    task_dir = require_task_dir(etiket, state_root)
    depth = baton_kopru.get_depth()
    max_depth = baton_kopru.get_max_depth()
    if depth >= max_depth:
        print(
            tr("err_recursion_blocked", depth=depth, max_depth=max_depth),
            file=sys.stderr,
        )
        sys.exit(1)
    if getattr(args, "orkestra", False):
        if args.model is not None:
            print(tr("err_orkestra_ve_model"), file=sys.stderr)
            sys.exit(1)
        args.model = "orkestra"
    izin_ekle = bool(getattr(args, "izin_ekle", False))
    gecici_izin = bool(getattr(args, "gecici_izin", False))
    if izin_ekle and gecici_izin:
        print(tr("err_izin_bayraklari_cakisiyor"), file=sys.stderr)
        sys.exit(1)
    kopru_flag = bool(getattr(args, "kopru", False))
    kopru_yok_flag = bool(getattr(args, "kopru_yok", False))
    if kopru_flag and kopru_yok_flag:
        print(tr("err_kopru_bayraklari_cakisiyor"), file=sys.stderr)
        sys.exit(1)
    if not _require_agy_binary():
        sys.exit(1)
    settings_path = get_settings_path()

    yaz_list = [
        os.path.abspath(os.path.expanduser(p)) for p in (args.yaz or [])
    ]
    oku_list = [
        os.path.abspath(os.path.expanduser(p)) for p in (args.oku or [])
    ]
    komut_list = [c.strip() for c in (args.komut or []) if c.strip()]

    # 1. Görev metnini belirle
    if args.gorev_dosyalari:
        contents: list[str] = []
        for fpath in args.gorev_dosyalari:
            p = os.path.abspath(os.path.expanduser(fpath))
            if not os.path.exists(p):
                print(
                    tr("err_task_file_not_found", fpath=fpath), file=sys.stderr
                )
                sys.exit(1)
            if os.path.isdir(p):
                err_msg = "is a directory" if get_lang() == "en" else "bir dizin"
                print(
                    tr("err_task_file_unreadable", fpath=fpath, err=err_msg),
                    file=sys.stderr,
                )
                sys.exit(1)
            try:
                with open(p, "r", encoding="utf-8") as f:
                    contents.append(f.read())
            except (OSError, UnicodeDecodeError) as e:
                err_msg = str(e).replace("\n", " ")
                print(
                    tr("err_task_file_unreadable", fpath=fpath, err=err_msg),
                    file=sys.stderr,
                )
                sys.exit(1)
        gorev_metni = "\n\n".join(contents)
    elif args.mesaj:
        gorev_metni = args.mesaj
    else:
        print(
            tr("err_task_input_required"),
            file=sys.stderr,
        )
        sys.exit(1)

    # 2. Canlı görev kontrolü
    if os.path.exists(task_dir):
        meta = load_meta(task_dir)
        if meta and meta.get("durum") == "calisiyor":
            pid = meta.get("pid")
            if gorev_canli(meta):
                print(
                    tr("err_task_running", etiket=etiket, pid=pid),
                    file=sys.stderr,
                )
                sys.exit(3)
        # Bitmiş veya ölü görev varsa arşivle
        ts = datetime.now().strftime("%Y%m%d-%H%M%S")
        archive_dir = f"{task_dir}.{ts}"
        i = 1
        while os.path.exists(archive_dir):
            archive_dir = f"{task_dir}.{ts}-{i}"
            i += 1
        shutil.move(task_dir, archive_dir)

    # 3. İzin ön kontrolü
    session_settings: dict[str, Any] | None = None
    if gecici_izin:
        try:
            session_settings = build_session_settings(
                yaz_list, komut_list, settings_path
            )
        except ValueError as e:
            print(str(e), file=sys.stderr)
            sys.exit(1)
    else:
        missing_permissions = check_permissions(
            yaz_list, komut_list, settings_path
        )
        if missing_permissions:
            if izin_ekle:
                try:
                    bak = add_permissions(missing_permissions, settings_path)
                except ValueError as e:
                    print(str(e), file=sys.stderr)
                    sys.exit(1)
                print(tr("permissions_added", bak=bak))
                for r in missing_permissions:
                    print(f"  + {r}")
            else:
                print(
                    tr("err_missing_permissions"),
                    file=sys.stderr,
                )
                for r in missing_permissions:
                    print(f"  {r}", file=sys.stderr)
                print(
                    tr("hint_add_permissions"),
                    file=sys.stderr,
                )
                sys.exit(2)

    for aktif_etiket, yeni_d, aktif_d in _find_parallel_write_overlaps(
        state_root, etiket, yaz_list
    ):
        print(
            tr(
                "warn_parallel_write_overlap",
                dizin=yeni_d,
                aktif=aktif_etiket,
                aktif_dizin=aktif_d,
            ),
            file=sys.stderr,
        )

    # 4. Dizin ve GEMINI.md hazırlığı
    os.makedirs(task_dir, exist_ok=True)
    calisma_dir = os.path.join(task_dir, "calisma")
    os.makedirs(calisma_dir, exist_ok=True)

    oturum_ayarlari_path: str | None = None
    if session_settings is not None:
        _atomic_write_json(task_dir, "oturum_ayarlari.json", session_settings)
        oturum_ayarlari_path = os.path.join(task_dir, "oturum_ayarlari.json")

    serbest_cikti = bool(getattr(args, "serbest_cikti", False))
    rapor_sema_path: str | None = None
    if not serbest_cikti:
        _atomic_write_json(task_dir, "rapor_sema.json", RAPOR_JSON_SCHEMA)
        rapor_sema_path = os.path.join(task_dir, "rapor_sema.json")

    env_kopru_raw = os.environ.get("AJAN_KOPRU", "").strip().lower()
    if kopru_flag:
        use_kopru = True
    elif kopru_yok_flag:
        use_kopru = False
    elif env_kopru_raw in ("0", "false", "no", "hayir"):
        use_kopru = False
    else:
        use_kopru = True
    if use_kopru:
        baton_kopru.write_agy_bridge_plugin(
            calisma_dir,
            os.path.abspath(__file__),
            etiket,
            state_root,
        )

    gemini_content = build_gemini_md(
        yaz_list, komut_list, gorev_metni, kopru=use_kopru
    )
    gemini_path = os.path.join(task_dir, "GEMINI.md")
    with open(gemini_path, "w", encoding="utf-8") as gf:
        gf.write(gemini_content)

    calisma_gemini = os.path.join(calisma_dir, "GEMINI.md")
    try:
        if os.path.islink(calisma_gemini) or os.path.exists(calisma_gemini):
            os.remove(calisma_gemini)
        os.symlink("../GEMINI.md", calisma_gemini)
    except Exception:
        shutil.copy2(gemini_path, calisma_gemini)

    # 5. Sandbox belirleme: --sandbox yoksa ve komut yoksa daima sandbox
    use_sandbox = bool(args.sandbox or (len(komut_list) == 0))

    initial_meta: dict[str, Any] = {
        "etiket": etiket,
        "model": args.model,
        "effort": args.effort,
        "yaz": yaz_list,
        "oku": oku_list,
        "komut": komut_list,
        "sure": args.sure,
        "sandbox": use_sandbox,
        "gecici_izin": gecici_izin,
        "oturum_ayarlari": oturum_ayarlari_path,
        "serbest_cikti": serbest_cikti,
        "rapor_sema": rapor_sema_path,
        "kopru": use_kopru,
        "durum": "calisiyor",
        "baslangic_zamani": datetime.now().isoformat(),
        "pid": None,
        "bekci_pid": None,
        "tur": 1,
        "turler": [],
        "dogrulama": [],
        "son_adim": None,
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
    save_meta(task_dir, initial_meta)

    # 6. Bekçi sürecini başlat
    script_path = os.path.abspath(__file__)
    bekci = subprocess.Popen(
        [sys.executable, script_path, "_bekci", etiket],
        start_new_session=True,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        close_fds=True,
    )
    # bekçi kendi meta yazımından önce okunursa da canlı görünsün; bekçinin yazdığı pid/baslangic_zamani korunur
    _record_bekci_pid(task_dir, initial_meta, bekci.pid)

    if args.bekle:
        code = wait_for_tasks([etiket], zaman_asimi=None)
        sys.exit(code)
    else:
        print(tr("task_started_bg", etiket=etiket))
        sys.exit(0)


def calistir_devam(
    etiket: str,
    mesaj: str,
    bekle: bool = False,
    zaman_asimi: float | None = None,
) -> int:
    state_root = get_state_root()
    try:
        task_dir = validate_etiket(etiket, state_root)
    except ValueError as e:
        print(str(e), file=sys.stderr)
        return 1
    if not _require_agy_binary():
        return 1
    if not os.path.exists(task_dir):
        print(tr("err_task_not_found", etiket=etiket), file=sys.stderr)
        return 1

    meta = load_meta(task_dir)
    if not meta:
        print(
            tr("err_meta_read", etiket=etiket), file=sys.stderr
        )
        return 1

    if meta.get("durum") == "calisiyor" and gorev_canli(meta):
        print(
            tr("err_task_not_finished", etiket=etiket),
            file=sys.stderr,
        )
        return 1

    conversation_id = meta.get("conversation_id")
    if not conversation_id:
        print(
            tr("err_no_conv_id", etiket=etiket),
            file=sys.stderr,
        )
        return 1

    current_tur = meta.get("tur", 1)
    turler = meta.get("turler", [])
    tur_entry: dict[str, Any] = {
        "tur": current_tur,
        "baslangic": meta.get("baslangic_zamani")
        or datetime.now().isoformat(),
        "sure_s": meta.get("sure_s", 0),
        "durum": effective_task_status(meta),
        "son_adim": meta.get("son_adim"),
        "yazilan_dosyalar": list(meta.get("yazilan_dosyalar", [])),
        "calistirilan_komutlar": list(
            meta.get("calistirilan_komutlar", [])
        ),
        "reddedilen_eylemler": list(
            meta.get("reddedilen_eylemler", [])
        ),
    }
    if meta.get("takip_mesaji"):
        tur_entry["takip_mesaji"] = meta["takip_mesaji"]
    turler.append(tur_entry)
    meta["turler"] = turler
    meta["tur"] = current_tur + 1
    meta["durum"] = "calisiyor"
    meta["baslangic_zamani"] = datetime.now().isoformat()
    meta["sure_s"] = 0.0
    meta["takip_mesaji"] = mesaj
    meta["hata"] = None
    meta["pid"] = None  # önceki turun agy pid'i ölü; yenisini bekçi yazar
    meta["bekci_pid"] = None
    save_meta(task_dir, meta)

    # Takip mesajı yalnız -p ile gönderilir (GEMINI.md şişirilmez); kayıt ayrı dosyada tutulur.
    takip_log_path = os.path.join(task_dir, "takip_gecmisi.md")
    with open(takip_log_path, "a", encoding="utf-8") as f:
        f.write(f"## Round {meta['tur']}\n{mesaj}\n\n")

    script_path = os.path.abspath(__file__)
    bekci = subprocess.Popen(
        [sys.executable, script_path, "_bekci", etiket],
        start_new_session=True,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        close_fds=True,
    )
    _record_bekci_pid(task_dir, meta, bekci.pid)

    if bekle:
        return wait_for_tasks([etiket], zaman_asimi=zaman_asimi)
    else:
        print(tr("task_started_round", etiket=etiket, tur=meta["tur"]))
        return 0


def cmd_devam(args: argparse.Namespace) -> None:
    code = calistir_devam(args.etiket, args.mesaj, bekle=args.bekle)
    sys.exit(code)


def cmd_dogrula(args: argparse.Namespace) -> None:
    etiket = args.etiket
    komut = args.test
    state_root = get_state_root()
    task_dir = require_task_dir(etiket, state_root)
    if not os.path.exists(task_dir):
        print(tr("err_task_not_found", etiket=etiket), file=sys.stderr)
        sys.exit(1)

    meta = load_meta(task_dir)
    if not meta:
        print(
            tr("err_meta_read", etiket=etiket), file=sys.stderr
        )
        sys.exit(1)

    # 1. ETIKET "bitti", "hata" ya da "kayip" durumunda olmalı (canlı çalışıyorsa önce bekle)
    if meta.get("durum") == "calisiyor" and gorev_canli(meta):
        print(
            tr("err_task_not_finished_verify", etiket=etiket),
            file=sys.stderr,
        )
        sys.exit(1)

    durum = effective_task_status(meta)
    if durum not in ("bitti", "hata", "kayip"):
        print(
            tr("err_task_not_verifiable", etiket=etiket, durum=durum),
            file=sys.stderr,
        )
        sys.exit(1)

    cwd = None
    if args.cwd:
        cwd = os.path.abspath(os.path.expanduser(args.cwd))
        if not os.path.isdir(cwd):
            print(
                tr("err_cwd_not_found", cwd=args.cwd), file=sys.stderr
            )
            sys.exit(1)

    max_duzeltme = max(0, args.tur)
    duzeltme_sayisi = 0
    deneme = 1
    son_cikti = ""
    while True:
        cikis, cikti = run_dogrulama_komut(
            komut, cwd=cwd, zaman_asimi=args.zaman_asimi
        )
        son_cikti = cikti
        if cikis == 0:
            _append_dogrulama_record(task_dir, meta, deneme, komut, 0, "")
            print("DOGRULANDI")
            sys.exit(0)

        # Başarısızlık kaydı
        ozet = extract_dogrulama_ozet(cikti)
        _append_dogrulama_record(task_dir, meta, deneme, komut, cikis, ozet)

        if duzeltme_sayisi >= max_duzeltme:
            break

        son = extract_dogrulama_kesit(cikti)
        if get_lang() == "en":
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
        if code != 0:
            break

        meta_after = load_meta(task_dir)
        if meta_after:
            meta = meta_after
        else:
            break

        durum = effective_task_status(meta)
        if durum not in ("bitti", "hata", "kayip"):
            break

        deneme += 1

    if son_cikti.strip():
        print("\n".join(son_cikti.splitlines()[-20:]), file=sys.stderr)
    print(f"DOGRULANAMADI ({duzeltme_sayisi} tur)")
    sys.exit(1)


def cmd_durum(args: argparse.Namespace) -> None:
    state_root = get_state_root()
    etiketler: list[str] = []
    if args.etiket is not None:
        require_task_dir(args.etiket, state_root)
        etiketler = [args.etiket]
    else:
        if os.path.exists(state_root):
            for entry in sorted(os.listdir(state_root)):
                tdir = os.path.join(state_root, entry)
                if os.path.isdir(tdir) and os.path.exists(
                    os.path.join(tdir, "meta.json")
                ):
                    etiketler.append(entry)

    items: list[dict[str, Any]] = []
    kopru_db = baton_kopru.get_kopru_db_path(state_root)
    for etiket in etiketler:
        task_dir = os.path.join(state_root, etiket)
        meta = load_meta(task_dir)
        if not meta:
            continue

        durum = effective_task_status(meta)

        sure = meta.get("sure_s", 0)
        tokens = (
            meta.get("token_toplami", {}).get("total_tokens", 0)
            if isinstance(meta.get("token_toplami"), dict)
            else 0
        )
        yazilan_sayisi = len(meta.get("yazilan_dosyalar", []))
        son_adim = meta.get("son_adim") or "-"
        bekleyen_sorular = (
            baton_kopru.bekleyen_sorulari_getir(kopru_db, etiket=etiket)
            if durum == "calisiyor"
            else []
        )
        if bekleyen_sorular:
            son_adim = tr(
                "step_waiting_answer", soru_id=bekleyen_sorular[0]["id"]
            )
        model = meta.get("model") or "-"
        tur = meta.get("tur", 1)

        dogrulama_sonucu = "-"
        dogrulama_list = meta.get("dogrulama")
        if isinstance(dogrulama_list, list) and dogrulama_list:
            son_dog = dogrulama_list[-1]
            if isinstance(son_dog, dict):
                cikis = son_dog.get("cikis")
                if cikis == 0:
                    dogrulama_sonucu = "✓"
                else:
                    dogrulama_sonucu = "✗"

        item_entry: dict[str, Any] = {
            "etiket": etiket,
            "model": model,
            "durum": durum,
            "dogrulama": dogrulama_sonucu,
            "tur": tur,
            "sure": sure,
            "toplam_sure": meta.get("toplam_sure_s", sure),
            "son_adim": son_adim,
            "yazilan_dosya_sayisi": yazilan_sayisi,
            "token": tokens,
        }
        if bekleyen_sorular:
            item_entry["bekleyen_soru"] = bekleyen_sorular[0]
        items.append(item_entry)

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
        print(tr("no_registered_tasks"))
        return

    headers = list(MESSAGES.get(get_lang(), MESSAGES["tr"])["headers"])
    rows: list[list[str]] = []
    for it in items:
        sure_val = it["sure"]
        sure_str = (
            f"{sure_val:.1f}s"
            if isinstance(sure_val, (int, float))
            else str(sure_val)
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


def wait_for_tasks(
    target_etikets: list[str] | None, zaman_asimi: float | None = None
) -> int:
    """
    Belirtilen görevler bitene kadar bekler.
    Her biri için tek satır özet yazar. Hepsi 'bitti' ise 0, aksi 1 döner.
    """
    state_root = get_state_root()
    if target_etikets:
        for etiket in target_etikets:
            try:
                validate_etiket(etiket, state_root)
            except ValueError as e:
                print(str(e), file=sys.stderr)
                return 1
    else:
        target_etikets = []
        if os.path.exists(state_root):
            for entry in sorted(os.listdir(state_root)):
                tdir = os.path.join(state_root, entry)
                meta = load_meta(tdir)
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
            meta = load_meta(task_dir)
            if not meta:
                finished[etiket] = "kayip"
                continue

            durum = meta.get("durum")
            if durum == "calisiyor":
                if not gorev_canli(meta):
                    meta_recheck = load_meta(task_dir)
                    if meta_recheck:
                        recheck_durum = meta_recheck.get("durum")
                        if recheck_durum != "calisiyor":
                            finished[etiket] = str(recheck_durum)
                        elif gorev_canli(meta_recheck):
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
                        print(
                            tr(
                                "wait_question",
                                etiket=etiket,
                                soru_id=q["id"],
                                soru=q["soru"],
                            )
                        )
                        if q.get("baglam"):
                            print(tr("wait_question_ctx", baglam=q["baglam"]))
                        print(
                            tr(
                                "wait_question_hint",
                                etiket=etiket,
                                soru_id=q["id"],
                            )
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

        time.sleep(0.2)

    all_bitti = True
    for etiket in target_etikets:
        task_dir = os.path.join(state_root, etiket)
        meta = load_meta(task_dir) or {}
        st = finished.get(etiket, "bilinmiyor")
        sure = meta.get("sure_s", 0.0)
        tur = meta.get("tur", 1)
        yazilan = len(meta.get("yazilan_dosyalar", []))
        hata = meta.get("hata")

        if st == "bitti":
            print(
                tr(
                    "wait_completed",
                    etiket=etiket,
                    tur=tur,
                    sure=sure,
                    yazilan=yazilan,
                )
            )
        elif st == "hata":
            all_bitti = False
            msg = f": {hata}" if hata else ""
            print(
                tr(
                    "wait_error",
                    etiket=etiket,
                    msg=msg,
                    tur=tur,
                    sure=sure,
                )
            )
            if is_invalid_model_error(task_dir, meta, durum=st):
                print(tr("hint_invalid_model"))
        elif st == "kayip":
            all_bitti = False
            print(tr("wait_lost", etiket=etiket))
        elif st == "iptal":
            all_bitti = False
            print(tr("wait_cancelled", etiket=etiket))
        else:
            all_bitti = False
            print(tr("wait_other", etiket=etiket, st=st, tur=tur))

    return 0 if all_bitti else 1


def cmd_bekle(args: argparse.Namespace) -> None:
    if args.etiketler:
        state_root = get_state_root()
        for etiket in args.etiketler:
            require_task_dir(etiket, state_root)
    code = wait_for_tasks(
        args.etiketler if args.etiketler else None,
        zaman_asimi=args.zaman_asimi,
    )
    sys.exit(code)


def _print_report_error_details(
    task_dir: str, meta: dict[str, Any] | None
) -> None:
    """Görev hata durumundaysa rapor çıktısına hata ve model ipucunu ekler."""
    if not meta or meta.get("durum") != "hata":
        return
    if meta.get("hata"):
        print(tr("report_error", err=meta["hata"]))
    if is_invalid_model_error(task_dir, meta):
        print(tr("hint_invalid_model"))


def cmd_rapor(args: argparse.Namespace) -> None:
    etiket = args.etiket
    state_root = get_state_root()
    task_dir = require_task_dir(etiket, state_root)
    if not os.path.exists(task_dir):
        print(tr("err_task_not_found", etiket=etiket), file=sys.stderr)
        sys.exit(1)

    if args.ham:
        yanit_path = os.path.join(task_dir, "yanit.md")
        if os.path.exists(yanit_path):
            with open(yanit_path, "r", encoding="utf-8") as f:
                print(f.read())
        else:
            print(tr("no_response_yet"))
        return

    meta = load_meta(task_dir)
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
    rapor: dict[str, Any] | None = None
    if os.path.exists(rapor_path):
        try:
            with open(rapor_path, "r", encoding="utf-8") as f:
                loaded_rapor = json.load(f)
                if isinstance(loaded_rapor, dict):
                    rapor = loaded_rapor
        except Exception as e:
            print(tr("err_report_read", err=e), file=sys.stderr)
            sys.exit(1)

    if getattr(args, "json", False):
        payload: dict[str, Any] = {
            "etiket": etiket,
            "durum": effective_task_status(meta) if meta else None,
            "tur": meta.get("tur", 1) if meta else None,
            "model": meta.get("model") if meta else None,
            "sure_s": meta.get("sure_s", 0.0) if meta else 0.0,
            "rapor": rapor,
            "reddedilen_eylemler": list(
                (rapor or {}).get("reddedilen_eylemler")
                or ((meta or {}).get("reddedilen_eylemler") or [])
            ),
            "hata": meta.get("hata") if meta else None,
            "kopru_sorulari": kopru_sorulari,
            "kopru_mesajlari": kopru_mesajlari,
        }
        print(json.dumps(payload, indent=2, ensure_ascii=False))
        return

    if rapor is None:
        print(tr("no_report_yet"))
        _print_report_error_details(task_dir, meta)
        return

    basarili_val = rapor.get("basarili")
    if basarili_val is True:
        basarili_str = tr("yes")
    elif basarili_val is False:
        basarili_str = tr("no")
    else:
        basarili_str = tr("not_specified")

    print(tr("report_title", etiket=etiket))
    print(tr("report_success", val=basarili_str))
    print(tr("report_summary", ozet=rapor.get("ozet", "-")))

    degisen = rapor.get("degisen_dosyalar", [])
    print(tr("report_changed_files"))
    if degisen:
        for d in degisen:
            print(f"  - {d}")
    else:
        print(tr("none_item"))

    testler = rapor.get("calistirilan_testler", [])
    print(tr("report_tests"))
    if testler:
        for t in testler:
            print(f"  - {t}")
    else:
        print(tr("none_item"))

    acik = rapor.get("acik_konular", [])
    print(tr("report_open_issues"))
    if acik:
        for a in acik:
            print(f"  - {a}")
    else:
        print(tr("none_item"))

    reddedilen = rapor.get("reddedilen_eylemler")
    if not reddedilen and isinstance(meta, dict):
        reddedilen = meta.get("reddedilen_eylemler")
    if reddedilen:
        print(tr("report_denied_actions"))
        for act in reddedilen:
            print(f"  - {act}")

    if kopru_sorulari:
        print(tr("report_bridge_questions"))
        for q in kopru_sorulari:
            yanit_txt = f" -> {q['yanit']}" if q.get("yanit") else ""
            print(f"  - [{q['durum']}] {q['id']}: {q['soru']}{yanit_txt}")

    if kopru_mesajlari:
        print(tr("report_bridge_messages"))
        for m in kopru_mesajlari:
            konu_ek = f" [{m['konu']}]" if m.get("konu") else ""
            print(f"  - {m['gonderen']} -> {m['alici']}{konu_ek}: {m['icerik']}")

    _print_report_error_details(task_dir, meta)


def cmd_izle(args: argparse.Namespace) -> None:
    etiket = args.etiket
    state_root = get_state_root()
    task_dir = require_task_dir(etiket, state_root)
    if not os.path.exists(task_dir):
        print(tr("err_task_not_found", etiket=etiket), file=sys.stderr)
        sys.exit(1)

    olaylar_path = os.path.join(task_dir, "olaylar.jsonl")
    print(tr("watching_events", etiket=etiket))

    waited = 0
    while not os.path.exists(olaylar_path) and waited < 50:
        if not _is_izle_active(task_dir, etiket):
            break
        time.sleep(0.1)
        waited += 1

    if not os.path.exists(olaylar_path):
        print(tr("event_file_not_found"))
        return

    with open(olaylar_path, "r", encoding="utf-8") as f:
        try:
            while True:
                line = f.readline()
                if line:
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
                                    extract_file_path(params)
                                    or extract_command(params)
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
                    if not _is_izle_active(task_dir, etiket):
                        break
                    time.sleep(0.2)
        except KeyboardInterrupt:
            print(tr("watching_stopped"))


def cmd_iptal(args: argparse.Namespace) -> None:
    etiket = args.etiket
    state_root = get_state_root()
    task_dir = require_task_dir(etiket, state_root)
    if not os.path.exists(task_dir):
        print(tr("err_task_not_found", etiket=etiket), file=sys.stderr)
        sys.exit(1)

    meta = load_meta(task_dir)
    if not meta:
        print(tr("err_meta_read", etiket=etiket), file=sys.stderr)
        sys.exit(1)

    if meta.get("durum") != "calisiyor" or not gorev_canli(meta):
        print(
            tr(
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
    save_meta(task_dir, meta)

    # SIGTERM gönder (önce agy süreç grubu, sonra bekçi)
    if pid and is_pid_alive(pid):
        try:
            pgid = os.getpgid(pid)
            os.killpg(pgid, signal.SIGTERM)
        except Exception:
            try:
                os.kill(pid, signal.SIGTERM)
            except Exception:
                pass

    if bekci_pid and is_pid_alive(bekci_pid):
        try:
            os.kill(bekci_pid, signal.SIGTERM)
        except Exception:
            pass

    # 5 saniye boyunca sonlanmayı bekle
    start_t = time.time()
    while time.time() - start_t < 5.0:
        pid_alive = bool(pid and is_pid_alive(pid))
        bekci_alive = bool(bekci_pid and is_pid_alive(bekci_pid))
        if not pid_alive and not bekci_alive:
            break
        time.sleep(0.2)
    else:
        # Hala canlıysa SIGKILL
        if pid and is_pid_alive(pid):
            try:
                pgid = os.getpgid(pid)
                os.killpg(pgid, signal.SIGKILL)
            except Exception:
                try:
                    os.kill(pid, signal.SIGKILL)
                except Exception:
                    pass
        if bekci_pid and is_pid_alive(bekci_pid):
            try:
                os.kill(bekci_pid, signal.SIGKILL)
            except Exception:
                pass

    # Bekçi, ölmeden önce kendi sözlüğüyle "calisiyor" yazmış olabilir; iptali kalıcı yap.
    final_meta = load_meta(task_dir) or meta
    if final_meta.get("durum") != "iptal":
        final_meta["durum"] = "iptal"
        save_meta(task_dir, final_meta)
    baton_kopru.sorulari_iptal_et(
        baton_kopru.get_kopru_db_path(state_root), etiket
    )
    print(tr("task_cancelled", etiket=etiket))


def cmd_temizle(args: argparse.Namespace) -> None:
    gun = args.gun
    state_root = get_state_root()
    if not os.path.exists(state_root):
        print(tr("no_tasks_to_clean"))
        return

    now = time.time()
    cutoff = now - (gun * 86400)
    cleaned = 0
    for entry in os.listdir(state_root):
        tdir = os.path.join(state_root, entry)
        if not os.path.isdir(tdir):
            continue
        meta = load_meta(tdir)
        if meta is None:
            continue
        if meta.get("durum") == "calisiyor" and gorev_canli(meta):
            continue

        try:
            mtime = os.path.getmtime(tdir)
            if mtime < cutoff:
                shutil.rmtree(tdir)
                print(tr("task_deleted", entry=entry))
                cleaned += 1
        except Exception:
            pass
    print(tr("tasks_cleaned", cleaned=cleaned))
    kopru_db = baton_kopru.get_kopru_db_path(state_root)
    db_cleaned = baton_kopru.kopru_temizle(kopru_db, gun=gun)
    if db_cleaned["mesaj"] or db_cleaned["soru"]:
        print(
            tr(
                "bridge_cleaned",
                mesaj=db_cleaned["mesaj"],
                soru=db_cleaned["soru"],
            )
        )


def cmd_izin_kontrol(args: argparse.Namespace) -> None:
    settings_path = get_settings_path()
    yaz_list = [
        os.path.abspath(os.path.expanduser(p)) for p in (args.yaz or [])
    ]
    komut_list = [c.strip() for c in (args.komut or []) if c.strip()]

    missing = check_permissions(yaz_list, komut_list, settings_path)
    if missing:
        if getattr(args, "izin_ekle", False):
            try:
                bak = add_permissions(missing, settings_path)
            except ValueError as e:
                print(str(e), file=sys.stderr)
                sys.exit(1)
            print(tr("permissions_added", bak=bak))
            for r in missing:
                print(f"  + {r}")
            sys.exit(0)
        else:
            print(
                tr("missing_permissions_detected"),
                file=sys.stderr,
            )
            for r in missing:
                print(f"  {r}", file=sys.stderr)
            sys.exit(2)
    else:
        print(tr("all_permissions_present"))
        sys.exit(0)


def cmd_modeller(args: argparse.Namespace) -> None:
    """Kullanılabilir modelleri, Gemini ailelerini ve takma adları listeler."""
    catalog = load_catalog(refresh=bool(getattr(args, "yenile", False)))
    models = catalog["models"]
    kaynak = catalog["kaynak"]

    fams = families(models)
    aliases = build_aliases(models)
    orchs = orchestrators(models)
    orch_aliases = build_orchestrator_aliases(models)
    orch_aliases_by_id: dict[str, list[str]] = {}
    for alias_name, target_id in orch_aliases.items():
        orch_aliases_by_id.setdefault(target_id, []).append(alias_name)
    varsayilan_id = default_model(models=models)
    m_def = GEMINI_MODEL_RE.fullmatch(varsayilan_id)
    varsayilan_aile = m_def.group(2) if m_def else None

    ordered_family_names = [a for a in PREFERRED_FAMILIES if a in fams] + [
        a for a in fams if a not in PREFERRED_FAMILIES
    ]

    if getattr(args, "json", False):
        aileler_json: dict[str, dict[str, Any]] = {}
        for aile in ordered_family_names:
            info = fams[aile]
            aileler_json[aile] = {
                "surum": ".".join(str(x) for x in info["surum"]),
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

    kaynak_label = tr(f"models_source_{kaynak}")
    varsayilan_disp = (
        f"{varsayilan_id} ({varsayilan_aile})"
        if varsayilan_aile
        else varsayilan_id
    )
    print(
        tr(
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
    print(tr("models_gemini_families"))
    if ordered_family_names:
        for aile in ordered_family_names:
            info = fams[aile]
            surum_str = ".".join(str(x) for x in info["surum"])
            is_def_fam = (
                varsayilan_aile == aile
                and varsayilan_id in info["seviyeler"].values()
            )
            fam_suffix = f" * {tr('models_default_tag')}" if is_def_fam else ""
            print(f"  {aile} (v{surum_str}){fam_suffix}")
            for lvl in LEVEL_ORDER:
                mid = info["seviyeler"].get(lvl)
                if not mid:
                    continue
                al_list = aliases_by_id.get(mid, [])
                al_str = f"  [{', '.join(al_list)}]" if al_list else ""
                mark = " *" if mid == varsayilan_id else ""
                print(f"    {lvl:<6}  {mid}{al_str}{mark}")
    else:
        print(tr("models_none_gemini"))

    orch_ids = {o["id"] for o in orchs}
    if orchs:
        print()
        print(tr("models_orchestrators"))
        for o in orchs:
            al_list = orch_aliases_by_id.get(o["id"], [])
            al_str = f"  [{', '.join(al_list)}]" if al_list else ""
            mark = (
                f" * {tr('models_default_tag')}"
                if o["id"] == varsayilan_id
                else ""
            )
            print(f"  {o['id']}  ({o['ad']}){al_str}{mark}")

    other_gemini = [
        m
        for m in models
        if m["id"].startswith("gemini-")
        and not GEMINI_MODEL_RE.fullmatch(m["id"])
        and m["id"] not in orch_ids
    ]
    if other_gemini:
        print()
        print(tr("models_other_gemini"))
        for m in other_gemini:
            mark = (
                f" * {tr('models_default_tag')}"
                if m["id"] == varsayilan_id
                else ""
            )
            print(f"  {m['id']}  ({m['ad']}){mark}")

    non_gemini = [m for m in models if not m["id"].startswith("gemini-")]
    if non_gemini:
        print()
        print(tr("models_non_gemini", adet=len(non_gemini)))
        names = [
            f"{m['id']} *" if m["id"] == varsayilan_id else m["id"]
            for m in non_gemini
        ]
        print("  " + ", ".join(names))


def cmd_yanitla(args: argparse.Namespace) -> None:
    """Çalışan görevden gelen canlı soruyu yanıtlar."""
    state_root = get_state_root()
    etiket = args.etiket
    require_task_dir(etiket, state_root)
    db_path = baton_kopru.get_kopru_db_path(state_root)
    sonuc = baton_kopru.soru_yanitla(
        db_path,
        yanit=args.mesaj,
        soru_id=getattr(args, "soru_id", "") or "",
        etiket=etiket,
        yanitlayan="claude",
    )
    if sonuc is None:
        print(tr("err_no_pending_question", etiket=etiket), file=sys.stderr)
        sys.exit(1)
    print(tr("answer_sent", etiket=etiket, soru_id=sonuc["id"]))


def cmd_mesaj(args: argparse.Namespace) -> None:
    """Ortak mesaj otobüsü (gonder / oku)."""
    state_root = get_state_root()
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
            tr(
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
            print(tr("no_messages"))
            return
        for it in items:
            konu_ek = f" [{it['konu']}]" if it["konu"] else ""
            print(
                f"#{it['id']} {it['zaman']} ({it['kanal']}) "
                f"{it['gonderen']} -> {it['alici']}{konu_ek}: {it['icerik']}"
            )


def cmd_pano(args: argparse.Namespace) -> None:
    """Ortak koordinasyon panosu (yaz / oku)."""
    state_root = get_state_root()
    db_path = baton_kopru.get_kopru_db_path(state_root)
    sub = args.pano_command
    if sub in ("yaz", "set"):
        try:
            res = baton_kopru.pano_yaz(
                db_path,
                anahtar=args.anahtar,
                deger=args.deger,
                yazar=getattr(args, "yazar", "") or "claude",
            )
        except ValueError as e:
            print(str(e), file=sys.stderr)
            sys.exit(1)
        print(tr("board_written", anahtar=res["anahtar"]))
    elif sub in ("oku", "get"):
        items = baton_kopru.pano_oku(
            db_path, anahtar=getattr(args, "anahtar", "") or ""
        )
        if getattr(args, "json", False):
            print(json.dumps(items, indent=2, ensure_ascii=False))
            return
        if not items:
            print(tr("board_empty"))
            return
        for it in items:
            print(f"{it['anahtar']} ({it['yazar']}, {it['guncelleme']}): {it['deger']}")


def cmd_claude(args: argparse.Namespace) -> None:
    """Ters yön: başsız salt-okunur Claude danışmanlığı (Gemini -> Claude)."""
    state_root = get_state_root()
    db_path = baton_kopru.get_kopru_db_path(state_root)
    sonuc = baton_kopru.claude_danis_calistir(
        soru=args.mesaj,
        baglam=getattr(args, "baglam", "") or "",
        calisma_dizini=getattr(args, "dizin", "") or "",
        model=getattr(args, "model", "") or "",
        effort=getattr(args, "effort", "") or "",
        oturum_id=getattr(args, "oturum_id", "") or "",
        zaman_asimi=float(
            getattr(args, "zaman_asimi", None)
            or baton_kopru.DEFAULT_CLAUDE_TIMEOUT
        ),
        db_path=db_path,
    )
    if getattr(args, "json", False):
        print(json.dumps(sonuc, indent=2, ensure_ascii=False))
        sys.exit(0 if sonuc.get("basarili") else 1)
    if not sonuc.get("basarili"):
        print(sonuc.get("hata") or "Hata", file=sys.stderr)
        sys.exit(1)
    print(sonuc.get("yanit") or "")


def _has_mcp_server(config_path: str, server_name: str = "baton") -> bool:
    """JSON MCP yapılandırma dosyasında belirtilen sunucunun tanımlı olup olmadığını denetler."""
    if not os.path.isfile(config_path):
        return False
    try:
        with open(config_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            return False
        servers = data.get("mcpServers")
        return isinstance(servers, dict) and server_name in servers
    except Exception:
        return False


def run_doktor_checks(state_root: str, settings_path: str) -> dict[str, Any]:
    """Kurulum, izin, önbellek ve MCP köprü sağlığını hızlı ve çevrimdışı denetler."""
    py_ok = sys.version_info >= (3, 10)
    py_ver = f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"

    agy_bin = get_agy_binary()
    agy_path = shutil.which(agy_bin) if agy_bin else None
    cache_path = os.path.join(state_root, MODELS_CACHE_FILENAME)
    cache_data = _read_models_cache(cache_path)
    model_count = len(cache_data["models"]) if cache_data else 0

    claude_bin = baton_kopru.get_claude_binary()
    claude_path = shutil.which(claude_bin) if claude_bin else None

    settings_exists = os.path.isfile(settings_path)
    settings_valid = True
    allow_count = 0
    settings_err = ""
    if settings_exists:
        try:
            with open(settings_path, "r", encoding="utf-8") as f:
                loaded = json.load(f)
            if not isinstance(loaded, dict):
                settings_valid = False
                settings_err = "root is not an object"
            else:
                allow = loaded.get("permissions", {}).get("allow", [])
                allow_count = len(allow) if isinstance(allow, list) else 0
        except Exception as e:
            settings_valid = False
            settings_err = str(e)

    kopru_db = baton_kopru.get_kopru_db_path(state_root)
    db_exists = os.path.isfile(kopru_db)
    pending_q = 0
    unread_m = 0
    if db_exists:
        try:
            pending_q = len(baton_kopru.bekleyen_sorulari_getir(kopru_db))
            unread_m = len(
                baton_kopru.mesajlari_oku(
                    kopru_db,
                    sadece_okunmamis=True,
                    limit=200,
                    okundu_isaretle=False,
                )
            )
        except Exception:
            pass

    home = os.path.expanduser("~")
    agy_mcp_paths = [
        os.path.join(home, ".gemini", "antigravity-cli", "mcp_config.json"),
        os.path.join(home, ".gemini", "config", "mcp_config.json"),
    ]
    mcp_agy_ok = any(_has_mcp_server(p, "baton") for p in agy_mcp_paths)
    claude_cfg = os.path.join(home, ".claude.json")
    mcp_claude_ok = _has_mcp_server(claude_cfg, "baton")

    core_ok = bool(py_ok and agy_path and settings_valid)
    return {
        "ok": core_ok,
        "python": {"ok": py_ok, "version": py_ver},
        "agy": {
            "ok": bool(agy_path),
            "path": agy_path,
            "cached_models": model_count,
        },
        "claude": {"ok": bool(claude_path), "path": claude_path},
        "settings": {
            "ok": settings_valid,
            "exists": settings_exists,
            "path": settings_path,
            "allow_rules": allow_count,
            "error": settings_err or None,
        },
        "kopru_db": {
            "exists": db_exists,
            "path": kopru_db,
            "pending_questions": pending_q,
            "unread_messages": unread_m,
        },
        "mcp_agy": {
            "ok": mcp_agy_ok,
            "hint": "agy mcp add baton -- baton mcp --rol gemini",
        },
        "mcp_claude": {
            "ok": mcp_claude_ok,
            "hint": "claude mcp add -s user baton -- baton mcp --rol claude",
        },
    }


def cmd_doktor(args: argparse.Namespace) -> None:
    """Kurulum, izin, önbellek ve MCP köprü sağlığını raporlar."""
    state_root = get_state_root()
    settings_path = get_settings_path()
    report = run_doktor_checks(state_root, settings_path)
    if getattr(args, "json", False):
        print(json.dumps(report, indent=2, ensure_ascii=False))
        sys.exit(0 if report["ok"] else 1)

    is_en = get_lang() == "en"
    mark = lambda ok: "OK" if ok else "MISSING" if is_en else "EKSİK"

    print(f"[{'OK' if report['python']['ok'] else 'ERR'}] python: {report['python']['version']}")
    agy_info = report["agy"]
    agy_tail = agy_info["path"] or (get_agy_binary() + " not found")
    print(f"[{mark(agy_info['ok'])}] agy: {agy_tail} (cache: {agy_info['cached_models']})")
    cl_info = report["claude"]
    print(f"[{mark(cl_info['ok'])}] claude: {cl_info['path'] or 'not found'}")
    st_info = report["settings"]
    if st_info["ok"]:
        st_lbl = "OK"
        st_detail = f"{st_info['path']} ({st_info['allow_rules']} allow rules)" if is_en else f"{st_info['path']} ({st_info['allow_rules']} izin kuralı)"
    else:
        st_lbl = "ERR"
        st_detail = f"{st_info['path']} (invalid JSON: {st_info['error']})"
    print(f"[{st_lbl}] settings: {st_detail}")
    db_info = report["kopru_db"]
    if is_en:
        print(
            f"[{'OK' if db_info['exists'] else 'NEW'}] kopru_db: {db_info['path']} "
            f"(pending questions: {db_info['pending_questions']}, unread: {db_info['unread_messages']})"
        )
    else:
        print(
            f"[{'OK' if db_info['exists'] else 'YENİ'}] kopru_db: {db_info['path']} "
            f"(bekleyen soru: {db_info['pending_questions']}, okunmamış mesaj: {db_info['unread_messages']})"
        )
    for key in ("mcp_agy", "mcp_claude"):
        info = report[key]
        if info["ok"]:
            print(f"[OK] {key}: registered" if is_en else f"[OK] {key}: kayıtlı")
        else:
            print(f"[{'OPT' if is_en else 'OPS'}] {key}: -> {info['hint']}")
    sys.exit(0 if report["ok"] else 1)


def cmd_mcp(args: argparse.Namespace) -> None:
    """Stdio JSON-RPC 2.0 MCP sunucusunu başlatır."""
    state_root = get_state_root()
    db_path = baton_kopru.get_kopru_db_path(state_root)
    baton_kopru.run_mcp_server(
        db_path=db_path,
        rol=getattr(args, "rol", "hepsi") or "hepsi",
        etiket=getattr(args, "etiket", "") or "",
        state_root=state_root,
    )


# ---------------------------------------------------------------------------
# Ana Giriş Noktası
# ---------------------------------------------------------------------------
def main() -> None:
    parser = argparse.ArgumentParser(
        description=tr("help_desc"), prog="baton"
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    # 1. baslat
    p_baslat = subparsers.add_parser(
        "baslat",
        aliases=["start"],
        help=tr("help_cmd_baslat"),
        description=tr("help_cmd_baslat"),
    )
    p_baslat.add_argument("etiket", help=tr("help_arg_etiket"))
    g_input = p_baslat.add_mutually_exclusive_group(required=True)
    g_input.add_argument(
        "-g",
        "--gorev-dosyalari",
        "--task-files",
        action="extend",
        nargs="+",
        help=tr("help_arg_gorev_dosyalari"),
    )
    g_input.add_argument(
        "-m", "--mesaj", "--message", help=tr("help_arg_mesaj")
    )
    p_baslat.add_argument(
        "--model",
        default=None,
        help=tr("help_arg_model"),
    )
    p_baslat.add_argument(
        "--orkestra",
        "--orchestrate",
        dest="orkestra",
        action="store_true",
        help=tr("help_arg_orkestra"),
    )
    p_baslat.add_argument(
        "--effort",
        choices=["low", "medium", "high", "xhigh", "max"],
        help=tr("help_arg_effort"),
    )
    p_baslat.add_argument(
        "--yaz",
        "--write",
        action="append",
        default=[],
        help=tr("help_arg_yaz"),
    )
    p_baslat.add_argument(
        "--oku",
        "--read",
        action="append",
        default=[],
        help=tr("help_arg_oku"),
    )
    p_baslat.add_argument(
        "--komut",
        "--allow-cmd",
        action="append",
        default=[],
        help=tr("help_arg_komut"),
    )
    p_baslat.add_argument(
        "--sure", "--max-time", help=tr("help_arg_sure")
    )
    p_baslat.add_argument(
        "--sandbox", action="store_true", help=tr("help_arg_sandbox")
    )
    p_baslat.add_argument(
        "--izin-ekle",
        "--add-perms",
        action="store_true",
        help=tr("help_arg_izin_ekle"),
    )
    p_baslat.add_argument(
        "--gecici-izin",
        "--session-perms",
        dest="gecici_izin",
        action="store_true",
        help=tr("help_arg_gecici_izin"),
    )
    p_baslat.add_argument(
        "--serbest-cikti",
        "--freeform",
        dest="serbest_cikti",
        action="store_true",
        help=tr("help_arg_serbest_cikti"),
    )
    p_baslat.add_argument(
        "--kopru",
        "--bridge",
        dest="kopru",
        action="store_true",
        help=tr("help_arg_kopru"),
    )
    p_baslat.add_argument(
        "--kopru-yok",
        "--no-bridge",
        dest="kopru_yok",
        action="store_true",
        help=tr("help_arg_kopru_yok"),
    )
    p_baslat.add_argument(
        "--bekle", "--wait", action="store_true", help=tr("help_arg_bekle")
    )

    # 2. devam
    p_devam = subparsers.add_parser(
        "devam",
        aliases=["continue"],
        help=tr("help_cmd_devam"),
        description=tr("help_cmd_devam"),
    )
    p_devam.add_argument("etiket", help=tr("help_arg_etiket"))
    p_devam.add_argument(
        "-m",
        "--mesaj",
        "--message",
        required=True,
        help=tr("help_arg_takip_mesaj"),
    )
    p_devam.add_argument(
        "--bekle", "--wait", action="store_true", help=tr("help_arg_bekle")
    )

    # 3. durum
    p_durum = subparsers.add_parser(
        "durum",
        aliases=["status"],
        help=tr("help_cmd_durum"),
        description=tr("help_cmd_durum"),
    )
    p_durum.add_argument("etiket", nargs="?", help=tr("help_arg_etiket"))
    p_durum.add_argument(
        "--json", action="store_true", help=tr("help_arg_json")
    )

    # 4. bekle
    p_bekle = subparsers.add_parser(
        "bekle",
        aliases=["wait"],
        help=tr("help_cmd_bekle"),
        description=tr("help_cmd_bekle"),
    )
    p_bekle.add_argument(
        "etiketler", nargs="*", help=tr("help_arg_etiketler")
    )
    p_bekle.add_argument(
        "--zaman-asimi",
        "--timeout",
        type=float,
        help=tr("help_arg_zaman_asimi"),
    )

    # 5. rapor
    p_rapor = subparsers.add_parser(
        "rapor",
        aliases=["report"],
        help=tr("help_cmd_rapor"),
        description=tr("help_cmd_rapor"),
    )
    p_rapor.add_argument("etiket", help=tr("help_arg_etiket"))
    p_rapor.add_argument(
        "--ham", "--raw", action="store_true", help=tr("help_arg_ham")
    )
    p_rapor.add_argument(
        "--json", action="store_true", help=tr("help_arg_json")
    )

    # 6. izle
    p_izle = subparsers.add_parser(
        "izle",
        aliases=["watch"],
        help=tr("help_cmd_izle"),
        description=tr("help_cmd_izle"),
    )
    p_izle.add_argument("etiket", help=tr("help_arg_etiket"))

    # 7. iptal
    p_iptal = subparsers.add_parser(
        "iptal",
        aliases=["cancel"],
        help=tr("help_cmd_iptal"),
        description=tr("help_cmd_iptal"),
    )
    p_iptal.add_argument("etiket", help=tr("help_arg_etiket"))

    # 8. temizle
    p_temizle = subparsers.add_parser(
        "temizle",
        aliases=["clean"],
        help=tr("help_cmd_temizle"),
        description=tr("help_cmd_temizle"),
    )
    p_temizle.add_argument(
        "--gun",
        "--days",
        type=int,
        default=7,
        help=tr("help_arg_gun"),
    )

    # 9. izin
    p_izin = subparsers.add_parser(
        "izin",
        aliases=["perms"],
        help=tr("help_cmd_izin"),
        description=tr("help_cmd_izin"),
    )
    izin_sub = p_izin.add_subparsers(dest="izin_command", required=True)
    p_izin_kontrol = izin_sub.add_parser(
        "kontrol",
        aliases=["check"],
        help=tr("help_cmd_izin_kontrol"),
        description=tr("help_cmd_izin_kontrol"),
    )
    p_izin_kontrol.add_argument(
        "--yaz",
        "--write",
        action="append",
        default=[],
        help=tr("help_arg_izin_yaz"),
    )
    p_izin_kontrol.add_argument(
        "--komut",
        "--allow-cmd",
        action="append",
        default=[],
        help=tr("help_arg_izin_komut"),
    )
    p_izin_kontrol.add_argument(
        "--izin-ekle",
        "--add-perms",
        action="store_true",
        help=tr("help_arg_izin_ekle_kisa"),
    )

    # 10. dogrula
    p_dogrula = subparsers.add_parser(
        "dogrula",
        aliases=["verify"],
        help=tr("help_cmd_dogrula"),
        description=tr("help_cmd_dogrula"),
    )
    p_dogrula.add_argument("etiket", help=tr("help_arg_etiket"))
    p_dogrula.add_argument(
        "--test", required=True, help=tr("help_arg_test")
    )
    p_dogrula.add_argument(
        "--tur",
        "--rounds",
        type=int,
        default=3,
        help=tr("help_arg_tur"),
    )
    p_dogrula.add_argument(
        "--cwd", help=tr("help_arg_cwd")
    )
    p_dogrula.add_argument(
        "--zaman-asimi",
        "--timeout",
        type=float,
        help=tr("help_arg_dogrula_zaman_asimi"),
    )

    # 11. modeller
    p_modeller = subparsers.add_parser(
        "modeller",
        aliases=["models"],
        help=tr("help_cmd_modeller"),
        description=tr("help_cmd_modeller"),
    )
    p_modeller.add_argument(
        "--yenile",
        "--refresh",
        action="store_true",
        help=tr("help_arg_yenile"),
    )
    p_modeller.add_argument(
        "--json", action="store_true", help=tr("help_arg_json")
    )

    # 12. yanitla
    p_yanitla = subparsers.add_parser(
        "yanitla",
        aliases=["answer", "reply"],
        help=tr("help_cmd_yanitla"),
        description=tr("help_cmd_yanitla"),
    )
    p_yanitla.add_argument("etiket", help=tr("help_arg_etiket"))
    p_yanitla.add_argument(
        "-m", "--mesaj", "--message", required=True, help=tr("help_arg_mesaj")
    )
    p_yanitla.add_argument(
        "--soru-id", "--question-id", dest="soru_id", default=""
    )

    # 13. mesaj
    p_mesaj = subparsers.add_parser(
        "mesaj",
        aliases=["msg"],
        help=tr("help_cmd_mesaj"),
        description=tr("help_cmd_mesaj"),
    )
    mesaj_sub = p_mesaj.add_subparsers(dest="mesaj_command", required=True)
    p_mesaj_gonder = mesaj_sub.add_parser(
        "gonder",
        aliases=["send"],
        help=tr("help_cmd_mesaj_gonder"),
        description=tr("help_cmd_mesaj_gonder"),
    )
    p_mesaj_gonder.add_argument("--alici", "--to", dest="alici", required=True)
    p_mesaj_gonder.add_argument(
        "-m", "--mesaj", "--message", required=True, help=tr("help_arg_mesaj")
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
        help=tr("help_cmd_mesaj_oku"),
        description=tr("help_cmd_mesaj_oku"),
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
        "--json", action="store_true", help=tr("help_arg_json")
    )

    # 14. pano
    p_pano = subparsers.add_parser(
        "pano",
        aliases=["board"],
        help=tr("help_cmd_pano"),
        description=tr("help_cmd_pano"),
    )
    pano_sub = p_pano.add_subparsers(dest="pano_command", required=True)
    p_pano_yaz = pano_sub.add_parser(
        "yaz",
        aliases=["set"],
        help=tr("help_cmd_pano_yaz"),
        description=tr("help_cmd_pano_yaz"),
    )
    p_pano_yaz.add_argument("anahtar")
    p_pano_yaz.add_argument("deger")
    p_pano_yaz.add_argument("--yazar", "--author", dest="yazar", default="claude")

    p_pano_oku = pano_sub.add_parser(
        "oku",
        aliases=["get"],
        help=tr("help_cmd_pano_oku"),
        description=tr("help_cmd_pano_oku"),
    )
    p_pano_oku.add_argument("anahtar", nargs="?", default="")
    p_pano_oku.add_argument(
        "--json", action="store_true", help=tr("help_arg_json")
    )

    # 15. claude (ters yön salt-okunur danışmanlık)
    p_claude = subparsers.add_parser(
        "claude",
        help=tr("help_cmd_claude"),
        description=tr("help_cmd_claude"),
    )
    p_claude.add_argument(
        "-m", "--mesaj", "--message", required=True, help=tr("help_arg_mesaj")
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
        "--json", action="store_true", help=tr("help_arg_json")
    )

    # 16. mcp (stdio MCP sunucusu)
    p_mcp = subparsers.add_parser(
        "mcp",
        help=tr("help_cmd_mcp"),
        description=tr("help_cmd_mcp"),
    )
    p_mcp.add_argument(
        "--rol",
        "--role",
        dest="rol",
        choices=["gemini", "claude", "hepsi"],
        default="hepsi",
    )
    p_mcp.add_argument("--etiket", "--tag", dest="etiket", default="")

    # 17. doktor
    p_doktor = subparsers.add_parser(
        "doktor",
        aliases=["doctor"],
        help=tr("help_cmd_doktor"),
        description=tr("help_cmd_doktor"),
    )
    p_doktor.add_argument(
        "--json", action="store_true", help=tr("help_arg_json")
    )

    # Dahili bekçi
    p_bekci = subparsers.add_parser("_bekci", help=argparse.SUPPRESS)
    p_bekci.add_argument("etiket", help=tr("help_arg_etiket"))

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
        "izle": cmd_izle,
        "watch": cmd_izle,
        "iptal": cmd_iptal,
        "cancel": cmd_iptal,
        "temizle": cmd_temizle,
        "clean": cmd_temizle,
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
        "doktor": cmd_doktor,
        "doctor": cmd_doktor,
    }
    if args.command in command_handlers:
        command_handlers[args.command](args)
    elif args.command in ("izin", "perms"):
        if args.izin_command in ("kontrol", "check"):
            cmd_izin_kontrol(args)
    elif args.command == "_bekci":
        run_bekci(args.etiket)


if __name__ == "__main__":
    main()
