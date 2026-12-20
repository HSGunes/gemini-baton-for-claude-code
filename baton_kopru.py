#!/usr/bin/env python3
"""
baton_kopru - Claude ve Gemini (agy) arasında iki yönlü haberleşme katmanı.

Özellikler (Python 3.10+, yalnızca standart kütüphane):
- SQLite (WAL) tabanlı ortak mesaj otobüsü (mesajlar), ortak pano (pano) ve
  canlı soru-cevap kuyruğu (sorular).
- Sıfır bağımlılıklı stdio JSON-RPC 2.0 MCP sunucusu (`baton mcp`).
- Görev kapsamlı agy eklenti üreticisi (`.agents/plugins/baton/`).
- Derinlik ve salt-okunur korumalı ters yön (`claude -p --permission-mode plan`).
"""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timedelta
import io
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import time
from typing import Any, Iterator
import uuid

DEFAULT_MAX_SORU = 8
DEFAULT_SORU_TIMEOUT = 180.0
DEFAULT_CLAUDE_TIMEOUT = 120.0
DEFAULT_MAX_DEPTH = 1
MAX_MCP_CONTENT_LENGTH = 10_000_000
_INITIALIZED_DBS: set[tuple[str, int]] = set()


def _now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def get_lang() -> str:
    return "en" if os.environ.get("AJAN_DIL", "").strip().lower() == "en" else "tr"


def get_depth() -> int:
    raw = os.environ.get("BATON_DEPTH", "0").strip()
    try:
        return max(0, int(raw))
    except ValueError:
        return 0


def get_max_depth() -> int:
    raw = os.environ.get("BATON_MAX_DEPTH", str(DEFAULT_MAX_DEPTH)).strip()
    try:
        return max(1, int(raw))
    except ValueError:
        return DEFAULT_MAX_DEPTH


def get_max_soru() -> int:
    raw = os.environ.get("BATON_MAX_SORU", str(DEFAULT_MAX_SORU)).strip()
    try:
        return max(1, int(raw))
    except ValueError:
        return DEFAULT_MAX_SORU


def get_default_soru_timeout() -> float:
    raw = os.environ.get(
        "BATON_SORU_ZAMAN_ASIMI", str(DEFAULT_SORU_TIMEOUT)
    ).strip()
    try:
        return max(0.5, min(600.0, float(raw)))
    except ValueError:
        return DEFAULT_SORU_TIMEOUT


def get_kopru_db_path(state_root: str | None = None) -> str:
    """Paylaşımlı köprü SQLite veritabanı yolunu döner."""
    env_db = os.environ.get("AJAN_KOPRU_DB", "").strip()
    if env_db:
        return os.path.abspath(os.path.expanduser(env_db))
    if state_root:
        root = os.path.abspath(os.path.expanduser(state_root))
    elif "AJAN_DIZIN" in os.environ:
        root = os.path.abspath(os.path.expanduser(os.environ["AJAN_DIZIN"]))
    else:
        xdg = os.environ.get("XDG_STATE_HOME")
        if xdg:
            root = os.path.abspath(os.path.join(os.path.expanduser(xdg), "ajan"))
        else:
            root = os.path.abspath(os.path.expanduser("~/.local/state/ajan"))
    return os.path.join(root, "kopru.db")


