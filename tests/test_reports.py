"""Raporlar modülü.  Tüm işlem / sinyal / telemetri kayıtları TEST FİKSTÜRÜDÜR (Binance'e bağlanılmaz, emir yok,
SMTP sahte nesnedir)."""
import asyncio
import json
from datetime import date, timedelta
from types import SimpleNamespace

import pytest

from reports import daily as D
from reports import diagnostic as G
from reports.mailer import Mailer, MailError, mask_email, subject_for
from reports.redact import redact, redact_text
from reports.service import ReportService
from reports.store import ReportStore
from strategy_agent.store import StrategyStore

DAY = date(2026, 11, 28)
F, T = D.day_bounds(DAY)


# ----------------------------------------------------------------------------------------- fixtures (TEST DATA)
class FakeKeys:
    def __init__(self):
        self.v = {}

    def load(self, n):
        return self.v.get(n)

    def save(self, n, v):
        self.v[n] = v

    def delete(self, n):
        self.v.pop(n, None)

    def info(self, n):
        return {"stored": n in self.v, "masked": (self.v[n][:2] + "…") if n in self.v else None, "source": "TEST"}


class FakeSMTP:
    sent = []
    fail_login = False
    fail_send = False

    def ehlo(self):
        pass

    def starttls(self, context=None):
        pass

    def login(self, u, p):
        if FakeSMTP.fail_login:
            import smtplib
            raise smtplib.SMTPAuthenticationError(535, b"bad")

    def noop(self):
        pass

    def send_message(self, m):
        if FakeSMTP.fail_send:
            raise TimeoutError("timed out")
        FakeSMTP.sent.append(m)
        return {}

    def quit(self):
        pass

    def close(self):
        pass


def ledger_with(cycles):
    db = SimpleNamespace(cycles=lambda env: list(cycles))
    return SimpleNamespace(db=db, env="TESTNET", positions=[], positions_ms=None)


def cyc(i, **kw):
    c = {"cycle_id": f"c{i}", "symbol": "BTCUSDT", "direction": "LONG", "status": "CLOSED", "origin": "BOT",
         "strategy_id": "S02_EMA_TREND", "strategy_version": "1.0.0+aaaa", "opened_ms": F + 3_600_000,
         "closed_ms": F + 7_200_000, "entry_avg": 100.0, "exit_avg": 102.0, "entry_qty": 1.0,
         "close_source": "STOP_LOSS", "realized_pnl_usdt": 2.0, "signed_commission_usdt": -0.1, "funding_net_usdt": 0.0,
         "net_pnl_usdt": 1.9, "reconciliation": "COMPLETE", "missing": [], "risked_amount_usdt": 1.0, "r_multiple": 1.9, "realized_trade_score": 80,
         "outcome": "WIN", "rating_status": "RATED", "risk_basis": {"entry": 100.0, "initial_stop": 99.0, "qty": 1.0},
         "entry_snapshot": {"signal_score": 70, "news_summary": {"status": "NEWS_SOURCE_UNAVAILABLE"}}}
    c.update(kw)
    return c


