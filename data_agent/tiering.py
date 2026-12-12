"""MQTP DATA-006: veri katmanları - sıcak SSD -> soğuk disk ve yedek (MQTP_DONANIM.md 'Disk rolleri').

  * Ham kayıtlar (raw/<YYYYMMDD>/...jsonl.gz) önce SSD'ye yazılır (canlı yol).  `storage.raw_hot_days` günden eski
    GÜN klasörleri `storage.raw_cold_dir`'e taşınır.  Taşıma: kopyala -> SHA-256 ile doğrula -> ancak o zaman kaynağı
    sil.  Bugünün ve dünün klasörüne (yazılıyor olabilir) asla dokunulmaz.
  * Yedek (`storage.backup_dir`, USB harici disk): ham kayıt dosyaları "yoksa kopyala + doğrula"; *.db veritabanları
    SQLite çevrimiçi yedek API'siyle tutarlı anlık görüntü (bot çalışırken güvenli).  Disk takılı değilse /
    erişilemiyorsa iş ATLANIR ve durumda görünür - canlı yol hiçbir zaman buna bağlı değildir.
  * Kendi ham kayıtlarımız Binance'te birebir yok: soğuk diske taşınan bir gün, yedekte de yoksa taşınmaz
    (backup_dir ayarlıysa).  Böylece eski/yavaş diskte TEK kopya kalmaz.
  * REPLAY iki kökü birlikte okur (raw_files): göreli yola göre sıralı, aynı dosya iki yerde ise bir kez.
"""
from __future__ import annotations

import glob
import hashlib
import os
import shutil
import sqlite3
import time
from datetime import datetime, timedelta, timezone


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _copy_verified(src: str, dst: str) -> str:
    """Kopyala, hedefi yeniden okuyup özetini karşılaştır, atomik adla yerine koy.  Özet döner; uyuşmazsa OSError."""
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    tmp = dst + ".part"
    shutil.copyfile(src, tmp)
    a, b = sha256_file(src), sha256_file(tmp)
    if a != b:
        os.remove(tmp)
        raise OSError(f"kopya doğrulanamadı: {src}")
    os.replace(tmp, dst)
    return a


def raw_files(*roots) -> list[str]:
    """Birden çok kökteki ham dosyalar, göreli yola (gün/oturum/parça) göre sıralı; aynı göreli yol bir kez."""
    seen = {}
    for root in roots:
        if not root or not os.path.isdir(root):
            continue
        for fp in glob.glob(os.path.join(root, "**", "*.jsonl.gz"), recursive=True):
            rel = os.path.relpath(fp, root).replace("\\", "/")
            seen.setdefault(rel, fp)
    return [seen[k] for k in sorted(seen)]


def _day_dirs(root: str) -> list[str]:
    if not root or not os.path.isdir(root):
        return []
    return sorted(d for d in os.listdir(root) if len(d) == 8 and d.isdigit() and os.path.isdir(os.path.join(root, d)))


def _usable(path: str | None) -> bool:
    if not path:
        return False
    try:
        os.makedirs(path, exist_ok=True)
        probe = os.path.join(path, ".memobot_probe")
        with open(probe, "w") as f:
            f.write("ok")
        os.remove(probe)
        return True
    except OSError:
        return False


def backup_raw(hot: str, backup: str) -> dict:
    """Ham dosyaları yedeğe 'yoksa kopyala + doğrula' (artımlı).  Son açık dosyaya dokunmaz (en yeni gün atlanır)."""
    out = {"copied": 0, "bytes": 0, "errors": []}
    days = _day_dirs(hot)
    for day in days[:-1]:                                   # en yeni gün hâlâ yazılıyor olabilir
        for fp in glob.glob(os.path.join(hot, day, "*.jsonl.gz")):
            dst = os.path.join(backup, "raw", day, os.path.basename(fp))
            if os.path.isfile(dst) and os.path.getsize(dst) == os.path.getsize(fp):
                continue
            try:
                _copy_verified(fp, dst)
                out["copied"] += 1
                out["bytes"] += os.path.getsize(fp)
            except OSError as e:
                out["errors"].append(f"{fp}: {e}")
    return out


