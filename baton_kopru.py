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

from collections import deque
from contextlib import contextmanager
from datetime import datetime, timedelta
import fnmatch
import hashlib
import io
import json
import os
import re
import select
import shlex
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any, Iterator
from urllib.parse import unquote
import uuid

DEFAULT_MAX_SORU = 8
DEFAULT_SORU_TIMEOUT = 180.0
DEFAULT_CLAUDE_TIMEOUT = 120.0
DEFAULT_MAX_DEPTH = 1
MAX_MCP_CONTENT_LENGTH = 10_000_000
MAX_SUBSCRIBED_URIS = 32
_INITIALIZED_DBS: set[tuple[str, int]] = set()
_DB_INIT_LOCK = threading.Lock()
_ARCHIVE_SUFFIX_RE = re.compile(r"\.\d{8}-\d{6}(?:-\d+)?$")


def _now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def get_lang() -> str:
    return "en" if os.environ.get("AJAN_DIL", "").strip().lower() == "en" else "tr"


def _t(tr_text: str, en_text: str) -> str:
    return en_text if get_lang() == "en" else tr_text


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
    anahtar TEXT NOT NULL,
    deger TEXT NOT NULL,
    yazar TEXT NOT NULL,
    guncelleme TEXT NOT NULL,
    proje TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (proje, anahtar)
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
        info_rows = conn.execute("PRAGMA table_info(pano)").fetchall()
        cols = {str(r[1]) for r in info_rows}
        if "proje" not in cols:
            conn.execute(
                "ALTER TABLE pano ADD COLUMN proje TEXT NOT NULL DEFAULT ''"
            )
            info_rows = conn.execute("PRAGMA table_info(pano)").fetchall()
        pk_cols = [str(r[1]) for r in info_rows if int(r[5] or 0) > 0]
        if set(pk_cols) != {"proje", "anahtar"}:
            conn.execute(
                """
                CREATE TABLE pano_v2 (
                    anahtar TEXT NOT NULL,
                    deger TEXT NOT NULL,
                    yazar TEXT NOT NULL,
                    guncelleme TEXT NOT NULL,
                    proje TEXT NOT NULL DEFAULT '',
                    PRIMARY KEY (proje, anahtar)
                )
                """
            )
            conn.execute(
                """
                INSERT OR REPLACE INTO pano_v2 (anahtar, deger, yazar, guncelleme, proje)
                SELECT anahtar, deger, yazar, guncelleme, COALESCE(proje, '') FROM pano
                """
            )
            conn.execute("DROP TABLE pano")
            conn.execute("ALTER TABLE pano_v2 RENAME TO pano")
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_pano_proje ON pano (proje, anahtar)"
        )
        conn.execute("COMMIT")
        _INITIALIZED_DBS.add(db_key)
    except Exception:
        try:
            conn.execute("ROLLBACK")
        except sqlite3.Error:
            pass
        raise


def _enable_wal_safe(conn: sqlite3.Connection) -> None:
    """Enable WAL mode with brief retry; tolerate transient lock if another opener owns setup."""
    for attempt in range(5):
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            return
        except sqlite3.OperationalError as e:
            msg = str(e).lower()
            if ("locked" in msg or "busy" in msg) and attempt < 4:
                time.sleep(0.025 * (attempt + 1))
                continue
            if "locked" in msg or "busy" in msg:
                return
            raise


def _is_schema_current_readonly(conn: sqlite3.Connection) -> bool:
    """Yazma kilidi almadan veritabanı şemasının güncel olduğunu doğrular."""
    try:
        tables = {
            str(r[0])
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
        }
        if not {"mesajlar", "mesaj_okuma", "sorular", "pano"}.issubset(tables):
            return False
        info_rows = conn.execute("PRAGMA table_info(pano)").fetchall()
        cols = {str(r[1]) for r in info_rows}
        if "proje" not in cols:
            return False
        pk_cols = {str(r[1]) for r in info_rows if int(r[5] or 0) > 0}
        return pk_cols == {"proje", "anahtar"}
    except sqlite3.Error:
        return False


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
        st = os.stat(abs_db)
        db_key = (abs_db, st.st_ino)
        if not existed or st.st_size == 0 or db_key not in _INITIALIZED_DBS:
            with _DB_INIT_LOCK:
                st = os.stat(abs_db)
                db_key = (abs_db, st.st_ino)
                if st.st_size == 0 or db_key not in _INITIALIZED_DBS:
                    if (
                        existed
                        and st.st_size > 0
                        and not write
                        and _is_schema_current_readonly(conn)
                    ):
                        _INITIALIZED_DBS.add(db_key)
                    else:
                        _enable_wal_safe(conn)
                        _ensure_schema(conn, db_key, force=True)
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
    try:
        conn.execute("PRAGMA busy_timeout=10000")
        with _DB_INIT_LOCK:
            _enable_wal_safe(conn)
            st = os.stat(abs_db)
            _ensure_schema(conn, (abs_db, st.st_ino), force=True)
        return conn
    except Exception:
        conn.close()
        raise


def _is_safe_child_dir(state_root: str, tag: str) -> str | None:
    if (
        not tag
        or "\x00" in tag
        or tag in (".", "..")
        or "/" in tag
        or "\\" in tag
    ):
        return None
    try:
        real_root = os.path.realpath(os.path.abspath(state_root))
        candidate = os.path.join(real_root, tag)
        real_cand = os.path.realpath(candidate)
        if os.path.commonpath([real_root, real_cand]) != real_root:
            return None
    except (ValueError, OSError):
        return None
    if real_cand == real_root:
        return None
    return real_cand


