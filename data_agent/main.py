"""Entry point.

    python -m data_agent.main --config config.yaml            # LIVE (public Binance data)
    python -m data_agent.main --replay data/raw               # REPLAY recorded raw files
"""
from __future__ import annotations

import argparse
import asyncio
import time
import json
import os
import signal
import sys

from . import common as C
from .config import load_config


async def run_live(cfg, serve: bool) -> None:
    from .runner import LiveRunner
    from .server import UiServer
    from .startup_page import StartupPage, step
    boot = StartupPage(cfg.server.host, cfg.server.port, cfg.storage.dir) if serve else None
    step("veriler yükleniyor, stratejiler ısınıyor")
    runner = LiveRunner(cfg)
    step("arayüz hazırlanıyor")
    ui = None
    if serve:
        ui = UiServer(cfg, runner.engine, runner.storage,
                      os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "ui"))
        runner.pipeline.listener = ui.on_packet
        ui.news = runner.pipeline.news
        ui.strategy = runner.pipeline.strategy
        ui.risk = getattr(runner, "risk", None)
        ui.execution = getattr(runner, "execution", None)
        ui.orchestrator = getattr(runner, "orchestrator", None)
        ui.settings = getattr(runner, "settings", None)
        ui.market = getattr(runner, "market", None)
        ui.backtest = getattr(runner, "backtest", None)
        ui.optimizer = getattr(runner, "optimizer", None)   # OPT-OTO: Otomatik Backtest servisi (ctx.optimizer)
        ui.cloud = getattr(runner, "cloud", None)           # bulut (GitHub Actions) senkronu (ctx.cloud)
        ui.link = runner.attach_link()
        orch = getattr(runner, "orchestrator", None)
        if orch is not None and ui.link is not None and getattr(ui.link, "ledger", None) is not None:
            # strategy confidence valid at entry: from the persistent Binance Demo trade ledger (same strategy version)
            orch.confidence_source = ui.link.ledger.confidence
            # OPT-002/003: strategy_version / signal_score of past demo trades completed from the verified snapshot
            from memobot.decision import find_snapshot
            ui.link.ledger.decision_lookup = lambda sid, _o=orch: find_snapshot(_o, sid)
        if orch is not None:
            # OPT-003 A2: CUTOFF_IN_FUTURE diagnostics - last measured Binance server-time offset + engine backlog
            orch.engine_ref = runner.engine
            _tn = getattr(ui.link, "testnet", None) if ui.link is not None else None
            orch.clock_offset_fn = lambda _t=_tn: getattr(_t, "last_clock_offset_ms", None)
        if ui.risk is not None and ui.link is not None and getattr(ui.link, "ledger", None) is not None:
            _seed_guards(ui.risk, ui.link.ledger)
        ui.paper_archive = getattr(runner, "paper_archive", None)   # old PAPER trades: read-only history
        if ui.link is not None and getattr(ui.link, "testnet", None) is not None and ui.risk is not None:
            ui.link.testnet.leverage_fn = ui.risk.leverage_now       # Risk Ayarları leverage -> demo alignment
        if ui.link is not None and getattr(ui.link.testnet, "primary", False):
            ui.link.testnet.ensure_worker()              # BINANCE DEMO: reconcile + protect open positions from the start
            _attach_group_engine(cfg, ui, runner)        # OPT-003.1 C8: multi-leg engine on the real demo adapter
        ui.coordinator = getattr(runner, "coordinator", None)
        try:                                                 # OPT-003: statistical model library (all OFF by default)
            from statlib.engine import StatEngine
            ui.statlib = StatEngine(cfg.storage.dir)
        except Exception as e:                               # noqa: BLE001 - numpy missing etc.: the bot runs without it
            ui.statlib = None
            print(f"İstatistik motoru başlatılamadı: {type(e).__name__}: {e}", flush=True)
        ui.scan = getattr(runner, "scan", None)
        ui.s11 = getattr(runner, "s11", None)               # Strategy 11: 1m feed + 10-minute clock (status)
        # Telegram notifications: read-only taps on the records that already go to the UI (send-only bot)
        from notify.service import NotifyService
        ui.notify = runner.notify = NotifyService(cfg.storage.dir)
        from notify.chart_source import make_source      # decision charts: recorded data only, worker thread
        ui.notify.chart_source = make_source(lambda: getattr(runner, "orchestrator", None),
                                             getattr(runner, "execution", None), runner.storage)
        # DATA-011: arayüz ve bildirim veri yolunda ayrı aboneler - biri hata verirse öteki yine alır (eskiden tek
        # dinleyici zinciri: arayüz hatası bildirimi de atlatıyordu)
        runner.pipeline.listener = None
        runner.pipeline.bus.subscribe("ui", ui.on_packet)
        runner.pipeline.bus.subscribe("notify", ui.notify.on_record)
        if ui.link is not None and getattr(ui.link, "testnet", None) is not None:
            ui.link.testnet.listener = ui.notify.on_testnet
        if ui.risk is not None and getattr(ui.risk, "guards", None) is not None:   # OPT-003: guard block starts
            ui.notify.guard_source = lambda: list(ui.risk.guards.events)
        runner.tasks.append(asyncio.create_task(ui.notify.run(runner.stop)))
        # Uzaktan güncelleme: GitHub'da yeni commit -> Pano bandı; uygula = çıkış kodu 75 (bekçi çeker/yeniden başlatır)
        from memobot.updater import UpdateService

        def _req_exit(code, _r=runner):
            EXIT["code"] = code
            _r.stop.set()

        def _upd_busy(_u=ui, _r=runner):
            r = []
            tn = getattr(_u.link, "testnet", None) if _u.link is not None else None
            if tn is not None:
                r += [f"{t.get('symbol')}: emir gönderiliyor / kapanıyor ({t.get('state')})"
                      for t in list(tn.trades.values()) if t.get("state") in ("SENDING", "CLOSING")]
            bj = getattr(getattr(_r, "backtest", None), "job", None)
            if bj and bj.get("state") in ("QUEUED", "LOADING_DATA", "RUNNING"):
                r.append("Backtest Laboratuvarı koşusu sürüyor")
            oj = getattr(getattr(_r, "optimizer", None), "job", None)
            if oj and oj.get("state") in ("QUEUED", "RUNNING"):
                r.append("Otomatik Backtest koşusu sürüyor")
            return r

        def _upd_notify(title, lines, eid, _n=ui.notify):
            from notify import messages as _MSG
            _n._enqueue(_MSG.N(eid, "system", "BINANCE_DEMO", title, lines, at_ms=int(time.time() * 1000)))
        ui.updater = UpdateService(cfg.storage.dir, request_exit=_req_exit, busy_fn=_upd_busy, notify=_upd_notify)
        runner.tasks.append(asyncio.create_task(ui.updater.loop(runner.stop)))
        ui.tuner = getattr(runner, "tuner", None)            # adım 2: otomatik ayar döngüsü (ctx.tuner)
        if ui.tuner is not None and ui.optimizer is not None:
            ui.tuner.doc_fn = ui.optimizer.result
        if ui.tuner is not None:
            def _tune_notify(title, lines, eid, _n=ui.notify):
                from notify import messages as _MSG
                _n._enqueue(_MSG.N(eid, "tuning", "BINANCE_DEMO", title, lines, at_ms=int(time.time() * 1000)))
            runner.tasks.append(asyncio.create_task(ui.tuner.loop(runner.stop, notify=_tune_notify)))
            if ui.optimizer is not None:
                async def _tune_backlog(_t=ui.tuner, _o=ui.optimizer):
                    """İçe aktarılmış ama henüz kapıdan geçirilmemiş bulut sonuçları (ör. bu özellikten önceki)."""
                    await asyncio.sleep(20)
                    for it in _o.list_results():
                        if it.get("mode") == "cloud":
                            doc = _o.result(it["id"])
                            if doc:
                                await asyncio.to_thread(_t.process, doc)
                runner.tasks.append(asyncio.create_task(_tune_backlog()))
        # news hub: market-wide + every ACTIVE coin (core, strategy-selected, scanned top-100, open positions)
        from newshub.service import NewsHub
        hub = ui.news_hub = NewsHub(cfg.storage.dir)
        hub.listener = ui.notify.on_record                   # critical verified events -> Telegram (category toggle)

        async def _tap_news():                               # the news runner is created when the runner starts
            while not runner.stop.is_set():
                nr = getattr(runner, "news_runner", None)
                if nr is not None:
                    nr.taps = [hub.on_shared_fetch]           # same feeds re-used: one request per URL
                    return
                await asyncio.sleep(1.0)
        runner.tasks.append(asyncio.create_task(_tap_news()))
        if orch is not None:
            orch.news_hub = hub                              # news component of the signal score
        hub.set_active(active_symbols(runner, ui))
        runner.tasks += hub.start(runner.stop)

        async def _active_loop():
            while not runner.stop.is_set():
                try:
                    hub.set_active(active_symbols(runner, ui))
                except Exception:                            # noqa: BLE001 - coverage stays on the last list
                    pass
                try:
                    await asyncio.wait_for(runner.stop.wait(), timeout=60)
                except asyncio.TimeoutError:
                    pass
        runner.tasks.append(asyncio.create_task(_active_loop()))
        ui.runner = runner                                 # read-only: /api/metrics (ws message counts, REST gate)
        # Raporlar: daily strategy analysis, Claude diagnostic, Gmail (read-only over existing records)
        try:
            from memobot.api import Ctx, strategy_perf_view
            from newshub.keys import ProviderKeys
            from reports.mailer import Mailer
            from reports.service import ReportService
            from reports.store import ReportStore
            _rctx = Ctx(ui)
            ui.reports = ReportService(_rctx, ReportStore(os.path.join(cfg.storage.dir, "reports.db")),
                                       Mailer(ProviderKeys(os.path.join(cfg.storage.dir, "report_secrets"))),
                                       perf_fn=lambda: strategy_perf_view(_rctx, {}, int(time.time() * 1000)),
                                       notify=ui.notify)
            runner.tasks.append(asyncio.create_task(ui.reports.run(runner.stop)))
        except Exception as e:                             # noqa: BLE001 - the bot runs without reports
            ui.reports = None
            print(f"Raporlar modülü başlatılamadı: {type(e).__name__}: {e}", flush=True)
        if boot is not None:
            boot.close()                              # açılış sayfası portu bırakır, gerçek arayüz aynı portu alır
        for _i in range(20):                          # port hemen boşalmazsa (Windows) kısa aralıklarla yeniden dene
            try:
                await ui.start()
                break
            except OSError:
                if _i == 19:
                    raise
                await asyncio.sleep(0.5)
        print(f"UI: http://{cfg.server.host}:{cfg.server.port}/", flush=True)
        _arm_local_stop(ui, runner)
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, runner.stop.set)
        except NotImplementedError:
            pass
    print(f"data agent running: {','.join(cfg.symbols)} {C.INTERVAL} (LIVE, Binance USD-M public data)", flush=True)
    try:
        await runner.run()
    finally:
        print("Memobot kapanıyor...", flush=True)
        await runner.shutdown()
        if ui:
            await ui.stop()
            try:
                if os.path.exists(STOP_TOKEN_FILE):
                    os.remove(STOP_TOKEN_FILE)
            except OSError:
                pass
        print("Memobot kapandı.", flush=True)