def orch_store():
    st = StrategyStore()
    bo = F + 3_600_000 - 900_000
    raw = {"S02_EMA_TREND": {"strategy_id": "S02_EMA_TREND", "status": "EVALUATED", "timeframe": "15m", "result": "LONG",
                             "conditions": [{"name": "trend_up", "passed": True, "value": 1.0},
                                            {"name": "vol_ok", "passed": False, "value": None}]},
           "S04_DONCHIAN": {"strategy_id": "S04_DONCHIAN", "status": "EVALUATED", "timeframe": "15m", "result": "SHORT",
                            "conditions": []}}
    st.put("run", {"record_id": "r1", "symbol": "BTCUSDT", "bar_open_ms": bo, "counts": {"raw_candidates": 2},
                   "strategy": {"raw_technical_results": raw}, "outcome": "RISK_REJECTED", "outcome_reasons": [],
                   "coordinator": {"strategy_id": "S02_EMA_TREND", "reason_codes": ["BEST_SCORE"]},
                   "risk": {"reason_codes": ["TOTAL_RISK_LIMIT"]}})
    st.put("run", {"record_id": "r0", "symbol": "ETHUSDT", "bar_open_ms": bo, "counts": {"raw_candidates": 0},
                   "strategy": {"raw_technical_results": {}}, "outcome": "NO_TRADE"})
    st.put("decision_snapshot", {"record_id": "d1", "at_ms": F + 3_600_000, "ref_id": "sig1",
                                 "decision": {"strategy_id": "S02_EMA_TREND"},
                                 "scores": {"signal_score": None, "signal_score_detail": {"status": "PARTIAL", "detail": {
                                     "news_context": {"flag": "NEWS_SOURCE_UNAVAILABLE"}}}},
                                 "data": {"data_status": "READY", "quality_state": "READY"}})
    return st


def ctx_with(cycles=(), orch=True):
    return SimpleNamespace(link=SimpleNamespace(ledger=ledger_with(cycles), testnet=SimpleNamespace(trades={})),
                           orchestrator=SimpleNamespace(store=orch_store()) if orch else None, engine=None, storage=None,
                           cfg=None, runner=None, scan=None)


def svc(ctx=None, clock=None, perf=None):
    FakeSMTP.sent, FakeSMTP.fail_login, FakeSMTP.fail_send = [], False, False
    keys = FakeKeys()
    s = ReportService(ctx or ctx_with(), ReportStore(), Mailer(keys, smtp_factory=FakeSMTP),
                      perf_fn=perf, clock=clock or (lambda: T + 3_600_000))
    return s


# ----------------------------------------------------------------------------------------- redaction
def test_redaction_removes_keys_secrets_tokens_and_emails():
    obj = {"api_key": "AbCdEf1234567890", "nested": {"secret": "s3cr3tvalue", "Authorization": "Bearer xyz123456"},
           "url": "https://fapi.binance.com/fapi/v1/order?symbol=BTCUSDT&signature=0123456789abcdef",
           "msg": "listenKey=" + "A" * 60 + " owner a.b@gmail.com", "app_password": "abcd efgh ijkl mnop",
           "ok": 5, "token_count": None}
    r = redact(obj)
    s = json.dumps(r)
    for bad in ("AbCdEf1234567890", "s3cr3tvalue", "xyz123456", "0123456789abcdef", "A" * 60, "a.b@gmail.com", "abcd efgh"):
        assert bad not in s
    assert r["ok"] == 5 and r["token_count"] is None and "<REDACTED>" in s and "<EMAIL>" in s
    assert redact_text("X-MBX-APIKEY: " + "k" * 40) == "X-MBX-APIKEY: <REDACTED>"


# ----------------------------------------------------------------------------------------- store / versions
def test_rerun_creates_new_version_and_keeps_old():
    st = ReportStore()
    a = st.add("DAILY", "2026-11-28", from_ms=F, to_ms=T, title="x", markdown="v1", body={})
    b = st.add("DAILY", "2026-11-28", from_ms=F, to_ms=T, title="x", markdown="v2", body={})
    assert (a["version"], b["version"]) == (1, 2) and a["report_id"] != b["report_id"]
    assert st.get(a["report_id"])["markdown"] == "v1" and st.latest("DAILY", "2026-11-28")["markdown"] == "v2"
    assert len(st.list("DAILY")) == 2


def test_migration_is_idempotent_on_existing_db(tmp_path):
    p = str(tmp_path / "r.db")
    s1 = ReportStore(p)
    s1.add("DAILY", "d", from_ms=0, to_ms=1, title="t", markdown="m", body={})
    s2 = ReportStore(p)
    assert s2.schema_version == 5 and len(s2.list()) == 1       # 4: eod_snapshots (OPT-004 T08), 5: accept_snapshots


