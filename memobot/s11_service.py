"""Strategy 11 live service: 1-minute universe feed + model fitting + 10-minute decision clock.

* runs only while S11 is ACTIVE in the strategy settings (otherwise the feed is stopped, nothing is fitted);
* the model is fitted `fit_lead_minutes` (5) before a 10-minute boundary on data up to that minute, in a
  separate PROCESS (the live event loop is never blocked); at the boundary only predictions are made;
* the decision is handed to the Orchestrator (on_s11): the SAME Strategy Agent -> Coordinator -> Risk ->
  Execution path as every other strategy (PAPER simulated orders; TESTNET mirror when enabled; LIVE locked);
* a boundary is decided once (idempotent); a boundary missed while the app was down is never back-filled;
* only symbols selected in S11's COINLER list that have live data (core / scanned) are forwarded; the other
  ranked symbols are recorded with the reason and produce no order.
"""
from __future__ import annotations

import asyncio
import time
from collections import deque

from strategy_agent import leadlag as LL

SID = "S11_CROSS_CRYPTO_LEAD_LAG"
ENGINE_KEYS = ("train_minutes", "refit_minutes", "val_frac", "n_lambda", "lambda_min_ratio", "gamma", "ridge_alpha",
               "min_symbols", "universe_size")
GRACE_S = 15                     # wait at most this long after a minute closes for its bars


def now_ms() -> int:
    return int(time.time() * 1000)


def cost_round_trip(cfg) -> float | None:
    """Round-trip cost estimate in return units from the Risk configuration (never assumed zero)."""
    c = getattr(getattr(cfg, "risk", None), "costs", None)
    try:
        fee, es, ss = float(c.taker_fee_bps), float(c.entry_slippage_bps), float(c.stop_slippage_bps)
    except (AttributeError, TypeError, ValueError):
        return None
    return (2 * fee + es + ss) / 10_000.0


def engine_params(entry) -> dict:
    return {k: entry["params"][k] for k in ENGINE_KEYS if k in entry["params"]}


