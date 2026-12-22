"""BINANCE_DEMO mode of the Execution Agent: the exchange adapter boundary.

The Execution Agent keeps its ledger (orders / fills / positions / kill switch / records, exec.db) exactly as in the
other modes, but in BINANCE_DEMO nothing is simulated: an approved entry is queued to the Binance Demo adapter
(binance_link/testnet_exec.py, the existing working order / initial-stop path) and every fill, quantity, protective
stop and exit is taken from what that adapter confirmed on Binance Demo (published trade snapshots).  Another
exchange can later implement the same adapter contract (submit / snapshot / marks / cancelled / filters).

Nothing here talks to the network; all calls happen on the event-loop thread."""
from __future__ import annotations

import hashlib

from data_agent import common as DC

STALE_MS = 300_000
SYNC_IDLE_MS = 1000           # unchanged Demo snapshot: re-checked at most once a second (time-outs)
MARK_MAX_AGE_MS = 30_000


def sha(*a) -> str:
    return hashlib.sha256("|".join(str(x) for x in a).encode()).hexdigest()[:24]


class DemoMixin:
    """Methods used by ExecutionAgent when mode == BINANCE_DEMO."""

    # ------------------------------------------------------------------ gates / inputs
    def demo_gates(self, t) -> list[dict]:
        g = []
        ex = self.exchange
        if ex is None:
            return [{"code": "BINANCE_DEMO_NOT_CONNECTED", "detail": "Binance Demo bağlantısı (adaptör) yok"}]
        bl = ex.entry_blockers()
        if bl:
            g.append({"code": "BINANCE_DEMO_NOT_READY", "detail": bl})
        unp = [p["symbol"] for p in self.positions.values() if p["state"] != "CLOSED" and
               (p.get("protection") or {}).get("state") != "PROTECTED"]
        if unp:
            g.append({"code": "UNPROTECTED_POSITION", "detail": unp})
        return g

    def demo_mark(self, sym, t):
        m = (self.exchange.marks.get(sym) if self.exchange is not None else None) or None
        if not m or t - m["at_ms"] > MARK_MAX_AGE_MS or m["at_ms"] > t + 5_000:
            return None
        return m

    def demo_tick(self, sym):
        try:
            f = (self.exchange._filters or {}).get(sym) if self.exchange is not None else None
            if f and f.get("tick"):
                return float(f["tick"])
        except Exception:                                    # noqa: BLE001
            pass
        st = self._st(sym)
        v = ((getattr(st, "info", None) or {}) if st is not None else {}).get("tick_size")
        try:
            v = float(v)
            return v if v > 0 else None
        except (TypeError, ValueError):
            return None

    def demo_costs(self, pos):
        """Break-even inputs from Binance Demo data: realised entry commission (USDT only), accrued funding (USDT),
        configured taker fee for the exit, Risk Manager stop-slippage estimate."""
        from risk_agent.trailing import cost_inputs
        x = pos.get("exchange") or {}
        slip = None
        bps = (getattr(self.risk, "costs", None) or {}).get("stop_slippage_bps") if self.risk is not None else None
        if bps is not None:
            slip = bps / 10000                       # missing -> None -> SLIPPAGE_ESTIMATE_UNKNOWN (never 0)
        rate, src = self.demo_fee_rate(pos["symbol"])
        return cost_inputs(x.get("entry_commission_usdt"), x.get("commission_status"), x.get("funding_usdt"),
                           x.get("funding_status"), rate, slip, fee_rate_source=src)

    def demo_fee_rate(self, sym):
        """(taker fee fraction, source) for ESTIMATES on `sym`: this Binance account's rate for the symbol when it has
        been read (GET /fapi/v1/commissionRate), else the configured rate - the source is always stated."""
        ex = self.exchange
        r = ex.taker_rate(sym) if ex is not None and hasattr(ex, "taker_rate") else None
        if r is not None:
            return r, "BINANCE_COMMISSION_RATE"
        return self.x.taker_fee_rate, "CONFIG"

    # ------------------------------------------------------------------ entry
    def demo_submit(self, o, c, pol, dec, now, out):
        """Right before the order: Risk re-checks EVERYTHING at the current executable price (pre_fill), the strategy
        pre-fill rules run, then the order is queued to Binance Demo.  Rejected -> reservation released."""
        side = 1 if c["direction"] == "LONG" else -1
        # OPT-003 A4: a symbol the demo environment cannot trade (e.g. EVAAUSDT PENDING_TRADING, 122 S11 signals on
        # 01.12) is refused HERE, before the queue - it no longer counts as ORDER_SUBMITTED and frees the reservation
        ua = getattr(self.exchange, "symbol_unavailable", None)
        why = ua(c["symbol"]) if callable(ua) else None
        if why:
            self._to(o, "REJECTED", now, "UNSUPPORTED_IN_ENVIRONMENT", why)
            out += self.risk.release(c["signal_id"], now, "EXECUTION_UNSUPPORTED_IN_ENVIRONMENT")
            return False, dec, self._flush(out)
        q = self._quote(c["symbol"], now)
        if q is None:
            self._to(o, "REJECTED", now, "QUOTE_STALE")
            out += self.risk.release(c["signal_id"], now, "EXECUTION_QUOTE_STALE")
            return False, dec, self._flush(out)
        px = float(q["ask"] if side == 1 else q["bid"])
        sp = self.strategy.prefill_problems(c, px, now, "ORDER_BOOK", pol) if self.strategy is not None else []
        if sp:
            self._to(o, "REJECTED", now, "STRATEGY_PREFILL_REJECT", sp)
            out += self.risk.release(c["signal_id"], now, "EXECUTION_STRATEGY_PREFILL_REJECT")
            return False, dec, self._flush(out)
        ok, rdec, rout = self.risk.pre_fill(c, px, now, pol)
        out += rout
        o["risk_prefill_decision_id"] = rdec["record_id"]
        if not ok:
            self._to(o, "REJECTED", now, "RISK_PREFILL_REJECT", {"decision": rdec["decision"],
                                                                "reason_codes": rdec["reason_codes"]})
            return False, rdec, self._flush(out)
        qty = min(float(o["max_qty"]), float(rdec["quantity"]))
        o.update(max_qty=qty, requested_qty=qty, unfilled_qty=qty, ref_price=px)
        job = self.exchange.submit("entry", cand=_cand_for_exchange(c), dec={"quantity": qty, "record_id": rdec["record_id"],
                                                                            "decision_ms": now,
                                                                            "execution_reference_price": px,
                                                                            "planned_risk_usdt": rdec.get("planned_risk_usdt")},
                                   symbol=c["symbol"], paper_order_id=o["order_id"])
        if job is None:
            bl = self.exchange.entry_blockers()
            self._to(o, "REJECTED", now, "BINANCE_DEMO_NOT_READY", bl)
            out += self.risk.release(c["signal_id"], now, "EXECUTION_BINANCE_DEMO_NOT_READY")
            return False, rdec, self._flush(out)
        o["submit_ms"] = now
        o["order_type"] = "BINANCE_DEMO_MARKET"
        self._to(o, "SUBMITTED_EXCHANGE", now, detail="Binance Demo'ya gönderildi (gerçek para değildir); dolum "
                                                       "Binance'in yanıtından gelir")
        return True, rdec, self._flush(out)

    def demo_cancel(self, o, t, reason, detail=None):
        """An entry still waiting in the adapter queue is dropped before it is sent.  An order already sent is a
        market order: nothing to cancel - its result arrives through the sync."""
        if o.get("kind") == "ENTRY" and self.exchange is not None:
            self.exchange.cancelled[o["candidate_id"]] = reason
            o["cancel_requested"] = {"at_ms": t, "reason": reason}
            self._dirty(o)
        return []

    # ------------------------------------------------------------------ exits / stops (protective: never gated by entries)
    def demo_close(self, pos, now, reason, manual=None) -> list[dict]:
        job = self.exchange.submit("exit", symbol=pos["symbol"], reason="MANUAL_CLOSE" if manual else reason,
                                   strategy_id=None) if self.exchange is not None else None
        if job is None:
            return self._flush([self._warning_rec("EXIT_NOT_SENT", pos["position_id"], now,
                                                  {"reason": reason, "blockers": self.exchange.manage_blockers()
                                                   if self.exchange is not None else ["BINANCE_DEMO_NOT_CONNECTED"]},
                                                  pos["symbol"])])
        pos["state"] = "CLOSE_PENDING"
        pos["exit_reason"] = "MANUAL_CLOSE" if manual is not None else f"STRATEGY_EXIT:{reason}"
        if manual is not None:
            pos["manual_close"] = {**manual, "requested_ms": now}
        pos["exit_order_id"] = sha("dexit", pos["position_id"], now)
        self._dirty(p=pos)
        return self._flush(self._emit("position_event", {
            "record_id": sha("pdexit", pos["position_id"], now), "symbol": pos["symbol"], "at_ms": now,
            "ref_id": pos["position_id"], "position_id": pos["position_id"],
            "event": "MANUAL_CLOSE_REQUESTED" if manual is not None else "STRATEGY_EXIT_REQUESTED", "reason": reason,
            "manual": manual, "position": _slim(pos), "note": "Binance Demo'ya reduce-only kapatma emri gönderildi"}))

    def demo_stop(self, pos, new_stop, now, source, meta=None) -> dict:
        """Queue a stop move.  The position's stop changes ONLY when Binance Demo confirms the new stop open."""
        job = self.exchange.submit("stop", symbol=pos["symbol"], new_stop=float(new_stop), source=source,
                                   meta=meta) if self.exchange is not None else None
        return {"status": "SENT" if job else "NOT_SENT", "blockers": None if job else
                (self.exchange.manage_blockers() if self.exchange is not None else ["BINANCE_DEMO_NOT_CONNECTED"])}

    def demo_partial(self, pos, qty, key, meta=None) -> dict:
        """OPT-003.1 K4: queue ONE reduce-only partial close (protective job: not gated by entry blockers)."""
        job = self.exchange.submit("partial", symbol=pos["symbol"], qty=float(qty), key=key,
                                   meta=meta) if self.exchange is not None else None
        return {"status": "SENT" if job else "NOT_SENT", "blockers": None if job else
                (self.exchange.manage_blockers() if self.exchange is not None else ["BINANCE_DEMO_NOT_CONNECTED"])}

    def demo_partial_state(self, sym):
        """The adapter's record of the partial close of the OPEN trade on `sym` (None = none sent)."""
        if self.exchange is None:
            return None
        for tr in list(self.exchange.trades.values()):
            if tr.get("symbol") == sym and tr.get("state") == "OPEN":
                return tr.get("partial_tp")
        return None

    def demo_filters(self, sym):
        try:
            return (self.exchange._filters or {}).get(sym) if self.exchange is not None else None
        except Exception:                                    # noqa: BLE001
            return None

    # ------------------------------------------------------------------ sync from the exchange adapter
    def demo_sync(self, t) -> list[dict]:
        """Apply what the Binance Demo adapter published.  The published state changes only when the adapter's
        worker / poller finishes a step (pub_seq); it used to be copied and every order and position ever made was
        sorted and scanned on EVERY stream message (bookTicker / aggTrade ...), which grew with the trade history
        (measured on the laptop: ~400 us per message, the main core full).  Now: re-read when pub_seq changed, and
        at least once a second for the time-outs (STALE_MS = 5 min).  Applying an unchanged snapshot again changes
        nothing (every step below is keyed by versions / states), so the result is the same."""
        if self.exchange is None:
            return []
        # idempotent: keeps the demo worker/poller alive (self.marks refresh, protection re-verify ...) even when
        # no entry/stop job has been submitted yet since restart - previously only submit() started it, so an
        # already-open position with no new job stayed on a stale/missing mark price forever (UI: unrealized PnL
        # stuck at "bilinmiyor").  getattr: harmless no-op against test doubles that don't model the worker/poller.
        ensure = getattr(self.exchange, "ensure_worker", None)
        if ensure is not None:
            ensure()
        ver = getattr(self.exchange, "pub_seq", None)        # read BEFORE the snapshot: a later change is never missed
        last = getattr(self, "_demo_sync_seen", None)
        if ver is not None and last is not None and last[0] == ver and t - last[1] < SYNC_IDLE_MS:
            return []
        self._demo_sync_seen = (ver, t)
        snap = self.exchange.snapshot()
        out = []
        by_order = {tr.get("order_id"): tr for tr in snap.values() if tr.get("order_id")}
        for o in sorted(self.orders.values(), key=lambda x: x["order_id"]):
            if o["kind"] != "ENTRY" or o["state"] != "SUBMITTED_EXCHANGE":
                continue
            tr = by_order.get(o["order_id"])
            if tr is None:
                if t - (o.get("submit_ms") or t) > STALE_MS:
                    self._to(o, "REJECTED", t, "BINANCE_DEMO_NO_RESULT", "adaptör sonucu 5 dk içinde gelmedi")
                    out += self.risk.release(o["candidate_id"], t, "EXECUTION_BINANCE_DEMO_NO_RESULT")
                continue
            st = tr["state"]
            if st == "SKIPPED":
                canc = [b for b in tr.get("blockers") or [] if b.startswith("CANCELLED_BEFORE_SEND")]
                if canc:
                    self._to(o, "CANCELED", t, canc[0].split(":", 1)[1], tr.get("blockers"))
                else:
                    self._to(o, "REJECTED", t, "BINANCE_DEMO_SKIPPED", tr.get("blockers"))
                out += self.risk.release(o["candidate_id"], t, "EXECUTION_BINANCE_DEMO_SKIPPED")
            elif st == "NOT_OPENED":
                self._to(o, "REJECTED", t, "BINANCE_DEMO_NOT_OPENED", {"result": tr.get("entry_result"),
                                                                       "error": tr.get("entry_error")})
                out += self.risk.release(o["candidate_id"], t, "EXECUTION_BINANCE_DEMO_NOT_OPENED")
            elif st in ("OPEN", "CLOSING", "CLOSED") and tr.get("entry_qty"):
                if tr.get("entry_avg") is None:          # miktar geldi, ortalama fiyat henüz gelmedi (adaptör
                    continue                             # yarış durumu) - bir sonraki pub_seq'te tekrar denenir
                out += self._demo_open(o, tr, t)
        for pos in sorted(self.positions.values(), key=lambda p: p["position_id"]):
            if pos["state"] == "CLOSED" or not pos.get("exchange"):
                continue
            tr = snap.get(pos["exchange"]["trade_id"])
            if tr is not None:
                out += self._demo_follow(pos, tr, t)
        return out

    def _demo_open(self, o, tr, t) -> list[dict]:
        qty, avg = float(tr["entry_qty"]), float(tr["entry_avg"])
        fee, fst = tr.get("entry_commission_usdt"), tr.get("entry_commission_status")
        fee_ledger = fee if fee is not None else self.demo_fee_rate(o["symbol"])[0] * qty * avg   # estimate; flagged below
        pid = sha("pos", o["order_id"])
        o["position_id"] = pid
        stop = tr.get("stop") or {}
        tgt = tr.get("target") or {}
        initial = tr.get("initial_stop") or tr.get("stop_planned")
        fid = sha("dfill", o["order_id"], tr["trade_id"])
        frec = {"record_id": fid, "fill_id": fid, "order_id": o["order_id"], "order_kind": "ENTRY",
                "candidate_id": o.get("candidate_id"), "position_id": pid, "risk_approval_id": o.get("risk_approval_id"),
                "strategy_id": o.get("strategy_id"), "symbol": o["symbol"], "direction": o["direction"],
                "side": o["side"], "at_ms": int(tr.get("opened_ms") or t), "at_utc": DC.iso(int(tr.get("opened_ms") or t)),
                "ref_id": o["order_id"], "qty": qty, "price": avg, "fee_usdt": fee, "fee_status": fst,
                "fee_rate": None, "liquidity": "TAKER", "fill_model": "BINANCE_DEMO",
                "exchange_fills": [{k: x.get(k) for k in ("trade_id", "price", "qty", "commission", "commission_asset",
                                                           "time")} for x in tr.get("fills") or [] if x.get("role") == "ENTRY"],
                "exchange_order_id": tr.get("entry_order_id"), "client_order_id": tr.get("entry_client_id"),
                "slippage_bps_vs_order_ref": ((avg - o["ref_price"]) / o["ref_price"] * 10000 *
                                              (1 if o["side"] == "BUY" else -1)) if o.get("ref_price") else None,
                "note": "Binance Demo dolumu (gerçek para değildir)"}
        self.fills[fid] = frec
        out = self._emit("fill", frec)
        o.update(filled_qty=qty, avg_fill_price=avg, fees_usdt=fee or 0.0, unfilled_qty=max(0.0, o["max_qty"] - qty),
                 fill_ids=[fid])
        pos = {"position_id": pid, "run_id": self.run_id, "symbol": o["symbol"], "direction": o["direction"],
               "side": 1 if o["direction"] == "LONG" else -1, "state": "OPEN", "qty": qty, "entry_qty": qty,
               "avg_entry": avg, "stop": stop.get("price") if stop else initial, "initial_stop": initial,
               "stop_source": "INITIAL", "target": tgt.get("price") if tgt else None, "target_r": o.get("target_r"),
               "target_price_fixed": o.get("target_price"),
               "target_formula": "Binance Demo TAKE_PROFIT_MARKET (reduce-only)" if tgt else
               "no target (exit by stop or strategy signal)",
               "trigger_source": self.x.trigger_price_source, "entry_order_id": o["order_id"],
               "candidate_id": o["candidate_id"], "risk_approval_id": o["risk_approval_id"],
               "strategy_id": o.get("strategy_id"), "max_qty_approved": o["max_qty"],
               "opened_ms": int(tr.get("opened_ms") or t), "closed_ms": None, "exit_qty": 0.0, "avg_exit": None,
               "entry_fees": fee_ledger, "exit_fees": 0.0, "gross_realized": 0.0, "qty_history": [[t, qty]],
               "funding_expected": [], "mark_seen_ms": None, "exit_reason": None, "stop_order_id": None,
               "target_order_id": None, "exit_order_id": None, "execution_mode": self.mode, "test_fixture": False,
               "entry_fill_ids": [fid], "exit_fill_ids": [], "gap": None, "r_value": abs(avg - initial) if initial else None,
               "protection": tr.get("protection") or {"state": "UNPROTECTED", "since_ms": t},
               "exchange": {"trade_id": tr["trade_id"], "entry_client_id": tr.get("entry_client_id"),
                            "entry_order_id": tr.get("entry_order_id"), "entry_commission_usdt": fee,
                            "commission_status": fst, "funding_usdt": tr.get("funding_usdt"),
                            "funding_status": tr.get("funding_status"), "stop_version": stop.get("version"),
                            "stop_client_id": stop.get("client_id"), "stop_status": stop.get("status"),
                            "stop_verified_ms": stop.get("verified_ms"), "fail_seen": len(tr.get("stop_failures") or []),
                            "qty_str": tr.get("qty_str")}}
        exit_side = "SELL" if pos["side"] == 1 else "BUY"
        for kind, key, x in (("STOP", "stop_order_id", stop), ("TARGET", "target_order_id", tgt)):
            if not x:
                continue
            eo = sha(kind.lower(), pid)
            pos[key] = eo
            ox = self._new_order(eo, kind, pos["symbol"], pos["direction"], exit_side, t, position_id=pid,
                                 candidate_id=pos["candidate_id"], risk_approval_id=pos["risk_approval_id"],
                                 strategy_id=pos["strategy_id"], trigger_source=pos["trigger_source"],
                                 trigger_price=x["price"], stop_price=pos["stop"], target_price=pos["target"],
                                 requested_qty=qty, max_qty=qty, unfilled_qty=qty, triggered_ms=None,
                                 order_type="BINANCE_DEMO_" + ("STOP_MARKET" if kind == "STOP" else "TAKE_PROFIT_MARKET"),
                                 exchange_client_id=x.get("client_id"), exchange_status=x.get("status"))
            self._to(ox, "SUBMITTED_EXCHANGE", t, detail="Binance Demo reduce-only algo emri")
        self.positions[pid] = pos
        from .agent import _level_log, _slim_pos
        _level_log(pos, t, "ENTRY_FILL")
        self._to(o, "FILLED", t)
        self._dirty(o, pos)
        out += self._emit("position_event", {"record_id": sha("pfill", pid, fid), "symbol": pos["symbol"], "at_ms": t,
                                             "ref_id": pid, "position_id": pid, "event": "OPENED",
                                             "position": _slim_pos(pos)})
        if fst != "OK":
            out.append(self._warning_rec("ENTRY_COMMISSION_INCOMPLETE", pid, t,
                                         f"giriş komisyonu {fst}: başabaş hesabı eksik (sıfır kabul edilmedi)", pos["symbol"]))
        if self.risk is not None:
            out += self.risk.on_fill(o["candidate_id"], qty, avg, t, partial=False, fee_usdt=fee_ledger)
        if pos["protection"].get("state") != "PROTECTED":
            out.append(self._warning_rec("UNPROTECTED_POSITION", pid, t, pos["protection"].get("detail") or
                                         "Binance'te doğrulanmış koruyucu stop yok; yeni girişler durdu", pos["symbol"]))
        return out

    def _demo_follow(self, pos, tr, t) -> list[dict]:
        out = []
        x = pos["exchange"]
        x["funding_usdt"], x["funding_status"] = tr.get("funding_usdt"), tr.get("funding_status")
        # entry commission read again by the adapter (fills listed late / unreadable at first): the break-even of the
        # trailing stop and the position's fee follow the real value
        if (tr.get("entry_commission_status"), tr.get("entry_commission_usdt")) != \
                (x.get("commission_status"), x.get("entry_commission_usdt")):
            x["entry_commission_usdt"], x["commission_status"] = tr.get("entry_commission_usdt"), tr.get("entry_commission_status")
            if tr.get("entry_commission_usdt") is not None:
                pos["entry_fees"] = float(tr["entry_commission_usdt"])
            self._dirty(p=pos)
        stop = tr.get("stop") or {}
        # -------- stop confirmed on Binance (new version) -> the position's stop changes now, never before
        if stop and stop.get("version") != x.get("stop_version") and stop.get("verified_ms"):
            old = pos["stop"]
            meta = stop.get("meta") or {}
            pos["stop"] = float(stop["price"])
            pos["stop_source"] = stop.get("source") or pos.get("stop_source")
            x.update(stop_version=stop["version"], stop_client_id=stop.get("client_id"), stop_status=stop.get("status"),
                     stop_verified_ms=stop.get("verified_ms"))
            so = self.orders.get(pos.get("stop_order_id"))
            if so is not None:
                so.update(trigger_price=pos["stop"], stop_price=pos["stop"], exchange_client_id=stop.get("client_id"),
                          exchange_status=stop.get("status"))
                self._dirty(so)
            from .agent import _level_log
            _level_log(pos, t, stop.get("source") or "STOP_UPDATED")
            if self.risk is not None and old is not None:
                self.risk.stop_change(pos["symbol"], pos["stop"], t)
            st = pos.get("trail")
            if st is not None:
                st["pending"] = None
                st["stages"]["verified"] = {"at_ms": stop.get("verified_ms"), "level": pos["stop"],
                                            "status": stop.get("status"), "client_id": stop.get("client_id")}
                st["updates"] = (st.get("updates") or []) + [{**{k: meta.get(k) for k in ("kind", "rule", "mark", "net_upnl",
                                                                                         "mfe_r", "candidate", "atr",
                                                                                         "breakeven", "breakeven_status",
                                                                                         "fee_rate_source", "slip",
                                                                                         "entry_fee", "funding")},
                                                              "old_stop": old, "new_stop": pos["stop"],
                                                              "verified_ms": stop.get("verified_ms"),
                                                              "adapter_status": "VERIFIED"}]
            if old is not None and abs(float(old) - pos["stop"]) > 0 and meta.get("kind") not in ("QTY_RESYNC",
                                                                                                   "PROTECTION_RESTORED"):
                out += self._emit("position_event", {
                    "record_id": sha("pstopv", pos["position_id"], stop["version"], stop.get("client_id")),
                    "symbol": pos["symbol"], "at_ms": t, "ref_id": pos["position_id"], "position_id": pos["position_id"],
                    "event": "STOP_UPDATED", "mode": "BINANCE_DEMO", "direction": pos["direction"],
                    "strategy_id": pos.get("strategy_id"), "old_stop": old, "new_stop": pos["stop"],
                    "source": stop.get("source"), "change_kind": meta.get("kind"), "rule": meta.get("rule"),
                    "mark_at_decision": meta.get("mark"), "mark_at_update": stop.get("mark_at_update"),
                    "net_upnl_usdt": meta.get("net_upnl"), "mfe_r": meta.get("mfe_r"), "breakeven": meta.get("breakeven"),
                    "bot_trade_id": x.get("trade_id"),
                    "fee_rate_source": meta.get("fee_rate_source"), "breakeven_status": meta.get("breakeven_status"),
                    "verified_ms": stop.get("verified_ms"), "exchange_status": stop.get("status"),
                    "exchange_client_id": stop.get("client_id"), "verified_by": "Binance Demo (GET algoOrder = NEW)",
                    "note": "stop Binance Demo'da açık emir olarak doğrulandıktan sonra güncellendi; risk rezervi değişmedi"})
            self._dirty(p=pos)
        elif stop and stop.get("version") != x.get("stop_version"):
            x.update(stop_version=stop.get("version"), stop_status=stop.get("status"))
        # -------- failures (rejected / unverified / not sent): the old stop stays
        fails = tr.get("stop_failures") or []
        for f in fails[x.get("fail_seen", 0):]:
            st = pos.get("trail")
            if st is not None:
                st["pending"] = None
                st["stages"]["rejected"] = {"at_ms": f["at_ms"], "level": f["attempted"], "stage": f["stage"],
                                            "reason": f["reason"]}
            out += self._emit("position_event", {
                "record_id": sha("pstopf", pos["position_id"], f.get("id")), "symbol": pos["symbol"], "at_ms": t,
                "ref_id": pos["position_id"], "position_id": pos["position_id"], "event": "STOP_UPDATE_FAILED",
                "mode": "BINANCE_DEMO", "direction": pos["direction"], "strategy_id": pos.get("strategy_id"),
                "attempted_stop": f["attempted"], "stage": f["stage"], "reason": f["reason"],
                "binance_code": f.get("binance_code"), "old_stop": f.get("old_stop"),
                "old_stop_status": f.get("old_stop_status"), "old_stop_verified_ms": f.get("old_stop_verified_ms"),
                "source": f.get("source"), "change_kind": (f.get("meta") or {}).get("kind"),
                "note": "eski koruyucu stop yerinde bırakıldı"})
        if len(fails) != x.get("fail_seen", 0):
            x["fail_seen"] = len(fails)
            self._dirty(p=pos)
        # -------- protection state
        pr = tr.get("protection") or {}
        if pr.get("state") and pr.get("state") != (pos.get("protection") or {}).get("state") and pr.get("state") != "CLOSED":
            prev = (pos.get("protection") or {}).get("state")
            pos["protection"] = pr
            self._dirty(p=pos)
            code = "UNPROTECTED_POSITION" if pr["state"] in ("UNPROTECTED", "UNVERIFIED") else "PROTECTION_RESTORED"
            if not (code == "PROTECTION_RESTORED" and prev is None):
                out.append(self._warning_rec(code, pos["position_id"], t, pr.get("detail") or
                                             f"koruyucu stop doğrulandı: {pr.get('stop')}", pos["symbol"]))
        # -------- quantity changed on Binance (partial close outside Memobot)
        tq = tr.get("qty")
        if tr["state"] == "OPEN" and tq is not None and 0 < float(tq) < pos["qty"] - 1e-12:
            red = pos["qty"] - float(tq)
            m = self.demo_mark(pos["symbol"], t)
            pos["qty"] = float(tq)
            pos["exit_qty"] += red
            pos["qty_history"].append([t, pos["qty"]])
            self._dirty(p=pos)
            out.append(self._warning_rec("EXCHANGE_QTY_REDUCED", pos["position_id"], t,
                                         {"reduced_by": red, "now": pos["qty"], "price_basis": "son demo mark (tahmin)"},
                                         pos["symbol"]))
            if self.risk is not None and m is not None:
                out += self.risk.on_reduce(pos["symbol"], red, m["mark"], t, "EXCHANGE_QTY_REDUCED")
        # -------- kısmi çıkışın dolum kaydı (yoksa ekle; eski kayıtlarda eksik olanı da tamamlar)
        if tr["state"] == "OPEN":
            out += self._demo_partial_fill(pos, tr, t)
        # -------- closed on Binance
        if tr["state"] == "CLOSED":
            out += self._demo_closed(pos, tr, t)
        return out

    def _demo_partial_fill(self, pos, tr, t) -> list[dict]:
        """07.12: kısmi kâr alma (K4) / Binance'te kısmi kapanış pozisyon miktarını düşürüyor ama ÇIKIŞ DOLUM KAYDI
        yazılmıyordu -> giriş - çıkış dolumu != miktar -> LEDGER_INCONSISTENT tüm yeni girişleri durduruyordu; kısmi
        kısmın kârı da gerçekleşen PnL'ye hiç girmiyordu.  Eksik çıkış miktarı kadar dolum kaydı yazılır: fiyat
        Binance'in gerçek çıkış dolumlarından (yoksa kısmi emir ortalaması, o da yoksa mark = tahmin, açıkça işaretli)."""
        from decimal import Decimal
        from .agent import _fmt
        from .liquidity import dq
        zero = Decimal(0)
        eids, xids = pos.get("entry_fill_ids") or [], pos.get("exit_fill_ids") or []
        if not eids:                         # dolum kaydı tutulmayan (eski/dış) pozisyon: tamamlanacak defter yok
            return []
        ent = sum((dq(_fmt(self.fills[i]["qty"])) for i in eids if i in self.fills), zero)
        ext = sum((dq(_fmt(self.fills[i]["qty"])) for i in xids if i in self.fills), zero)
        gap = float((ent - ext) - dq(_fmt(pos["qty"])))
        if gap <= 1e-12:
            return []
        xf = [x for x in tr.get("fills") or [] if x.get("role") == "EXIT" and x.get("qty") and x.get("price")]
        xq = sum(float(x["qty"]) for x in xf)
        ptp = tr.get("partial_tp") or {}
        fee, fst = None, "ESTIMATE"
        if xf and abs(xq - gap) <= max(1e-9, gap * 1e-6):
            px_ = sum(float(x["qty"]) * float(x["price"]) for x in xf) / xq
            basis = "BINANCE_DEMO_FILLS"
            if all(x.get("commission") is not None and x.get("commission_asset") in ("USDT", None) for x in xf):
                fee, fst = sum(float(x["commission"]) for x in xf), "OK"
        elif ptp.get("status") == "FILLED" and ptp.get("avg_price"):
            px_, basis = float(ptp["avg_price"]), "BINANCE_DEMO_PARTIAL_ORDER_AVG"
        else:
            m = self.demo_mark(pos["symbol"], t)
            px_, basis = (m["mark"] if m else pos["avg_entry"]), "MARK_ESTIMATE"
        fee_ledger = fee if fee is not None else self.demo_fee_rate(pos["symbol"])[0] * gap * float(px_)
        n = len(pos["exit_fill_ids"])
        fid = sha("dpxfill", pos["position_id"], tr["trade_id"], n, _fmt(gap))
        rec = {"record_id": fid, "fill_id": fid, "order_id": f"partial:{pos['position_id']}:{n}",
               "order_kind": "PARTIAL_EXIT", "position_id": pos["position_id"], "candidate_id": pos.get("candidate_id"),
               "symbol": pos["symbol"], "direction": pos["direction"], "side": "SELL" if pos["side"] == 1 else "BUY",
               "strategy_id": pos.get("strategy_id"), "at_ms": int(ptp.get("filled_ms") or t),
               "at_utc": DC.iso(int(ptp.get("filled_ms") or t)), "ref_id": pos["position_id"], "qty": gap,
               "price": float(px_), "fee_usdt": fee, "fee_status": fst, "price_basis": basis, "fill_model": "BINANCE_DEMO",
               "note": "Binance Demo kısmi çıkış dolumu (kısmi kâr alma / borsada kısmi kapanış; gerçek para değildir)"}
        self.fills[fid] = rec
        out = self._emit("fill", rec)
        pos["exit_fill_ids"].append(fid)
        pos["gross_realized"] = pos["gross_realized"] + pos["side"] * gap * (float(px_) - pos["avg_entry"])
        pos["exit_fees"] = pos["exit_fees"] + fee_ledger
        self._dirty(p=pos)
        if self.inconsistent:                       # tutarsızlık bununla gidiyorsa kilit hemen kalkar (yeniden başlatma
            self.inconsistent = self.check_consistency()    # beklenmez); başka bir sorun varsa kilit kalır
        return out

    def _demo_closed(self, pos, tr, t) -> list[dict]:
        from .agent import _slim_pos
        qty = pos["qty"]
        px_ = tr.get("exit_avg")
        basis = "BINANCE_DEMO_FILLS"
        if not px_:
            m = self.demo_mark(pos["symbol"], t)
            px_, basis = (m["mark"] if m else pos["avg_entry"]), "EXIT_FILLS_UNREADABLE_MARK_ESTIMATE"
        fee, fst = tr.get("exit_commission_usdt"), tr.get("exit_commission_status")
        fee_ledger = fee if fee is not None else self.demo_fee_rate(pos["symbol"])[0] * qty * float(px_)
        why = tr.get("exit_reason") or "EXCHANGE_EXIT"
        if why in ("STOP",) and pos.get("stop_source") == "TRAILING_STOP":
            why = "TRAILING_STOP"
        fid = sha("dxfill", pos["position_id"], tr["trade_id"])
        rec = {"record_id": fid, "fill_id": fid, "order_id": pos.get("stop_order_id") if why in ("STOP", "TRAILING_STOP")
               else pos.get("target_order_id") if why == "TARGET" else pos.get("exit_order_id"),
               "order_kind": "STOP" if why in ("STOP", "TRAILING_STOP") else ("TARGET" if why == "TARGET" else "EXIT"),
               "position_id": pos["position_id"], "candidate_id": pos.get("candidate_id"), "symbol": pos["symbol"],
               "direction": pos["direction"], "side": "SELL" if pos["side"] == 1 else "BUY",
               "strategy_id": pos.get("strategy_id"), "at_ms": int(tr.get("closed_ms") or t),
               "at_utc": DC.iso(int(tr.get("closed_ms") or t)), "ref_id": pos["position_id"], "qty": qty,
               "price": float(px_), "fee_usdt": fee, "fee_status": fst, "price_basis": basis,
               "trigger_level": pos["stop"] if why in ("STOP", "TRAILING_STOP") else None,
               "realized_pnl_binance": tr.get("realized_pnl_binance"), "fill_model": "BINANCE_DEMO",
               "note": "Binance Demo çıkış dolumu (gerçek para değildir)"}
        self.fills[fid] = rec
        out = self._emit("fill", rec)
        gross = pos["side"] * qty * (float(px_) - pos["avg_entry"])
        pos.update(avg_exit=float(px_), exit_qty=pos["exit_qty"] + qty, qty=0.0, exit_fees=pos["exit_fees"] + fee_ledger,
                   gross_realized=pos["gross_realized"] + gross, exit_reason=pos.get("exit_reason") if
                   pos.get("state") == "CLOSE_PENDING" and pos.get("exit_reason") else why)
        pos["exit_fill_ids"].append(fid)
        pos["qty_history"].append([t, 0.0])
        pos["exchange"]["cleanup"] = tr.get("cleanup")
        st = pos.get("trail")
        if st is not None and why in ("STOP", "TRAILING_STOP"):
            st["stages"]["triggered"] = {"at_ms": rec["at_ms"], "level": pos["stop"], "exit_avg": float(px_)}
        for key in ("stop_order_id", "target_order_id"):
            o = self.orders.get(pos.get(key))
            if o is not None and o["state"] == "SUBMITTED_EXCHANGE":
                hit = (key == "stop_order_id" and rec["order_kind"] == "STOP") or (key == "target_order_id" and
                                                                                    rec["order_kind"] == "TARGET")
                if hit:
                    o.update(filled_qty=qty, avg_fill_price=float(px_), triggered_ms=rec["at_ms"])
                    self._to(o, "FILLED", t)
                else:
                    self._to(o, "CANCELED", t, "POSITION_CLOSED")
        if self.risk is not None:
            out += self.risk.on_close(pos["symbol"], float(px_), t, why, fee_usdt=fee_ledger)
        out += self._close_position(pos, t)
        if (tr.get("cleanup") or {}).get("still_open"):
            out.append(self._warning_rec("OLD_PROTECTIVE_ORDER_STILL_OPEN", pos["position_id"], t,
                                         tr["cleanup"]["still_open"], pos["symbol"]))
        return out


# What the Binance Demo adapter freezes on its trade record at the moment the entry is sent (entry snapshot).
# OPT-002 P1 root cause: only the order fields were passed, so `strategy_version` / `signal_score` / `strategy_config`
# / `news_summary` reached the adapter as None and every closed trade showed strategy_version = null.
_ENTRY_SNAPSHOT_KEYS = ("signal_score", "signal_score_detail", "signal_score_partial", "signal_score_status",
                        "strategy_confidence", "strategy_confidence_detail", "strategy_version_key", "strategy_config",
                        "news_summary", "created_ms", "bar_open_ms", "tf_bar_open_ms", "timeframe",
                        "entry_reference_price", "coordinator_decision_id", "evaluation_id", "data_snapshot_id")


def _cand_for_exchange(c):
    out = {k: c.get(k) for k in ("signal_id", "symbol", "direction", "owner_strategy", "stop_price", "target_price",
                                 "target_r")}
    for k in _ENTRY_SNAPSHOT_KEYS:
        if k in c:
            out[k] = c.get(k)
    return out


def _slim(p):
    return {k: v for k, v in p.items() if k not in ("qty_history",)}