_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS mesajlar (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kanal TEXT NOT NULL,
    gonderen TEXT NOT NULL,
    alici TEXT NOT NULL,
    konu TEXT NOT NULL DEFAULT '',
    icerik TEXT NOT NULL,
    okundu INTEGER NOT NULL DEFAULT 0,
    zaman TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_mesajlar_alici_okundu
    ON mesajlar (alici, okundu, id);
CREATE INDEX IF NOT EXISTS idx_mesajlar_kanal
    ON mesajlar (kanal, id);

CREATE TABLE IF NOT EXISTS mesaj_okuma (
    mesaj_id INTEGER NOT NULL,
    okuyucu TEXT NOT NULL,
    PRIMARY KEY (mesaj_id, okuyucu)
);

CREATE TABLE IF NOT EXISTS sorular (
    id TEXT PRIMARY KEY,
    etiket TEXT NOT NULL,
    gonderen TEXT NOT NULL,
    soru TEXT NOT NULL,
    baglam TEXT NOT NULL DEFAULT '',
    durum TEXT NOT NULL,
    yanit TEXT,
    yanitlayan TEXT,
    sorulma_zamani TEXT NOT NULL,
    yanit_zamani TEXT
);
CREATE INDEX IF NOT EXISTS idx_sorular_etiket_durum
    ON sorular (etiket, durum, sorulma_zamani);

CREATE TABLE IF NOT EXISTS pano (
    anahtar TEXT PRIMARY KEY,
    deger TEXT NOT NULL,
    yazar TEXT NOT NULL,
    guncelleme TEXT NOT NULL
);
"""


def _ensure_schema(
    conn: sqlite3.Connection, db_key: tuple[str, int], *, force: bool = False
) -> None:
    if not force and db_key in _INITIALIZED_DBS:
        return
    conn.execute("BEGIN IMMEDIATE")
    try:
        for stmt in _SCHEMA_SQL.split(";"):
            clean = stmt.strip()
            if clean:
                conn.execute(clean)
        conn.execute("COMMIT")
        _INITIALIZED_DBS.add(db_key)
    except Exception:
        try:
            conn.execute("ROLLBACK")
        except sqlite3.Error:
            pass
        raise


@contextmanager
def _db_conn(
    db_path: str, *, write: bool = False
) -> Iterator[sqlite3.Connection]:
    """Her çıkışta bağlantıyı kapatan, busy_timeout/WAL ve BEGIN IMMEDIATE yöneten bağlam."""
    abs_db = os.path.abspath(db_path)
    parent = os.path.dirname(abs_db)
    if parent:
        os.makedirs(parent, exist_ok=True)
    existed = os.path.isfile(abs_db)
    conn = sqlite3.connect(abs_db, timeout=10.0, isolation_level=None)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA busy_timeout=10000")
        conn.execute("PRAGMA journal_mode=WAL")
        st = os.stat(abs_db)
        db_key = (abs_db, st.st_ino)
        _ensure_schema(conn, db_key, force=not existed or st.st_size == 0)
        if write:
            conn.execute("BEGIN IMMEDIATE")
        try:
            yield conn
            if write and conn.in_transaction:
                conn.execute("COMMIT")
        except Exception:
            if write and conn.in_transaction:
                try:
                    conn.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
            raise
    finally:
        conn.close()


def _connect(db_path: str) -> sqlite3.Connection:
    """Geriye dönük uyumluluk için tek seferlik bağlantı açıcı (çağıran kapatmalıdır)."""
    abs_db = os.path.abspath(db_path)
    parent = os.path.dirname(abs_db)
    if parent:
        os.makedirs(parent, exist_ok=True)
    conn = sqlite3.connect(abs_db, timeout=10.0, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=10000")
    conn.execute("PRAGMA journal_mode=WAL")
    st = os.stat(abs_db)
    _ensure_schema(conn, (abs_db, st.st_ino), force=True)
    return conn


def _is_safe_child_dir(state_root: str, tag: str) -> str | None:
    if not tag or tag in (".", "..") or "/" in tag or "\\" in tag:
        return None
    real_root = os.path.realpath(os.path.abspath(state_root))
    candidate = os.path.join(real_root, tag)
    real_cand = os.path.realpath(candidate)
    try:
        if os.path.commonpath([real_root, real_cand]) != real_root:
            return None
    except ValueError:
        return None
    if real_cand == real_root:
        return None
    return real_cand


# ---------------------------------------------------------------------------
# Ortak Mesaj Otobüsü & Pano İşlemleri
# ---------------------------------------------------------------------------
def mesaj_gonder(
    db_path: str,
    gonderen: str,
    alici: str,
    icerik: str,
    kanal: str = "genel",
    konu: str = "",
) -> dict[str, Any]:
    """Ortak mesaj otobüsüne yeni mesaj yazar."""
    zaman = _now_iso()
    kanal_val = (kanal or "genel").strip() or "genel"
    gonderen_val = (gonderen or "bilinmiyor").strip() or "bilinmiyor"
    alici_val = (alici or "hepsi").strip() or "hepsi"
    konu_val = (konu or "").strip()
    icerik_val = str(icerik)

    with _db_conn(db_path, write=True) as conn:
        cur = conn.execute(
            """
            INSERT INTO mesajlar (kanal, gonderen, alici, konu, icerik, okundu, zaman)
            VALUES (?, ?, ?, ?, ?, 0, ?)
            """,
            (kanal_val, gonderen_val, alici_val, konu_val, icerik_val, zaman),
        )
        msg_id = int(cur.lastrowid or 0)

    return {
        "id": msg_id,
        "kanal": kanal_val,
        "gonderen": gonderen_val,
        "alici": alici_val,
        "konu": konu_val,
        "icerik": icerik_val,
        "okundu": False,
        "zaman": zaman,
    }


def mesajlari_oku(
    db_path: str,
    kanal: str = "",
    alici: str | list[str] | tuple[str, ...] = "",
    sadece_okunmamis: bool = True,
    limit: int = 20,
    okundu_isaretle: bool = True,
    okuyucu: str = "",
) -> list[dict[str, Any]]:
    """Ortak mesaj otobüsünden mesajları okur; yayın mesajlarında okuyucu bazlı iz tutar."""
    if not os.path.isfile(db_path):
        return []
    safe_limit = max(1, min(200, int(limit)))
    clauses: list[str] = []
    params: list[Any] = []

    if kanal and kanal.strip():
        clauses.append("kanal = ?")
        params.append(kanal.strip())

    if isinstance(alici, (list, tuple)):
        alici_list = [str(x).strip() for x in alici if str(x).strip()]
    elif isinstance(alici, str) and alici.strip():
        alici_list = [alici.strip()]
    else:
        alici_list = []

    if alici_list:
        unique_alici = list(dict.fromkeys(alici_list))
        placeholders = ",".join("?" for _ in unique_alici)
        clauses.append(f"(alici IN ({placeholders}) OR alici = 'hepsi')")
        params.extend(unique_alici)

    reader = (
        okuyucu.strip()
        if okuyucu and okuyucu.strip()
        else (alici.strip() if isinstance(alici, str) else "")
    )

    if sadece_okunmamis:
        if reader:
            clauses.append(
                "(okundu = 0 AND NOT EXISTS ("
                "SELECT 1 FROM mesaj_okuma mo "
                "WHERE mo.mesaj_id = mesajlar.id AND mo.okuyucu = ?))"
            )
            params.append(reader)
        else:
            clauses.append("okundu = 0")

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    sql = (
        f"SELECT id, kanal, gonderen, alici, konu, icerik, okundu, zaman "
        f"FROM mesajlar {where_sql} ORDER BY id DESC LIMIT ?"
    )
    params.append(safe_limit)

    with _db_conn(db_path, write=okundu_isaretle) as conn:
        rows = conn.execute(sql, params).fetchall()
        items = [
            {
                "id": int(r["id"]),
                "kanal": str(r["kanal"]),
                "gonderen": str(r["gonderen"]),
                "alici": str(r["alici"]),
                "konu": str(r["konu"]),
                "icerik": str(r["icerik"]),
                "okundu": bool(r["okundu"]),
                "zaman": str(r["zaman"]),
            }
            for r in reversed(rows)
        ]
        if okundu_isaretle and items:
            direct_ids: list[int] = []
            read_pairs: list[tuple[int, str]] = []
            for it in items:
                if it["okundu"]:
                    continue
                if not reader or it["alici"] == reader:
                    direct_ids.append(it["id"])
                if reader:
                    read_pairs.append((it["id"], reader))
            if read_pairs:
                conn.executemany(
                    "INSERT OR IGNORE INTO mesaj_okuma (mesaj_id, okuyucu) VALUES (?, ?)",
                    read_pairs,
                )
            if direct_ids:
                placeholders = ",".join("?" for _ in direct_ids)
                conn.execute(
                    f"UPDATE mesajlar SET okundu = 1 WHERE id IN ({placeholders})",
                    direct_ids,
                )
    return items


def pano_yaz(
    db_path: str, anahtar: str, deger: str, yazar: str = "bilinmiyor"
) -> dict[str, Any]:
    """Ortak koordinasyon panosuna anahtar/değer yazar veya günceller."""
    key = anahtar.strip()
    if not key:
        raise ValueError("Anahtar boş olamaz.")
    zaman = _now_iso()
    yazar_val = (yazar or "bilinmiyor").strip() or "bilinmiyor"
    with _db_conn(db_path, write=True) as conn:
        conn.execute(
            """
            INSERT INTO pano (anahtar, deger, yazar, guncelleme)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(anahtar) DO UPDATE SET
                deger = excluded.deger,
                yazar = excluded.yazar,
                guncelleme = excluded.guncelleme
            """,
            (key, str(deger), yazar_val, zaman),
        )
    return {
        "anahtar": key,
        "deger": str(deger),
        "yazar": yazar_val,
        "guncelleme": zaman,
    }


def pano_oku(db_path: str, anahtar: str = "") -> list[dict[str, Any]]:
    """Ortak panodan tek bir anahtarı veya tüm kayıtları okur."""
    if not os.path.isfile(db_path):
        return []
    with _db_conn(db_path) as conn:
        if anahtar and anahtar.strip():
            rows = conn.execute(
                "SELECT anahtar, deger, yazar, guncelleme FROM pano WHERE anahtar = ?",
                (anahtar.strip(),),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT anahtar, deger, yazar, guncelleme FROM pano ORDER BY anahtar ASC"
            ).fetchall()
    return [
        {
            "anahtar": str(r["anahtar"]),
            "deger": str(r["deger"]),
            "yazar": str(r["yazar"]),
            "guncelleme": str(r["guncelleme"]),
        }
        for r in rows
    ]


# ---------------------------------------------------------------------------
# Canlı Soru-Cevap Kuyruğu (Gemini <-> Claude)
# ---------------------------------------------------------------------------
def _row_to_soru(r: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": str(r["id"]),
        "etiket": str(r["etiket"]),
        "gonderen": str(r["gonderen"]),
        "soru": str(r["soru"]),
        "baglam": str(r["baglam"] or ""),
        "durum": str(r["durum"]),
        "yanit": r["yanit"],
        "yanitlayan": r["yanitlayan"],
        "sorulma_zamani": str(r["sorulma_zamani"]),
        "yanit_zamani": r["yanit_zamani"],
    }


def bekleyen_sorulari_getir(
    db_path: str, etiket: str = ""
) -> list[dict[str, Any]]:
    """Bekleyen (yanıtlanmamış) soruları döner; veritabanı yoksa dosya oluşturmaz."""
    if not os.path.isfile(db_path):
        return []
    with _db_conn(db_path) as conn:
        if etiket and etiket.strip():
            rows = conn.execute(
                """
                SELECT * FROM sorular
                WHERE etiket = ? AND durum = 'bekliyor'
                ORDER BY sorulma_zamani ASC
                """,
                (etiket.strip(),),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT * FROM sorular
                WHERE durum = 'bekliyor'
                ORDER BY sorulma_zamani ASC
                """
            ).fetchall()
    return [_row_to_soru(r) for r in rows]