def _normalize_proje(proje: str) -> str:
    raw = (proje or "").strip()
    if not raw or "\x00" in raw:
        return ""
    if (
        raw in (".", "..")
        or raw.startswith(("~", "/", "./", "../"))
        or os.path.sep in raw
        or os.path.exists(raw)
    ):
        try:
            return os.path.realpath(os.path.abspath(os.path.expanduser(raw)))
        except OSError:
            return raw.rstrip("/") or raw
    return raw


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
    okundu: bool = False,
) -> dict[str, Any]:
    """Ortak mesaj otobüsüne yeni mesaj yazar."""
    zaman = _now_iso()
    kanal_val = (kanal or "genel").strip() or "genel"
    gonderen_val = (gonderen or "bilinmiyor").strip() or "bilinmiyor"
    alici_val = (alici or "hepsi").strip() or "hepsi"
    konu_val = (konu or "").strip()
    icerik_val = str(icerik)
    okundu_int = 1 if okundu else 0

    with _db_conn(db_path, write=True) as conn:
        cur = conn.execute(
            """
            INSERT INTO mesajlar (kanal, gonderen, alici, konu, icerik, okundu, zaman)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (kanal_val, gonderen_val, alici_val, konu_val, icerik_val, okundu_int, zaman),
        )
        msg_id = int(cur.lastrowid or 0)

    return {
        "id": msg_id,
        "kanal": kanal_val,
        "gonderen": gonderen_val,
        "alici": alici_val,
        "konu": konu_val,
        "icerik": icerik_val,
        "okundu": bool(okundu),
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
                elif reader:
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


def mesajlari_okundu_isaretle(
    db_path: str, mesaj_ids: list[int], okuyucu: str = ""
) -> int:
    """Belirtilen mesajlar.id kayıtlarını okundu olarak işaretler ve etkilenen kimlik sayısını döner."""
    if not mesaj_ids or not os.path.isfile(db_path):
        return 0
    clean_ids: list[int] = []
    seen: set[int] = set()
    for mid in mesaj_ids:
        if mid is None or isinstance(mid, bool):
            continue
        try:
            imid = int(mid)
        except (ValueError, TypeError):
            continue
        if imid not in seen:
            seen.add(imid)
            clean_ids.append(imid)
    if not clean_ids:
        return 0

    reader = (okuyucu or "").strip()
    affected: set[int] = set()
    chunk_size = 500
    with _db_conn(db_path, write=True) as conn:
        for i in range(0, len(clean_ids), chunk_size):
            chunk = clean_ids[i : i + chunk_size]
            placeholders = ",".join("?" for _ in chunk)
            rows = conn.execute(
                f"SELECT id, alici, okundu FROM mesajlar WHERE id IN ({placeholders})",
                chunk,
            ).fetchall()
            if not rows:
                continue
            if reader:
                for r in rows:
                    mid = int(r["id"])
                    cur = conn.execute(
                        "INSERT OR IGNORE INTO mesaj_okuma (mesaj_id, okuyucu) VALUES (?, ?)",
                        (mid, reader),
                    )
                    if cur.rowcount and cur.rowcount > 0:
                        affected.add(mid)
            direct_candidates = [
                int(r["id"])
                for r in rows
                if int(r["okundu"] or 0) == 0
                and (not reader or str(r["alici"]) == reader)
            ]
            if direct_candidates:
                d_ph = ",".join("?" for _ in direct_candidates)
                conn.execute(
                    f"UPDATE mesajlar SET okundu = 1 WHERE id IN ({d_ph}) AND (alici = ? OR ? = '')",
                    [*direct_candidates, reader, reader],
                )
                affected.update(direct_candidates)
    return len(affected)


def pano_yaz(
    db_path: str,
    anahtar: str,
    deger: str,
    yazar: str = "bilinmiyor",
    proje: str = "",
) -> dict[str, Any]:
    """Ortak koordinasyon panosuna (proje, anahtar) kapsamıyla yazar veya günceller."""
    key = anahtar.strip()
    if not key:
        raise ValueError(_t("Anahtar boş olamaz.", "Key cannot be empty."))
    zaman = _now_iso()
    yazar_val = (yazar or "bilinmiyor").strip() or "bilinmiyor"
    proje_val = _normalize_proje(proje)
    with _db_conn(db_path, write=True) as conn:
        conn.execute(
            """
            INSERT INTO pano (anahtar, deger, yazar, guncelleme, proje)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(proje, anahtar) DO UPDATE SET
                deger = excluded.deger,
                yazar = excluded.yazar,
                guncelleme = excluded.guncelleme
            """,
            (key, str(deger), yazar_val, zaman, proje_val),
        )
    return {
        "anahtar": key,
        "deger": str(deger),
        "yazar": yazar_val,
        "guncelleme": zaman,
        "proje": proje_val,
    }


def pano_oku(
    db_path: str, anahtar: str = "", proje: str = ""
) -> list[dict[str, Any]]:
    """Ortak panodan tek bir anahtarı veya tüm kayıtları okur; proje kapsamı globali gölgeler."""
    if not os.path.isfile(db_path):
        return []
    key = (anahtar or "").strip()
    proje_val = _normalize_proje(proje)
    with _db_conn(db_path) as conn:
        if key:
            if proje_val:
                rows = conn.execute(
                    "SELECT anahtar, deger, yazar, guncelleme, proje FROM pano "
                    "WHERE anahtar = ? AND proje IN (?, '') "
                    "ORDER BY CASE WHEN proje = ? THEN 0 ELSE 1 END ASC",
                    (key, proje_val, proje_val),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT anahtar, deger, yazar, guncelleme, proje FROM pano "
                    "WHERE anahtar = ? ORDER BY proje ASC",
                    (key,),
                ).fetchall()
        elif proje_val:
            rows = conn.execute(
                "SELECT anahtar, deger, yazar, guncelleme, proje FROM pano "
                "WHERE proje IN (?, '') "
                "ORDER BY anahtar ASC, CASE WHEN proje = ? THEN 0 ELSE 1 END ASC",
                (proje_val, proje_val),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT anahtar, deger, yazar, guncelleme, proje FROM pano "
                "ORDER BY anahtar ASC, proje ASC"
            ).fetchall()
    out: list[dict[str, Any]] = []
    seen_keys: set[str] = set()
    for r in rows:
        k_val = str(r["anahtar"])
        if proje_val and k_val in seen_keys:
            continue
        seen_keys.add(k_val)
        out.append(
            {
                "anahtar": k_val,
                "deger": str(r["deger"]),
                "yazar": str(r["yazar"]),
                "guncelleme": str(r["guncelleme"]),
                "proje": str(r["proje"] or ""),
            }
        )
    return out


def pano_sil(
    db_path: str, anahtar: str, proje: str = "", *, tumu_projeler: bool = False
) -> dict[str, Any]:
    """Ortak panodan belirtilen anahtarı (proje kapsamına saygı göstererek) siler."""
    key = (anahtar or "").strip()
    if not key:
        raise ValueError(_t("Anahtar boş olamaz.", "Key cannot be empty."))
    proje_val = _normalize_proje(proje)
    if not os.path.isfile(db_path):
        return {"anahtar": key, "proje": proje_val, "silindi": False}
    with _db_conn(db_path, write=True) as conn:
        if proje_val:
            cur = conn.execute(
                "DELETE FROM pano WHERE anahtar = ? AND proje = ?",
                (key, proje_val),
            )
        elif tumu_projeler:
            cur = conn.execute("DELETE FROM pano WHERE anahtar = ?", (key,))
        else:
            cur = conn.execute(
                "DELETE FROM pano WHERE anahtar = ? AND proje = ''",
                (key,),
            )
            if int(cur.rowcount or 0) == 0:
                rows = conn.execute(
                    "SELECT proje FROM pano WHERE anahtar = ?", (key,)
                ).fetchall()
                if len(rows) == 1:
                    cur = conn.execute(
                        "DELETE FROM pano WHERE anahtar = ? AND proje = ?",
                        (key, str(rows[0]["proje"] or "")),
                    )
        return {
            "anahtar": key,
            "proje": proje_val,
            "silindi": int(cur.rowcount or 0) > 0,
        }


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
    progress_cb: Any = None,
    progress_interval: float = 5.0,
) -> dict[str, Any]:
    """Açılmış bir sorunun yanıtlanmasını bekler; zaman aşımında durum='zaman_asimi'."""
    timeout = (
        max(0.1, float(zaman_asimi))
        if zaman_asimi is not None
        else get_default_soru_timeout()
    )
    deadline = time.time() + timeout
    t0 = time.monotonic()
    last_prog = t0
    prog_step = max(0.05, float(progress_interval))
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
                conn.execute(
                    "UPDATE mesajlar SET okundu = 1 WHERE konu = ? AND okundu = 0",
                    (f"soru:{soru_id}",),
                )
                row_after = conn.execute(
                    "SELECT * FROM sorular WHERE id = ?",
                    (soru_id,),
                ).fetchone()
            if row_after:
                return _row_to_soru(row_after)
            return {"id": soru_id, "durum": "zaman_asimi", "yanit": None}

        now_mono = time.monotonic()
        if callable(progress_cb) and (now_mono - last_prog) >= prog_step:
            last_prog = now_mono
            try:
                progress_cb(
                    round(now_mono - t0, 2),
                    float(timeout),
                    _t(
                        "Koordinatör yanıtı bekleniyor...",
                        "Waiting for coordinator answer...",
                    ),
                )
            except Exception:
                pass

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
    progress_cb: Any = None,
    progress_interval: float = 5.0,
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
        progress_cb=progress_cb,
        progress_interval=progress_interval,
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
            "UPDATE mesajlar SET okundu = 1 WHERE konu = ? AND okundu = 0",
            (f"soru:{target_id}",),
        )
        conn.execute(
            """
            INSERT INTO mesajlar (kanal, gonderen, alici, konu, icerik, okundu, zaman)
            VALUES (?, ?, ?, ?, ?, 1, ?)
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
        open_ids = [
            str(r["id"])
            for r in conn.execute(
                "SELECT id FROM sorular WHERE etiket = ? AND durum = 'bekliyor'",
                (etiket,),
            ).fetchall()
        ]
        cur = conn.execute(
            """
            UPDATE sorular SET durum = 'iptal'
            WHERE etiket = ? AND durum = 'bekliyor'
            """,
            (etiket,),
        )
        for sid in open_ids:
            conn.execute(
                "UPDATE mesajlar SET okundu = 1 WHERE konu = ? AND okundu = 0",
                (f"soru:{sid}",),
            )
        return int(cur.rowcount or 0)


def kopru_temizle(
    db_path: str, gun: int = 7, pano_gun: int | None = None
) -> dict[str, int]:
    """Belirtilen günden eski okunmuş mesajları, kapanmış soruları ve pano kayıtlarını siler."""
    if not os.path.isfile(db_path):
        return {"mesaj": 0, "soru": 0, "pano": 0}
    cutoff_iso = (datetime.now() - timedelta(days=max(0, int(gun)))).isoformat(
        timespec="seconds"
    )
    eff_pano_gun = gun if pano_gun is None else pano_gun
    pano_cutoff_iso = (
        datetime.now() - timedelta(days=max(0, int(eff_pano_gun)))
    ).isoformat(timespec="seconds")
    with _db_conn(db_path, write=True) as conn:
        cur_m = conn.execute(
            """
            DELETE FROM mesajlar
            WHERE zaman < ?
              AND (
                  okundu = 1
                  OR EXISTS (SELECT 1 FROM mesaj_okuma mo WHERE mo.mesaj_id = mesajlar.id)
              )
            """,
            (cutoff_iso,),
        )
        conn.execute(
            "DELETE FROM mesaj_okuma WHERE mesaj_id NOT IN (SELECT id FROM mesajlar)"
        )
        cur_s = conn.execute(
            "DELETE FROM sorular WHERE durum != 'bekliyor' AND sorulma_zamani < ?",
            (cutoff_iso,),
        )
        cur_p = conn.execute(
            "DELETE FROM pano WHERE guncelleme < ?",
            (pano_cutoff_iso,),
        )
        return {
            "mesaj": int(cur_m.rowcount or 0),
            "soru": int(cur_s.rowcount or 0),
            "pano": int(cur_p.rowcount or 0),
        }


def _effective_status_safe(meta: dict[str, Any]) -> str:
    try:
        from baton import ortam as _ortam

        return _ortam.effective_task_status(meta)
    except Exception:
        return str(meta.get("durum") or "bilinmiyor")


def gorev_durumu_ozetle(
    state_root: str,
    db_path: str,
    etiket: str = "",
    *,
    sadece_aktif: bool = False,
    limit: int = 20,
    arsiv_dahil: bool = False,
) -> list[dict[str, Any]]:
    """
    Ortak MCP araçları için $AJAN_DIZIN altındaki görevlerin salt-okunur durum
    özetini döner (aktifler önce, son güncellenenler üstte, varsayılan limit=20).
    """
    if not os.path.isdir(state_root):
        return []
    single_tag = (etiket or "").strip()
    targets = (
        [single_tag]
        if single_tag
        else sorted(os.listdir(state_root))
    )
    safe_limit = max(1, min(200, int(limit)))
    entries: list[tuple[int, float, dict[str, Any]]] = []
    for name in targets:
        if not single_tag and not arsiv_dahil and _ARCHIVE_SUFFIX_RE.search(name):
            continue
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
            mtime = os.path.getmtime(meta_path)
        except Exception:
            continue
        eff_durum = _effective_status_safe(meta)
        if sadece_aktif and eff_durum != "calisiyor":
            continue
        bekleyen = (
            bekleyen_sorulari_getir(db_path, etiket=name)
            if eff_durum == "calisiyor" or bool(single_tag)
            else []
        )
        item: dict[str, Any] = {
            "etiket": name,
            "durum": eff_durum,
            "tur": meta.get("tur", 1),
            "model": meta.get("model"),
            "son_adim": meta.get("son_adim"),
            "sure_s": meta.get("sure_s", 0.0),
            "yaz": list(meta.get("yaz", [])),
            "yazilan_dosyalar": list(meta.get("yazilan_dosyalar", [])),
        }
        if bekleyen:
            item["bekleyen_soru"] = bekleyen[0]
        rank = 0 if eff_durum == "calisiyor" else 1
        entries.append((rank, -mtime, item))
    entries.sort(key=lambda t: (t[0], t[1]))
    return [t[2] for t in entries[:safe_limit]]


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


def _infer_cwd_and_add_dirs(cleaned_files: list[str]) -> tuple[str | None, list[str]]:
    """Dosya listesinden güvenli cwd ve ek --add-dir dizinlerini çıkarır (asla '/' veya $HOME'a genişlemez)."""
    parents: list[str] = []
    seen: set[str] = set()
    for raw in cleaned_files:
        cand = os.path.abspath(os.path.expanduser(raw))
        p_dir = cand if os.path.isdir(cand) else (
            os.path.dirname(cand) if os.path.exists(cand) else ""
        )
        if p_dir and os.path.isdir(p_dir):
            real_p = os.path.realpath(p_dir)
            if real_p not in seen:
                seen.add(real_p)
                parents.append(real_p)
    home_real = os.path.realpath(os.path.expanduser("~"))
    tmp_real = os.path.realpath(tempfile.gettempdir())
    if parents:
        try:
            common = os.path.commonpath(parents)
        except ValueError:
            common = ""
        if (
            common
            and os.path.isdir(common)
            and common != os.path.sep
            and common != home_real
            and common != tmp_real
            and common not in ("/private/tmp", "/private/var")
            and len([p for p in common.split(os.sep) if p]) > 1
        ):
            return common, []
        return parents[0], parents[1:]
    cur = os.getcwd()
    return (cur if cur != os.path.sep else None), []


def _parse_claude_json_output(raw_out: str) -> dict[str, Any] | None:
    if not raw_out:
        return None
    try:
        cand = json.loads(raw_out)
        if isinstance(cand, dict):
            return cand
    except ValueError:
        pass
    for line in reversed(raw_out.splitlines()):
        stripped = line.strip()
        if stripped.startswith("{") and stripped.endswith("}"):
            try:
                cand = json.loads(stripped)
                if isinstance(cand, dict):
                    return cand
            except ValueError:
                continue
    return None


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
    progress_cb: Any = None,
    progress_interval: float = 2.0,
    max_budget_usd: float | None = None,
    fallback_model: str = "",
    oturum_kaydet: bool = False,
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

    cleaned_files = [
        str(d).strip() for d in (dosyalar or []) if str(d).strip()
    ]

    cwd: str | None = None
    extra_add_dirs: list[str] = []
    if calisma_dizini and calisma_dizini.strip():
        if "\x00" in calisma_dizini:
            err = _t(
                "Geçersiz çalışma dizini (NUL baytı içeremez).",
                "Invalid working directory (cannot contain NUL byte).",
            )
            return {"basarili": False, "yanit": "", "hata": err, "oturum_id": None}
        cand = os.path.abspath(os.path.expanduser(calisma_dizini.strip()))
        if not os.path.isdir(cand):
            err = (
                f"Working directory not found: {calisma_dizini}"
                if get_lang() == "en"
                else f"Çalışma dizini bulunamadı: {calisma_dizini}"
            )
            return {"basarili": False, "yanit": "", "hata": err, "oturum_id": None}
        cwd = cand
    elif cleaned_files:
        cwd, extra_add_dirs = _infer_cwd_and_add_dirs(cleaned_files)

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
    chosen_fallback = (
        fallback_model.strip()
        if fallback_model and fallback_model.strip()
        else os.environ.get("BATON_CLAUDE_FALLBACK_MODEL", "").strip()
    )
    clean_oturum_id = oturum_id.strip() if isinstance(oturum_id, str) else ""
    for param_name, raw_val, clean_val in (
        ("model", model, chosen_model),
        ("effort", effort, chosen_effort),
        ("fallback_model", fallback_model, chosen_fallback),
        ("oturum_id", oturum_id, clean_oturum_id),
    ):
        if (isinstance(raw_val, str) and "\x00" in raw_val) or (
            clean_val
            and (
                clean_val.startswith("-")
                or "\x00" in clean_val
                or any(ch.isspace() for ch in clean_val)
            )
        ):
            err = _t(
                f"Geçersiz {param_name} parametresi ('-' ile başlayamaz, boşluk/NUL içeremez): {clean_val or raw_val!r}",
                f"Invalid {param_name} parameter (cannot start with '-' or contain whitespace/NUL): {clean_val or raw_val!r}",
            )
            return {"basarili": False, "yanit": "", "hata": err, "oturum_id": None}
    eff_budget: float | None = max_budget_usd
    if eff_budget is None:
        raw_b = os.environ.get("BATON_CLAUDE_MAX_BUDGET_USD", "").strip()
        if raw_b:
            try:
                val_b = float(raw_b)
                if val_b > 0:
                    eff_budget = val_b
            except ValueError:
                pass

    prompt_parts = [
        _t(
            "Kullanıcının yerel baton köprüsü üzerinden paralel çalışan mühendislik ortağından "
            "(Gemini) salt-okunur teknik danışma. Kısa, doğrudan ve kanıta dayalı yanıt ver.",
            "Peer engineering consultation via the user's local baton bridge (read-only mode). "
            "Please provide a concise, direct, evidence-based technical answer.",
        )
    ]
    if cleaned_files:
        label = _t("İlgili dosyalar", "Related files")
        prompt_parts.append(f"{label}: {', '.join(cleaned_files)}")
    if baglam and baglam.strip():
        ctx_label = _t("Bağlam", "Context")
        prompt_parts.append(f"{ctx_label}:\n{baglam.strip()}")
    q_label = _t("Soru", "Question")
    prompt_parts.append(f"{q_label}:\n{soru.strip()}")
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
        "--strict-mcp-config",
        "--safe-mode",
        "--restricted",
        "--permission-prompts",
        "none",
        "--exclude-dynamic-system-prompt-sections",
    ]
    for ad in extra_add_dirs:
        cmd.extend(["--add-dir", ad])
    if clean_oturum_id:
        cmd.extend(["--resume", clean_oturum_id])
    elif not oturum_kaydet:
        cmd.append("--no-session-persistence")
    if eff_budget is not None and float(eff_budget) > 0:
        cmd.extend(["--max-budget-usd", str(eff_budget)])
    if chosen_fallback:
        cmd.extend(["--fallback-model", chosen_fallback])

    child_env = dict(os.environ)
    child_env["BATON_DEPTH"] = str(depth + 1)
    eff_timeout = max(5.0, float(zaman_asimi))
    t0 = time.monotonic()

    returncode = 0
    stdout_text = ""
    stderr_text = ""

    def _kill_pg(p: subprocess.Popen[str]) -> None:
        try:
            os.killpg(os.getpgid(p.pid), signal.SIGKILL)
        except OSError:
            try:
                p.kill()
            except OSError:
                pass

    try:
        if callable(progress_cb):
            proc = subprocess.Popen(
                cmd,
                cwd=cwd,
                env=child_env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                start_new_session=True,
            )
            comm_result: dict[str, str] = {"out": "", "err": ""}
            done_evt = threading.Event()

            def _reader() -> None:
                try:
                    out, err = proc.communicate()
                    comm_result["out"] = out or ""
                    comm_result["err"] = err or ""
                finally:
                    done_evt.set()

            reader_thread = threading.Thread(target=_reader, daemon=True)
            reader_thread.start()
            deadline = t0 + eff_timeout
            prog_step = max(0.05, float(progress_interval))
            timed_out = False
            try:
                while not done_evt.is_set():
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        timed_out = True
                        _kill_pg(proc)
                        reader_thread.join(timeout=2.0)
                        break
                    if done_evt.wait(min(prog_step, remaining)):
                        break
                    try:
                        progress_cb(
                            round(time.monotonic() - t0, 2),
                            eff_timeout,
                            _t(
                                "Claude danışmanlığı bekleniyor...",
                                "Waiting for Claude consultation...",
                            ),
                        )
                    except Exception:
                        pass
            except BaseException:
                _kill_pg(proc)
                reader_thread.join(timeout=2.0)
                raise
            if timed_out:
                raise subprocess.TimeoutExpired(cmd, eff_timeout)
            reader_thread.join(timeout=2.0)
            returncode = proc.returncode if proc.returncode is not None else 1
            stdout_text = comm_result["out"]
            stderr_text = comm_result["err"]
        else:
            proc = subprocess.Popen(
                cmd,
                cwd=cwd,
                env=child_env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                start_new_session=True,
            )
            try:
                out, err = proc.communicate(timeout=eff_timeout)
            except subprocess.TimeoutExpired:
                _kill_pg(proc)
                try:
                    proc.communicate(timeout=2.0)
                except Exception:
                    pass
                raise
            except BaseException:
                _kill_pg(proc)
                try:
                    proc.wait(timeout=1.0)
                except Exception:
                    pass
                raise
            returncode = proc.returncode if proc.returncode is not None else 1
            stdout_text = out or ""
            stderr_text = err or ""
    except subprocess.TimeoutExpired:
        err = (
            f"Claude advisory call timed out ({eff_timeout}s)."
            if get_lang() == "en"
            else f"Claude danışmanlık çağrısı zaman aşımına uğradı ({eff_timeout}s)."
        )
        return {"basarili": False, "yanit": "", "hata": err, "oturum_id": None}
    except OSError as e:
        return {"basarili": False, "yanit": "", "hata": str(e), "oturum_id": None}

    raw_out = stdout_text.strip()
    parsed = _parse_claude_json_output(raw_out)

    elapsed_ms = round((time.monotonic() - t0) * 1000)
    cost_usd = parsed.get("total_cost_usd") if parsed else None
    duration_ms = (
        parsed.get("duration_ms")
        if (parsed and parsed.get("duration_ms") is not None)
        else elapsed_ms
    )

    if returncode != 0 or (parsed and parsed.get("is_error")):
        err_detail = (
            str(parsed.get("result") or "")
            if parsed
            else (stderr_text or raw_out or f"exit code {returncode}").strip()
        )
        return {
            "basarili": False,
            "yanit": "",
            "hata": err_detail[:600],
            "oturum_id": parsed.get("session_id") if parsed else None,
            "cost_usd": cost_usd,
            "duration_ms": duration_ms,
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
                okundu=True,
            )
            mesaj_gonder(
                db_path,
                gonderen="claude-headless",
                alici="gemini",
                konu="claude_danis_yanit",
                icerik=answer,
                kanal="claude-danis",
                okundu=True,
            )
        except Exception:
            pass

    return {
        "basarili": True,
        "yanit": answer,
        "hata": None,
        "oturum_id": session_id,
        "oturum_kalici": bool(oturum_kaydet or (oturum_id and oturum_id.strip())),
        "model": chosen_model,
        "cost_usd": cost_usd,
        "duration_ms": duration_ms,
    }