# ----------------------------------------------------------------------------------------- daily report
def test_daily_without_trades_does_not_invent_performance():
    body, md, snap, ver = D.build(ctx_with([]), DAY, T + 1000)
    s = body["summary"]
    assert s["closed"] == 0 and s["realized"]["net_pnl_usdt"] is None
    assert "N/A" in md and "Ham sinyal: 1" in md                 # signals still reported
    st = {x["strategy_id"]: x for x in body["strategies"]}
    assert st["S02_EMA_TREND"]["day"]["outcomes"] == {"RISK_REJECTED": 1}
    assert st["S02_EMA_TREND"]["day"]["risk_reasons"] == {"TOTAL_RISK_LIMIT": 1}
    assert st["S04_DONCHIAN"]["day"]["outcomes"] == {"NOT_SELECTED": 1}
    assert st["S02_EMA_TREND"]["day"]["conditions_pass_rate"] == {"trend_up": 1.0, "vol_ok": 0.0}
    # news source failure is NOT "no news"
    assert st["S02_EMA_TREND"]["day"]["news_status_at_decision"] == {"NEWS_SOURCE_UNAVAILABLE": 1}
    assert st["S02_EMA_TREND"]["day"]["signal_score"]["partial"] == 1
    assert "seçim yanlılığı" in md and st["S02_EMA_TREND"]["label"] == "GÖZLEMLE"


def test_daily_open_positions_not_counted_as_closed_and_unrated_kept_separate():
    cs = [cyc(1), cyc(2, status="OPEN", closed_ms=None, net_pnl_usdt=None),
          cyc(3, rating_status="UNRATED_INCOMPLETE_RECONCILIATION", r_multiple=None, realized_trade_score=None,
              net_pnl_usdt=1.5, reconciliation="INCOMPLETE", missing=["COMMISSION_UNKNOWN"],
              unrated_reason="COMMISSION_UNKNOWN")]
    body, md, _, _ = D.build(ctx_with(cs), DAY, T + 1000)
    s = body["summary"]
    assert s["closed"] == 2 and s["closed_rated"] == 1 and s["open_at_day_end"] == 1
    assert s["realized"]["net_pnl_usdt"] == pytest.approx(1.9) and not s["realized"]["net_complete"]   # complete set only
    assert s["unrealized_now"] is None and "Gerçekleşmemiş PnL: N/A" in md
    assert "UNRATED (COMMISSION_UNKNOWN)" in md
    f = s["realized"]
    assert f["complete_n"] == 1 and f["incomplete_n"] == 1 and f["incomplete_missing"] == {"COMMISSION_UNKNOWN": 1}
    assert f["commission_usdt"] == pytest.approx(-0.1) and f["identity_difference_usdt"] == 0   # 2.0 - 0.1 + 0 = 1.9
    assert "net_complete=false" in md and "Eksik maliyet sıfır sayılmadı" in md


def test_mfe_mae_only_when_candles_cover_holding_period():
    c = cyc(1, opened_ms=F, closed_ms=F + 1_800_000)
    full = [(F, 103.0, 99.5), (F + 900_000, 101.0, 98.0)]
    assert D.mfe_mae(c, full) == {"mfe_r": 3.0, "mae_r": -2.0, "bars": 2, "method": "15m mum yüksek/düşük (mum içi sıra bilinmez)"}
    assert D.mfe_mae(c, full[:1]) is None and D.mfe_mae(c, []) is None
    assert D.mfe_mae({**c, "risk_basis": {}}, full) is None


def test_istanbul_day_bounds():
    f, t = D.day_bounds(date(2026, 11, 28))
    assert t - f == 86_400_000 and f % 86_400_000 == 86_400_000 - 3 * 3_600_000


