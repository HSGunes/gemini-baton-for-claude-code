"""Dynamic model catalog discovery, caching, and alias resolution."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from typing import Any

from baton import _platform, mesajlar, ortam

# Kalite sırası elle belirlenir, isimden tahmin edilmez.
PREFERRED_FAMILIES: list[str] = [
    "neon",
    "carbon",
    "hydrogen",
    "helium",
    "argon",
    "flash",
]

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
    r"^gemini-(?:(\d+(?:\.\d+)*)-)?([a-z][a-z0-9]*)-(xhigh|high|medium|low)$"
)
ORCHESTRATOR_RE = re.compile(
    r"^gemini-pro-orchestrator(?:-([a-z0-9][a-z0-9.-]*))?$"
)
_ORCH_PAREN_RE = re.compile(r"\(([A-Za-z0-9][A-Za-z0-9._ -]*)\)\s*$")
_ANSI_ESCAPE_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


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
            [*_platform.resolve_exec_cmd(ortam.get_agy_binary()), "models"],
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


def _parse_version_tuple(version_str: str | None) -> tuple[int, ...]:
    """Sürüm dizesini sayısal karşılaştırma için tamsayı demetine çevirir."""
    if not version_str:
        return ()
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
        if "xhigh" in seviyeler:
            aliases[f"{aile}-xhigh"] = seviyeler["xhigh"]
        if "high" in seviyeler:
            aliases[f"{aile}-high"] = seviyeler["high"]
        if "medium" in seviyeler:
            aliases[f"{aile}-orta"] = seviyeler["medium"]
            aliases[f"{aile}-medium"] = seviyeler["medium"]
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


def cached_catalog_models(
    state_root: str | None = None,
) -> list[dict[str, str]] | None:
    """Yerel önbellekteki model listesini agy çağırmadan okur; yoksa None döner."""
    root = state_root or ortam.get_state_root()
    cache_path = os.path.join(root, MODELS_CACHE_FILENAME)
    data = _read_models_cache(cache_path)
    if not data:
        return None
    return [dict(m) for m in data["models"]]


def load_catalog(refresh: bool = False) -> dict[str, Any]:
    """Model kataloğunu yükler (taze önbellek -> agy -> bayat önbellek -> yerleşik)."""
    state_root = ortam.get_state_root()
    agy_bin = ortam.get_agy_binary()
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
                print(
                    mesajlar.tr("hint_new_family", aile=added[0]),
                    file=sys.stderr,
                )
            elif len(added) > 1:
                print(
                    mesajlar.tr(
                        "hint_new_families",
                        aileler=", ".join(added),
                        ornek=added[0],
                    ),
                    file=sys.stderr,
                )

        cache_payload = {"fetched_at": fetched_now, "models": fetched}
        try:
            ortam._atomic_write_json(
                state_root, MODELS_CACHE_FILENAME, cache_payload
            )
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


def _model_version_tuple(model_id: str) -> tuple[int, ...]:
    """Model kimliğinden sayısal sürüm demetini çıkarır (yoksa boş demet)."""
    match = GEMINI_MODEL_RE.fullmatch(model_id)
    if not match:
        return ()
    return _parse_version_tuple(match.group(1))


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
    if models is None:
        models = load_catalog()["models"]
    orch_aliases = build_orchestrator_aliases(models)
    if cleaned in orch_aliases:
        return orch_aliases[cleaned]
    dynamic = build_aliases(models)
    if cleaned in LEGACY_ALIASES:
        legacy_target = LEGACY_ALIASES[cleaned]
        if cleaned in dynamic:
            dyn_target = dynamic[cleaned]
            if _model_version_tuple(dyn_target) > _model_version_tuple(
                legacy_target
            ):
                return dyn_target
        if prefer_existing_for_legacy:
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