def sorulari_listele(
    db_path: str, etiket: str = "", sadece_bekleyen: bool = True
) -> list[dict[str, Any]]:
    """Soruları listeler."""
    if not os.path.isfile(db_path):
        return []
    clauses: list[str] = []
    params: list[Any] = []
    if etiket and etiket.strip():
        clauses.append("etiket = ?")
        params.append(etiket.strip())
    if sadece_bekleyen:
        clauses.append("durum = 'bekliyor'")
    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    with _db_conn(db_path) as conn:
        rows = conn.execute(
            f"SELECT * FROM sorular {where_sql} ORDER BY sorulma_zamani ASC",
            params,
        ).fetchall()
    return [_row_to_soru(r) for r in rows]


def soru_ac(
    db_path: str,
    etiket: str,
    soru: str,
    baglam: str = "",
    gonderen: str = "gemini",
    max_soru: int | None = None,
) -> dict[str, Any]:
    """Yeni bir bekleyen soru açar; görev başına kota aşılmışsa limit_asildi döner."""
    et = (etiket or "genel").strip() or "genel"
    limit = max_soru if max_soru is not None else get_max_soru()
    zaman = _now_iso()
    soru_id = f"s-{uuid.uuid4().hex[:8]}"

    with _db_conn(db_path, write=True) as conn:
        row = conn.execute(
            "SELECT COUNT(*) AS cnt FROM sorular WHERE etiket = ?",
            (et,),
        ).fetchone()
        mevcut = int(row["cnt"]) if row else 0
        if mevcut >= limit:
            msg = (
                f"Question limit reached for task '{et}' ({mevcut}/{limit}). "
                "Proceed with the safest assumption and note it in acik_konular."
                if get_lang() == "en"
                else f"'{et}' görevi için soru sınırına ulaşıldı ({mevcut}/{limit}). "
                "En güvenli varsayımla devam edip acik_konular'da belirt."
            )
            return {"durum": "limit_asildi", "mesaj": msg, "etiket": et}

        conn.execute(
            """
            INSERT INTO sorular
                (id, etiket, gonderen, soru, baglam, durum, sorulma_zamani)
            VALUES (?, ?, ?, ?, ?, 'bekliyor', ?)
            """,
            (soru_id, et, gonderen, soru.strip(), (baglam or "").strip(), zaman),
        )
        conn.execute(
            """
            INSERT INTO mesajlar (kanal, gonderen, alici, konu, icerik, okundu, zaman)
            VALUES (?, ?, ?, ?, ?, 0, ?)
            """,
            (et, f"{gonderen}:{et}", "claude", f"soru:{soru_id}", soru.strip(), zaman),
        )
    return {
        "id": soru_id,
        "etiket": et,
        "gonderen": gonderen,
        "soru": soru.strip(),
        "baglam": (baglam or "").strip(),
        "durum": "bekliyor",
        "sorulma_zamani": zaman,
    }


def soru_bekle(
    db_path: str,
    soru_id: str,
    zaman_asimi: float | None = None,
    poll_interval: float = 0.25,
) -> dict[str, Any]:
    """Açılmış bir sorunun yanıtlanmasını bekler; zaman aşımında durum='zaman_asimi'."""
    timeout = (
        max(0.1, float(zaman_asimi))
        if zaman_asimi is not None
        else get_default_soru_timeout()
    )
    deadline = time.time() + timeout
    while True:
        with _db_conn(db_path) as conn:
            row = conn.execute(
                "SELECT * FROM sorular WHERE id = ?",
                (soru_id,),
            ).fetchone()
            if row is None:
                return {"id": soru_id, "durum": "bulunamadi", "yanit": None}
            if row["durum"] != "bekliyor":
                return _row_to_soru(row)

        if time.time() >= deadline:
            with _db_conn(db_path, write=True) as conn:
                conn.execute(
                    """
                    UPDATE sorular SET durum = 'zaman_asimi'
                    WHERE id = ? AND durum = 'bekliyor'
                    """,
                    (soru_id,),
                )
                row_after = conn.execute(
                    "SELECT * FROM sorular WHERE id = ?",
                    (soru_id,),
                ).fetchone()
            if row_after:
                return _row_to_soru(row_after)
            return {"id": soru_id, "durum": "zaman_asimi", "yanit": None}

        time.sleep(min(poll_interval, max(0.05, deadline - time.time())))