# ----------------------------------------------------------------------------------------- scheduler / catch-up
def test_scheduler_catches_up_missed_days_but_not_before_install_and_no_duplicates():
    now = {"t": T + 3_600_000}                     # 29.11 01:00 Istanbul -> 28.11 due (00:05 passed)
    s = svc(clock=lambda: now["t"])
    s.store.kv_set("first_seen_day", (DAY - timedelta(days=2)).isoformat())
    assert [d.isoformat() for d in s.due_days()] == ["2026-11-26", "2026-11-27", "2026-11-28"]
    for d in s.due_days():
        s.generate_daily(d, "CATCH_UP")
    assert s.due_days() == []                       # never regenerated by the scheduler
    now["t"] = T + 60_000                           # 00:01 -> not due yet with the default 00:05
    s2 = svc(clock=lambda: now["t"])
    s2.store.kv_set("first_seen_day", DAY.isoformat())
    assert s2.due_days() == []
    s2.update_settings({"daily_time": "00:00"})
    assert s2.due_days() == [DAY]
    with pytest.raises(ValueError):
        s2.update_settings({"daily_time": "25:00"})


# ----------------------------------------------------------------------------------------- e-mail
def _setup_mail(s):
    s.update_settings({"sender": "bot.sender@gmail.com", "recipient": "me.reader@gmail.com", "app_password": "abcd efgh ijkl mnop",
                       "email_enabled": True})


def test_email_sent_once_subject_and_body_and_secrets_masked():
    s = svc()
    _setup_mail(s)
    v = s.settings_view()
    blob = json.dumps(v)
    assert "abcdefgh" not in blob and "bot.sender@gmail.com" not in blob and "me.reader@gmail.com" not in blob
    assert v["sender_masked"] == "bo…@gmail.com"
    rep = s.generate_daily(DAY)
    r1 = s.send(rep["report_id"], "SCHEDULED")
    assert r1["status"] == "SENT" and len(FakeSMTP.sent) == 1
    m = FakeSMTP.sent[0]
    assert m["Subject"] == "Memobot Günlük Strateji Raporu | 2026-11-28" == subject_for("2026-11-28")
    assert "# Memobot Günlük Strateji Raporu | 2026-11-28" in m.get_content()
    r2 = s.send(rep["report_id"], "SCHEDULED")                     # no double send
    assert r2["status"] == "ALREADY_SENT" and len(FakeSMTP.sent) == 1
    rep2 = s.generate_daily(DAY)                                   # a new version is also not re-sent automatically
    assert s.send(rep2["report_id"], "SCHEDULED")["status"] == "ALREADY_SENT"
    assert s.send(rep2["report_id"], "MANUAL", confirm_resend=True)["status"] == "SENT" and len(FakeSMTP.sent) == 2


def test_email_failure_keeps_report_and_is_retryable_uncertain_is_not_auto_retried():
    s = svc()
    _setup_mail(s)
    rep = s.generate_daily(DAY)
    FakeSMTP.fail_login = True
    r = s.send(rep["report_id"], "SCHEDULED")
    assert r["status"] == "FAILED" and "uygulama şifresi" in r["send"]["error"] and s.store.get(rep["report_id"])
    FakeSMTP.fail_login = False
    s.clock = lambda: T + 3_600_000 + 400_000                      # after the first back-off
    s._retry_failed()
    assert s.store.sent("DAILY", "2026-11-28") is not None and len(FakeSMTP.sent) == 1
    # send-stage failure: the server may have the message -> UNCERTAIN, never retried automatically
    s3 = svc()
    _setup_mail(s3)
    rep3 = s3.generate_daily(DAY)
    FakeSMTP.fail_send = True
    assert s3.send(rep3["report_id"], "SCHEDULED")["status"] == "UNCERTAIN"
    FakeSMTP.fail_send = False
    s3.clock = lambda: T + 9_999_999
    s3._retry_failed()
    assert FakeSMTP.sent == [] and s3.send(rep3["report_id"])["status"] == "UNCERTAIN_PENDING"