def _seed_guards(risk, lg) -> None:
    """Entry guards remember the bot's closed trades of the last 2 days across a restart (trade ledger)."""
    import time
    from risk_agent.guards import is_stop
    try:
        now = int(time.time() * 1000)
        cs = [c for c in lg.db.cycles(lg.env) if c.get("origin") == "BOT" and c.get("status") == "CLOSED"
              and now - 2 * 86_400_000 <= (c.get("closed_ms") or 0) <= now]
        cs.sort(key=lambda c: c["closed_ms"])
        n = risk.seed_guards([(c.get("symbol"), c["closed_ms"],
                               "STOP" if c.get("close_source") == "STOP_LOSS" or is_stop(c.get("close_reason")) else c.get("close_source"),
                               c.get("net_pnl_usdt"),
                               {"strategy_id": c.get("strategy_id"), "signal_id": c.get("signal_id"),
                                "risk_usdt": c.get("risked_amount_usdt")}) for c in cs])
        print(f"Giriş korumaları: son 2 günün {n} kapanmış bot işlemi yüklendi "
              f"({'AÇIK' if risk.guards.enabled else 'KAPALI'})", flush=True)
    except Exception as e:                                   # noqa: BLE001 - the bot runs without the history
        print(f"Giriş korumaları geçmişi yüklenemedi: {type(e).__name__}: {e}", flush=True)