# ---------------------------------------------------------------------------
# agy Görev-Kapsamlı Eklenti Üreticisi (.agents/plugins/baton/)
# ---------------------------------------------------------------------------
def write_agy_bridge_plugin(
    calisma_dir: str,
    script_path: str,
    etiket: str,
    state_root: str,
    *,
    proje: str = "",
) -> str:
    """
    Görev çalışma dizininde (`calisma/.agents/plugins/baton/`) görev-kapsamlı
    agy MCP eklentisi oluşturur. Global agy ayarlarına dokunmaz.
    """
    plugin_dir = os.path.join(calisma_dir, ".agents", "plugins", "baton")
    os.makedirs(plugin_dir, exist_ok=True)

    plugin_manifest = {
        "name": "baton",
        "version": "0.11.0",
        "description": "Baton local Claude-Gemini MCP bridge",
    }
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
    if proje and proje.strip():
        env_map["BATON_PROJE"] = proje.strip()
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

    if os.environ.get("AJAN_GEMINI_HOOKS", "1").strip().lower() not in (
        "0",
        "false",
        "no",
    ):
        py_q = shlex.quote(sys.executable)
        script_q = shlex.quote(os.path.abspath(script_path))
        tag_q = shlex.quote(etiket)
        hooks_cfg = {
            "baton-guard": {
                "PreToolUse": [
                    {
                        "matcher": "write_file|edit_file",
                        "hooks": [
                            {
                                "command": (
                                    f"{py_q} {script_q} _hook gemini-pre-write "
                                    f"--etiket {tag_q} --baton-managed"
                                )
                            }
                        ],
                    }
                ],
                "Stop": [
                    {
                        "command": (
                            f"{py_q} {script_q} _hook gemini-stop "
                            f"--etiket {tag_q} --baton-managed"
                        )
                    }
                ],
            }
        }
        hooks_path = os.path.join(plugin_dir, "hooks.json")
        with open(hooks_path, "w", encoding="utf-8") as hf:
            json.dump(hooks_cfg, hf, indent=2, ensure_ascii=False)
            hf.write("\n")
    return plugin_dir


# ---------------------------------------------------------------------------
# Salt-okunur diff / denetim yardımcıları (tembel baton import)
# ---------------------------------------------------------------------------
def _load_task_meta(state_root: str, etiket: str) -> tuple[str, dict[str, Any]] | None:
    et = (etiket or "").strip()
    tdir = _is_safe_child_dir(state_root, et)
    if tdir is None or not os.path.isdir(tdir):
        return None
    meta_path = os.path.join(tdir, "meta.json")
    if not os.path.isfile(meta_path):
        return None
    try:
        with open(meta_path, "r", encoding="utf-8") as f:
            loaded = json.load(f)
        if not isinstance(loaded, dict):
            return None
        return tdir, loaded
    except Exception:
        return None


def gorev_diff_oku(
    state_root: str,
    etiket: str,
    *,
    stat_only: bool = True,
    maks_karakter: int = 12000,
) -> dict[str, Any] | None:
    """Belirli bir görevin git diff çıktısını salt-okunur ve boyut-sınırlı döner."""
    et = (etiket or "").strip()
    loaded = _load_task_meta(state_root, et)
    if loaded is None:
        return None
    tdir, meta = loaded
    from baton import worktree as _wt

    res = _wt.collect_task_diff(meta, tdir, stat_only=stat_only)
    if res.get("error"):
        return {
            "etiket": et,
            "hata": _t(
                f"'{et}' görevi bir git deposuna bağlı değil.",
                f"Task '{et}' is not linked to a git repository.",
            ),
        }
    cap = max(500, min(100_000, int(maks_karakter)))
    raw_diff = "" if stat_only else str(res.get("diff") or "")
    kirpildi = len(raw_diff) > cap
    diff_text = raw_diff[:cap] if kirpildi else raw_diff
    files_list = list(res.get("files") or [])
    untracked_list = list(res.get("untracked") or [])
    untracked_set = set(untracked_list)
    tracked_list = [f for f in files_list if f not in untracked_set]
    return {
        "etiket": et,
        "is_worktree": bool(res.get("is_worktree")),
        "has_changes": bool(res.get("has_changes")),
        "files": files_list,
        "tracked_files": tracked_list,
        "untracked_files": untracked_list,
        "stat": str(res.get("stat") or ""),
        "diff": diff_text,
        "kirpildi": kirpildi,
    }