def test_diagnostic_report_is_never_emailed_and_test_connection_sends_nothing():
    s = svc()
    _setup_mail(s)
    r = s.generate_diagnostic(F, T)
    with pytest.raises(ValueError):
        s.send(r["report_id"])
    assert s.test_email()["ok"] and FakeSMTP.sent == []
    s.forget_password()
    assert not s.test_email()["ok"]
    assert mask_email("ab@x.com") == "a…@x.com"


# ----------------------------------------------------------------------------------------- diagnostic
def test_diagnostic_unmeasured_scenarios_and_missing_telemetry_without_estimates():
    s = svc()
    body, md = G.build(s.ctx, s.store, T, F, T)
    assert set(body["load_scenarios"]) == {"10", "25", "50", "75", "100"}
    assert all(v["status"] == G.NOT_MEASURED for v in body["load_scenarios"].values())
    assert "bu senaryo ölçülmedi" in md
    assert any("telemetri özeti yok" in x for x in body["missing_telemetry"])
    assert body["period_counts"]["http_429"] is None                # no data -> None, never 0
    assert "Kesin kök neden bu rapordan çıkarılamaz." in md
    with pytest.raises(ValueError):
        G.build(s.ctx, s.store, T, F, T, error_class="NOPE")


def test_diagnostic_counts_from_snapshots_handle_restart():
    snaps = [{"rest": {"http_429": 2}}, {"rest": {"http_429": 5}}, {"rest": {"http_429": 1}}, {"rest": {"http_429": 4}}]
    assert G._deltas(snaps, ("rest", "http_429")) == (3 + 1 + 3, 1)
    assert G._deltas([{}], ("rest", "http_429")) == (None, 0)


# ----------------------------------------------------------------------------------------- API / no side effects
def test_api_routes_and_rejected_counts_on_cards():
    from memobot import api as A
    from strategy_agent.suite.settings import SettingsStore
    s = svc()
    ctx = SimpleNamespace(link=s.ctx.link, orchestrator=s.ctx.orchestrator, settings=SettingsStore(None, ("BTCUSDT",)),
                          reports=s, cfg=SimpleNamespace(server=SimpleNamespace(host="127.0.0.1")),
                          req={"headers": {"host": "127.0.0.1:8787"}, "peer": "127.0.0.1"})
    code, v = asyncio.run(A.handle(ctx, "GET", "/api/reports", {}, None, T))
    assert code == 200 and v["settings"]["subject_filter"].startswith("Memobot Günlük Strateji Raporu")
    code, r = asyncio.run(A.handle(ctx, "POST", "/api/reports/daily/run", {}, {"day": "2026-11-28"}, T + 3_600_000))
    assert code == 200 and r["version"] == 1
    code, _ = asyncio.run(A.handle(ctx, "POST", "/api/reports/daily/run", {}, {"day": D.local_day(T + 3_600_000).isoformat()}, T + 3_600_000))
    assert code == 400
    code, dg = asyncio.run(A.handle(ctx, "POST", "/api/reports/diagnostic", {}, {"hours": 6, "error_class": "REST"}, T))
    assert code == 200 and dg["kind"] == "DIAGNOSTIC"
    code, item = asyncio.run(A.handle(ctx, "GET", "/api/reports/item", {"id": dg["report_id"]}, None, T))
    assert code == 200 and "bu senaryo ölçülmedi" in item["markdown"]
    code, perf = asyncio.run(A.handle(ctx, "GET", "/api/strategy-performance", {}, None, T))
    assert all(c["rejected"] is None for c in perf["cards"])          # not computed on the request path
    s.refresh_rejected()
    code, perf = asyncio.run(A.handle(ctx, "GET", "/api/strategy-performance", {}, None, T))
    card = next(c for c in perf["cards"] if c["strategy_id"] == "S02_EMA_TREND")
    assert card["rejected"]["risk_rejected"] == 1
    # credentials only from the local machine
    ctx.req = {"headers": {"host": "evil.example:8787"}, "peer": "10.0.0.5"}
    code, _ = asyncio.run(A.handle(ctx, "POST", "/api/reports/email/settings", {}, {"app_password": "x" * 16}, T))
    assert code == 403