def _attach_group_engine(cfg, ui, runner) -> None:
    """Multi-leg (S17 / S19) groups on the REAL Binance Demo adapter, through the standard line:
    Strategy Agent -> Orchestrator -> news policy (per leg) -> Risk Agent (reserve_group: the same limits, slots,
    exposure and entry guards as a single entry) -> kill-switch / entry gates -> legs.  There is no parallel risk
    book.  The gate still refuses every group unless `multileg.enabled` is true, and each strategy keeps its own
    on/off switch.  A journal / exchange mismatch found at start-up blocks NEW group entries."""
    ml = getattr(cfg, "multileg", None)
    strat = getattr(ui, "strategy", None) or getattr(runner, "strategy", None)
    orch = getattr(ui, "orchestrator", None)
    tn = ui.link.testnet
    if strat is None or orch is None or not hasattr(strat, "attach_group_executor"):
        return
    p = {k: v for k, v in (vars(ml) if ml is not None and not isinstance(ml, dict) else (ml or {})).items()}
    try:
        from execution_agent.group_engine import RiskAgentBook
        book = RiskAgentBook(ui.risk, orch.group_policy, orch.group_gates, lambda: int(time.time() * 1000),
                             caps={"max_group_risk_usdt": p.get("max_group_risk_usdt"),
                                   "max_active_groups": p.get("max_active_groups")})
        try:                                                 # OPT-004: thread callers (group test button) run on this loop
            import asyncio
            book.attach_loop(asyncio.get_running_loop())
        except RuntimeError:
            pass                                             # no running loop here: direct calls (previous behaviour)
        orch.group_executor = tn.group_engine(book=book, params=p)
        issues = tn.group_recover(params=p)
        ok = strat.attach_group_executor(orch)
        print(f"Çok bacaklı motor: {'bağlandı (Orkestratör → Risk Ajanı → kill-switch)' if ok else 'bağlanamadı'} "
              f"({'AÇIK' if p.get('enabled') else 'KAPALI — PAIR/BASKET sinyali reddedilir'})"
              + (f"; {len(issues)} grup uyuşmazlığı: yeni grup girişi durduruldu" if issues else ""), flush=True)
    except Exception as e:                                   # noqa: BLE001 - single-symbol trading is unaffected
        print(f"Çok bacaklı motor bağlanamadı: {type(e).__name__}: {e}", flush=True)


