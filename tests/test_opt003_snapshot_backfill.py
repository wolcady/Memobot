"""MEMOBOT-OPT-003 A3 - decision snapshot hash stays verifiable after storage; strategy_version / signal_score of a
Binance Demo cycle are completed ONLY from the verified snapshot of the same signal (write-once, provenance)."""
import json

from orchestrator import decision_snapshot as DS
from tests.test_trade_ledger import T0, FakeCl, bot, ledger


def _snap(sid="sig-tn-1", strategy="S02_EMA_TREND", sym="BTCUSDT", ver="S02@v3", score=64.0):
    s = {"record_id": "dsnap-x", "ref_id": sid, "symbol": sym, "schema": DS.SCHEMA,
         "decision": {"strategy_id": strategy, "direction": "LONG"},
         "scores": {"signal_score": score, "strategy_version_key": ver,
                    "signal_score_detail": {"detail": {"news_context": {"scale": {0: "a", 25: "b", 100: "c"}}}}}}
    s["content_hash"] = DS.content_hash(s)
    return s


def test_hash_survives_json_round_trip_with_numeric_keys():
    s = _snap()
    stored = json.loads(json.dumps(s))                       # what the records table gives back
    assert DS.verify(stored) == (True, "CANONICAL")


def test_legacy_records_with_numeric_keys_still_verify_and_tampering_is_detected():
    s = _snap()
    body = {k: v for k, v in s.items() if k not in DS._HASH_SKIP}
    import hashlib
    from data_agent import common as DC
    s["content_hash"] = hashlib.sha256(DC.dumps(body).encode()).hexdigest()   # pre-fix hashing
    stored = json.loads(json.dumps(s))
    assert DS.verify(stored) == (True, "LEGACY_NUMERIC_KEYS")
    stored["scores"]["signal_score"] = 99.0
    assert DS.verify(stored) == (False, None)


def _sync(lookup):
    cl = FakeCl()
    cl.order(100, "mbe")
    cl.fill(1, 100, "BUY", 1.0, 100.0, T0)
    lg, _ = ledger()
    lg.decision_lookup = lookup
    bt = bot(ver=None, state="OPEN")
    bt["tn-1"]["entry_scores"]["signal_score"] = None
    lg.sync(cl, bt)
    [c] = lg.db.cycles(lg.env)
    return lg, c


def test_verified_snapshot_completes_version_and_score_with_provenance():
    lg, c = _sync(lambda sid: json.loads(json.dumps(_snap(sid))))
    es = c["entry_snapshot"]
    assert es["strategy_version"] == "S02@v3" and es["signal_score"] == 64.0 and es["supplemented"]
    assert "doğrulandı" in es["strategy_version_source"]
    assert c["strategy_version"] == "S02@v3"


def test_mismatched_or_tampered_snapshot_is_never_used():
    for bad in (lambda sid: _snap(sid, strategy="S06_OTHER"),
                lambda sid: _snap("sig-other"),
                lambda sid: {**_snap(sid), "content_hash": "0" * 64},
                lambda sid: None):
        lg, c = _sync(bad)
        es = c["entry_snapshot"]
        assert es.get("strategy_version") is None and es.get("signal_score") is None