def test_report_module_changes_no_trading_state():
    cs = [cyc(1)]
    ctx = ctx_with(cs)
    before = json.dumps(cs, sort_keys=True)
    rows_before = ctx.orchestrator.store.db.execute("SELECT COUNT(*) FROM records").fetchone()
    s = svc(ctx)
    s.generate_daily(DAY)
    s.generate_diagnostic(F, T)
    assert json.dumps(cs, sort_keys=True) == before
    assert ctx.orchestrator.store.db.execute("SELECT COUNT(*) FROM records").fetchone() == rows_before
    import reports.service as RS
    import reports.daily as RD
    src = open(RS.__file__, encoding="utf-8").read() + open(RD.__file__, encoding="utf-8").read()
    for bad in ("place_order", "submit_order", "update_limits", "set_leverage", "cancel_order", "close_position", "new_order"):
        assert bad + "(" not in src


# ----------------------------------------------------------------------------------------- durable telemetry (fixes)
def test_period_counts_exact_across_restart_and_unclean_end_reported():
    P1, P2 = F - 10_000, F + 600_000
    rows = [{"at_ms": F - 1000, "process_started_ms": P1, "baseline": True, "http_429": 5, "http_5xx": 1},
            {"at_ms": F + 60_000, "process_started_ms": P1, "http_429": 7, "http_5xx": 1},
            {"at_ms": F + 120_000, "process_started_ms": P1, "final": True, "http_429": 8, "http_5xx": 2},
            {"at_ms": F + 660_000, "process_started_ms": P2, "http_429": 1, "http_5xx": 0},
            {"at_ms": F + 720_000, "process_started_ms": P2, "http_429": 4, "http_5xx": 0}]
    pc = G.period_counts(rows, F)
    assert pc["http_429"] == 2 + 1 + 1 + 3 and pc["http_5xx"] == 1
    assert pc["process_restarts"] == 1 and pc["processes_ended_without_final_row"] == 0 and pc["starts_at_period_start"]
    rows[2]["final"] = False
    assert G.period_counts(rows, F)["processes_ended_without_final_row"] == 1
    assert G.period_counts([], F) is None


def test_counters_incidents_and_rate_events_survive_restart():
    st = ReportStore()
    eng = SimpleNamespace(conn_state={"m": {"reconnects": 2}}, INCIDENTS_MAX=300,
                          incidents_view=lambda now, symbol=None, limit=50: [
                              {"symbol": "BTCUSDT", "start_ms": F + 1000, "end_ms": None, "status": "OPEN", "reasons": ["STALE"]}])
    rest = SimpleNamespace(rate_events=[{"at_ms": F + 5000, "client": "data", "path": "/fapi/v1/klines", "status": 429,
                                         "retry_after_s": 7.0, "retry_after_source": "retry-after-header", "retry_after_header": "7"}])
    ctx = SimpleNamespace(engine=eng, runner=SimpleNamespace(rest=rest), market=None, link=None, orchestrator=None)
    s1 = ReportService(ctx, st, None, clock=lambda: F + 60_000)
    s1.process_started_ms = F
    s1.tick_fast()
    s1.tick_fast(F + 120_000, final=True)
    # new process: the open incident of the old one is closed as PROCESS_ENDED, history stays readable
    ctx2 = SimpleNamespace(engine=SimpleNamespace(conn_state={}, incidents_view=lambda *a, **k: []), runner=None,
                           market=None, link=None, orchestrator=None, cfg=None, scan=None)
    s2 = ReportService(ctx2, st, None, clock=lambda: F + 600_000)
    s2.process_started_ms = F + 500_000
    assert st.close_orphan_incidents(s2.process_started_ms, F + 600_000) == 1
    inc = st.incidents(F, T)
    assert len(inc) == 1 and inc[0]["status"] == "PROCESS_ENDED"
    ev = st.rate_events(F, T)
    assert len(ev) == 1 and ev[0]["retry_after_header"] == "7"
    c = st.counters(F, T)
    assert c[-1]["final"] and c[-1]["ws_reconnects"] == 2
    body, md = G.build(ctx2, st, F + 600_000, F, T)
    assert body["incidents"][0]["status"] == "PROCESS_ENDED" and "Retry-After başlığı 7" in md
    assert body["period_counts"]["source"].startswith("dakikalık")