_LIST_SKIP_DIRS = frozenset(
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


_DIZIN_LISTELE_MAX_SCAN = 10_000


def dizin_listele_oku(
    state_root: str,
    etiket: str = "",
    *,
    dizin: str = "",
    desen: str = "",
    derinlik: int = 2,
    limit: int = 100,
) -> dict[str, Any]:
    """Kapsam-kilitli salt-okunur dizin dosya listesi döner (sandbox görevleri için)."""
    from baton import izinler as _izinler

    depth_cap = max(1, min(4, int(derinlik)))
    file_cap = max(1, min(200, int(limit)))
    pat = (desen or "").strip()
    req_dir = (dizin or "").strip()

    if "\x00" in req_dir or "\x00" in pat:
        return {
            "hata": _t(
                "Geçersiz dizin veya desen (NUL baytı içeremez).",
                "Invalid directory or pattern (cannot contain NUL byte).",
            )
        }

    target_roots: list[str] = []
    allowed_roots: list[str] | None = None
    if etiket and etiket.strip():
        loaded = _load_task_meta(state_root, etiket.strip())
        if loaded is None:
            return {
                "hata": _t(
                    f"Görev bulunamadı: {etiket}", f"Task not found: {etiket}"
                )
            }
        _, meta = loaded
        allowed_raw = list(meta.get("yaz") or []) + list(meta.get("oku") or [])
        allowed_roots = []
        seen_a: set[str] = set()
        for p in allowed_raw:
            if not isinstance(p, str) or not p.strip() or "\x00" in p:
                continue
            try:
                abs_p = os.path.abspath(os.path.expanduser(p.strip()))
                real_p = os.path.realpath(abs_p)
            except (ValueError, OSError):
                continue
            if real_p not in seen_a and os.path.isdir(real_p):
                seen_a.add(real_p)
                allowed_roots.append(real_p)
        if not allowed_roots:
            return {
                "hata": _t(
                    "Bu görev için izinli --yaz veya --oku dizini yok.",
                    "No allowed --yaz or --oku directories for this task.",
                )
            }
        if req_dir:
            try:
                cand_abs = os.path.abspath(os.path.expanduser(req_dir))
                cand_real = os.path.realpath(cand_abs)
            except (ValueError, OSError) as e:
                return {
                    "hata": _t(
                        f"Geçersiz dizin yolu: {e}",
                        f"Invalid directory path: {e}",
                    )
                }
            if not any(
                _izinler.path_covers(ar, cand_real) for ar in allowed_roots
            ):
                return {
                    "hata": _t(
                        f"Dizin görev kapsamı dışında: {req_dir}",
                        f"Directory outside task scope: {req_dir}",
                    )
                }
            if not os.path.isdir(cand_real):
                return {
                    "hata": _t(
                        f"Dizin bulunamadı: {req_dir}",
                        f"Directory not found: {req_dir}",
                    )
                }
            target_roots = [cand_real]
        else:
            target_roots = allowed_roots
    else:
        if not req_dir:
            return {
                "hata": _t(
                    "etiket olmadan dizin parametresi zorunludur.",
                    "dizin parameter is required when no task tag is set.",
                )
            }
        try:
            cand_real = os.path.realpath(
                os.path.abspath(os.path.expanduser(req_dir))
            )
        except (ValueError, OSError) as e:
            return {
                "hata": _t(
                    f"Geçersiz dizin yolu: {e}",
                    f"Invalid directory path: {e}",
                )
            }
        if not os.path.isdir(cand_real):
            return {
                "hata": _t(
                    f"Dizin bulunamadı: {req_dir}",
                    f"Directory not found: {req_dir}",
                )
            }
        target_roots = [cand_real]

    dosyalar: list[str] = []
    kirpildi = False
    scanned = 0
    max_scan = _DIZIN_LISTELE_MAX_SCAN
    for root_dir in target_roots:
        for cur_root, dirnames, filenames in os.walk(root_dir, followlinks=False):
            rel_dir = os.path.relpath(cur_root, root_dir)
            depth = 0 if rel_dir == "." else rel_dir.count(os.sep) + 1
            kept_dirs: list[str] = []
            for d in sorted(dirnames):
                scanned += 1
                if scanned > max_scan:
                    kirpildi = True
                    break
                if d in _LIST_SKIP_DIRS or d.startswith("."):
                    continue
                if os.path.islink(os.path.join(cur_root, d)):
                    continue
                kept_dirs.append(d)
            if kirpildi:
                dirnames[:] = []
                break
            dirnames[:] = [] if depth >= depth_cap else kept_dirs
            for fn in sorted(filenames):
                scanned += 1
                if scanned > max_scan:
                    kirpildi = True
                    break
                if fn.startswith("."):
                    continue
                full_p = os.path.join(cur_root, fn)
                if os.path.islink(full_p):
                    if not os.path.exists(full_p):
                        continue
                    try:
                        real_target = os.path.realpath(full_p)
                    except (ValueError, OSError):
                        continue
                    if allowed_roots is not None and not any(
                        _izinler.path_covers(ar, real_target)
                        for ar in allowed_roots
                    ):
                        continue
                rel_p = fn if rel_dir == "." else os.path.join(rel_dir, fn)
                if pat and not (
                    fnmatch.fnmatch(fn, pat)
                    or fnmatch.fnmatch(rel_p, pat)
                    or pat.lower() in rel_p.lower()
                ):
                    continue
                if len(dosyalar) >= file_cap:
                    kirpildi = True
                    break
                dosyalar.append(full_p)
            if kirpildi:
                break
        if kirpildi:
            break

    return {
        "kokler": target_roots,
        "dosyalar": dosyalar,
        "adet": len(dosyalar),
        "kirpildi": kirpildi,
        "hata": None,
    }


def gorev_denetle_oku(state_root: str, etiket: str) -> dict[str, Any] | None:
    """Belirli bir görevin diff'ini pasif statik denetleyici ile inceler."""
    et = (etiket or "").strip()
    loaded = _load_task_meta(state_root, et)
    if loaded is None:
        return None
    tdir, meta = loaded
    from baton import denetle as _denetle
    from baton import worktree as _wt

    diff_res = _wt.collect_task_diff(meta, tdir, stat_only=False)
    if diff_res.get("error"):
        return {
            "etiket": et,
            "hata": _t(
                f"'{et}' görevi bir git deposuna bağlı değil.",
                f"Task '{et}' is not linked to a git repository.",
            ),
        }
    audit_res = _denetle.audit_task_diff(meta, diff_res)
    return {"etiket": et, **audit_res}


# ---------------------------------------------------------------------------
# Sıfır Bağımlılıklı Stdio MCP Sunucusu (JSON-RPC 2.0)
# ---------------------------------------------------------------------------
def _tool_annotations(
    *,
    read_only: bool = False,
    destructive: bool = False,
    idempotent: bool = False,
    open_world: bool = False,
) -> dict[str, bool]:
    return {
        "readOnlyHint": read_only,
        "destructiveHint": destructive,
        "idempotentHint": idempotent,
        "openWorldHint": open_world,
    }


def _build_mcp_tools(
    rol: str, *, etiket: str = "", allow_elicitation: bool = False
) -> list[dict[str, Any]]:
    common: list[dict[str, Any]] = [
        {
            "name": "mesaj_gonder",
            "description": _t(
                "Ortak Claude-Gemini mesaj otobüsüne mesaj gönderir.",
                "Send a message on the shared Claude-Gemini message bus.",
            ),
            "annotations": _tool_annotations(
                read_only=False, destructive=False, idempotent=False, open_world=False
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "alici": {
                        "type": "string",
                        "description": _t(
                            "Hedef ajan: 'claude', 'gemini', 'hepsi' veya 'gemini:<etiket>'.",
                            "Recipient: 'claude', 'gemini', 'hepsi', or 'gemini:<tag>'.",
                        ),
                    },
                    "icerik": {
                        "type": "string",
                        "description": _t("Mesaj içeriği.", "Message content."),
                    },
                    "kanal": {
                        "type": "string",
                        "description": _t(
                            "İsteğe bağlı kanal veya görev etiketi (varsayılan: aktif etiket veya 'genel').",
                            "Optional channel or task tag (default: active tag or 'genel').",
                        ),
                    },
                    "konu": {
                        "type": "string",
                        "description": _t(
                            "İsteğe bağlı kısa konu başlığı.",
                            "Optional short subject.",
                        ),
                    },
                },
                "required": ["alici", "icerik"],
            },
            "outputSchema": {
                "type": "object",
                "properties": {
                    "id": {"type": "integer"},
                    "kanal": {"type": "string"},
                    "gonderen": {"type": "string"},
                    "alici": {"type": "string"},
                    "konu": {"type": "string"},
                    "icerik": {"type": "string"},
                    "okundu": {"type": "boolean"},
                    "zaman": {"type": "string"},
                    "yeni_mesajlar": {"type": "array"},
                },
            },
        },
        {
            "name": "mesajlari_oku",
            "description": _t(
                "Ortak mesaj otobüsünden bekleyen veya son mesajları okur.",
                "Read pending or recent messages from the shared message bus.",
            ),
            "annotations": _tool_annotations(
                read_only=False, destructive=False, idempotent=True, open_world=False
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "kanal": {"type": "string"},
                    "alici": {"type": "string"},
                    "sadece_okunmamis": {"type": "boolean"},
                    "okundu_isaretle": {"type": "boolean"},
                    "limit": {"type": "integer"},
                },
            },
            "outputSchema": {
                "type": "object",
                "properties": {
                    "mesajlar": {"type": "array", "items": {"type": "object"}},
                    "adet": {"type": "integer"},
                },
            },
        },
        {
            "name": "pano_yaz",
            "description": _t(
                "Ortak koordinasyon panosuna bir karar, durum veya sözleşme notu yazar.",
                "Write or update a decision, status, or contract note on the shared board.",
            ),
            "annotations": _tool_annotations(
                read_only=False, destructive=False, idempotent=True, open_world=False
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "anahtar": {"type": "string"},
                    "deger": {"type": "string"},
                    "proje": {
                        "type": "string",
                        "description": _t(
                            "İsteğe bağlı proje kapsamı (varsayılan: BATON_PROJE veya global).",
                            "Optional project scope (default: BATON_PROJE or global).",
                        ),
                    },
                },
                "required": ["anahtar", "deger"],
            },
            "outputSchema": {
                "type": "object",
                "properties": {
                    "anahtar": {"type": "string"},
                    "deger": {"type": "string"},
                    "yazar": {"type": "string"},
                    "guncelleme": {"type": "string"},
                    "proje": {"type": "string"},
                    "yeni_mesajlar": {"type": "array"},
                },
            },
        },
        {
            "name": "pano_oku",
            "description": _t(
                "Ortak koordinasyon panosundaki tek bir anahtarı veya tüm kayıtları okur.",
                "Read one key or all entries from the shared coordination board.",
            ),
            "annotations": _tool_annotations(
                read_only=True, destructive=False, idempotent=True, open_world=False
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "anahtar": {"type": "string"},
                    "proje": {"type": "string"},
                },
            },
            "outputSchema": {
                "type": "object",
                "properties": {
                    "kayitlar": {"type": "array", "items": {"type": "object"}},
                    "adet": {"type": "integer"},
                },
            },
        },
        {
            "name": "pano_sil",
            "description": _t(
                "Ortak koordinasyon panosundan belirtilen anahtarı siler.",
                "Delete an entry by key from the shared coordination board.",
            ),
            "annotations": _tool_annotations(
                read_only=False, destructive=True, idempotent=True, open_world=False
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "anahtar": {"type": "string"},
                    "proje": {"type": "string"},
                },
                "required": ["anahtar"],
            },
            "outputSchema": {
                "type": "object",
                "properties": {
                    "anahtar": {"type": "string"},
                    "proje": {"type": "string"},
                    "silindi": {"type": "boolean"},
                },
            },
        },
        {
            "name": "sorulari_listele",
            "description": _t(
                "Canlı soru-cevap kuyruğundaki bekleyen veya tüm soruları listeler.",
                "List pending or all questions in the live Q&A queue.",
            ),
            "annotations": _tool_annotations(
                read_only=True, destructive=False, idempotent=True, open_world=False
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "etiket": {"type": "string"},
                    "sadece_bekleyen": {"type": "boolean"},
                },
            },
            "outputSchema": {
                "type": "object",
                "properties": {
                    "sorular": {"type": "array", "items": {"type": "object"}},
                    "adet": {"type": "integer"},
                },
            },
        },
        {
            "name": "gorev_durumu",
            "description": _t(
                "Aktif veya tamamlanmış baton görevlerinin durumunu, yazma kapsamını "
                "ve dokunulan dosyalarını salt-okunur listeler (paralel çakışmayı önlemek için).",
                "List active or completed baton tasks, write scopes, and touched files read-only.",
            ),
            "annotations": _tool_annotations(
                read_only=True, destructive=False, idempotent=True, open_world=False
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "etiket": {"type": "string"},
                    "sadece_aktif": {"type": "boolean"},
                    "limit": {"type": "integer"},
                },
            },
            "outputSchema": {
                "type": "object",
                "properties": {
                    "gorevler": {"type": "array", "items": {"type": "object"}},
                    "adet": {"type": "integer"},
                    "yeni_mesajlar": {"type": "array", "items": {"type": "object"}},
                },
            },
        },
        {
            "name": "gorev_raporu",
            "description": _t(
                "Belirli bir baton görevinin özet raporunu ve köprü kayıtlarını salt-okunur döner.",
                "Return the summary report and bridge records for a baton task read-only.",
            ),
            "annotations": _tool_annotations(
                read_only=True, destructive=False, idempotent=True, open_world=False
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "etiket": {"type": "string"},
                },
                "required": ["etiket"],
            },
            "outputSchema": {
                "type": "object",
                "properties": {
                    "etiket": {"type": "string"},
                    "durum": {"type": ["string", "null"]},
                    "tur": {"type": "integer"},
                    "sure_s": {"type": "number"},
                    "rapor": {"type": ["object", "null"]},
                    "hata": {"type": ["string", "null"]},
                    "reddedilen_eylemler": {"type": "array", "items": {}},
                    "kopru_sorulari": {"type": "array", "items": {"type": "object"}},
                    "kopru_mesajlari": {"type": "array", "items": {"type": "object"}},
                },
            },
        },
        {
            "name": "gorev_diff",
            "description": _t(
                "Bir baton görevinin git diff özetini veya kırpılmış tam diff çıktısını salt-okunur döner.",
                "Return a baton task's git diff summary (default stat_only=true) or truncated patch read-only.",
            ),
            "annotations": _tool_annotations(
                read_only=True, destructive=False, idempotent=True, open_world=False
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "etiket": {"type": "string"},
                    "stat_only": {"type": "boolean"},
                    "maks_karakter": {"type": "integer"},
                },
                "required": ["etiket"],
            },
            "outputSchema": {
                "type": "object",
                "properties": {
                    "etiket": {"type": "string"},
                    "is_worktree": {"type": "boolean"},
                    "has_changes": {"type": "boolean"},
                    "files": {"type": "array", "items": {"type": "string"}},
                    "tracked_files": {"type": "array", "items": {"type": "string"}},
                    "untracked_files": {"type": "array", "items": {"type": "string"}},
                    "stat": {"type": "string"},
                    "diff": {"type": "string"},
                    "kirpildi": {"type": "boolean"},
                    "hata": {"type": ["string", "null"]},
                },
            },
        },
        {
            "name": "gorev_denetle",
            "description": _t(
                "Bir baton görevinin diff çıktısını test gevşetme, kapsam ihlali, silme ve gizli anahtar açısından statik denetler.",
                "Statically audit a baton task diff for relaxed tests, scope violations, deletions, and secrets.",
            ),
            "annotations": _tool_annotations(
                read_only=True, destructive=False, idempotent=True, open_world=False
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "etiket": {"type": "string"},
                },
                "required": ["etiket"],
            },
            "outputSchema": {
                "type": "object",
                "properties": {
                    "etiket": {"type": "string"},
                    "temiz": {"type": "boolean"},
                    "uyari_sayisi": {"type": "integer"},
                    "dosyalar": {"type": "array", "items": {"type": "string"}},
                    "bulgular": {"type": "array", "items": {"type": "object"}},
                    "hata": {"type": ["string", "null"]},
                },
            },
        },
    ]

    claude_sor_tool: dict[str, Any] = {
        "name": "claude_sor",
        "description": _t(
            "Çalışma anında kritik bir belirsizlikte koordinatör Claude'a canlı soru sorar "
            "ve yanıt gelene kadar bekler (oturumu kapatmadan devam etmek için).",
            "Ask the coordinating Claude a live question on critical ambiguity and wait "
            "for the reply without ending the session.",
        ),
        "annotations": _tool_annotations(
            read_only=False, destructive=False, idempotent=False, open_world=False
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "soru": {
                    "type": "string",
                    "description": _t("Kısa ve net soru.", "Short, clear question."),
                },
                "baglam": {
                    "type": "string",
                    "description": _t(
                        "İlgili dosya/satır veya seçenekler (isteğe bağlı).",
                        "Relevant file/line or options (optional).",
                    ),
                },
                "zaman_asimi": {
                    "type": "number",
                    "description": _t(
                        "Bekleme süresi saniye (varsayılan 180).",
                        "Wait timeout in seconds (default 180).",
                    ),
                },
                "secenekler": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": _t(
                        "İsteğe bağlı çoktan seçmeli seçenek listesi (MCP elicitation destekliyse kullanılır).",
                        "Optional choice list (used when client supports MCP elicitation).",
                    ),
                },
            },
            "required": ["soru"],
        },
        "outputSchema": {
            "type": "object",
            "properties": {
                "id": {"type": "string"},
                "etiket": {"type": "string"},
                "gonderen": {"type": "string"},
                "soru": {"type": "string"},
                "baglam": {"type": "string"},
                "durum": {"type": "string"},
                "yanit": {"type": ["string", "null"]},
                "yanitlayan": {"type": ["string", "null"]},
                "sorulma_zamani": {"type": "string"},
                "yanit_zamani": {"type": ["string", "null"]},
                "kaynak": {"type": "string"},
                "mesaj": {"type": "string"},
            },
        },
    }

    claude_danis_tool: dict[str, Any] = {
        "name": "claude_danis",
        "description": _t(
            "Bağımsız (üst düzey) oturumda salt-okunur başsız Claude'a (sonnet, plan modu) "
            "mimari veya kod inceleme sorusu sorar. Alt ajan derinliğinde (BATON_DEPTH>=1) kapalıdır.",
            "Consult headless read-only Claude (sonnet, plan mode) for architecture or review "
            "questions from a top-level session. Disabled at delegated depth (BATON_DEPTH>=1).",
        ),
        "annotations": _tool_annotations(
            read_only=True, destructive=False, idempotent=False, open_world=True
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "soru": {"type": "string"},
                "baglam": {"type": "string"},
                "calisma_dizini": {"type": "string"},
                "dosyalar": {"type": "array", "items": {"type": "string"}},
                "oturum_id": {"type": "string"},
                "oturum_kaydet": {"type": "boolean"},
                "model": {"type": "string"},
                "effort": {"type": "string"},
                "max_budget_usd": {"type": "number"},
                "fallback_model": {"type": "string"},
                "zaman_asimi": {"type": "number"},
            },
            "required": ["soru"],
        },
        "outputSchema": {
            "type": "object",
            "properties": {
                "basarili": {"type": "boolean"},
                "yanit": {"type": "string"},
                "hata": {"type": ["string", "null"]},
                "oturum_id": {"type": ["string", "null"]},
                "oturum_kalici": {"type": "boolean"},
                "model": {"type": "string"},
                "cost_usd": {"type": ["number", "null"]},
                "duration_ms": {"type": "number"},
            },
        },
    }

    dizin_listele_tool: dict[str, Any] = {
        "name": "dizin_listele",
        "description": _t(
            "Görevin izinli --oku/--yaz dizinlerindeki dosyaları salt-okunur ve kapsam-kilitli listeler "
            "(sandbox altında read_file öncesi dosya adlarını keşfetmek için).",
            "List files inside the task's allowed --oku/--yaz directories read-only and scope-locked "
            "(for discovering file paths before read_file under sandbox).",
        ),
        "annotations": _tool_annotations(
            read_only=True, destructive=False, idempotent=True, open_world=False
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "dizin": {
                    "type": "string",
                    "description": _t(
                        "İsteğe bağlı alt dizin (boşsa tüm izinli kökler listelenir).",
                        "Optional subdirectory (defaults to all allowed roots).",
                    ),
                },
                "desen": {
                    "type": "string",
                    "description": _t(
                        "İsteğe bağlı glob/metin filtresi (ör. '*.jpg').",
                        "Optional glob/substring filter (e.g. '*.jpg').",
                    ),
                },
                "derinlik": {"type": "integer"},
                "limit": {"type": "integer"},
            },
        },
        "outputSchema": {
            "type": "object",
            "properties": {
                "kokler": {"type": "array", "items": {"type": "string"}},
                "dosyalar": {"type": "array", "items": {"type": "string"}},
                "adet": {"type": "integer"},
                "kirpildi": {"type": "boolean"},
                "hata": {"type": ["string", "null"]},
            },
        },
    }

    claude_tools: list[dict[str, Any]] = [
        {
            "name": "soru_yanitla",
            "description": _t(
                "Çalışan Gemini görevinden gelen bekleyen soruyu yanıtlayarak ajanı hemen devam ettirir.",
                "Answer a pending question from a running Gemini task so it resumes immediately.",
            ),
            "annotations": _tool_annotations(
                read_only=False, destructive=False, idempotent=False, open_world=False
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
            "outputSchema": {
                "type": "object",
                "properties": {
                    "id": {"type": "string"},
                    "etiket": {"type": "string"},
                    "gonderen": {"type": "string"},
                    "soru": {"type": "string"},
                    "baglam": {"type": "string"},
                    "durum": {"type": "string"},
                    "yanit": {"type": ["string", "null"]},
                    "yanitlayan": {"type": ["string", "null"]},
                    "sorulma_zamani": {"type": "string"},
                    "yanit_zamani": {"type": ["string", "null"]},
                },
            },
        },
    ]

    if rol == "gemini":
        has_etiket = bool(etiket and etiket.strip())
        # Global agy MCP sunucusu delege edilmiş görev içinde (BATON_DEPTH>=max, etiketsiz)
        # tekrar yüklendiğinde görev-kapsamlı baton_bridge ile araçları çiftleme.
        if (
            get_depth() >= get_max_depth()
            and not has_etiket
            and os.environ.get("BATON_CANLI_KOORDINATOR") != "1"
        ):
            return []
        active_gemini: list[dict[str, Any]] = []
        if has_etiket:
            active_gemini.append(dizin_listele_tool)
        has_live_coord = (
            os.environ.get("BATON_CANLI_KOORDINATOR") == "1"
            or has_etiket
            or allow_elicitation
        )
        if has_live_coord:
            active_gemini.append(claude_sor_tool)
        if get_depth() < get_max_depth():
            active_gemini.append(claude_danis_tool)
        return common + active_gemini
    if rol == "claude":
        return common + claude_tools
    return common + [dizin_listele_tool, claude_sor_tool, claude_danis_tool] + claude_tools


def _peek_peer_messages(
    db_path: str, rol: str, etiket: str, sender: str, limit: int = 5
) -> list[dict[str, Any]]:
    if rol not in ("gemini", "claude") or not os.path.isfile(db_path):
        return []
    targets: str | list[str] = (
        [rol, f"{rol}:{etiket}"] if (etiket and etiket.strip()) else rol
    )
    items = mesajlari_oku(
        db_path,
        alici=targets,
        sadece_okunmamis=True,
        limit=limit,
        okundu_isaretle=False,
        okuyucu=sender,
    )
    return [m for m in items if m.get("gonderen") != sender]


def build_elicitation_request(
    req_id: str, message: str, requested_schema: dict[str, Any]
) -> dict[str, Any]:
    """MCP elicitation/create JSON-RPC 2.0 isteğini oluşturur."""
    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "method": "elicitation/create",
        "params": {
            "message": message,
            "requestedSchema": requested_schema,
        },
    }


