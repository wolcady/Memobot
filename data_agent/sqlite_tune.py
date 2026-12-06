"""SQLite connection tuning (performance section of config.yaml).  Set once at startup by the
runner, before any store is opened.  Durability is unchanged (WAL); only caches grow."""
from __future__ import annotations

SETTINGS = {"cache_mb": 0, "mmap_mb": 0, "temp_store_memory": False, "synchronous": None, "busy_timeout_ms": 5000}


def configure(perf) -> None:
    if perf is None:
        return
    SETTINGS["cache_mb"] = int(getattr(perf, "sqlite_cache_mb", 0) or 0)
    SETTINGS["mmap_mb"] = int(getattr(perf, "sqlite_mmap_mb", 0) or 0)
    SETTINGS["temp_store_memory"] = bool(getattr(perf, "sqlite_temp_store_memory", False))
    sync = str(getattr(perf, "sqlite_synchronous", "") or "").upper()
    SETTINGS["synchronous"] = sync if sync in ("NORMAL", "FULL") else None


def tune(db, durable: bool = False) -> None:
    """durable=True (execution ledger): synchronous is never relaxed."""
    db.execute(f"PRAGMA busy_timeout={int(SETTINGS['busy_timeout_ms'])}")
    if SETTINGS["synchronous"] and not durable:
        db.execute(f"PRAGMA synchronous={SETTINGS['synchronous']}")
    if SETTINGS["cache_mb"] > 0:
        db.execute(f"PRAGMA cache_size=-{SETTINGS['cache_mb'] * 1024}")      # negative = KiB
    if SETTINGS["mmap_mb"] > 0:
        db.execute(f"PRAGMA mmap_size={SETTINGS['mmap_mb'] * 1024 * 1024}")
    if SETTINGS["temp_store_memory"]:
        db.execute("PRAGMA temp_store=MEMORY")