def test_end_of_day_positions_snapshot_only_in_window_and_used_by_daily():
    lg = SimpleNamespace(positions=[{"symbol": "XRPUSDT", "unrealized_pnl": -1.5}], positions_ms=T - 30_000,
                         positions_error=None, db=SimpleNamespace(cycles=lambda env: []), env="TESTNET")
    ctx = SimpleNamespace(link=SimpleNamespace(ledger=lg, testnet=SimpleNamespace(trades={})), orchestrator=None,
                          engine=None, storage=None)
    st = ReportStore()
    s = ReportService(ctx, st, None, clock=lambda: T - 3_600_000)
    assert s.tick_eod() is None                                    # 23:00 -> not the end of the day
    s.clock = lambda: T - 60_000                                   # 23:59
    assert s.tick_eod()["unrealized_pnl_usdt"] == -1.5
    lg.positions[0]["unrealized_pnl"] = 99.0
    s.clock = lambda: T + 60_000                                   # 00:01: already taken -> not replaced
    assert s.tick_eod() is None and st.eod(DAY.isoformat())["unrealized_pnl_usdt"] == -1.5
    rep = s.generate_daily(DAY)
    u = rep["json"]["summary"]["unrealized_now"]
    assert u["end_of_day"] and u["value_usdt"] == -1.5


def test_run_records_get_index_column_and_old_rows_are_backfilled():
    from strategy_agent.store import backfill_run_at_ms, row_at_ms
    st = StrategyStore()
    assert row_at_ms("run", {"started_at_ms": 5, "bar_open_ms": 1}) == 5
    assert row_at_ms("run", {"bar_open_ms": 1}) == 900_001 and row_at_ms("signal", {"bar_open_ms": 1}) is None
    st.put("run", {"record_id": "new", "started_at_ms": F + 1000, "bar_open_ms": F - 899_000, "counts": {"raw_candidates": 1},
                   "strategy": {"raw_technical_results": {}}})
    # an old row written without the column (as before this version)
    st.db.execute("INSERT INTO records VALUES(?,?,?,?,?,?,?)", ("old", "run", None, "ETHUSDT", None, None, json.dumps(
        {"record_id": "old", "bar_open_ms": F + 3_600_000, "started_at_ms": F + 4_500_000, "counts": {"raw_candidates": 1},
         "strategy": {"raw_technical_results": {}}})))
    runs, _ = D.orchestrator_records(st, F, T)
    assert {r["record_id"] for r in runs} == {"new", "old"}           # old row read through the JSON fallback
    assert backfill_run_at_ms(st, batch=1) == 1
    assert st.db.execute("SELECT at_ms FROM records WHERE record_id='old'").fetchone()[0] == F + 4_500_000
    runs, _ = D.orchestrator_records(st, F, T)
    assert sorted(r["record_id"] for r in runs) == ["new", "old"]     # no duplicates after the fill
    plan = " ".join(str(r) for r in st.db.execute(
        "EXPLAIN QUERY PLAN SELECT body FROM records WHERE kind='run' AND at_ms>=? AND at_ms<?", (F, T)))
    assert "ix_kind_at" in plan