def parse_elicitation_response(resp: dict[str, Any]) -> dict[str, Any]:
    """İstemcinin elicitation/create yanıtını ayrıştırır."""
    if not isinstance(resp, dict) or "error" in resp:
        return {"action": "decline", "yanit": ""}
    result = resp.get("result")
    if not isinstance(result, dict):
        return {"action": "decline", "yanit": ""}
    action = str(result.get("action") or "decline").strip().lower()
    content = result.get("content")
    yanit = ""
    if isinstance(content, dict):
        raw_val = content.get("yanit")
        if raw_val is None and content:
            raw_val = next(iter(content.values()))
        if raw_val is not None:
            yanit = str(raw_val).strip()
    return {"action": action, "yanit": yanit}


def _snapshot_channel_state(db_path: str) -> tuple[set[str], int]:
    """Kanal yoklama döngüsü için başlangıç soru ve mesaj konumunu yakalar."""
    seen_q: set[str] = set()
    last_msg_id = 0
    if not os.path.isfile(db_path):
        return seen_q, last_msg_id
    try:
        with _db_conn(db_path) as conn:
            for r in conn.execute(
                "SELECT id FROM sorular WHERE durum = 'bekliyor'"
            ).fetchall():
                seen_q.add(str(r["id"]))
            row = conn.execute(
                "SELECT COALESCE(MAX(id), 0) AS max_id FROM mesajlar"
            ).fetchone()
            if row:
                last_msg_id = int(row["max_id"] or 0)
    except Exception:
        pass
    return seen_q, last_msg_id


def _poll_channel_events(
    db_path: str,
    seen_q_ids: set[str],
    last_msg_id: int,
    sender: str,
    etiket: str = "",
) -> tuple[list[dict[str, Any]], int]:
    """Yeni bekleyen sorular ve Claude mesajlarını Claude Code channel biçiminde döner."""
    events: list[dict[str, Any]] = []
    if not os.path.isfile(db_path):
        return events, last_msg_id
    targets = ["claude", "hepsi"]
    if sender and sender not in targets:
        targets.append(sender)
    if etiket and etiket.strip():
        scoped = f"claude:{etiket.strip()}"
        if scoped not in targets:
            targets.append(scoped)
    placeholders = ",".join("?" for _ in targets)
    try:
        with _db_conn(db_path) as conn:
            q_rows = conn.execute(
                "SELECT id, etiket, soru, baglam, sorulma_zamani FROM sorular "
                "WHERE durum = 'bekliyor' ORDER BY sorulma_zamani ASC"
            ).fetchall()
            for r in q_rows:
                qid = str(r["id"])
                if qid in seen_q_ids:
                    continue
                seen_q_ids.add(qid)
                ctx_ek = f" ({r['baglam']})" if r["baglam"] else ""
                events.append(
                    {
                        "content": f"[{r['etiket']}] SORU ({qid}): {r['soru']}{ctx_ek}",
                        "meta": {
                            "type": "question",
                            "soru_id": qid,
                            "etiket": str(r["etiket"]),
                            "zaman": str(r["sorulma_zamani"]),
                        },
                    }
                )
            m_rows = conn.execute(
                f"SELECT id, kanal, gonderen, alici, konu, icerik, zaman "
                f"FROM mesajlar WHERE id > ? AND alici IN ({placeholders}) "
                f"AND gonderen != ? AND gonderen != 'claude' "
                f"AND COALESCE(konu, '') NOT LIKE 'soru:%' ORDER BY id ASC",
                [last_msg_id, *targets, sender],
            ).fetchall()
            for r in m_rows:
                mid = int(r["id"])
                if mid > last_msg_id:
                    last_msg_id = mid
                konu_ek = f" [{r['konu']}]" if r["konu"] else ""
                events.append(
                    {
                        "content": f"({r['kanal']}) {r['gonderen']}{konu_ek}: {r['icerik']}",
                        "meta": {
                            "type": "message",
                            "id": str(mid),
                            "kanal": str(r["kanal"]),
                            "gonderen": str(r["gonderen"]),
                            "zaman": str(r["zaman"]),
                        },
                    }
                )
    except Exception:
        pass
    return events, last_msg_id


def _safe_int(val: Any, default: int) -> int:
    if val is None or isinstance(val, bool):
        return default
    try:
        return int(val)
    except (ValueError, TypeError) as e:
        raise ValueError(f"invalid integer: {val!r}") from e


def _safe_float(val: Any, default: float | None = None) -> float | None:
    if val is None:
        return default
    if isinstance(val, bool):
        raise ValueError(f"invalid number: {val!r}")
    try:
        return float(val)
    except (ValueError, TypeError) as e:
        raise ValueError(f"invalid number: {val!r}") from e


