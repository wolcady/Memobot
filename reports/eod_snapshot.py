"""OPT-004 T08: immutable end-of-day snapshot (gün sonu değiştirilemez kayıt).

Written ONCE per Istanbul day by the report service, at the end of the day, from the readings the trade ledger
already had (Binance Demo positionRisk + account) - nothing is recomputed, estimated, back-filled or averaged
here, and no request is made to the exchange for it.  The record carries a content hash, so a later change can be
detected; the store refuses to write over an existing day (INSERT OR IGNORE).  It is display only: building or
storing it never touches a position, an order or the ledger, and a value that was not read stays null with a
reason code - never zero.
"""
from __future__ import annotations

import hashlib
import json

from data_agent import common as DC

SCHEMA = "eod_snapshot-1"
NOTE = "gün sonu değiştirilemez kayıt; sonradan güncellenmez, eksik okuma sıfır sayılmaz"


def content_hash(snap: dict) -> str:
    """Hash of the stored form: the body (without the hash field itself) is canonicalised through one JSON
    round-trip first, so it is identical before and after the record is written."""
    body = {k: v for k, v in snap.items() if k != "content_hash"}
    return hashlib.sha256(DC.dumps(json.loads(DC.dumps(body))).encode()).hexdigest()


def verify(snap: dict) -> tuple[bool, str | None]:
    h = (snap or {}).get("content_hash")
    if not h:
        return False, None
    return (True, "CANONICAL") if h == content_hash(snap) else (False, None)


def _num(x):
    return x if isinstance(x, (int, float)) and not isinstance(x, bool) else None


def build(*, day, label, taken_ms, positions, positions_ms, positions_error, account, source) -> dict:
    """`positions` / `account` are the ledger's last readings as they stand; a missing one is recorded as such."""
    pos = [dict(p) for p in (positions or []) if hasattr(p, "get")]
    vals = [p.get("unrealized_pnl") for p in pos]
    acc = dict(account) if hasattr(account, "get") else None
    missing = []
    unreal_sum = None
    if positions_ms is None:
        missing.append("POSITIONS_NOT_READ")
    elif not all(v is not None for v in vals):
        missing.append("UNREALIZED_VALUE_MISSING")
    else:
        unreal_sum = sum(vals)
    wallet = _num((acc or {}).get("wallet"))
    acc_unreal = _num((acc or {}).get("unrealized"))
    if acc is None:
        missing.append("ACCOUNT_NOT_READ")
    elif acc.get("error"):
        missing.append("ACCOUNT_READ_ERROR")
    equity = None
    if wallet is not None and acc_unreal is not None:
        equity = wallet + acc_unreal
    elif "ACCOUNT_NOT_READ" not in missing:
        missing.append("EQUITY_NOT_COMPUTABLE")
    snap = {
        "schema": SCHEMA, "day": day, "label": label, "note": NOTE, "source": source,
        "taken_ms": taken_ms, "taken_utc": DC.iso(taken_ms) if taken_ms is not None else None,
        "positions_ms": positions_ms, "positions_count": len(pos), "positions": pos,
        "positions_error": positions_error,
        "unrealized_pnl_usdt": unreal_sum,
        "account": None if acc is None else {k: acc.get(k) for k in
                                             ("at_ms", "wallet", "unrealized", "margin_balance", "available", "error")
                                             if k in acc},
        "wallet_usdt": wallet, "equity_usdt": equity, "missing": missing,
    }
    snap["content_hash"] = content_hash(snap)
    return snap


def report_view(snap, verified_method=None) -> dict:
    """What the daily report shows: status + the frozen values, with the hash re-verified at read time.
    No record is stored, changed or re-hashed here."""
    out = {"status": "NOT_RECORDED", "reasons": [], "day": None, "label": None, "content_hash": None,
           "verified": False, "verified_method": None, "taken_ms": None, "positions_ms": None,
           "positions_count": None, "unrealized_pnl_usdt": None, "wallet_usdt": None, "equity_usdt": None,
           "missing": None}
    if not hasattr(snap, "get"):
        out["reasons"].append("EOD_SNAPSHOT_MISSING")
        return out
    ok, method = verify(snap)
    if verified_method is not None and method is None:
        method = verified_method
    for k in ("day", "label", "content_hash", "taken_ms", "positions_ms", "positions_count",
              "unrealized_pnl_usdt", "wallet_usdt", "equity_usdt", "missing"):
        out[k] = snap.get(k)
    out["verified"], out["verified_method"] = ok, method
    if not ok:
        out["reasons"].append("CONTENT_HASH_MISMATCH" if snap.get("content_hash") else "CONTENT_HASH_MISSING")
    out["reasons"] += list(snap.get("missing") or [])
    if not ok:
        out["status"] = "MISMATCH"
    else:
        out["status"] = "UNRATED" if out["reasons"] else "OK"
    return out