def test_rest_client_records_rate_and_5xx_events():
    import asyncio as aio
    from data_agent.metrics import METRICS
    from data_agent.rest import RateGate, RestClient, RestError
    rc = RestClient("https://example.invalid", 1, RateGate(1200, 1.0))
    replies = iter([(429, {"Retry-After": "3", "X-MBX-USED-WEIGHT-1M": "100"}, '{"code":-1003,"msg":"x"}', 1, 2),
                    (503, {}, "busy", 3, 4)])
    rc._fetch = lambda url: next(replies)
    before = METRICS.view()["counters"].get("rest.http_5xx", 0)

    async def go():
        for _ in range(2):
            try:
                await rc.get("/fapi/v1/klines", {"symbol": "BTCUSDT"})
            except RestError:
                pass
            rc.gate.blocked_until = 0
    aio.run(go())
    ev = list(rc.rate_events)
    assert [e["status"] for e in ev] == [429, 503]
    assert ev[0]["retry_after_header"] == "3" and ev[0]["retry_after_s"] == 3.0 and ev[0]["used_weight_1m"] == 100
    assert "symbol" not in json.dumps(ev)                                # no query string stored
    assert METRICS.view()["counters"]["rest.http_5xx"] == before + 1
    assert rc.view()["rate_events"][1]["status"] == 503



def test_windows_count_all_versions_metrics_and_manual_kept_apart():
    """29.11: every 1/7/30/90 window showed 0 (cycles carry no version; the filter used the current one)."""
    cs = [cyc(i, strategy_version=None, closed_ms=F + 7_200_000 + i, net_pnl_usdt=n, realized_pnl_usdt=n + 0.1,
              signed_commission_usdt=-0.1, r_multiple=n, outcome="WIN" if n > 0 else "LOSS")
          for i, n in enumerate([2.0, -1.0, 3.0, -2.0])]
    cs.append(cyc(9, origin="MANUAL_UNASSIGNED", strategy_id=None, net_pnl_usdt=-5.0, rating_status="UNRATED_MISSING_RISK"))
    body, md, _, _ = D.build(ctx_with(cs), DAY, T + 1000)
    st = {x["strategy_id"]: x for x in body["strategies"]}["S02_EMA_TREND"]
    w = st["windows"][1]
    assert w["closed"] == 4 and w["net_pnl_usdt"] == pytest.approx(2.0) and w["profit_factor"] == pytest.approx(5 / 3)
    assert w["max_drawdown_usdt"] == pytest.approx(-2.0) and w["avg_win_usdt"] == pytest.approx(2.5)
    assert w["avg_loss_usdt"] == pytest.approx(-1.5) and w["expectancy_usdt"] == pytest.approx(0.5)
    assert st["windows"][90]["closed"] == 4
    s = body["summary"]
    assert s["bot_metrics"]["closed"] == 4 and s["manual_metrics"]["closed"] == 1
    assert s["manual_metrics"]["net_pnl_usdt"] == pytest.approx(-5.0)


def test_decision_data_status_read_from_the_snapshot_and_unconfirmed_open_cycles_listed():
    st = orch_store()
    st.put("decision_snapshot", {"record_id": "d2", "at_ms": F + 3_600_000, "ref_id": "sig2",
                                 "decision": {"strategy_id": "S04_DONCHIAN"}, "scores": {},
                                 "data": {"data_status": "READY", "quality_state": "READY"}})
    ctx = ctx_with([cyc(1), cyc(5, status="OPEN", closed_ms=None, exchange_check={"state": "EXCHANGE_FLAT",
                                                                                  "ledger_amount": 1.0, "binance_amount": 0.0})])
    ctx.orchestrator = SimpleNamespace(store=st)
    body, md, _, _ = D.build(ctx, DAY, T + 1000)
    don = {x["strategy_id"]: x for x in body["strategies"]}["S04_DONCHIAN"]
    assert don["day"]["data_status_at_decision"] == {"READY": 1}
    assert body["summary"]["open_at_day_end"] == 0 and body["summary"]["open_mismatch"][0]["state"] == "EXCHANGE_FLAT"
    assert "Binance'in doğrulamadığı" in md
