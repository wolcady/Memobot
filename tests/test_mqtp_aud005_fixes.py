"""MQTP AUD-005 hata düzeltmeleri: OI geçmişi başlangıç zamanı, Demo'da işlem görmeyen coin taranmaz.
Tüm piyasa verileri SENTETİK test fixture'ıdır."""
import time

from data_agent.runner import DAY_MS, OI_HIST_DAYS
from memobot.scan import ScanManager
from strategy_agent.suite.settings import SettingsStore

from .test_scaling import _runner, run
from .test_scan import UNI, _Runner


def test_oi_hist_backfill_starts_inside_binance_30_day_window(tmp_path):
    r = _runner(tmp_path)
    calls = []

    async def get(path, params=None, weight=1, group=None):
        calls.append((path, dict(params or {})))
        return [], "[]", 1, 2
    r.rest.get = get
    r.ingest_rest = lambda *a, **k: None
    t0 = int(time.time() * 1000)
    run(r.initial_derivatives("BTCUSDT", days=1))
    oi = [p for path, p in calls if path == "/futures/data/openInterestHist"]
    assert oi, "openInterestHist istenmedi"
    assert OI_HIST_DAYS < 30
    # exactly now-30d is rejected by Binance (-1130); the request must start at least ~1 day inside the window
    assert oi[0]["startTime"] >= t0 - 29 * DAY_MS - 5_000


def _env(**syms):
    return {"env": "BINANCE_DEMO", "symbols": {s: {"status": st, "contract_type": "PERPETUAL", "quote_asset": "USDT"}
                                              for s, st in syms.items()}}


def test_scanner_skips_coins_demo_cannot_trade():
    st = SettingsStore(None, ("BTCUSDT", "ETHUSDT"), universe=lambda: UNI)
    st.update("S04_DONCHIAN", {"symbols": ["SOLUSDT", "XRPUSDT", "DOGEUSDT"]})
    r = _Runner(st, UNI)
    m = ScanManager(r)
    # coverage not read yet -> UNKNOWN -> nothing excluded (never assumed unsupported)
    want, ex = m.desired()
    assert want == ["DOGEUSDT", "SOLUSDT", "XRPUSDT"] and ex == {}
    r.engine.order_env = _env(SOLUSDT="TRADING", XRPUSDT="PENDING_TRADING")        # DOGE not listed on Demo
    want, ex = m.desired()
    assert want == ["SOLUSDT"]
    assert ex == {"XRPUSDT": "ORDER_ENV_NOT_TRADING", "DOGEUSDT": "ORDER_ENV_NOT_LISTED"}
    # switch off -> old behaviour
    m.sc.skip_order_env_unsupported = False
    want, ex = m.desired()
    assert want == ["DOGEUSDT", "SOLUSDT", "XRPUSDT"]


def test_scanner_keeps_unsupported_coin_while_position_is_held():
    st = SettingsStore(None, ("BTCUSDT", "ETHUSDT"), universe=lambda: UNI)
    st.update("S04_DONCHIAN", {"symbols": ["XRPUSDT"]})
    r = _Runner(st, UNI)
    m = ScanManager(r)
    r.engine.order_env = _env()
    r.held = {"XRPUSDT"}
    r.execution.positions = {"p1": {"symbol": "XRPUSDT", "state": "OPEN"}}
    want, ex = m.desired()
    assert "XRPUSDT" in want and "XRPUSDT" not in ex


def test_db_report_reads_risk_reasons_and_news_sizes(tmp_path):
    from news_agent.store import NewsStore
    from strategy_agent.store import StrategyStore
    from tools.aud005_db_report import main as report
    now = int(time.time() * 1000)
    rs = StrategyStore(str(tmp_path / "risk.db"))
    base = {"phase": "SIGNAL", "istanbul_day": "2026-12-08", "at_utc": "x"}
    rs.put("decision", {**base, "record_id": "a", "decision": "REJECT", "symbol": "BTCUSDT", "at_ms": now - 1000,
                        "reason_codes": ["ACCOUNT_STATE_UNKNOWN", "DATA_NOT_READY"], "quote": "no fresh bid/ask",
                        "equity_components": {"missing_prices": ["SOLUSDT"]}})
    rs.put("decision", {**base, "record_id": "b", "decision": "APPROVE", "symbol": "ETHUSDT", "at_ms": now - 2000,
                        "reason_codes": []})
    rs.put("decision", {**base, "record_id": "c", "decision": "REJECT", "symbol": "ETHUSDT",
                        "at_ms": now - 30 * DAY_MS, "reason_codes": ["NEWS_WAIT"]})          # outside 7 days
    rs.db.close()
    ns = NewsStore(str(tmp_path / "news.db"))
    ns.context({"news_snapshot_id": "n1", "data_snapshot_id": "d", "symbol": "BTCUSDT", "decision_cutoff_at_ms": now - 40 * DAY_MS,
                "x": "y" * 100})
    ns.db.close()
    out = tmp_path / "o.json"
    assert report(["--data", str(tmp_path), "--out", str(out)]) == 0
    import json
    d = json.loads(out.read_text(encoding="utf-8"))
    r = d["risk"]
    assert r["decisions"] == 2 and r["by_decision"] == {"REJECT": 1, "APPROVE": 1}
    assert r["account_unknown_missing_prices"] == {"SOLUSDT": 1}
    assert r["data_not_ready_no_quote_by_symbol"] == {"BTCUSDT": 1}
    c = d["news"]["tables"]["contexts"]
    assert c["rows"] == 1 and c["older_than_21d"] == 1


def test_backtest_auto_workers_capped_for_shared_target_pc(monkeypatch):
    """MQTP_DONANIM.md kural 1: 'auto' en çok 4 işçi; elle verilen sayı korunur."""
    import os
    from types import SimpleNamespace
    from memobot import backtest_service as BS
    svc = BS.BacktestService.__new__(BS.BacktestService)
    monkeypatch.setattr(os, "cpu_count", lambda: 12)
    svc.cfg = SimpleNamespace(performance=SimpleNamespace(backtest_workers="auto"))
    assert svc.workers() == BS.AUTO_WORKER_CAP == 4
    svc.cfg.performance.backtest_workers = 6
    assert svc.workers() == 6