def handle_mcp_tool_call(
    tool_name: str,
    arguments: dict[str, Any],
    *,
    db_path: str,
    rol: str = "hepsi",
    etiket: str = "",
    state_root: str | None = None,
    progress_cb: Any = None,
    elicitation_cb: Any = None,
    allow_elicitation: bool = False,
) -> tuple[dict[str, Any], bool]:
    """MCP araç çağrısını işler; (sonuç_sözlüğü, is_error) döner."""
    args = arguments if isinstance(arguments, dict) else {}
    sender = f"{rol}:{etiket}" if (etiket and rol in ("gemini", "claude")) else rol
    allowed_tools = {
        t["name"]
        for t in _build_mcp_tools(
            rol,
            etiket=etiket,
            allow_elicitation=allow_elicitation or callable(elicitation_cb),
        )
    }
    if tool_name not in allowed_tools:
        return {
            "hata": _t(
                f"Rol '{rol}' için yetkisiz veya bağlam dışı araç: {tool_name}",
                f"Tool '{tool_name}' is not authorized or available in this context for role '{rol}'.",
            )
        }, True

    eff_root = state_root or os.path.dirname(os.path.abspath(db_path))
    default_proje = _normalize_proje(os.environ.get("BATON_PROJE", ""))

    if tool_name == "mesaj_gonder":
        alici = str(args.get("alici") or "").strip()
        icerik = str(args.get("icerik") or "")
        if not alici or not icerik.strip():
            return {
                "hata": _t(
                    "alici ve icerik zorunludur.",
                    "alici and icerik are required.",
                )
            }, True
        kanal = str(args.get("kanal") or etiket or "genel")
        konu = str(args.get("konu") or "")
        res = mesaj_gonder(
            db_path, gonderen=sender, alici=alici, icerik=icerik, kanal=kanal, konu=konu
        )
        unread = _peek_peer_messages(db_path, rol, etiket, sender)
        if unread:
            res["yeni_mesajlar"] = unread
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
        try:
            limit = _safe_int(args.get("limit"), 20)
        except ValueError as e:
            return {"hata": str(e)}, True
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
            return {
                "hata": _t("anahtar zorunludur.", "anahtar is required.")
            }, True
        deger = str(args.get("deger") or "")
        proje = str(args.get("proje") or default_proje).strip()
        res = pano_yaz(
            db_path, anahtar=anahtar, deger=deger, yazar=sender, proje=proje
        )
        unread = _peek_peer_messages(db_path, rol, etiket, sender)
        if unread:
            res["yeni_mesajlar"] = unread
        return res, False

    if tool_name == "pano_oku":
        anahtar = str(args.get("anahtar") or "")
        proje = str(args.get("proje") or default_proje).strip()
        kayitlar = pano_oku(db_path, anahtar=anahtar, proje=proje)
        return {"kayitlar": kayitlar, "adet": len(kayitlar)}, False

    if tool_name == "pano_sil":
        anahtar = str(args.get("anahtar") or "").strip()
        if not anahtar:
            return {
                "hata": _t("anahtar zorunludur.", "anahtar is required.")
            }, True
        proje = str(args.get("proje") or default_proje).strip()
        return pano_sil(db_path, anahtar=anahtar, proje=proje), False

    if tool_name == "sorulari_listele":
        et = str(args.get("etiket") or "")
        sadece_bekleyen = bool(args.get("sadece_bekleyen", True))
        items = sorulari_listele(
            db_path, etiket=et, sadece_bekleyen=sadece_bekleyen
        )
        return {"sorular": items, "adet": len(items)}, False

    if tool_name == "gorev_durumu":
        et = str(args.get("etiket") or "")
        sadece_aktif = bool(args.get("sadece_aktif", False))
        try:
            limit = _safe_int(args.get("limit"), 20)
        except ValueError as e:
            return {"hata": str(e)}, True
        items = gorev_durumu_ozetle(
            eff_root, db_path, etiket=et, sadece_aktif=sadece_aktif, limit=limit
        )
        res = {"gorevler": items, "adet": len(items)}
        unread = _peek_peer_messages(db_path, rol, etiket, sender)
        if unread:
            res["yeni_mesajlar"] = unread
        return res, False

    if tool_name == "gorev_raporu":
        et = str(args.get("etiket") or "").strip()
        if not et:
            return {
                "hata": _t("etiket zorunludur.", "etiket is required.")
            }, True
        rep = gorev_raporu_oku(eff_root, db_path, et)
        if rep is None:
            return {
                "hata": _t(f"Görev bulunamadı: {et}", f"Task not found: {et}")
            }, True
        return rep, False

    if tool_name == "gorev_diff":
        et = str(args.get("etiket") or "").strip()
        if not et:
            return {
                "hata": _t("etiket zorunludur.", "etiket is required.")
            }, True
        stat_only = bool(args.get("stat_only", True))
        try:
            maks_karakter = _safe_int(args.get("maks_karakter"), 12000)
        except ValueError as e:
            return {"hata": str(e)}, True
        diff_out = gorev_diff_oku(
            eff_root, et, stat_only=stat_only, maks_karakter=maks_karakter
        )
        if diff_out is None:
            return {
                "hata": _t(f"Görev bulunamadı: {et}", f"Task not found: {et}")
            }, True
        return diff_out, bool(diff_out.get("hata"))

    if tool_name == "gorev_denetle":
        et = str(args.get("etiket") or "").strip()
        if not et:
            return {
                "hata": _t("etiket zorunludur.", "etiket is required.")
            }, True
        audit_out = gorev_denetle_oku(eff_root, et)
        if audit_out is None:
            return {
                "hata": _t(f"Görev bulunamadı: {et}", f"Task not found: {et}")
            }, True
        return audit_out, bool(audit_out.get("hata"))

    if tool_name == "claude_sor":
        soru = str(args.get("soru") or "").strip()
        if not soru:
            return {
                "hata": _t("soru zorunludur.", "soru is required.")
            }, True
        baglam = str(args.get("baglam") or "")
        try:
            zaman_asimi = _safe_float(args.get("zaman_asimi"), None)
        except ValueError as e:
            return {"hata": str(e)}, True
        raw_sec = args.get("secenekler")
        secenekler = (
            [str(s).strip() for s in raw_sec if str(s).strip()]
            if isinstance(raw_sec, list)
            else []
        )
        et = etiket or str(args.get("etiket") or "genel")
        if (
            callable(elicitation_cb)
            and os.environ.get("BATON_CANLI_KOORDINATOR") != "1"
        ):
            el_res = elicitation_cb(
                soru,
                baglam,
                secenekler,
                zaman_asimi if zaman_asimi is not None else get_default_soru_timeout(),
            )
            if isinstance(el_res, dict):
                act = str(el_res.get("action") or "decline").lower()
                ans_txt = str(el_res.get("yanit") or "").strip()
                if act == "accept" and ans_txt:
                    qid = f"el-{uuid.uuid4().hex[:8]}"
                    try:
                        ac = soru_ac(
                            db_path,
                            etiket=et,
                            soru=soru,
                            baglam=baglam,
                            gonderen="gemini",
                        )
                        if ac.get("id"):
                            qid = str(ac["id"])
                            soru_yanitla(
                                db_path,
                                yanit=ans_txt,
                                soru_id=qid,
                                etiket=et,
                                yanitlayan="elicitation",
                            )
                            with _db_conn(db_path, write=True) as conn:
                                conn.execute(
                                    "UPDATE mesajlar SET okundu = 1 WHERE konu IN (?, ?)",
                                    (f"soru:{qid}", f"yanit:{qid}"),
                                )
                    except Exception:
                        pass
                    return {
                        "id": qid,
                        "etiket": et,
                        "durum": "yanitlandi",
                        "yanit": ans_txt,
                        "kaynak": "elicitation",
                    }, False
                if act == "timeout":
                    return {
                        "etiket": et,
                        "durum": "zaman_asimi",
                        "yanit": None,
                        "kaynak": "elicitation",
                    }, False
                if act == "cancel":
                    return {
                        "etiket": et,
                        "durum": "iptal",
                        "yanit": None,
                        "kaynak": "elicitation",
                    }, False
                return {
                    "etiket": et,
                    "durum": "reddedildi",
                    "yanit": None,
                    "kaynak": "elicitation",
                }, False
        sonuc = soru_ac_ve_bekle(
            db_path,
            etiket=et,
            soru=soru,
            baglam=baglam,
            zaman_asimi=zaman_asimi,
            gonderen="gemini",
            progress_cb=progress_cb,
        )
        is_err = sonuc.get("durum") == "limit_asildi"
        return sonuc, is_err

    if tool_name == "soru_yanitla":
        yanit = str(args.get("yanit") or "").strip()
        if not yanit:
            return {
                "hata": _t("yanit zorunludur.", "yanit is required.")
            }, True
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
            return {
                "hata": _t(
                    "Bekleyen eşleşen soru bulunamadı.",
                    "No matching pending question found.",
                )
            }, True
        return sonuc, False

    if tool_name == "dizin_listele":
        try:
            derinlik = _safe_int(args.get("derinlik"), 2)
            limit = _safe_int(args.get("limit"), 100)
        except ValueError as e:
            return {"hata": str(e)}, True
        res = dizin_listele_oku(
            eff_root,
            etiket=etiket,
            dizin=str(args.get("dizin") or ""),
            desen=str(args.get("desen") or ""),
            derinlik=derinlik,
            limit=limit,
        )
        return res, bool(res.get("hata"))

    if tool_name == "claude_danis":
        soru = str(args.get("soru") or "").strip()
        if not soru:
            return {
                "hata": _t("soru zorunludur.", "soru is required.")
            }, True
        raw_dosyalar = args.get("dosyalar")
        dosyalar = (
            [str(d) for d in raw_dosyalar if isinstance(d, str)]
            if isinstance(raw_dosyalar, list)
            else None
        )
        try:
            zaman_asimi = _safe_float(args.get("zaman_asimi"), DEFAULT_CLAUDE_TIMEOUT)
            max_budget = (
                _safe_float(args.get("max_budget_usd"), None)
                if args.get("max_budget_usd") is not None
                else None
            )
        except ValueError as e:
            return {"hata": str(e)}, True
        sonuc = claude_danis_calistir(
            soru=soru,
            baglam=str(args.get("baglam") or ""),
            calisma_dizini=str(args.get("calisma_dizini") or ""),
            model=str(args.get("model") or ""),
            effort=str(args.get("effort") or ""),
            oturum_id=str(args.get("oturum_id") or ""),
            dosyalar=dosyalar,
            zaman_asimi=(
                zaman_asimi if zaman_asimi is not None else DEFAULT_CLAUDE_TIMEOUT
            ),
            db_path=db_path,
            progress_cb=progress_cb,
            max_budget_usd=max_budget,
            fallback_model=str(args.get("fallback_model") or ""),
            oturum_kaydet=bool(args.get("oturum_kaydet", False)),
        )
        return sonuc, not bool(sonuc.get("basarili"))

    return {
        "hata": _t(
            f"Bilinmeyen araç: {tool_name}", f"Unknown tool: {tool_name}"
        )
    }, True


# ---------------------------------------------------------------------------
# MCP Resources & Prompts
# ---------------------------------------------------------------------------
def _build_mcp_resources() -> list[dict[str, Any]]:
    return [
        {
            "uri": "baton://tasks",
            "name": "tasks",
            "description": _t(
                "Aktif ve tamamlanmış baton görevlerinin özeti.",
                "Summary of active and completed baton tasks.",
            ),
            "mimeType": "application/json",
        },
        {
            "uri": "baton://board",
            "name": "board",
            "description": _t(
                "Ortak koordinasyon panosu kayıtları (proje kapsamına göre filtrelenir).",
                "Shared coordination board entries (scoped by BATON_PROJE when set).",
            ),
            "mimeType": "application/json",
        },
        {
            "uri": "baton://questions/pending",
            "name": "pending-questions",
            "description": _t(
                "Çalışan görevlerden gelen bekleyen canlı sorular.",
                "Pending live questions from running tasks.",
            ),
            "mimeType": "application/json",
        },
    ]


def _build_mcp_resource_templates() -> list[dict[str, Any]]:
    return [
        {
            "uriTemplate": "baton://tasks/{etiket}/report",
            "name": "task-report",
            "description": _t(
                "Bir baton görevinin JSON raporu ve köprü kayıtları.",
                "JSON report and bridge records for a baton task.",
            ),
            "mimeType": "application/json",
        },
        {
            "uriTemplate": "baton://tasks/{etiket}/diff",
            "name": "task-diff",
            "description": _t(
                "Bir baton görevinin salt-okunur git diff çıktısı.",
                "Read-only git diff output for a baton task.",
            ),
            "mimeType": "text/plain",
        },
    ]