def soru_ac_ve_bekle(
    db_path: str,
    etiket: str,
    soru: str,
    baglam: str = "",
    zaman_asimi: float | None = None,
    gonderen: str = "gemini",
    max_soru: int | None = None,
    poll_interval: float = 0.25,
) -> dict[str, Any]:
    """Soru açar ve koordinatör yanıtı gelene (veya zaman aşımına) kadar bekler."""
    acilan = soru_ac(
        db_path,
        etiket=etiket,
        soru=soru,
        baglam=baglam,
        gonderen=gonderen,
        max_soru=max_soru,
    )
    if acilan.get("durum") != "bekliyor":
        return acilan
    sonuc = soru_bekle(
        db_path,
        soru_id=acilan["id"],
        zaman_asimi=zaman_asimi,
        poll_interval=poll_interval,
    )
    if sonuc.get("durum") == "zaman_asimi":
        sonuc["mesaj"] = (
            "Coordinator did not answer before timeout. "
            "Use the safest assumption and record it in acik_konular."
            if get_lang() == "en"
            else "Koordinatör zaman aşımına kadar yanıt vermedi. "
            "En güvenli varsayımla devam edip acik_konular'da belirt."
        )
    return sonuc


def soru_yanitla(
    db_path: str,
    yanit: str,
    soru_id: str = "",
    etiket: str = "",
    yanitlayan: str = "claude",
) -> dict[str, Any] | None:
    """Bekleyen bir soruyu yanıtlayarak bekleyen ajanı uyandırır."""
    if not os.path.isfile(db_path):
        return None
    zaman = _now_iso()
    yanit_val = str(yanit).strip()

    with _db_conn(db_path, write=True) as conn:
        target: sqlite3.Row | None = None
        if soru_id and soru_id.strip():
            sid = soru_id.strip()
            if etiket and etiket.strip():
                target = conn.execute(
                    """
                    SELECT * FROM sorular
                    WHERE id = ? AND etiket = ? AND durum = 'bekliyor'
                    """,
                    (sid, etiket.strip()),
                ).fetchone()
            else:
                target = conn.execute(
                    "SELECT * FROM sorular WHERE id = ? AND durum = 'bekliyor'",
                    (sid,),
                ).fetchone()
        elif etiket and etiket.strip():
            target = conn.execute(
                """
                SELECT * FROM sorular
                WHERE etiket = ? AND durum = 'bekliyor'
                ORDER BY sorulma_zamani ASC LIMIT 1
                """,
                (etiket.strip(),),
            ).fetchone()
        else:
            target = conn.execute(
                """
                SELECT * FROM sorular
                WHERE durum = 'bekliyor'
                ORDER BY sorulma_zamani ASC LIMIT 1
                """
            ).fetchone()

        if target is None:
            return None

        target_id = str(target["id"])
        target_etiket = str(target["etiket"])
        cur = conn.execute(
            """
            UPDATE sorular
            SET durum = 'yanitlandi', yanit = ?, yanitlayan = ?, yanit_zamani = ?
            WHERE id = ? AND durum = 'bekliyor'
            """,
            (yanit_val, yanitlayan, zaman, target_id),
        )
        if int(cur.rowcount or 0) != 1:
            return None
        conn.execute(
            """
            INSERT INTO mesajlar (kanal, gonderen, alici, konu, icerik, okundu, zaman)
            VALUES (?, ?, ?, ?, ?, 0, ?)
            """,
            (
                target_etiket,
                yanitlayan,
                f"gemini:{target_etiket}",
                f"yanit:{target_id}",
                yanit_val,
                zaman,
            ),
        )
        updated = conn.execute(
            "SELECT * FROM sorular WHERE id = ?",
            (target_id,),
        ).fetchone()

    if updated is None:
        return None
    return _row_to_soru(updated)


def sorulari_iptal_et(db_path: str, etiket: str) -> int:
    """Biten/iptal edilen bir görevin açık kalmış sorularını kapatır."""
    if not os.path.isfile(db_path):
        return 0
    with _db_conn(db_path, write=True) as conn:
        cur = conn.execute(
            """
            UPDATE sorular SET durum = 'iptal'
            WHERE etiket = ? AND durum = 'bekliyor'
            """,
            (etiket,),
        )
        return int(cur.rowcount or 0)


def kopru_temizle(db_path: str, gun: int = 7) -> dict[str, int]:
    """Belirtilen günden eski okunmuş mesajları ve kapanmış soruları siler."""
    if not os.path.isfile(db_path):
        return {"mesaj": 0, "soru": 0}
    cutoff_iso = (datetime.now() - timedelta(days=max(0, int(gun)))).isoformat(
        timespec="seconds"
    )
    with _db_conn(db_path, write=True) as conn:
        cur_m = conn.execute(
            "DELETE FROM mesajlar WHERE okundu = 1 AND zaman < ?",
            (cutoff_iso,),
        )
        conn.execute(
            "DELETE FROM mesaj_okuma WHERE mesaj_id NOT IN (SELECT id FROM mesajlar)"
        )
        cur_s = conn.execute(
            "DELETE FROM sorular WHERE durum != 'bekliyor' AND sorulma_zamani < ?",
            (cutoff_iso,),
        )
        return {
            "mesaj": int(cur_m.rowcount or 0),
            "soru": int(cur_s.rowcount or 0),
        }


def gorev_durumu_ozetle(
    state_root: str, db_path: str, etiket: str = ""
) -> list[dict[str, Any]]:
    """
    Ortak MCP araçları için $AJAN_DIZIN altındaki görevlerin salt-okunur durum
    özetini döner (paralel çalışan ajanlar birbirinin dosya kapsamını görebilir).
    """
    if not os.path.isdir(state_root):
        return []
    targets = (
        [etiket.strip()]
        if (etiket and etiket.strip())
        else sorted(os.listdir(state_root))
    )
    out: list[dict[str, Any]] = []
    for name in targets:
        tdir = _is_safe_child_dir(state_root, name)
        if tdir is None:
            continue
        meta_path = os.path.join(tdir, "meta.json")
        if not os.path.isfile(meta_path):
            continue
        try:
            with open(meta_path, "r", encoding="utf-8") as f:
                meta = json.load(f)
            if not isinstance(meta, dict):
                continue
        except Exception:
            continue
        bekleyen = bekleyen_sorulari_getir(db_path, etiket=name)
        item: dict[str, Any] = {
            "etiket": name,
            "durum": meta.get("durum"),
            "tur": meta.get("tur", 1),
            "model": meta.get("model"),
            "son_adim": meta.get("son_adim"),
            "sure_s": meta.get("sure_s", 0.0),
            "yaz": list(meta.get("yaz", [])),
            "yazilan_dosyalar": list(meta.get("yazilan_dosyalar", [])),
        }
        if bekleyen:
            item["bekleyen_soru"] = bekleyen[0]
        out.append(item)
    return out


