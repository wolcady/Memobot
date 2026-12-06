"""OPT-004 T07 (karar kaydı değişmezliği) + T08 (gün sonu değiştirilemez kayıt).

Tüm kayıt, pozisyon ve hesap değerleri TEST FİKSTÜRÜDÜR: ağa çıkılmaz, emir gönderilmez, bot başlatılmaz.
Testler yalnızca denetim / görüntüleme yollarını doğrular; hiçbir kayıt yeniden yazılmaz.
"""
from datetime import date
from types import SimpleNamespace

from orchestrator import decision_snapshot as DS
from reports import daily as D
from reports import eod_snapshot as ES
from reports.service import ReportService
from reports.store import ReportStore
from strategy_agent.store import StrategyStore

DAY = date(2026, 11, 28)
F, T = D.day_bounds(DAY)


def snap(sid, scale=False, **extra):
    s = {"record_id": f"dsnap-{sid}", "ref_id": sid, "schema": DS.SCHEMA, "symbol": "BTCUSDT", "at_ms": F + 1000,
         "scores": {"signal_score": 61, "scale": {0: "a", 25: "b", 100: "c"}} if scale else {"signal_score": 61}}
    s.update(extra)
    s["content_hash"] = DS.content_hash(s)
    return s


# ------------------------------------------------------------------------------------ T07 immutable snapshot
def test_integrity_counts_canonical_legacy_tampered_and_missing_hash():
    import json as J

    from data_agent import common as DC
    ok = snap("sig1")
    legacy = snap("sig2", scale=True)
    legacy["content_hash"] = DS._legacy_hash(legacy)                 # kayıt düzeltmesinden önce yazılmış biçim
    stored_legacy = J.loads(DC.dumps(legacy))                        # SQLite'tan geri okunmuş hâli
    assert DS.verify(stored_legacy) == (True, "LEGACY_NUMERIC_KEYS")
    tampered = snap("sig3")
    tampered["scores"]["signal_score"] = 99                          # kayıt sonradan değiştirilmiş
    nohash = snap("sig4")
    nohash.pop("content_hash")
    r = DS.integrity([ok, stored_legacy, tampered, nohash, "legacy-string-row"])
    assert (r["total"], r["canonical"], r["legacy"], r["mismatch"], r["hash_missing"], r["not_mapping"]) == (4, 1, 1, 1, 1, 1)
    assert r["status"] == "MISMATCH"
    assert set(r["reasons"]) == {"NON_MAPPING_RECORD", "CONTENT_HASH_MISSING", "CONTENT_HASH_MISMATCH"}
    assert r["mismatch_ids"] == ["dsnap-sig3"] and r["hash_missing_ids"] == ["dsnap-sig4"]
    assert DS.integrity([ok])["status"] == "OK"


def test_integrity_never_calls_missing_records_clean():
    assert DS.integrity(None) == {**DS.integrity(None), "status": "UNRATED"}
    assert DS.integrity(None)["reasons"] == ["SNAPSHOT_RECORDS_NOT_READ"]
    empty = DS.integrity([])
    assert empty["status"] == "UNRATED" and empty["reasons"] == ["NO_SNAPSHOT_IN_PERIOD"]


def test_integrity_reports_two_different_snapshots_for_one_signal():
    a = snap("sigX")
    b = snap("sigX", at_ms=F + 2000)
    b["record_id"] = "dsnap-sigX-2"
    r = DS.integrity([a, b])
    assert r["status"] == "MISMATCH" and "DIFFERENT_SNAPSHOTS_FOR_ONE_SIGNAL" in r["reasons"]
    assert r["duplicate_signals"][0]["ref_id"] == "sigX"
    assert sorted(r["duplicate_signals"][0]["record_ids"]) == ["dsnap-sigX", "dsnap-sigX-2"]