def _read_mcp_resource(
    uri: str, *, db_path: str, eff_root: str
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    clean_uri = (uri or "").strip()
    if clean_uri == "baton://tasks":
        items = gorev_durumu_ozetle(eff_root, db_path)
        return {
            "contents": [
                {
                    "uri": clean_uri,
                    "mimeType": "application/json",
                    "text": json.dumps(items, ensure_ascii=False),
                }
            ]
        }, None
    if clean_uri == "baton://board":
        proje = os.environ.get("BATON_PROJE", "").strip()
        items = pano_oku(db_path, proje=proje)
        return {
            "contents": [
                {
                    "uri": clean_uri,
                    "mimeType": "application/json",
                    "text": json.dumps(items, ensure_ascii=False),
                }
            ]
        }, None
    if clean_uri == "baton://questions/pending":
        items = bekleyen_sorulari_getir(db_path)
        return {
            "contents": [
                {
                    "uri": clean_uri,
                    "mimeType": "application/json",
                    "text": json.dumps(items, ensure_ascii=False),
                }
            ]
        }, None

    prefix = "baton://tasks/"
    if clean_uri.startswith(prefix):
        rest = clean_uri[len(prefix) :]
        for suffix in ("/report", "/diff"):
            if rest.endswith(suffix):
                raw_tag = rest[: -len(suffix)]
                tag = unquote(raw_tag)
                if (
                    not tag
                    or "/" in tag
                    or "\\" in tag
                    or _is_safe_child_dir(eff_root, tag) is None
                ):
                    return None, {
                        "code": -32602,
                        "message": _t(
                            f"Geçersiz görev etiketi URI içinde: {raw_tag}",
                            f"Invalid task tag in URI: {raw_tag}",
                        ),
                    }
                if suffix == "/report":
                    rep = gorev_raporu_oku(eff_root, db_path, tag)
                    if rep is None:
                        return None, {
                            "code": -32002,
                            "message": _t(
                                f"Görev bulunamadı: {tag}",
                                f"Task not found: {tag}",
                            ),
                        }
                    return {
                        "contents": [
                            {
                                "uri": clean_uri,
                                "mimeType": "application/json",
                                "text": json.dumps(rep, ensure_ascii=False),
                            }
                        ]
                    }, None
                diff_out = gorev_diff_oku(
                    eff_root, tag, stat_only=False, maks_karakter=32000
                )
                if diff_out is None:
                    return None, {
                        "code": -32002,
                        "message": _t(
                            f"Görev bulunamadı: {tag}",
                            f"Task not found: {tag}",
                        ),
                    }
                if diff_out.get("hata"):
                    text_val = str(diff_out["hata"])
                else:
                    text_val = str(diff_out.get("diff") or diff_out.get("stat") or "")
                    if diff_out.get("kirpildi"):
                        text_val += _t(
                            "\n... [kırpıldı]\n", "\n... [truncated]\n"
                        )
                return {
                    "contents": [
                        {
                            "uri": clean_uri,
                            "mimeType": "text/plain",
                            "text": text_val,
                        }
                    ]
                }, None
        decoded_rest = unquote(rest)
        if ".." in decoded_rest or "\\" in decoded_rest:
            return None, {
                "code": -32602,
                "message": _t(
                    f"Geçersiz kaynak URI: {clean_uri}",
                    f"Invalid resource URI: {clean_uri}",
                ),
            }

    return None, {
        "code": -32002,
        "message": _t(
            f"Kaynak bulunamadı: {clean_uri}",
            f"Resource not found: {clean_uri}",
        ),
    }


def _is_valid_subscribable_uri(uri: str, eff_root: str) -> bool:
    clean_uri = (uri or "").strip()
    if clean_uri in ("baton://tasks", "baton://board", "baton://questions/pending"):
        return True
    prefix = "baton://tasks/"
    if clean_uri.startswith(prefix):
        rest = clean_uri[len(prefix) :]
        for suffix in ("/report", "/diff"):
            if rest.endswith(suffix):
                tag = unquote(rest[: -len(suffix)])
                if (
                    tag
                    and "/" not in tag
                    and "\\" not in tag
                    and _is_safe_child_dir(eff_root, tag) is not None
                ):
                    return True
    return False


def _resource_snapshot_digest(
    uri: str, *, db_path: str, eff_root: str
) -> str:
    res_ok, res_err = _read_mcp_resource(uri, db_path=db_path, eff_root=eff_root)
    raw = json.dumps(
        res_ok if res_err is None else {"error": res_err},
        sort_keys=True,
        ensure_ascii=False,
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _mcp_task_status(durum: str) -> str:
    if durum == "calisiyor":
        return "working"
    if durum == "bitti":
        return "completed"
    if durum == "iptal":
        return "cancelled"
    return "failed"


def _format_mcp_task(etiket: str, meta: dict[str, Any]) -> dict[str, Any]:
    from baton import ortam as _ortam

    eff_status = _ortam.effective_task_status(meta)
    return {
        "taskId": etiket,
        "status": _mcp_task_status(eff_status),
        "statusMessage": str(
            meta.get("hata") or meta.get("son_adim") or eff_status
        ),
        "createdAt": str(meta.get("baslangic_zamani") or ""),
        "lastUpdatedAt": str(
            meta.get("son_guncelleme") or meta.get("baslangic_zamani") or ""
        ),
        "ttl": None,
        "pollInterval": 2000,
    }


def _mcp_tasks_list(eff_root: str, *, limit: int = 50) -> dict[str, Any]:
    items: list[tuple[float, dict[str, Any]]] = []
    if os.path.isdir(eff_root):
        for entry in os.listdir(eff_root):
            if _ARCHIVE_SUFFIX_RE.search(entry):
                continue
            loaded = _load_task_meta(eff_root, entry)
            if loaded is None:
                continue
            tdir, meta = loaded
            try:
                mtime = os.path.getmtime(os.path.join(tdir, "meta.json"))
            except OSError:
                mtime = 0.0
            items.append((mtime, _format_mcp_task(entry, meta)))
    items.sort(key=lambda pair: pair[0], reverse=True)
    return {"tasks": [obj for _, obj in items[: max(1, int(limit))]]}


def _mcp_tasks_get(
    eff_root: str, task_id: str
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    tid = (task_id or "").strip()
    if not tid or _is_safe_child_dir(eff_root, tid) is None:
        return None, {
            "code": -32602,
            "message": _t(f"Geçersiz taskId: {task_id}", f"Invalid taskId: {task_id}"),
        }
    loaded = _load_task_meta(eff_root, tid)
    if loaded is None:
        return None, {
            "code": -32002,
            "message": _t(f"Görev bulunamadı: {tid}", f"Task not found: {tid}"),
        }
    return _format_mcp_task(tid, loaded[1]), None


def _mcp_tasks_result(
    eff_root: str, db_path: str, task_id: str
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    task_obj, err = _mcp_tasks_get(eff_root, task_id)
    if err is not None or task_obj is None:
        return None, err
    if task_obj["status"] == "working":
        return None, {
            "code": -32001,
            "message": _t(
                f"Görev hâlâ çalışıyor: {task_id}",
                f"Task is still running: {task_id}",
            ),
        }
    tid = task_obj["taskId"]
    rep = gorev_raporu_oku(eff_root, db_path, tid)
    if rep is None:
        return None, {
            "code": -32002,
            "message": _t(f"Görev bulunamadı: {tid}", f"Task not found: {tid}"),
        }
    return {
        "content": [
            {"type": "text", "text": json.dumps(rep, ensure_ascii=False)}
        ],
        "structuredContent": rep,
        "isError": task_obj["status"] == "failed",
        "_meta": {"io.modelcontextprotocol/related-task": {"taskId": tid}},
    }, None


def _mcp_tasks_cancel(
    eff_root: str, db_path: str, task_id: str
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    tid = (task_id or "").strip()
    if not tid or _is_safe_child_dir(eff_root, tid) is None:
        return None, {
            "code": -32602,
            "message": _t(f"Geçersiz taskId: {task_id}", f"Invalid taskId: {task_id}"),
        }
    loaded = _load_task_meta(eff_root, tid)
    if loaded is None:
        return None, {
            "code": -32002,
            "message": _t(f"Görev bulunamadı: {tid}", f"Task not found: {tid}"),
        }
    tdir, meta = loaded
    from baton import ortam as _ortam

    eff_status = _ortam.effective_task_status(meta)
    if eff_status == "calisiyor":
        meta["durum"] = "iptal"
        _ortam.save_meta(tdir, meta)
        pid = meta.get("pid")
        bekci_pid = meta.get("bekci_pid")

        def _sig_target(target_pid: Any, sig: int, use_pg: bool) -> None:
            if not target_pid or not _ortam.is_pid_alive(target_pid):
                return
            try:
                if use_pg:
                    pgid = os.getpgid(target_pid)
                    if pgid != os.getpgrp():
                        os.killpg(pgid, sig)
                        return
                os.kill(target_pid, sig)
            except Exception:
                try:
                    os.kill(target_pid, sig)
                except Exception:
                    pass

        _sig_target(pid, signal.SIGTERM, True)
        _sig_target(bekci_pid, signal.SIGTERM, False)
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            p_alive = bool(pid and _ortam.is_pid_alive(pid))
            b_alive = bool(bekci_pid and _ortam.is_pid_alive(bekci_pid))
            if not p_alive and not b_alive:
                break
            time.sleep(0.05)
        else:
            _sig_target(pid, signal.SIGKILL, True)
            _sig_target(bekci_pid, signal.SIGKILL, False)
        final_meta = _ortam.load_meta(tdir) or meta
        if final_meta.get("durum") != "iptal":
            final_meta["durum"] = "iptal"
            _ortam.save_meta(tdir, final_meta)
        meta = final_meta
        sorulari_iptal_et(db_path, tid)
    return _format_mcp_task(tid, meta), None


def _build_mcp_prompts() -> list[dict[str, Any]]:
    return [
        {
            "name": "adversarial-diff-review",
            "description": _t(
                "Bir baton görevinin diff çıktısını şüpheci, kanıt odaklı olarak inceler.",
                "Perform a skeptical, evidence-first review of a baton task diff.",
            ),
            "arguments": [
                {
                    "name": "etiket",
                    "description": _t("İncelenecek görev etiketi.", "Task tag to review."),
                    "required": True,
                },
                {
                    "name": "focus",
                    "description": _t("İsteğe bağlı odak alanı.", "Optional focus area."),
                    "required": False,
                },
            ],
        },
        {
            "name": "task-brief",
            "description": _t(
                "Yeni bir baton görevi için net, kapsamlı ama modeli boğmayan görev metni üretir.",
                "Draft a crisp, scoped baton task brief without over-constraining the model.",
            ),
            "arguments": [
                {
                    "name": "hedef",
                    "description": _t("Görevin hedefi.", "Task objective."),
                    "required": True,
                },
                {
                    "name": "kapsam",
                    "description": _t("İsteğe bağlı dosya/dizin kapsamı.", "Optional file/dir scope."),
                    "required": False,
                },
                {
                    "name": "kriterler",
                    "description": _t("İsteğe bağlı kabul ölçütleri.", "Optional acceptance criteria."),
                    "required": False,
                },
            ],
        },
        {
            "name": "handoff-summary",
            "description": _t(
                "Tamamlanan veya yarım kalan bir görevden diğer ajana devir özeti oluşturur.",
                "Generate a peer handoff summary from a finished or paused baton task.",
            ),
            "arguments": [
                {
                    "name": "etiket",
                    "description": _t("Görev etiketi.", "Task tag."),
                    "required": True,
                },
            ],
        },
    ]


def _get_mcp_prompt(
    name: str, arguments: dict[str, Any]
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    args = arguments if isinstance(arguments, dict) else {}
    if name == "adversarial-diff-review":
        et = str(args.get("etiket") or "").strip()
        if not et:
            return None, {
                "code": -32602,
                "message": _t(
                    "adversarial-diff-review için 'etiket' zorunludur.",
                    "'etiket' is required for adversarial-diff-review.",
                ),
            }
        focus = str(args.get("focus") or "").strip()
        focus_line = (
            _t(f"\nOdak alanı: {focus}", f"\nFocus area: {focus}") if focus else ""
        )
        text = _t(
            f"'{et}' görevinin diff ve raporunu gorev_diff (stat_only=false), gorev_denetle ve "
            "gorev_raporu araçlarıyla incele. Hata, test gevşetme, kapsam dışı değişiklik, "
            "gizli anahtar ve eksik sınır durumlarını dosya/satır kanıtıyla raporla."
            f"{focus_line}",
            f"Review task '{et}' using gorev_diff (stat_only=false), gorev_denetle, and "
            "gorev_raporu. Report bugs, relaxed tests, scope creep, secrets, and missing edge "
            f"cases with file/line evidence.{focus_line}",
        )
        return {
            "description": _t(
                f"'{et}' için karşıt diff incelemesi",
                f"Adversarial diff review for '{et}'",
            ),
            "messages": [
                {"role": "user", "content": {"type": "text", "text": text}}
            ],
        }, None

    if name == "task-brief":
        hedef = str(args.get("hedef") or "").strip()
        if not hedef:
            return None, {
                "code": -32602,
                "message": _t(
                    "task-brief için 'hedef' zorunludur.",
                    "'hedef' is required for task-brief.",
                ),
            }
        kapsam = str(args.get("kapsam") or "").strip()
        kriterler = str(args.get("kriterler") or "").strip()
        extra = ""
        if kapsam:
            extra += _t(f"\nKapsam: {kapsam}", f"\nScope: {kapsam}")
        if kriterler:
            extra += _t(
                f"\nKabul ölçütleri: {kriterler}",
                f"\nAcceptance criteria: {kriterler}",
            )
        text = _t(
            f"Aşağıdaki hedef için kısa ve net bir baton görev dosyası hazırla:\nHedef: {hedef}"
            f"{extra}\nİç tasarım kararlarını ajana bırak; yalnız kapsam, sözleşme ve doğrulama "
            "ölçütünü belirt.",
            f"Write a concise, clear baton task brief for:\nObjective: {hedef}"
            f"{extra}\nLeave internal design decisions to the agent; specify scope, contracts, "
            "and verification criteria only.",
        )
        return {
            "description": _t("Baton görev özeti şablonu", "Baton task brief template"),
            "messages": [
                {"role": "user", "content": {"type": "text", "text": text}}
            ],
        }, None

    if name == "handoff-summary":
        et = str(args.get("etiket") or "").strip()
        if not et:
            return None, {
                "code": -32602,
                "message": _t(
                    "handoff-summary için 'etiket' zorunludur.",
                    "'etiket' is required for handoff-summary.",
                ),
            }
        text = _t(
            f"'{et}' görevini gorev_raporu ve gorev_diff (stat_only=true) ile okuyup diğer "
            "ortak için kısa bir devir özeti çıkar: ne tamamlandı, hangi dosyalar değişti, "
            "açık riskler ve bir sonraki somut adım.",
            f"Read task '{et}' via gorev_raporu and gorev_diff (stat_only=true) and write a "
            "concise peer handoff summary: completed work, changed files, open risks, and next step.",
        )
        return {
            "description": _t(
                f"'{et}' için devir özeti",
                f"Handoff summary for '{et}'",
            ),
            "messages": [
                {"role": "user", "content": {"type": "text", "text": text}}
            ],
        }, None

    return None, {
        "code": -32602,
        "message": _t(f"Bilinmeyen prompt: {name}", f"Unknown prompt: {name}"),
    }


def handle_mcp_request(
    req: dict[str, Any],
    *,
    db_path: str,
    rol: str = "hepsi",
    etiket: str = "",
    state_root: str | None = None,
    notify_cb: Any = None,
    elicitation_cb: Any = None,
    channel: bool = False,
    allow_elicitation: bool = False,
    subscribe_cb: Any = None,
    unsubscribe_cb: Any = None,
) -> dict[str, Any] | None:
    """Tek bir JSON-RPC 2.0 isteğini işler; bildirimse None döner."""
    req_id = req.get("id")
    method = req.get("method")
    params = req.get("params") if isinstance(req.get("params"), dict) else {}
    eff_root = state_root or os.path.dirname(os.path.abspath(db_path))

    if method is None and req_id is not None and ("result" in req or "error" in req):
        return None

    if method == "notifications/initialized" or (
        isinstance(method, str) and method.startswith("notifications/")
    ):
        return None

    if method == "initialize":
        proto = str(params.get("protocolVersion") or "2025-11-25")
        tasks_cap: dict[str, Any] = (
            {"list": {}, "cancel": {}} if rol in ("claude", "hepsi") else {"list": {}}
        )
        caps: dict[str, Any] = {
            "tools": {},
            "resources": {"subscribe": True},
            "prompts": {},
            "tasks": tasks_cap,
        }
        instructions = _t(
            "Baton köprüsü Claude ve Gemini arasında yerel görev, pano, mesaj, canlı soru-cevap, diff ve statik denetim erişimi sağlar.",
            "Baton bridge provides local task, board, message, live Q&A, diff, and static audit access between Claude and Gemini.",
        )
        if channel and rol in ("claude", "hepsi"):
            caps["experimental"] = {"claude/channel": {}}
            instructions += " " + _t(
                'Gelen canlı soru ve mesajlar <channel source="baton-bridge" ...> etiketleriyle ulaşır; sorulara soru_yanitla, mesajlara mesaj_gonder ile yanıt ver.',
                'Incoming live questions and peer messages arrive in <channel source="baton-bridge" ...> tags; reply to questions via soru_yanitla and messages via mesaj_gonder.',
            )
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": proto,
                "capabilities": caps,
                "serverInfo": {"name": "baton-bridge", "version": "0.11.0"},
                "instructions": instructions,
            },
        }

    if method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}

    if method == "tools/list":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "tools": _build_mcp_tools(
                    rol,
                    etiket=etiket,
                    allow_elicitation=allow_elicitation or callable(elicitation_cb),
                )
            },
        }

    if method == "tools/call":
        t_name = str(params.get("name") or "")
        t_args = params.get("arguments")
        meta = params.get("_meta")
        progress_token = (
            meta.get("progressToken") if isinstance(meta, dict) else None
        )
        progress_cb = None
        if progress_token is not None and callable(notify_cb):

            def _emit_progress(
                progress: float, total: float | None, message: str
            ) -> None:
                p_params: dict[str, Any] = {
                    "progressToken": progress_token,
                    "progress": progress,
                    "message": message,
                }
                if total is not None:
                    p_params["total"] = total
                notify_cb(
                    {
                        "jsonrpc": "2.0",
                        "method": "notifications/progress",
                        "params": p_params,
                    }
                )

            progress_cb = _emit_progress

        payload, is_err = handle_mcp_tool_call(
            t_name,
            t_args if isinstance(t_args, dict) else {},
            db_path=db_path,
            rol=rol,
            etiket=etiket,
            state_root=state_root,
            progress_cb=progress_cb,
            elicitation_cb=elicitation_cb,
            allow_elicitation=allow_elicitation,
        )
        result_obj: dict[str, Any] = {
            "content": [
                {
                    "type": "text",
                    "text": json.dumps(payload, ensure_ascii=False),
                }
            ],
            "isError": is_err,
        }
        if not is_err:
            result_obj["structuredContent"] = payload
        return {"jsonrpc": "2.0", "id": req_id, "result": result_obj}

    if method == "resources/list":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {"resources": _build_mcp_resources()},
        }

    if method == "resources/templates/list":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {"resourceTemplates": _build_mcp_resource_templates()},
        }

    if method == "resources/read":
        uri = str(params.get("uri") or "")
        res_ok, res_err = _read_mcp_resource(
            uri, db_path=db_path, eff_root=eff_root
        )
        if res_err is not None:
            return {"jsonrpc": "2.0", "id": req_id, "error": res_err}
        return {"jsonrpc": "2.0", "id": req_id, "result": res_ok}

    if method == "resources/subscribe":
        uri = str(params.get("uri") or "").strip()
        if not _is_valid_subscribable_uri(uri, eff_root):
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {
                    "code": -32002,
                    "message": _t(
                        f"Abonelik desteklenmiyor veya geçersiz URI: {uri}",
                        f"Resource not subscribable or invalid URI: {uri}",
                    ),
                },
            }
        if callable(subscribe_cb):
            try:
                subscribe_cb(uri)
            except ValueError as e:
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32602, "message": str(e)},
                }
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}

    if method == "resources/unsubscribe":
        uri = str(params.get("uri") or "").strip()
        if callable(unsubscribe_cb):
            unsubscribe_cb(uri)
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}

    if method == "tasks/list":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": _mcp_tasks_list(eff_root),
        }

    if method == "tasks/get":
        t_ok, t_err = _mcp_tasks_get(eff_root, str(params.get("taskId") or ""))
        if t_err is not None:
            return {"jsonrpc": "2.0", "id": req_id, "error": t_err}
        return {"jsonrpc": "2.0", "id": req_id, "result": t_ok}

    if method == "tasks/result":
        t_ok, t_err = _mcp_tasks_result(
            eff_root, db_path, str(params.get("taskId") or "")
        )
        if t_err is not None:
            return {"jsonrpc": "2.0", "id": req_id, "error": t_err}
        return {"jsonrpc": "2.0", "id": req_id, "result": t_ok}

    if method == "tasks/cancel":
        if rol not in ("claude", "hepsi"):
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {
                    "code": -32602,
                    "message": _t(
                        "tasks/cancel yalnızca koordinatör rolüne (claude/hepsi) açıktır.",
                        "tasks/cancel is restricted to coordinator roles (claude/hepsi).",
                    ),
                },
            }
        t_ok, t_err = _mcp_tasks_cancel(
            eff_root, db_path, str(params.get("taskId") or "")
        )
        if t_err is not None:
            return {"jsonrpc": "2.0", "id": req_id, "error": t_err}
        return {"jsonrpc": "2.0", "id": req_id, "result": t_ok}

    if method == "prompts/list":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {"prompts": _build_mcp_prompts()},
        }

    if method == "prompts/get":
        p_name = str(params.get("name") or "")
        p_args = params.get("arguments")
        p_ok, p_err = _get_mcp_prompt(
            p_name, p_args if isinstance(p_args, dict) else {}
        )
        if p_err is not None:
            return {"jsonrpc": "2.0", "id": req_id, "error": p_err}
        return {"jsonrpc": "2.0", "id": req_id, "result": p_ok}

    if req_id is None:
        return None
    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }


class _FdBufferedStream:
    """Explicit-buffer binary reader over a raw POSIX fd so select() never misses buffered bytes."""

    mode = "rb"

    def __init__(self, fd: int) -> None:
        self._fd = fd
        self._buf = bytearray()
        self._eof = False

    def fileno(self) -> int:
        return self._fd

    def has_buffered(self) -> bool:
        return bool(self._buf)

    def _fill(self) -> bool:
        if self._eof:
            return False
        chunk = os.read(self._fd, 4096)
        if not chunk:
            self._eof = True
            return False
        self._buf.extend(chunk)
        return True

    def readline(self) -> bytes:
        while True:
            idx = self._buf.find(b"\n")
            if idx != -1:
                out = bytes(self._buf[: idx + 1])
                del self._buf[: idx + 1]
                return out
            if not self._fill():
                out = bytes(self._buf)
                self._buf.clear()
                return out

    def read(self, n: int = -1) -> bytes:
        if n == 0:
            return b""
        if n < 0:
            while self._fill():
                pass
            out = bytes(self._buf)
            self._buf.clear()
            return out
        while len(self._buf) < n and self._fill():
            pass
        out = bytes(self._buf[:n])
        del self._buf[:n]
        return out


def _is_binary_stream(stream: Any) -> bool:
    return isinstance(stream, (io.RawIOBase, io.BufferedIOBase, _FdBufferedStream)) or (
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
    channel: bool = False,
    channel_poll_interval: float = 0.5,
    resource_poll_interval: float = 0.5,
) -> None:
    """Stdio üzerinden JSON-RPC 2.0 MCP sunucusunu çalıştırır."""
    raw_in_stream = stdin if stdin is not None else sys.stdin
    fd_stream: _FdBufferedStream | None = None
    try:
        cand_fd = raw_in_stream.fileno()
        if isinstance(cand_fd, int) and cand_fd >= 0:
            fd_stream = _FdBufferedStream(cand_fd)
    except Exception:
        fd_stream = None
    in_stream: Any = fd_stream if fd_stream is not None else raw_in_stream
    out_stream = stdout if stdout is not None else sys.stdout
    eff_root = state_root or os.path.dirname(os.path.abspath(db_path))
    write_lock = threading.Lock()
    pending_reqs: deque[tuple[dict[str, Any], str]] = deque()
    client_supports_elicitation = False
    elicit_counter = 0
    current_mode = "ndjson"

    def _emit_raw(msg: dict[str, Any], _mode: str) -> None:
        with write_lock:
            _write_mcp_message(out_stream, msg, _mode)

    stop_channel = threading.Event()
    channel_thread: threading.Thread | None = None
    channel_started = False

    sub_lock = threading.Lock()
    subscribed_uris: dict[str, str] = {}
    res_thread: threading.Thread | None = None
    res_started = False

    def _start_resource_poller_if_needed() -> None:
        nonlocal res_thread, res_started
        if res_started:
            return
        res_started = True

        def _resource_loop() -> None:
            nonlocal res_started
            poll_s = max(0.05, float(resource_poll_interval))
            try:
                while not stop_channel.wait(poll_s):
                    with sub_lock:
                        items = list(subscribed_uris.items())
                    for uri, prev_digest in items:
                        try:
                            new_digest = _resource_snapshot_digest(
                                uri, db_path=db_path, eff_root=eff_root
                            )
                        except Exception:
                            continue
                        if new_digest != prev_digest:
                            with sub_lock:
                                if subscribed_uris.get(uri) != prev_digest:
                                    continue
                                subscribed_uris[uri] = new_digest
                            try:
                                _emit_raw(
                                    {
                                        "jsonrpc": "2.0",
                                        "method": "notifications/resources/updated",
                                        "params": {"uri": uri},
                                    },
                                    current_mode,
                                )
                            except Exception:
                                return
            finally:
                with sub_lock:
                    res_started = False

        res_thread = threading.Thread(target=_resource_loop, daemon=True)
        res_thread.start()

    def _on_subscribe(uri: str) -> None:
        digest = _resource_snapshot_digest(uri, db_path=db_path, eff_root=eff_root)
        with sub_lock:
            if uri not in subscribed_uris and len(subscribed_uris) >= MAX_SUBSCRIBED_URIS:
                raise ValueError(
                    f"Maximum subscribed resources limit reached ({MAX_SUBSCRIBED_URIS})."
                )
            subscribed_uris[uri] = digest
            need_start = not res_started
        if need_start:
            _start_resource_poller_if_needed()

    def _on_unsubscribe(uri: str) -> None:
        with sub_lock:
            subscribed_uris.pop(uri, None)

    def _start_channel_if_needed() -> None:
        nonlocal channel_thread, channel_started
        if channel_started or not (channel and rol in ("claude", "hepsi")):
            return
        channel_started = True
        sender = (
            f"{rol}:{etiket}" if (etiket and rol in ("gemini", "claude")) else rol
        )
        seen_q, last_msg_id = _snapshot_channel_state(db_path)

        def _channel_loop() -> None:
            nonlocal last_msg_id
            poll_s = max(0.05, float(channel_poll_interval))
            while not stop_channel.wait(poll_s):
                events, last_msg_id = _poll_channel_events(
                    db_path, seen_q, last_msg_id, sender, etiket=etiket
                )
                for ev in events:
                    try:
                        _emit_raw(
                            {
                                "jsonrpc": "2.0",
                                "method": "notifications/claude/channel",
                                "params": ev,
                            },
                            current_mode,
                        )
                    except Exception:
                        return

        channel_thread = threading.Thread(target=_channel_loop, daemon=True)
        channel_thread.start()

    try:
        while True:
            if pending_reqs:
                req, mode = pending_reqs.popleft()
            else:
                req, mode = _read_mcp_message_ex(in_stream)
            if req is None:
                break
            current_mode = mode

            if req.get("method") == "initialize":
                params = req.get("params") if isinstance(req.get("params"), dict) else {}
                c_caps = params.get("capabilities")
                if isinstance(c_caps, dict) and isinstance(
                    c_caps.get("elicitation"), dict
                ):
                    client_supports_elicitation = True

            def _notify(msg: dict[str, Any], _mode: str = mode) -> None:
                _emit_raw(msg, _mode)

            elicitation_cb = None
            if client_supports_elicitation:
                cur_req_id = req.get("id")

                def _elicit(
                    soru: str,
                    baglam: str,
                    secenekler: list[str],
                    timeout_s: float = DEFAULT_SORU_TIMEOUT,
                    _mode: str = mode,
                    _req_id: Any = cur_req_id,
                ) -> dict[str, Any]:
                    nonlocal elicit_counter
                    elicit_counter += 1
                    el_id = f"elicit-{elicit_counter}"
                    prop: dict[str, Any] = {
                        "type": "string",
                        "description": _t("Soru yanıtı.", "Answer to the question."),
                    }
                    if secenekler:
                        prop["enum"] = secenekler
                    schema = {
                        "type": "object",
                        "properties": {"yanit": prop},
                        "required": ["yanit"],
                    }
                    msg = f"{soru}\n\n{baglam}" if baglam else soru
                    _emit_raw(
                        build_elicitation_request(el_id, msg, schema), _mode
                    )
                    deadline = time.monotonic() + max(0.1, float(timeout_s))
                    raw_fd: int | None = None
                    try:
                        raw_fd = in_stream.fileno()
                    except Exception:
                        raw_fd = None
                    while True:
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            return {"action": "timeout", "yanit": ""}
                        if raw_fd is not None and not (
                            isinstance(in_stream, _FdBufferedStream)
                            and in_stream.has_buffered()
                        ):
                            try:
                                rlist, _, _ = select.select(
                                    [raw_fd], [], [], min(0.5, remaining)
                                )
                                if not rlist:
                                    continue
                            except (OSError, ValueError):
                                pass
                        nxt, nxt_mode = _read_mcp_message_ex(in_stream)
                        if nxt is None:
                            return {"action": "cancel", "yanit": ""}
                        if (
                            nxt.get("method") == "notifications/cancelled"
                            and isinstance(nxt.get("params"), dict)
                            and nxt["params"].get("requestId") == _req_id
                        ):
                            return {"action": "cancel", "yanit": ""}
                        if (
                            nxt.get("id") == el_id
                            and "method" not in nxt
                            and ("result" in nxt or "error" in nxt)
                        ):
                            return parse_elicitation_response(nxt)
                        pending_reqs.append((nxt, nxt_mode))

                elicitation_cb = _elicit

            try:
                resp = handle_mcp_request(
                    req,
                    db_path=db_path,
                    rol=rol,
                    etiket=etiket,
                    state_root=state_root,
                    notify_cb=_notify,
                    elicitation_cb=elicitation_cb,
                    channel=channel,
                    allow_elicitation=client_supports_elicitation,
                    subscribe_cb=_on_subscribe,
                    unsubscribe_cb=_on_unsubscribe,
                )
            except Exception as e:
                req_id = req.get("id")
                resp = (
                    {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "error": {"code": -32603, "message": str(e)},
                    }
                    if req_id is not None
                    else None
                )
            if resp is not None:
                _emit_raw(resp, mode)
            if req.get("method") == "initialize":
                _start_channel_if_needed()
    finally:
        stop_channel.set()
        if channel_thread is not None:
            channel_thread.join(timeout=2.0)
        if res_thread is not None:
            res_thread.join(timeout=2.0)