def gorev_raporu_oku(
    state_root: str, db_path: str, etiket: str
) -> dict[str, Any] | None:
    """Belirli bir görevin rapor.json + köprü özetini salt-okunur döner."""
    et = (etiket or "").strip()
    tdir = _is_safe_child_dir(state_root, et)
    if tdir is None or not os.path.isdir(tdir):
        return None
    meta: dict[str, Any] = {}
    meta_path = os.path.join(tdir, "meta.json")
    if os.path.isfile(meta_path):
        try:
            with open(meta_path, "r", encoding="utf-8") as f:
                loaded = json.load(f)
                if isinstance(loaded, dict):
                    meta = loaded
        except Exception:
            pass
    rapor: dict[str, Any] | None = None
    rapor_path = os.path.join(tdir, "rapor.json")
    if os.path.isfile(rapor_path):
        try:
            with open(rapor_path, "r", encoding="utf-8") as f:
                loaded_r = json.load(f)
                if isinstance(loaded_r, dict):
                    rapor = loaded_r
        except Exception:
            pass
    return {
        "etiket": et,
        "durum": meta.get("durum"),
        "tur": meta.get("tur", 1),
        "sure_s": meta.get("sure_s", 0.0),
        "rapor": rapor,
        "reddedilen_eylemler": list(meta.get("reddedilen_eylemler", [])),
        "hata": meta.get("hata"),
        "kopru_sorulari": sorulari_listele(
            db_path, etiket=et, sadece_bekleyen=False
        ),
        "kopru_mesajlari": mesajlari_oku(
            db_path,
            kanal=et,
            sadece_okunmamis=False,
            limit=20,
            okundu_isaretle=False,
        ),
    }


# ---------------------------------------------------------------------------
# Ters Yön: Başsız Salt-Okunur Claude Danışmanı (Gemini -> Claude)
# ---------------------------------------------------------------------------
def get_claude_binary() -> str:
    return os.environ.get("AJAN_CLAUDE", "claude")


def claude_danis_calistir(
    soru: str,
    baglam: str = "",
    calisma_dizini: str = "",
    model: str = "",
    effort: str = "",
    oturum_id: str = "",
    dosyalar: list[str] | None = None,
    zaman_asimi: float = DEFAULT_CLAUDE_TIMEOUT,
    db_path: str | None = None,
) -> dict[str, Any]:
    """
    Başsız Claude Code (`claude -p`) ile salt-okunur (`--permission-mode plan`)
    kısa danışmanlık çağrısı yapar. BATON_DEPTH >= BATON_MAX_DEPTH iken reddeder.
    """
    depth = get_depth()
    max_depth = get_max_depth()
    if depth >= max_depth:
        err = (
            f"Recursion blocked (BATON_DEPTH={depth} >= {max_depth}): "
            "a delegated sub-agent cannot spawn another peer agent."
            if get_lang() == "en"
            else f"Özyineleme engellendi (BATON_DEPTH={depth} >= {max_depth}): "
            "alt ajan başka bir akran ajanı başlatamaz."
        )
        return {"basarili": False, "yanit": "", "hata": err, "oturum_id": None}

    claude_bin = get_claude_binary()
    if not claude_bin or shutil.which(claude_bin) is None:
        err = (
            f"claude binary not found: {claude_bin} (override with AJAN_CLAUDE)."
            if get_lang() == "en"
            else f"claude ikilisi bulunamadı: {claude_bin} (AJAN_CLAUDE ile değiştirilebilir)."
        )
        return {"basarili": False, "yanit": "", "hata": err, "oturum_id": None}

    cwd: str | None = None
    if calisma_dizini and calisma_dizini.strip():
        cand = os.path.abspath(os.path.expanduser(calisma_dizini.strip()))
        if not os.path.isdir(cand):
            err = (
                f"Working directory not found: {calisma_dizini}"
                if get_lang() == "en"
                else f"Çalışma dizini bulunamadı: {calisma_dizini}"
            )
            return {"basarili": False, "yanit": "", "hata": err, "oturum_id": None}
        cwd = cand

    chosen_model = (
        model.strip()
        if model and model.strip()
        else os.environ.get("AJAN_CLAUDE_MODEL", "sonnet").strip() or "sonnet"
    )
    chosen_effort = (
        effort.strip()
        if effort and effort.strip()
        else os.environ.get("AJAN_CLAUDE_EFFORT", "low").strip() or "low"
    )

    prompt_parts = [
        "Peer engineering consultation via the user's local baton bridge (read-only mode). "
        "Please provide a concise, direct, evidence-based technical answer."
        if get_lang() == "en"
        else "Kullanıcının yerel baton köprüsü üzerinden paralel çalışan mühendislik ortağından "
        "(Gemini) salt-okunur teknik danışma. Kısa, doğrudan ve kanıta dayalı yanıt ver."
    ]
    cleaned_files = [
        str(d).strip() for d in (dosyalar or []) if str(d).strip()
    ]
    if cleaned_files:
        label = "Related files" if get_lang() == "en" else "İlgili dosyalar"
        prompt_parts.append(f"{label}: {', '.join(cleaned_files)}")
    if baglam and baglam.strip():
        prompt_parts.append(f"Bağlam:\n{baglam.strip()}")
    prompt_parts.append(f"Soru:\n{soru.strip()}")
    full_prompt = "\n\n".join(prompt_parts)

    cmd = [
        claude_bin,
        "-p",
        full_prompt,
        "--model",
        chosen_model,
        "--effort",
        chosen_effort,
        "--permission-mode",
        "plan",
        "--tools",
        "Read,Grep,Glob" if cwd else "",
        "--output-format",
        "json",
        "--disable-slash-commands",
    ]
    if oturum_id and oturum_id.strip():
        cmd.extend(["--resume", oturum_id.strip()])

    child_env = dict(os.environ)
    child_env["BATON_DEPTH"] = str(depth + 1)

    try:
        proc = subprocess.run(
            cmd,
            cwd=cwd,
            env=child_env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=max(5.0, float(zaman_asimi)),
        )
    except subprocess.TimeoutExpired:
        err = (
            f"Claude advisory call timed out ({zaman_asimi}s)."
            if get_lang() == "en"
            else f"Claude danışmanlık çağrısı zaman aşımına uğradı ({zaman_asimi}s)."
        )
        return {"basarili": False, "yanit": "", "hata": err, "oturum_id": None}
    except OSError as e:
        return {"basarili": False, "yanit": "", "hata": str(e), "oturum_id": None}

    raw_out = (proc.stdout or "").strip()
    parsed: dict[str, Any] | None = None
    if raw_out:
        try:
            cand_json = json.loads(raw_out)
            if isinstance(cand_json, dict):
                parsed = cand_json
        except ValueError:
            parsed = None

    if proc.returncode != 0 or (parsed and parsed.get("is_error")):
        err_detail = (
            str(parsed.get("result") or "")
            if parsed
            else (proc.stderr or raw_out or f"exit code {proc.returncode}").strip()
        )
        return {
            "basarili": False,
            "yanit": "",
            "hata": err_detail[:600],
            "oturum_id": parsed.get("session_id") if parsed else None,
        }

    answer = (
        str(parsed.get("result", "")).strip()
        if parsed is not None
        else raw_out
    )
    session_id = parsed.get("session_id") if parsed else None

    if db_path:
        try:
            mesaj_gonder(
                db_path,
                gonderen="gemini",
                alici="claude",
                konu="claude_danis",
                icerik=soru.strip(),
                kanal="claude-danis",
            )
            mesaj_gonder(
                db_path,
                gonderen="claude-headless",
                alici="gemini",
                konu="claude_danis_yanit",
                icerik=answer,
                kanal="claude-danis",
            )
        except Exception:
            pass

    return {
        "basarili": True,
        "yanit": answer,
        "hata": None,
        "oturum_id": session_id,
        "model": chosen_model,
    }


