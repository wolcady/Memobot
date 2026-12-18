"""MQTP RES-004: gölge politikaları bot kayıtları üzerinde çalıştır (SALT-OKUNUR; bot çalışırken de güvenli).

  python -m tools.res_shadow --data data [--since 2026-12-19] [--out data/research/shadow] [--reps 2000]

Okur:  {data}/orchestrator.db  records(kind='decision_snapshot')  ->  karar kayıtları
       {data}/trade_ledger.db  cycles(status='CLOSED', signal_id, r_multiple)  ->  gerçekleşen R
SQLite `mode=ro` ile açılır: botun veritabanına yazmaz, kilit almaz (WAL okuyucu).  Yazdığı tek yer --out:
shadow_decisions_YYYYMMDD.jsonl + comparisons_YYYYMMDD.jsonl + son özet (shadow_summary.json).
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _ro(path: str) -> sqlite3.Connection:
    return sqlite3.connect(f"file:{Path(path).resolve().as_posix()}?mode=ro", uri=True)


def load_snapshots(db: str, since_ms: int = 0) -> list:
    if not os.path.exists(db):
        return []
    con = _ro(db)
    try:
        rows = con.execute("SELECT body FROM records WHERE kind='decision_snapshot' AND at_ms>=? ORDER BY at_ms",
                           (since_ms,)).fetchall()
    finally:
        con.close()
    return [json.loads(r[0]) for r in rows]


def load_outcomes(db: str, since_ms: int = 0) -> dict:
    if not os.path.exists(db):
        return {}
    con = _ro(db)
    try:
        rows = con.execute("SELECT signal_id, r_multiple FROM cycles WHERE status='CLOSED' AND signal_id IS NOT NULL "
                           "AND r_multiple IS NOT NULL AND opened_ms>=?", (since_ms,)).fetchall()
    finally:
        con.close()
    return {sid: float(r) for sid, r in rows}


def _write_jsonl(path: Path, rows: list):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as fh:
        for r in rows:
            fh.write(json.dumps(r, ensure_ascii=False, default=str, separators=(",", ":")) + "\n")


def run(data_dir: str, out_dir: str, since_ms: int = 0, engine=None, **compare_opts) -> dict:
    sys.path.insert(0, str(ROOT))
    from research import shadow as S
    snaps = load_snapshots(os.path.join(data_dir, "orchestrator.db"), since_ms)
    outcomes = load_outcomes(os.path.join(data_dir, "trade_ledger.db"), since_ms)
    recs = S.evaluate(snaps, engine=engine)
    res = S.compare_policies(recs, outcomes, **compare_opts)
    day = time.strftime("%Y%m%d", time.gmtime())
    out = Path(out_dir)
    _write_jsonl(out / f"shadow_decisions_{day}.jsonl", recs)
    _write_jsonl(out / f"comparisons_{day}.jsonl", [{"at_ms": int(time.time() * 1000), **res}])
    summary = {"at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"), "since_ms": since_ms,
               "snapshots": len(snaps), "outcomes": len(outcomes), "shadow_records": len(recs),
               "policies": {n: {"counts": p["counts"], "status": p["comparison"]["status"],
                                "verdict": (p["comparison"].get("challengers") or {}).get(n, {}).get("verdict"),
                                "mean_diff_r": (p["comparison"].get("challengers") or {}).get(n, {}).get("mean_diff"),
                                "reason": p["comparison"].get("reason")}
                            for n, p in res["policies"].items()}}
    (out / "shadow_summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
    return summary


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default="data")
    ap.add_argument("--out", default=None)
    ap.add_argument("--since", default=None, help="YYYY-AA-GG (UTC)")
    ap.add_argument("--reps", type=int, default=2000)
    a = ap.parse_args(argv)
    since = 0
    if a.since:
        since = int(datetime.strptime(a.since, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp() * 1000)
    s = run(a.data, a.out or os.path.join(a.data, "research", "shadow"), since, reps=a.reps)
    print(f"{s['snapshots']} karar, {s['outcomes']} kapanmış işlem, {s['shadow_records']} gölge kaydı")
    for n, p in s["policies"].items():
        c = p["counts"]
        print(f"  {n}: eşli {c['paired']}, {p['status']} {p['verdict'] or ''} {p['reason'] or ''}".rstrip())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