def backup_databases(data_dir: str, backup: str, stamp: str) -> dict:
    """*.db -> backup/db/<stamp>/<ad>.db, SQLite çevrimiçi yedek API'siyle (çalışırken tutarlı anlık görüntü)."""
    out = {"dbs": [], "errors": []}
    for fp in sorted(glob.glob(os.path.join(data_dir, "*.db"))):
        dst = os.path.join(backup, "db", stamp, os.path.basename(fp))
        try:
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            src = sqlite3.connect(f"file:{fp}?mode=ro", uri=True, timeout=30)
            tgt = sqlite3.connect(dst + ".part")
            with tgt:
                src.backup(tgt)
            src.close()
            tgt.close()
            chk = sqlite3.connect(dst + ".part")
            ok = chk.execute("PRAGMA quick_check").fetchone()[0] == "ok"
            chk.close()
            if not ok:
                raise sqlite3.DatabaseError("quick_check başarısız")
            os.replace(dst + ".part", dst)
            out["dbs"].append(os.path.basename(fp))
        except (sqlite3.Error, OSError) as e:
            out["errors"].append(f"{os.path.basename(fp)}: {e}")
    return out


def prune_db_backups(backup: str, keep: int) -> list[str]:
    root = os.path.join(backup, "db")
    if not os.path.isdir(root):
        return []
    stamps = sorted(os.listdir(root))
    gone = stamps[:-keep] if keep > 0 else []
    for s in gone:
        shutil.rmtree(os.path.join(root, s), ignore_errors=True)
    return gone


def move_cold(hot: str, cold: str, hot_days: int, now: datetime | None = None, backup: str | None = None) -> dict:
    """hot_days'ten eski gün klasörlerini soğuk diske taşı (kopyala + doğrula + kaynağı sil).  backup verilmişse
    yalnız yedekte de AYNI boyutla bulunan dosyalar taşınır (eski diskte tek kopya kalmasın)."""
    now = now or datetime.now(timezone.utc)
    limit = (now - timedelta(days=max(2, int(hot_days)))).strftime("%Y%m%d")
    out = {"moved_files": 0, "bytes": 0, "days": [], "held_no_backup": 0, "errors": []}
    for day in _day_dirs(hot):
        if day >= limit:
            break
        moved_all = True
        for fp in sorted(glob.glob(os.path.join(hot, day, "*.jsonl.gz"))):
            name = os.path.basename(fp)
            if backup:
                b = os.path.join(backup, "raw", day, name)
                if not (os.path.isfile(b) and os.path.getsize(b) == os.path.getsize(fp)):
                    out["held_no_backup"] += 1
                    moved_all = False
                    continue
            try:
                size = os.path.getsize(fp)
                _copy_verified(fp, os.path.join(cold, day, name))
                os.remove(fp)
                out["moved_files"] += 1
                out["bytes"] += size
            except OSError as e:
                out["errors"].append(f"{fp}: {e}")
                moved_all = False
        if moved_all:
            try:
                os.rmdir(os.path.join(hot, day))
                out["days"].append(day)
            except OSError:
                pass
    return out


def run_once(cfg, now: datetime | None = None) -> dict:
    """Bir tur: yedek (varsa ve erişilebilirse) -> soğuk taşıma (varsa).  Sonuç durum sözlüğü (UI / rapor)."""
    st = cfg.storage
    data = st.dir
    hot = os.path.join(data, "raw")
    cold, bak = getattr(st, "raw_cold_dir", None), getattr(st, "backup_dir", None)
    now = now or datetime.now(timezone.utc)
    rep = {"at": now.isoformat(), "hot_dir": hot, "cold_dir": cold, "backup_dir": bak}
    bak_ok = _usable(bak)
    if bak and not bak_ok:
        rep["backup"] = {"skipped": "yedek diski takılı değil / yazılamıyor"}
    elif bak_ok:
        stamp = now.strftime("%Y%m%d")
        rep["backup"] = {"raw": backup_raw(hot, bak)}
        if not os.path.isdir(os.path.join(bak, "db", stamp)):       # veritabanları günde bir kez
            rep["backup"]["db"] = backup_databases(data, bak, stamp)
            rep["backup"]["pruned"] = prune_db_backups(bak, int(getattr(st, "backup_keep_days", 14) or 14))
    if cold:
        if not _usable(cold):
            rep["cold"] = {"skipped": "soğuk disk erişilemiyor"}
        else:
            rep["cold"] = move_cold(hot, cold, int(getattr(st, "raw_hot_days", 14) or 14), now,
                                    bak if bak else None)
            if bak and not bak_ok:
                rep["cold"]["note"] = "yedek erişilemediği için taşıma yapılmadı"
    return rep