# ---------------------------------------------------------------------------
# agy Görev-Kapsamlı Eklenti Üreticisi (.agents/plugins/baton/)
# ---------------------------------------------------------------------------
def write_agy_bridge_plugin(
    calisma_dir: str,
    script_path: str,
    etiket: str,
    state_root: str,
) -> str:
    """
    Görev çalışma dizininde (`calisma/.agents/plugins/baton/`) görev-kapsamlı
    agy MCP eklentisi oluşturur. Global agy ayarlarına dokunmaz.
    """
    plugin_dir = os.path.join(calisma_dir, ".agents", "plugins", "baton")
    os.makedirs(plugin_dir, exist_ok=True)

    plugin_manifest = {"name": "baton"}
    with open(
        os.path.join(plugin_dir, "plugin.json"), "w", encoding="utf-8"
    ) as pf:
        json.dump(plugin_manifest, pf, indent=2, ensure_ascii=False)
        pf.write("\n")

    env_map: dict[str, str] = {
        "AJAN_DIZIN": os.path.abspath(state_root),
        "AJAN_DIL": get_lang(),
        "BATON_DEPTH": str(get_depth() + 1),
        "BATON_CANLI_KOORDINATOR": "1",
    }
    for pass_var in (
        "AJAN_KOPRU_DB",
        "BATON_MAX_SORU",
        "BATON_SORU_ZAMAN_ASIMI",
        "BATON_MAX_DEPTH",
    ):
        if pass_var in os.environ:
            env_map[pass_var] = os.environ[pass_var]

    mcp_cfg = {
        "mcpServers": {
            "bridge": {
                "command": sys.executable,
                "args": [
                    os.path.abspath(script_path),
                    "mcp",
                    "--rol",
                    "gemini",
                    "--etiket",
                    etiket,
                ],
                "env": env_map,
            }
        }
    }
    mcp_path = os.path.join(plugin_dir, "mcp_config.json")
    with open(mcp_path, "w", encoding="utf-8") as mf:
        json.dump(mcp_cfg, mf, indent=2, ensure_ascii=False)
        mf.write("\n")
    return plugin_dir


# ---------------------------------------------------------------------------
# Sıfır Bağımlılıklı Stdio MCP Sunucusu (JSON-RPC 2.0)
# ---------------------------------------------------------------------------
def _build_mcp_tools(rol: str) -> list[dict[str, Any]]:
    common: list[dict[str, Any]] = [
        {
            "name": "mesaj_gonder",
            "description": (
                "Ortak Claude-Gemini mesaj otobüsüne mesaj gönderir."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "alici": {
                        "type": "string",
                        "description": "Hedef ajan: 'claude', 'gemini', 'hepsi' veya 'gemini:<etiket>'.",
                    },
                    "icerik": {
                        "type": "string",
                        "description": "Mesaj içeriği.",
                    },
                    "kanal": {
                        "type": "string",
                        "description": "İsteğe bağlı kanal veya görev etiketi (varsayılan: aktif etiket veya 'genel').",
                    },
                    "konu": {
                        "type": "string",
                        "description": "İsteğe bağlı kısa konu başlığı.",
                    },
                },
                "required": ["alici", "icerik"],
            },
        },
        {
            "name": "mesajlari_oku",
            "description": (
                "Ortak mesaj otobüsünden bekleyen veya son mesajları okur."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "kanal": {"type": "string"},
                    "alici": {"type": "string"},
                    "sadece_okunmamis": {"type": "boolean"},
                    "limit": {"type": "integer"},
                },
            },
        },
        {
            "name": "pano_yaz",
            "description": (
                "Ortak koordinasyon panosuna bir karar, durum veya sözleşme notu yazar."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "anahtar": {"type": "string"},
                    "deger": {"type": "string"},
                },
                "required": ["anahtar", "deger"],
            },
        },
        {
            "name": "pano_oku",
            "description": (
                "Ortak koordinasyon panosundaki tek bir anahtarı veya tüm kayıtları okur."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "anahtar": {"type": "string"},
                },
            },
        },
        {
            "name": "sorulari_listele",
            "description": (
                "Canlı soru-cevap kuyruğundaki bekleyen veya tüm soruları listeler."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "etiket": {"type": "string"},
                    "sadece_bekleyen": {"type": "boolean"},
                },
            },
        },
        {
            "name": "gorev_durumu",
            "description": (
                "Aktif veya tamamlanmış baton görevlerinin durumunu, yazma kapsamını "
                "ve dokunulan dosyalarını salt-okunur listeler (paralel çakışmayı önlemek için)."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "etiket": {"type": "string"},
                },
            },
        },
        {
            "name": "gorev_raporu",
            "description": (
                "Belirli bir baton görevinin özet raporunu ve köprü kayıtlarını salt-okunur döner."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "etiket": {"type": "string"},
                },
                "required": ["etiket"],
            },
        },
    ]

    gemini_tools: list[dict[str, Any]] = [
        {
            "name": "claude_sor",
            "description": (
                "Çalışma anında kritik bir belirsizlikte koordinatör Claude'a canlı soru sorar "
                "ve yanıt gelene kadar bekler (oturumu kapatmadan devam etmek için)."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "soru": {
                        "type": "string",
                        "description": "Kısa ve net soru.",
                    },
                    "baglam": {
                        "type": "string",
                        "description": "İlgili dosya/satır veya seçenekler (isteğe bağlı).",
                    },
                    "zaman_asimi": {
                        "type": "number",
                        "description": "Bekleme süresi saniye (varsayılan 180).",
                    },
                },
                "required": ["soru"],
            },
        },
        {
            "name": "claude_danis",
            "description": (
                "Bağımsız (üst düzey) oturumda salt-okunur başsız Claude'a (sonnet, plan modu) "
                "mimari veya kod inceleme sorusu sorar. Alt ajan derinliğinde (BATON_DEPTH>=1) kapalıdır."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "soru": {"type": "string"},
                    "baglam": {"type": "string"},
                    "calisma_dizini": {"type": "string"},
                    "dosyalar": {"type": "array", "items": {"type": "string"}},
                    "oturum_id": {"type": "string"},
                },
                "required": ["soru"],
            },
        },
    ]

    claude_tools: list[dict[str, Any]] = [
        {
            "name": "soru_yanitla",
            "description": (
                "Çalışan Gemini görevinden gelen bekleyen soruyu yanıtlayarak ajanı hemen devam ettirir."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "yanit": {"type": "string"},
                    "soru_id": {"type": "string"},
                    "etiket": {"type": "string"},
                },
                "required": ["yanit"],
            },
        },
    ]

    if rol == "gemini":
        return common + gemini_tools
    if rol == "claude":
        return common + claude_tools
    return common + gemini_tools + claude_tools