class S11Service:
    def __init__(self, runner, clock=now_ms):
        from data_agent.minute import MinuteFeed
        self.r, self.clock = runner, clock
        self.settings = runner.settings
        e = self.settings.get(SID)
        self.params = engine_params(e)
        self.engine = LL.LeadLagEngine(self.params, cost_round_trip(runner.cfg))
        keep = LL.history_minutes(self.engine.p) + 400
        self.feed = MinuteFeed(runner.cfg, runner.rest, runner.market.universe_set, keep_minutes=keep, clock=clock)
        self.pool = None
        self.fit_future = None
        self.fit_state = {"state": "IDLE", "started_ms": None, "finished_ms": None, "error": None, "fit_cutoff_ms": None,
                          "models": 0, "skipped": 0, "seconds": None}
        self.last_minute = None
        self.decisions = deque(maxlen=30)

    # ------------------------------------------------------------------ helpers
    def active(self) -> bool:
        return LL.NUMPY_OK and bool(self.settings.get(SID)["active"])

    def _refresh_params(self):
        p = engine_params(self.settings.get(SID))
        if p != self.params:
            self.params = p
            done = self.engine.done
            self.engine = LL.LeadLagEngine(p, self.engine.cost)       # old model is dropped: refit with new settings
            self.engine.done = done
            self.fit_state["note"] = "parametre değişti: model yeniden eğitilecek"
            self.feed.keep = self.feed.store.keep = max(self.feed.keep, LL.history_minutes(self.engine.p) + 400)

    def _pool(self):
        if self.pool is None:
            from concurrent.futures import ProcessPoolExecutor
            self.pool = ProcessPoolExecutor(max_workers=1)
        return self.pool

    # ------------------------------------------------------------------ loop
    async def run(self, stop):
        feed_task = asyncio.create_task(self.feed.run(stop, lambda: LL.history_minutes(self.engine.p)))
        try:
            while not stop.is_set():
                try:
                    await self.tick(stop)
                except Exception as e:                     # noqa: BLE001 - visible, never stops the app
                    self.fit_state["error"] = f"tick: {type(e).__name__}: {str(e)[:200]}"
                try:
                    await asyncio.wait_for(stop.wait(), 1.0)
                except asyncio.TimeoutError:
                    pass
        finally:
            feed_task.cancel()
            if self.pool is not None:
                self.pool.shutdown(wait=False, cancel_futures=True)

    async def tick(self, stop):
        on = self.active()
        self.feed.enabled = on
        if not on:
            return
        self._refresh_params()
        now = self.clock()
        M = now - now % LL.MIN                             # the newest minute that has CLOSED
        if self.last_minute is None:
            self.last_minute = M                           # start: never decide a boundary that already passed
            return
        if M <= self.last_minute:
            return
        syms = self.feed.symbols
        have = sum(1 for s in syms if self.feed.store.get(s, M) is not None)
        if syms and have < len(syms) and now - M < GRACE_S * 1000:
            return                                         # wait a little for the closed bars of minute M
        self.last_minute = M
        T_fit_mod = (LL.REBALANCE_MIN - int(self.engine.p["fit_lead_minutes"])) % LL.REBALANCE_MIN
        if (M // LL.MIN) % LL.REBALANCE_MIN == T_fit_mod:
            self._start_fit(M)
        if M % (LL.REBALANCE_MIN * LL.MIN) == 0:
            self.decide(M, now)

    def _start_fit(self, T_fit):
        if self.fit_future is not None and not self.fit_future.done():
            return
        if not self.engine.refit_due(T_fit):
            return
        uni, why = LL.universe_at(self.feed.store, T_fit, self.engine.p)
        if len(uni) < int(self.engine.p["min_symbols"]):
            self.fit_state.update(state="WAITING_FOR_DATA", error=f"uygun sembol {len(uni)} < {self.engine.p['min_symbols']}",
                                  eligible=len(uni))
            return
        arrays = LL.export_arrays(self.feed.store, uni, T_fit - LL.history_minutes(self.engine.p) * LL.MIN, T_fit)
        self.fit_state.update(state="RUNNING", started_ms=self.clock(), error=None, fit_cutoff_ms=T_fit, eligible=len(uni))
        loop = asyncio.get_running_loop()
        fut = loop.run_in_executor(self._pool(), LL.fit_job, arrays, uni, T_fit, dict(self.engine.p))
        self.fit_future = fut
        fut.add_done_callback(self._fit_done)

    def _fit_done(self, fut):
        try:
            res = fut.result()
        except Exception as e:                             # noqa: BLE001 - recorded; no model = no trade
            self.fit_state.update(state="ERROR", finished_ms=self.clock(), error=f"{type(e).__name__}: {str(e)[:200]}")
            return
        self.engine.install(res)
        st = self.fit_state
        st.update(state="READY", finished_ms=self.clock(), models=len(res["models"]), skipped=len(res["skipped"]),
                  seconds=round((self.clock() - (st["started_ms"] or self.clock())) / 1000, 1), error=None)

    # ------------------------------------------------------------------ decision -> Orchestrator
    def decide(self, T, now):
        orch = getattr(self.r, "orchestrator", None)
        ex = getattr(self.r, "execution", None)
        positions = {}
        if ex is not None:
            for s in self.feed.symbols:
                try:
                    if ex.exposure(s):
                        positions[s] = True
                except Exception:                          # noqa: BLE001
                    positions[s] = True                    # unknown -> treated as exposed (no add)
        dec = self.engine.rebalance(self.feed.store, T, positions)
        dec["decision_id"] = f"s11:{T}"
        sel = set(self.settings.get(SID)["symbols"])
        items, nf = [], {}
        for c in dec.get("candidates") or []:
            s = c["symbol"]
            if s not in sel:
                nf[s] = "NOT_SELECTED_IN_S11_COINS"
            elif orch is None or s not in orch.syms:
                nf[s] = "NO_LIVE_DATA_FOR_EXECUTION"
            else:
                bar = self.feed.store.get(s, T)
                items.append({**c, "close": bar[0], "available_ms": now})
        dec["not_forwarded"] = nf
        out = []
        if orch is not None:
            ctxs = {}
            news = getattr(self.r.pipeline, "news", None)
            if news is not None:
                for it in items:
                    try:
                        ctxs[it["symbol"]] = news.context(it["symbol"], T, f"s11:{it['symbol']}:{T}", now)
                    except Exception:                      # noqa: BLE001 - missing context -> NEWS_UNAVAILABLE
                        pass
            out = orch.on_s11(dec, items, ctxs, now)
            self.r.pipeline._notify(out)
        self.decisions.appendleft({k: dec.get(k) for k in ("decision_ms", "status", "reason", "fit_cutoff_ms", "quantile_k")}
                                  | {"universe": len(dec.get("universe") or []), "candidates": dec.get("candidates") or [],
                                     "forwarded": [x["symbol"] for x in items], "not_forwarded": nf,
                                     "skipped_count": len(dec.get("skipped") or {}), "at_ms": now})
        return dec, out

    def view(self):
        f = self.engine.fit
        return {"strategy_id": SID, "active": self.active(), "numpy": LL.NUMPY_OK, "version": LL.VERSION,
                "feed": self.feed.view(), "fit": dict(self.fit_state),
                "model": None if f is None else {"fit_cutoff_ms": f["fit_cutoff_ms"], "models": len(f["models"]),
                                                 "skipped": f["skipped"], "universe_size": len(f["universe"])},
                "params": dict(self.engine.p), "cost_round_trip": self.engine.cost, "decisions": list(self.decisions),
                "clock": "UTC :00/:10/:20/:30/:40/:50 karar; model 5 dk önce o ana kadarki veriyle (ayrı işlem)",
                "note": "Yalnızca S11 COİNLER listesinde seçili ve canlı verisi olan sembollerde emir oluşur."}