def test_store_refuses_to_write_over_a_record_and_notes_the_attempt():
    st = StrategyStore()
    rec = snap("sig1")
    assert st.put("decision_snapshot", rec, run_id="r1") is True
    assert st.put("decision_snapshot", dict(rec), run_id="r1") is False      # aynı içerik: sessiz, çakışma değil
    assert st.immutable_conflicts == []
    changed = dict(rec, scores={"signal_score": 99})
    assert st.put("decision_snapshot", changed, run_id="r1") is False
    assert len(st.immutable_conflicts) == 1
    c = st.immutable_conflicts[0]
    assert c["record_id"] == rec["record_id"] and c["kind"] == "decision_snapshot" and c["ref_id"] == "sig1"
    assert c["stored_fingerprint"] != c["rejected_fingerprint"]
    kept = st.by_ref("decision_snapshot", "sig1")                            # kayıt değişmedi
    assert kept[0]["scores"]["signal_score"] == 61 and DS.verify(kept[0])[0]


def test_store_does_not_report_a_conflict_for_run_id_or_mode_only_differences():
    st = StrategyStore()
    rec = snap("sig9", scale=True)
    rec.update(record_kind="decision_snapshot", orchestrator_run_id="run-1", run_id="run-1",
               mode="BINANCE_DEMO", simulated_only=False)
    assert st.put("decision_snapshot", rec, run_id="run-1") is True
    again = dict(rec, orchestrator_run_id="run-2", run_id="run-2", mode="PAPER", simulated_only=True)
    assert st.put("decision_snapshot", again, run_id="run-2") is False
    assert st.immutable_conflicts == []                                      # süreç alanları içerik değil


def test_daily_report_shows_snapshot_integrity_including_refused_writes():
    st = StrategyStore()
    st.put("decision_snapshot", snap("sig1"), run_id="r1")
    st.put("decision_snapshot", dict(snap("sig1"), scores={"signal_score": 7}), run_id="r1")
    v = D.snapshot_integrity([snap("sig1")], st)
    assert v["status"] == "MISMATCH" and "WRITE_OVER_EXISTING_RECORD_REFUSED" in v["reasons"]
    assert v["store_conflicts_total"] == 1 and v["store_conflicts"][0]["kind"] == "decision_snapshot"
    body, md, _, _ = D.build(SimpleNamespace(), DAY, T + 1000)
    assert body["summary"]["snapshot_integrity"]["status"] == "UNRATED"      # kayıt okunamadı -> sıfır sayılmaz
    assert body["summary"]["snapshot_integrity"]["reasons"] == ["SNAPSHOT_RECORDS_NOT_READ"]
    assert "Karar kaydı değişmezliği" in md


# ------------------------------------------------------------------------------------ T08 end-of-day snapshot
def eod_args(**over):
    a = {"day": DAY.isoformat(), "label": "gün sonu okuması (23:58–24:00)", "taken_ms": T - 60_000,
         "positions": [{"symbol": "XRPUSDT", "direction": "LONG", "amount": 10.0, "unrealized_pnl": -1.5}],
         "positions_ms": T - 90_000, "positions_error": None,
         "account": {"at_ms": T - 90_000, "wallet": 1000.0, "unrealized": -1.5, "margin_balance": 998.5,
                     "available": 900.0},
         "source": "Binance Demo positionRisk (test fikstürü)"}
    a.update(over)
    return a


def test_eod_snapshot_is_hashed_and_detects_a_later_change():
    s = ES.build(**eod_args())
    assert s["schema"] == ES.SCHEMA and s["positions_count"] == 1
    assert s["unrealized_pnl_usdt"] == -1.5 and s["wallet_usdt"] == 1000.0 and s["equity_usdt"] == 998.5
    assert s["missing"] == [] and ES.verify(s) == (True, "CANONICAL")
    t = dict(s, unrealized_pnl_usdt=0.0)
    assert ES.verify(t) == (False, None)
    nohash = {k: v for k, v in s.items() if k != "content_hash"}
    assert ES.verify(nohash) == (False, None)