def handle_mcp_tool_call(
    tool_name: str,
    arguments: dict[str, Any],
    *,
    db_path: str,
    rol: str = "hepsi",
    etiket: str = "",
    state_root: str | None = None,
) -> tuple[dict[str, Any], bool]:
    """MCP araç çağrısını işler; (sonuç_sözlüğü, is_error) döner."""
    args = arguments if isinstance(arguments, dict) else {}
    sender = f"{rol}:{etiket}" if (etiket and rol in ("gemini", "claude")) else rol
    allowed_tools = {t["name"] for t in _build_mcp_tools(rol)}
    if tool_name not in allowed_tools:
        return {"hata": f"Rol '{rol}' için yetkisiz araç: {tool_name}"}, True

    if tool_name == "mesaj_gonder":
        alici = str(args.get("alici") or "").strip()
        icerik = str(args.get("icerik") or "")
        if not alici or not icerik.strip():
            return {"hata": "alici ve icerik zorunludur."}, True
        kanal = str(args.get("kanal") or etiket or "genel")
        konu = str(args.get("konu") or "")
        res = mesaj_gonder(
            db_path, gonderen=sender, alici=alici, icerik=icerik, kanal=kanal, konu=konu
        )
        return res, False

    if tool_name == "mesajlari_oku":
        kanal = str(args.get("kanal") or "")
        if "alici" in args and str(args.get("alici") or "").strip():
            target_alici: str | list[str] = str(args.get("alici") or "").strip()
        elif rol in ("gemini", "claude"):
            target_alici = (
                [rol, f"{rol}:{etiket}"] if (etiket and etiket.strip()) else rol
            )
        else:
            target_alici = ""
        sadece_okunmamis = bool(args.get("sadece_okunmamis", True))
        okundu_isaretle = bool(args.get("okundu_isaretle", True))
        limit = int(args.get("limit", 20))
        items = mesajlari_oku(
            db_path,
            kanal=kanal,
            alici=target_alici,
            sadece_okunmamis=sadece_okunmamis,
            limit=limit,
            okundu_isaretle=okundu_isaretle,
            okuyucu=sender if rol in ("gemini", "claude") else "",
        )
        return {"mesajlar": items, "adet": len(items)}, False

    if tool_name == "pano_yaz":
        anahtar = str(args.get("anahtar") or "").strip()
        if not anahtar:
            return {"hata": "anahtar zorunludur."}, True
        deger = str(args.get("deger") or "")
        return pano_yaz(db_path, anahtar=anahtar, deger=deger, yazar=sender), False

    if tool_name == "pano_oku":
        anahtar = str(args.get("anahtar") or "")
        kayitlar = pano_oku(db_path, anahtar=anahtar)
        return {"kayitlar": kayitlar, "adet": len(kayitlar)}, False

    if tool_name == "sorulari_listele":
        et = str(args.get("etiket") or "")
        sadece_bekleyen = bool(args.get("sadece_bekleyen", True))
        items = sorulari_listele(
            db_path, etiket=et, sadece_bekleyen=sadece_bekleyen
        )
        return {"sorular": items, "adet": len(items)}, False

    if tool_name == "gorev_durumu":
        eff_root = state_root or os.path.dirname(os.path.abspath(db_path))
        et = str(args.get("etiket") or "")
        items = gorev_durumu_ozetle(eff_root, db_path, etiket=et)
        return {"gorevler": items, "adet": len(items)}, False

    if tool_name == "gorev_raporu":
        eff_root = state_root or os.path.dirname(os.path.abspath(db_path))
        et = str(args.get("etiket") or "").strip()
        if not et:
            return {"hata": "etiket zorunludur."}, True
        rep = gorev_raporu_oku(eff_root, db_path, et)
        if rep is None:
            return {"hata": f"Görev bulunamadı: {et}"}, True
        return rep, False

    if tool_name == "claude_sor":
        soru = str(args.get("soru") or "").strip()
        if not soru:
            return {"hata": "soru zorunludur."}, True
        baglam = str(args.get("baglam") or "")
        zaman_asimi = args.get("zaman_asimi")
        et = etiket or str(args.get("etiket") or "genel")
        sonuc = soru_ac_ve_bekle(
            db_path,
            etiket=et,
            soru=soru,
            baglam=baglam,
            zaman_asimi=float(zaman_asimi) if zaman_asimi is not None else None,
            gonderen="gemini",
        )
        is_err = sonuc.get("durum") == "limit_asildi"
        return sonuc, is_err

    if tool_name == "soru_yanitla":
        yanit = str(args.get("yanit") or "").strip()
        if not yanit:
            return {"hata": "yanit zorunludur."}, True
        soru_id = str(args.get("soru_id") or "")
        et = str(args.get("etiket") or "")
        sonuc = soru_yanitla(
            db_path,
            yanit=yanit,
            soru_id=soru_id,
            etiket=et,
            yanitlayan="claude",
        )
        if sonuc is None:
            return {"hata": "Bekleyen eşleşen soru bulunamadı."}, True
        return sonuc, False

    if tool_name == "claude_danis":
        soru = str(args.get("soru") or "").strip()
        if not soru:
            return {"hata": "soru zorunludur."}, True
        raw_dosyalar = args.get("dosyalar")
        dosyalar = (
            [str(d) for d in raw_dosyalar if isinstance(d, str)]
            if isinstance(raw_dosyalar, list)
            else None
        )
        sonuc = claude_danis_calistir(
            soru=soru,
            baglam=str(args.get("baglam") or ""),
            calisma_dizini=str(args.get("calisma_dizini") or ""),
            oturum_id=str(args.get("oturum_id") or ""),
            dosyalar=dosyalar,
            db_path=db_path,
        )
        return sonuc, not bool(sonuc.get("basarili"))

    return {"hata": f"Bilinmeyen araç: {tool_name}"}, True