EXIT = {"code": 0}                 # süreç çıkış kodu (memobot/updater.py: 75 = güncelleme)
STOP_TOKEN_FILE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", ".durdur_token")


def _arm_local_stop(ui, runner) -> None:
    """Clean stop from MEMOBOT_DURDUR.bat: a random token is written to data/.durdur_token (readable only by
    someone on this computer); POST /api/control/shutdown with that token sets the same stop event as Ctrl+C.
    The token is never shown in the UI, the logs or any API answer.  Positions and exchange orders are untouched."""
    import secrets
    tok = secrets.token_hex(24)
    try:
        os.makedirs(os.path.dirname(STOP_TOKEN_FILE), exist_ok=True)
        with open(STOP_TOKEN_FILE, "w", encoding="ascii") as fh:
            fh.write(tok)
    except OSError as e:
        print(f"Durdurma anahtarı yazılamadı ({type(e).__name__}); MEMOBOT_DURDUR.bat zorla kapatmaya düşer", flush=True)
        return
    ui.shutdown_token = tok
    ui.request_stop = runner.stop.set


def active_symbols(runner, ui) -> dict:
    """{exchange_symbol: base_asset|None}: core symbols, strategy-selected coins, the scanned top-100 (when the
    scanner is on), the scanner's held coins and every position open on the Binance Demo account."""
    out = {s: None for s in runner.cfg.symbols}
    mk = getattr(runner, "market", None)
    rows = {r["symbol"]: r for r in (getattr(mk, "rows", None) or [])}
    st = getattr(runner, "settings", None)
    if st is not None:
        try:
            out.update({s: None for s in st.selected(active_only=True)})
        except Exception:                                    # noqa: BLE001
            pass
    sc = getattr(runner, "scan", None)
    if sc is not None and getattr(sc, "enabled", False):
        out.update({s: None for s in rows})
    link = getattr(ui, "link", None)
    lg = getattr(link, "ledger", None) if link is not None else None
    for p in (getattr(lg, "positions", None) or []):
        out[p["symbol"]] = None
    return {s: (rows.get(s) or {}).get("base_asset") for s in out}