def test_eod_snapshot_never_counts_a_missing_reading_as_zero():
    s = ES.build(**eod_args(positions=[], positions_ms=None, positions_error="timeout", account=None))
    assert s["unrealized_pnl_usdt"] is None and s["wallet_usdt"] is None and s["equity_usdt"] is None
    assert s["missing"] == ["POSITIONS_NOT_READ", "ACCOUNT_NOT_READ"] and s["positions_error"] == "timeout"
    assert ES.verify(s)[0]
    p = ES.build(**eod_args(positions=[{"symbol": "XRPUSDT", "unrealized_pnl": None}],
                            account={"at_ms": T, "error": "HTTPError: 418"}))
    assert p["unrealized_pnl_usdt"] is None and p["equity_usdt"] is None
    assert p["missing"] == ["UNREALIZED_VALUE_MISSING", "ACCOUNT_READ_ERROR", "EQUITY_NOT_COMPUTABLE"]


def test_eod_snapshot_report_view_statuses():
    assert ES.report_view(None)["status"] == "NOT_RECORDED"
    assert ES.report_view(None)["reasons"] == ["EOD_SNAPSHOT_MISSING"]
    ok = ES.report_view(ES.build(**eod_args()))
    assert ok["status"] == "OK" and ok["verified"] and ok["verified_method"] == "CANONICAL"
    assert ok["equity_usdt"] == 998.5 and ok["day"] == DAY.isoformat()
    partial = ES.report_view(ES.build(**eod_args(account=None)))
    assert partial["status"] == "UNRATED" and partial["reasons"] == ["ACCOUNT_NOT_READ"]
    bad = ES.report_view(dict(ES.build(**eod_args()), equity_usdt=1.0))
    assert bad["status"] == "MISMATCH" and "CONTENT_HASH_MISMATCH" in bad["reasons"] and not bad["verified"]


def test_report_store_writes_the_end_of_day_snapshot_once():
    st = ReportStore()
    assert st.eod_snapshot(DAY.isoformat()) is None
    s = ES.build(**eod_args())
    assert st.put_eod_snapshot(DAY.isoformat(), s) is True
    assert st.put_eod_snapshot(DAY.isoformat(), ES.build(**eod_args(positions=[]))) is False
    got = st.eod_snapshot(DAY.isoformat())
    assert got["positions_count"] == 1 and ES.verify(got) == (True, "CANONICAL")


def test_tick_eod_stores_the_snapshot_and_the_daily_report_shows_it():
    lg = SimpleNamespace(positions=[{"symbol": "XRPUSDT", "direction": "LONG", "unrealized_pnl": -1.5}],
                         positions_ms=T - 30_000, positions_error=None,
                         account={"at_ms": T - 30_000, "wallet": 1000.0, "unrealized": -1.5, "available": 900.0},
                         db=SimpleNamespace(cycles=lambda env: []), env="TESTNET")
    ctx = SimpleNamespace(link=SimpleNamespace(ledger=lg, testnet=SimpleNamespace(trades={})), orchestrator=None,
                          engine=None, storage=None)
    st = ReportStore()
    s = ReportService(ctx, st, None, clock=lambda: T - 3_600_000)
    assert s.tick_eod() is None and st.eod_snapshot(DAY.isoformat()) is None      # 23:00: gün sonu değil
    s.clock = lambda: T - 60_000
    assert s.tick_eod()["unrealized_pnl_usdt"] == -1.5
    rec = st.eod_snapshot(DAY.isoformat())
    assert rec["equity_usdt"] == 998.5 and ES.verify(rec) == (True, "CANONICAL")
    lg.positions[0]["unrealized_pnl"] = 99.0                                     # sonraki okuma kaydı değiştirmez
    s.clock = lambda: T + 60_000
    assert s.tick_eod() is None and st.eod_snapshot(DAY.isoformat())["unrealized_pnl_usdt"] == -1.5
    rep = s.generate_daily(DAY)
    v = rep["json"]["summary"]["eod_snapshot"]
    assert v["status"] == "OK" and v["verified"] and v["equity_usdt"] == 998.5
    assert "Gün sonu değiştirilemez kayıt" in rep["markdown"]