def handle_mcp_request(
    req: dict[str, Any],
    *,
    db_path: str,
    rol: str = "hepsi",
    etiket: str = "",
    state_root: str | None = None,
) -> dict[str, Any] | None:
    """Tek bir JSON-RPC 2.0 isteğini işler; bildirimse None döner."""
    req_id = req.get("id")
    method = req.get("method")
    params = req.get("params") if isinstance(req.get("params"), dict) else {}

    if method == "notifications/initialized" or (
        isinstance(method, str) and method.startswith("notifications/")
    ):
        return None

    if method == "initialize":
        proto = str(params.get("protocolVersion") or "2024-11-05")
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": proto,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "baton-bridge", "version": "0.11.0"},
            },
        }

    if method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}

    if method == "tools/list":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {"tools": _build_mcp_tools(rol)},
        }

    if method == "tools/call":
        t_name = str(params.get("name") or "")
        t_args = params.get("arguments")
        payload, is_err = handle_mcp_tool_call(
            t_name,
            t_args if isinstance(t_args, dict) else {},
            db_path=db_path,
            rol=rol,
            etiket=etiket,
            state_root=state_root,
        )
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "content": [
                    {
                        "type": "text",
                        "text": json.dumps(payload, ensure_ascii=False),
                    }
                ],
                "isError": is_err,
            },
        }

    if req_id is None:
        return None
    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }


def _is_binary_stream(stream: Any) -> bool:
    return isinstance(stream, (io.RawIOBase, io.BufferedIOBase)) or (
        "b" in str(getattr(stream, "mode", ""))
    )


def _read_mcp_message_ex(stream: Any) -> tuple[dict[str, Any] | None, str]:
    """UTF-8 bayt-doğru Content-Length ve NDJSON çerçevelemesini okur; (mesaj, mod) döner."""
    raw_in = stream.buffer if hasattr(stream, "buffer") else stream
    is_bin = _is_binary_stream(raw_in)

    while True:
        line = raw_in.readline()
        if not line:
            return None, "ndjson"
        if is_bin:
            stripped_b = line.strip()
            if not stripped_b:
                continue
            if stripped_b.lower().startswith(b"content-length:"):
                try:
                    length = int(stripped_b.split(b":", 1)[1].strip())
                except ValueError:
                    continue
                if length < 0 or length > MAX_MCP_CONTENT_LENGTH:
                    continue
                while True:
                    hdr = raw_in.readline()
                    if not hdr or hdr.strip() == b"":
                        break
                body_b = raw_in.read(length)
                if not body_b:
                    return None, "content_length"
                try:
                    data = json.loads(body_b.decode("utf-8"))
                    if isinstance(data, dict):
                        return data, "content_length"
                except (ValueError, UnicodeDecodeError):
                    continue
                continue
            try:
                data = json.loads(stripped_b.decode("utf-8"))
                if isinstance(data, dict):
                    return data, "ndjson"
            except (ValueError, UnicodeDecodeError):
                continue
        else:
            stripped = line.strip()
            if not stripped:
                continue
            if stripped.lower().startswith("content-length:"):
                try:
                    length = int(stripped.split(":", 1)[1].strip())
                except ValueError:
                    continue
                if length < 0 or length > MAX_MCP_CONTENT_LENGTH:
                    continue
                while True:
                    hdr = raw_in.readline()
                    if not hdr or hdr.strip() == "":
                        break
                chunks: list[str] = []
                byte_count = 0
                while byte_count < length:
                    ch = raw_in.read(1)
                    if not ch:
                        break
                    chunks.append(ch)
                    byte_count += len(ch.encode("utf-8"))
                body = "".join(chunks)
                if not body:
                    return None, "content_length"
                try:
                    data = json.loads(body)
                    if isinstance(data, dict):
                        return data, "content_length"
                except ValueError:
                    continue
                continue
            try:
                data = json.loads(stripped)
                if isinstance(data, dict):
                    return data, "ndjson"
            except ValueError:
                continue


def _read_mcp_message(stream: Any) -> dict[str, Any] | None:
    """Hem satır-sonlu JSON-RPC hem Content-Length çerçevelemesini okur."""
    msg, _ = _read_mcp_message_ex(stream)
    return msg


def _write_mcp_message(stream: Any, payload: dict[str, Any], mode: str) -> None:
    body_bytes = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    raw_out = stream.buffer if hasattr(stream, "buffer") else stream
    if mode == "content_length":
        header_bytes = f"Content-Length: {len(body_bytes)}\r\n\r\n".encode("ascii")
        if _is_binary_stream(raw_out):
            raw_out.write(header_bytes + body_bytes)
        else:
            raw_out.write(
                f"Content-Length: {len(body_bytes)}\r\n\r\n"
                + body_bytes.decode("utf-8")
            )
    else:
        if _is_binary_stream(raw_out):
            raw_out.write(body_bytes + b"\n")
        else:
            raw_out.write(body_bytes.decode("utf-8") + "\n")
    raw_out.flush()


def run_mcp_server(
    db_path: str,
    rol: str = "hepsi",
    etiket: str = "",
    stdin: Any = None,
    stdout: Any = None,
    state_root: str | None = None,
) -> None:
    """Stdio üzerinden JSON-RPC 2.0 MCP sunucusunu çalıştırır."""
    in_stream = stdin if stdin is not None else sys.stdin
    out_stream = stdout if stdout is not None else sys.stdout

    while True:
        req, mode = _read_mcp_message_ex(in_stream)
        if req is None:
            break
        resp = handle_mcp_request(
            req,
            db_path=db_path,
            rol=rol,
            etiket=etiket,
            state_root=state_root,
        )
        if resp is not None:
            _write_mcp_message(out_stream, resp, mode)