def run_replay(cfg, source: str) -> None:
    from .replay import replay_files
    from .tiering import raw_files
    cold = getattr(cfg.storage, "raw_cold_dir", None)
    if cold and os.path.isdir(source):                     # DATA-006: sıcak + soğuk ham kayıtlar birlikte
        source = raw_files(source, cold)
    pkts, eng = replay_files(cfg, source)
    summary = {}
    for p in pkts:
        k = f"{p['symbol']}:{p['event_type']}"
        summary[k] = summary.get(k, 0) + 1
    print(json.dumps({"data_mode": "REPLAY", "packets": summary}, indent=2))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="data_agent")
    ap.add_argument("--config", default=None)
    ap.add_argument("--replay", default=None, help="raw directory or .jsonl.gz file")
    ap.add_argument("--no-server", action="store_true")
    a = ap.parse_args(argv)
    cfg = load_config(a.config)
    if a.replay:
        run_replay(cfg, a.replay)
        return 0
    try:
        _run_loop(run_live(cfg, not a.no_server))
    except KeyboardInterrupt:
        pass
    return EXIT["code"]           # 75 = güncelleme istendi (MEMOBOT_BEKCI çeker ve yeniden başlatır)


EXECUTOR_JOIN_S = 20


def _run_loop(coro):
    """asyncio.run ile aynı, tek fark: kapanışta iş parçacıkları en fazla EXECUTOR_JOIN_S beklenir (asyncio.run 300 sn
    bekler, sonra da Python çıkışta bitmeyen iş parçacığını SONSUZA kadar bekler).  07.12: "Memobot kapandı" yazdıktan
    sonra süreç asılı kaldı, arayüz kapalı, bekçi de onu bekledi -> saatlerce beyaz ekran."""
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        return loop.run_until_complete(coro)
    finally:
        try:
            pending = [t for t in asyncio.all_tasks(loop) if not t.done()]
            for t in pending:
                t.cancel()
            if pending:
                loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
            loop.run_until_complete(loop.shutdown_asyncgens())
            try:
                loop.run_until_complete(loop.shutdown_default_executor(timeout=EXECUTOR_JOIN_S))
            except TypeError:                                   # Python < 3.12: timeout parametresi yok
                pass
        finally:
            asyncio.set_event_loop(None)
            loop.close()


def report_stuck_threads(out=None) -> list[str]:
    """Kapanışta hâlâ çalışan (daemon olmayan) iş parçacıkları ve nerede beklediklerini yazar - bir sonraki teşhis için."""
    import threading
    import traceback
    frames, lines = sys._current_frames(), []
    for th in threading.enumerate():
        if th is threading.main_thread() or th.daemon or not th.is_alive():
            continue
        fr = frames.get(th.ident)
        if fr is not None and fr.f_code.co_name == "_worker" and \
                fr.f_code.co_filename.replace("\\", "/").endswith("concurrent/futures/thread.py"):
            continue                    # boşta bekleyen havuz işçisi: Python çıkışta kendisi kapatır
        where = "".join(traceback.format_stack(fr, limit=6)) if fr is not None else "?"
        lines.append(f"[asılı iş parçacığı] {th.name}\n{where}")
    for ln in lines:
        print(ln, file=out or sys.stdout, flush=True)
    return lines


def _exit(code: int):
    """Temiz kapanış bitti: asılı kalan iş parçacığı varsa nerede olduğunu yaz ve süreci KESİN kapat (bekçi yeniden
    başlatabilsin).  Veri yazımları run_live içinde zaten kapatıldı."""
    stuck = report_stuck_threads()
    sys.stdout.flush()
    sys.stderr.flush()
    if stuck:
        print(f"Memobot: {len(stuck)} iş parçacığı bitmedi, süreç zorla kapatılıyor (kod {code})", flush=True)
        os._exit(code)
    sys.exit(code)


if __name__ == "__main__":
    _exit(main())
