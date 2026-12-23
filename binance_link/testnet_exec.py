"""TESTNET/DEMO execution adapter (Binance USDⓈ-M Futures demo account).

* Uses ONLY the verified demo/test hosts of the TESTNET environment (SignedClient host lock; there is no
  fallback to the main network - if the demo host cannot be used, nothing is sent and the reason is shown).
* Off by default.  Orders reach the demo account only when BOTH the working environment is TESTNET and the
  separate "TESTNET otomatik işlem" switch is on (neither is restored after a restart), and every gate below
  passes.  LIVE does not exist here.
* Same decisions as PAPER: the Orchestrator forwards the entry the Strategy Coordinator selected and the Risk
  Manager approved (same quantity, same stop / target) - PAPER keeps running unchanged; demo orders, balances
  and positions are stored separately (data/testnet_exec.db) and never mixed with PAPER records.
* Protection: reduce-only STOP_MARKET / TAKE_PROFIT_MARKET through the Algo Order API (POST /fapi/v1/algoOrder;
  conditional types are rejected by /fapi/v1/order since 2025-12-09, code -4120).  A replaced stop is created
  and confirmed BEFORE the old one is cancelled.
* Unknown results (timeout / -1007 / -1006): never resent blindly - first reconciled by client order id
  (GET /fapi/v1/order?origClientOrderId / GET /fapi/v1/algoOrder?clientAlgoId).  Entries are never resent.
* Never logged / recorded: API key, secret, signature.  No withdrawal / transfer endpoint exists in this code.
"""
from __future__ import annotations

import asyncio
import hashlib
import math
import threading
import time
from collections import deque
from decimal import ROUND_CEILING, ROUND_DOWN, ROUND_FLOOR, Decimal

from .fees import FeeBook
from .signed import LinkError

VERSION = "testnet-exec-1.1"
UNKNOWN_CODES = (-1007, -1006)
QUERY_ABSENT_CODES = (-2013,)
STALE_SENDING_S = 120          # a SENDING record older than this blocks entries (STALE_SENDING_ENTRY)


def sha(*a) -> str:
    return hashlib.sha256("|".join(str(x) for x in a).encode()).hexdigest()


def now_ms() -> int:
    return int(time.time() * 1000)


def _d(x):
    return Decimal(str(x))


def round_step(v, step, mode):
    """Round `v` to a multiple of `step` (exchange filter) - mode: down | up | nearest-safe handled by caller."""
    s = _d(step)
    q = (_d(v) / s).to_integral_value(rounding={"down": ROUND_DOWN, "up": ROUND_CEILING, "floor": ROUND_FLOOR}[mode])
    return q * s


def fmt(v: Decimal) -> str:
    s = format(v.normalize(), "f")
    return s


def filters_of(sym_info: dict) -> dict:
    f = {x.get("filterType"): x for x in sym_info.get("filters", [])}
    lot = f.get("LOT_SIZE") or {}
    mlot = f.get("MARKET_LOT_SIZE") or lot
    out = {"tick": (f.get("PRICE_FILTER") or {}).get("tickSize"), "step": lot.get("stepSize"),
           "min_qty": lot.get("minQty"), "max_qty": lot.get("maxQty"),
           "market_step": mlot.get("stepSize"), "market_min_qty": mlot.get("minQty"), "market_max_qty": mlot.get("maxQty"),
           "min_notional": (f.get("MIN_NOTIONAL") or {}).get("notional"),
           "status": sym_info.get("status"), "contract_type": sym_info.get("contractType"),
           "quote_asset": sym_info.get("quoteAsset"), "margin_asset": sym_info.get("marginAsset")}
    missing = [k for k in ("tick", "step", "min_qty", "market_step", "market_min_qty", "min_notional") if not out[k]]
    out["missing"] = missing
    return out


def is_unknown(e: LinkError) -> bool:
    return e.stage == "network" or (e.stage == "http" and (e.http_status or 0) >= 500) or e.code in UNKNOWN_CODES


ALIGNABLE = ("LEVERAGE_MISMATCH", "MARGIN_TYPE_MISMATCH")
RECHECK_MS = 30 * 60_000            # auto trading on: read-only connection check refreshed every 30 min
RECHECK_RETRY_MS = 5 * 60_000       # after a failed automatic check: retry every 5 min
CHECK_MAX_AGE_MS = 6 * 3600_000     # entries blocked when the last successful check is older than this
POLL_S = 5                          # open demo position: mark / position / protection read every 5 s (+ user-stream wake)
VERIFY_EVERY_MS = 60_000            # protective stop re-verified on Binance every minute
FUNDING_EVERY_MS = 10 * 60_000      # accrued funding (GET /fapi/v1/income FUNDING_FEE) refreshed every 10 min
RESTORE_STOP_STATES = ("CANCELED", "EXPIRED", "REJECTED", "NOT_FOUND")   # T10: only these allow a replacement stop
OPEN_ALGO = ("NEW",)               # algo order status that means "open, armed" (Algo Order API)


def _serialized(fn):
    """Every operation that changes demo trades / protective orders runs under ONE lock.  The job worker (entry /
    stop / exit) and the poller (protection check, quantity resync) run in different worker threads; without the
    lock the poller could see a trade OPEN before its first stop was recorded and place a second stop that was then
    overwritten (untracked on Binance -> later 'ClientOrderId is duplicated' loops and left-over orders)."""
    import functools

    @functools.wraps(fn)
    def w(self, *a, **k):
        with self._op_lock:
            return fn(self, *a, **k)
    return w


DUPLICATE_ID = -4116                 # ClientOrderId is duplicated: an OPEN order with this id already exists
STOP_PRICE_INVALID = -2021           # "Order would immediately trigger": the trigger price is already on the
                                      # wrong side of the current market - resending the SAME price will never
                                      # succeed (price only moves further away), so this is not a transient /
                                      # retriable failure like a disconnect or a rate limit
CLOSE_RETRY_MAX = 3                  # _close(): bounded retries when a fresh symbol_state() read right after an
                                      # entry/close disagrees with the read that was just acted on (Binance demo's
                                      # positionRisk can lag a fresh fill by a second or two)
CLOSE_RETRY_DELAY_S = 1.0
PROTECT_RESTORE_FAIL_STREAK_MAX = 3  # _check_protection(): consecutive re-verifies (each VERIFY_EVERY_MS apart)
                                      # that may fail with STOP_PRICE_INVALID before giving up and closing instead
                                      # of retrying the same price forever - gives a brief price wick a couple of
                                      # minutes to pass on its own before treating the level as permanently gone


class TestnetExecutor:
    MODE = "TESTNET"

    def __init__(self, link, store=None, risk_cfg=None, trigger_source="MARK_PRICE", clock=time.time,
                 sleep=time.sleep, prefs_path=None):
        self.link = link
        self.store = store                         # StrategyStore (data/testnet_exec.db) or None (tests)
        self.risk_cfg = risk_cfg
        self.leverage_fn = None          # set by main: the Risk Manager's current leverage (Risk Ayarları)
        self.trigger_source = "MARK_PRICE" if trigger_source == "MARK_PRICE" else "CONTRACT_PRICE"
        self.clock, self.sleep = clock, sleep
        self.auto = False                          # NEVER restored: off after every start
        self.trades: dict[str, dict] = {}          # local demo trades (one per forwarded signal)
        self.log = deque(maxlen=1000)              # order requests / responses / reconciliations
        self.skips = deque(maxlen=200)
        self._filters, self._filters_ms = {}, 0
        self.queue = None
        self.worker = None
        self.wake = None
        self._lock = threading.Lock()
        self._op_lock = threading.RLock()
        self.orphan_scans = deque(maxlen=10)
        self.test_runs = deque(maxlen=20)
        self.pending_test = None
        self.pending_group_test = None                   # OPT-003.1 C8: onay bekleyen Demo grup emir testi
        self.prefs_path = prefs_path
        # user's standing approval (UI checkbox + confirm, revocable): align a DEMO symbol's margin type / leverage
        # to the Risk Manager settings right before an entry.  Persisted only as this one boolean.
        self.auto_align = self._load_prefs().get("auto_align") is True
        self.order_accepted_ms = None             # last demo order Binance accepted (proves trade permission)
        self._recheck_try_ms = 0
        self.auto_checks = deque(maxlen=20)
        # BINANCE DEMO (primary executor): the Execution Agent (mode BINANCE_DEMO) reads the published trade snapshots;
        # management jobs (stop / exit / protection) run whenever the link is usable, new entries only when every gate passes
        self.primary = False
        self.marks: dict[str, dict] = {}            # symbol -> {"mark", "at_ms"} from GET /fapi/v3/positionRisk (demo)
        self.cancelled: dict[str, str] = {}         # signal_id -> reason (entry dropped before it was sent)
        self.unknown_positions: dict[str, float] = {}
        self.reconciled_ms = None
        self.reconcile_notes = deque(maxlen=50)
        self.reconcile_orphans = {}          # OPT-004 T10: {client_id: symbol} Memobot leftovers found at restart (never cancelled here)
        self._pub_lock = threading.Lock()
        self.published: dict[str, dict] = {}
        self.pub_seq = 0
        self._funding_ms: dict[str, int] = {}
        self._verify_ms: dict[str, int] = {}
        self.last_reject = None
        # per-symbol commission rates of this account (estimates only; realised fees come from the fills)
        self.fees = FeeBook()
        self.fee_symbols = None                     # set by main: () -> symbols the bot follows
        self._restore()

    # ------------------------------------------------------------------ prefs

    def want_leverage(self):
        """Leverage the demo symbol must have: the Risk Manager's (user-editable) value, else config."""
        if self.leverage_fn is not None:
            try:
                return self.leverage_fn()
            except Exception:                                   # noqa: BLE001
                pass
        return getattr(self.risk_cfg, "leverage", None)
    def _load_prefs(self) -> dict:
        if not self.prefs_path:
            return {}
        try:
            import json
            with open(self.prefs_path, encoding="utf-8") as fh:
                d = json.load(fh)
            return d if isinstance(d, dict) else {}
        except (OSError, ValueError):
            return {}

    def set_auto_align(self, body):
        on = (body or {}).get("on")
        if not isinstance(on, bool):
            return 400, {"error": "on: true/false gerekli"}
        if on and body.get("confirm") is not True:
            return 400, {"error": "confirm: true gerekli (demo kaldıraç/marjin ayarı yalnızca açık onayla değişir)"}
        self.auto_align = on
        saved = None
        if self.prefs_path:
            try:
                import json
                import os
                tmp = self.prefs_path + ".tmp"
                with open(tmp, "w", encoding="utf-8") as fh:
                    json.dump({"auto_align": on}, fh)
                os.replace(tmp, self.prefs_path)
                saved = True
            except OSError as e:
                saved = False
                self._log("PREFS_NOT_SAVED", f"{type(e).__name__}: {e}")
        self._log("AUTO_ALIGN_SETTING", "açık (kullanıcı onayı)" if on else "kapalı")
        return 200, {"ok": True, "auto_align": on, "saved": saved}

    # ------------------------------------------------------------------ records
    def _rec(self, kind, rec):
        rec = dict(rec)
        rec.setdefault("at_ms", now_ms())
        rec["record_kind"], rec["mode"] = kind, "BINANCE_DEMO" if self.primary else "TESTNET_DEMO"
        rec["label"] = "BINANCE DEMO — gerçek bakiye veya gerçek para değildir"
        lst = getattr(self, "listener", None)
        if lst is not None:                              # notifications (read-only tap; never raises into this flow)
            try:
                lst(rec)
            except Exception:                            # noqa: BLE001
                pass
        if self.store is not None:
            try:
                self.store.put(kind, rec, run_id="testnet")
            except Exception:                     # noqa: BLE001 - shown as storage error, never hidden
                rec["storage_error"] = True
        return rec

    def _save_trade(self, tr):
        tr["version"] = tr.get("version", 0) + 1
        tr["updated_ms"] = now_ms()
        self._publish(tr)
        self._rec("tn_trade", {**tr, "record_id": f"{tr['trade_id']}:{tr['version']}", "ref_id": tr["trade_id"]})

    def _publish(self, tr):
        """Consistent copy for the Execution Agent (event-loop thread) - written only at the end of a job step."""
        import copy as _copy
        with self._pub_lock:
            self.published[tr["trade_id"]] = _copy.deepcopy(tr)
            self.pub_seq += 1                        # the Execution Agent re-reads the snapshot only after a change

    def snapshot(self) -> dict:
        with self._pub_lock:
            return dict(self.published)

    def _restore(self):
        if self.store is None:
            return
        rows = self.store.get("testnet", "tn_trade", limit=100000)
        for r in sorted(rows, key=lambda x: x.get("version", 0)):
            tid = r.get("trade_id")
            if tid and r.get("version", 0) >= self.trades.get(tid, {}).get("version", -1):
                self.trades[tid] = {k: v for k, v in r.items() if k not in ("record_kind", "record_id", "ref_id")}
        for tr in self.trades.values():
            self._publish(tr)
        for r in sorted(self.store.get("testnet", "tn_order", limit=1000), key=lambda x: x.get("at_ms") or 0):
            self.log.append(r)
            if r.get("step") in ("RESPONSE", "RECONCILED"):
                self.order_accepted_ms = max(self.order_accepted_ms or 0, r.get("at_ms") or 0) or None

    def _log(self, step, detail, **kw):
        r = self._rec("tn_order", {"record_id": sha("tnlog", step, now_ms(), kw.get("client_id"), len(self.log))[:24],
                                   "step": step, "detail": detail, **kw})
        self.log.append(r)
        return r

    # ------------------------------------------------------------------ gates
    def client(self):
        k, s, _ = self.link._creds("TESTNET", {})
        cl = self.link._client("TESTNET", k, s)            # host-locked to the verified demo/test hosts
        from .service import HARD_HOSTS
        host = getattr(cl, "host", None)
        if host not in HARD_HOSTS["TESTNET"] or host in HARD_HOSTS["LIVE"]:
            raise LinkError("config", "Binance üretim (gerçek hesap) hostuna emir gönderilmez; yalnızca doğrulanmış demo hostu")
        cl.sync_time()
        self.last_clock_offset_ms = getattr(cl, "offset_ms", None)   # read by diagnostics (no network)
        return cl

    def manage_blockers(self) -> list[str]:
        """Protective management (stop moves, exits, protection retry, reconciliation) needs only a usable demo link:
        it is never stopped by the entry switch, the kill-switch or a stale connection check."""
        b = []
        if self.link.environment != "TESTNET":
            b.append("ENVIRONMENT_NOT_TESTNET")
        try:
            if not self.link.store.info("TESTNET").get("stored"):
                b.append("DEMO_KEY_NOT_STORED")
        except Exception:                                  # noqa: BLE001
            b.append("DEMO_KEY_NOT_STORED")
        try:
            self.link._client("TESTNET")
        except LinkError:
            b.append("URL_NOT_VERIFIED")
        return b

    def stream_connected_ms(self):
        """When the read-only account stream last reached LIVE_SYNC (None: not connected / never)."""
        sy = self.link.sync.get("TESTNET") or {}
        if sy.get("state") != "LIVE_SYNC":
            return None
        v = (sy.get("stream") or {}).get("connected_ms")
        return v if isinstance(v, (int, float)) and not isinstance(v, bool) else None

    def reconnect_pending(self) -> bool:
        """ADIM4: after the account stream (re)connected, positions / fills of the gap are not known until a
        reconciliation has run AFTER that connection.  Primary mode only; the first start-up keeps its own code."""
        if not self.primary or self.reconciled_ms is None:
            return False
        c = self.stream_connected_ms()
        return c is not None and self.reconciled_ms < c

    @staticmethod
    def _stale_sending(t) -> bool:
        """A SENDING record untouched for STALE_SENDING_S is hung: it is never edited here, it only blocks entries."""
        if t.get("state") != "SENDING":
            return False
        u = t.get("updated_ms")
        if not isinstance(u, (int, float)) or isinstance(u, bool):
            u = t.get("created_ms")
        if not isinstance(u, (int, float)) or isinstance(u, bool):
            return False                                        # no timestamp (never saved): age not provable
        return now_ms() - u > STALE_SENDING_S * 1000

    def entry_blockers(self) -> list[str]:
        b = self.base_blockers()
        if self.primary:
            if self.reconciled_ms is None:
                b.append("EXCHANGE_RECONCILIATION_PENDING")
            elif self.reconnect_pending():
                b.append("RECONNECT_RECONCILIATION_PENDING")
            b += [f"UNKNOWN_EXCHANGE_POSITION:{s}" for s in sorted(self.unknown_positions)]
            b += [f"UNPROTECTED_POSITION:{t['symbol']}" for t in list(self.trades.values())
                  if t["state"] in ("OPEN", "CLOSING") and not _protected(t)]
            b += [f"STALE_SENDING_ENTRY:{t['symbol']}" for t in list(self.trades.values())
                  if self._stale_sending(t)]
            pend = {t["symbol"] for t in list(self.trades.values())
                    if t.get("state") == "CLOSED" and (t.get("cleanup") or {}).get("still_open")}
            pend |= {s for s in dict(self.reconcile_orphans).values() if s}
            b += [f"PROTECTIVE_CLEANUP_PENDING:{s}" for s in sorted(pend)]    # cleanup is user-confirmed (orphan_cancel)
        self._note_readiness(b)
        return b

    def _note_readiness(self, bl):
        """READY <-> NOT_READY transitions (codes only, detail after ':' dropped) - kept in memory for the status view,
        one entry per change, never per call."""
        codes = tuple(sorted({str(x).split(":", 1)[0] for x in bl}))
        if getattr(self, "_ready_codes", None) == codes:
            return
        self._ready_codes = codes
        ev = getattr(self, "readiness_events", None)
        if ev is None:
            ev = self.readiness_events = deque(maxlen=50)
        ev.append({"at_ms": now_ms(), "state": "NOT_READY" if codes else "READY", "codes": list(codes)})

    def readiness(self) -> dict:
        """Start-up / reconnect readiness for new entries (BINANCE_DEMO_NOT_READY explained).  Read-only."""
        bl = self.entry_blockers() if self.primary else self.base_blockers()
        return {"ready": not bl, "blockers": bl, "primary": self.primary, "reconciled_ms": self.reconciled_ms,
                "stream_connected_ms": self.stream_connected_ms(), "reconnect_pending": self.reconnect_pending(),
                "clock_offset_ms": getattr(self, "last_clock_offset_ms", None),
                "events": list(getattr(self, "readiness_events", None) or [])[-10:]}

    def base_blockers(self) -> list[str]:
        b = []
        if self.link.environment != "TESTNET":
            b.append("ENVIRONMENT_NOT_TESTNET")
        if not self.auto:
            b.append("AUTO_TRADING_OFF")
        ch = self.link.checks["TESTNET"]
        ok = all(ch[k]["state"] == "OK" for k in ("server", "auth", "account"))
        last = self.link.last_success_ms.get("TESTNET")
        if not ok or last is None or now_ms() - last > CHECK_MAX_AGE_MS:
            b.append("CONNECTION_CHECK_REQUIRED")
        sy = self.link.sync["TESTNET"]
        if sy["state"] != "LIVE_SYNC":
            b.append("USER_STREAM_NOT_CONNECTED")
        snap = sy.get("snapshot") or {}
        if snap.get("position_mode") == "HEDGE":
            b.append("POSITION_MODE_HEDGE")
        if snap.get("multi_assets_margin"):
            b.append("MULTI_ASSETS_MODE_ON")
        if snap.get("can_trade") is False:
            b.append("ACCOUNT_CANNOT_TRADE")
        try:
            self.link._client("TESTNET")
        except LinkError:
            b.append("URL_NOT_VERIFIED")
        return b

    def active(self) -> bool:
        return not self.base_blockers()

    def filters(self, cl, sym):
        if not self._filters or now_ms() - self._filters_ms > 10 * 60_000:
            info = cl.get("/fapi/v1/exchangeInfo")
            self._filters = {x["symbol"]: filters_of(x) for x in info.get("symbols", []) if x.get("symbol")}
            self._filters_ms = now_ms()
        return self._filters.get(sym)

    def symbol_state(self, cl, sym) -> dict:
        pr = cl.get("/fapi/v3/positionRisk", {"symbol": sym}, signed=True) or []
        row = next((x for x in pr if x.get("positionSide") in ("BOTH", None)), pr[0] if pr else {})
        # GET /fapi/v1/symbolConfig (documented: marginType, leverage); v3 positionRisk has neither
        cfg_err = None
        try:
            lv = cl.get("/fapi/v1/symbolConfig", {"symbol": sym}, signed=True) or []
        except LinkError as e:                     # e.g. not served by the demo host: entries are blocked, shown
            lv, cfg_err = [], str(e)
            self._log("SYMBOL_CONFIG_UNREADABLE", cfg_err, symbol=sym)
        cfgrow = next((x for x in lv if x.get("symbol") == sym), {}) if isinstance(lv, list) else {}
        lev, mt = cfgrow.get("leverage"), cfgrow.get("marginType")
        return {"amount": float(row.get("positionAmt") or 0), "entry": float(row.get("entryPrice") or 0) or None,
                "mark": float(row.get("markPrice") or 0) or None, "leverage": int(float(lev)) if lev else None,
                "margin_type": (str(mt).upper() if mt else None), "config_error": cfg_err}

    def symbol_unavailable(self, sym) -> str | None:
        """OPT-003 A4: from the cached exchangeInfo only (no network).  'SYMBOL_NOT_TRADING:<status>' or
        'SYMBOL_NOT_ON_TESTNET' when the demo environment cannot trade the symbol; None when tradable OR when
        exchangeInfo was not read yet (then the worker's full check still decides)."""
        fl = self._filters
        if not fl:
            return None
        f = fl.get(sym)
        if f is None:
            return "SYMBOL_NOT_ON_TESTNET"
        if f.get("status") not in (None, "TRADING"):
            return f"SYMBOL_NOT_TRADING:{f.get('status')}"
        return None

    def symbol_blockers(self, cl, sym, f, st) -> list[str]:
        b = []
        if f is None:
            return ["SYMBOL_NOT_ON_TESTNET"]
        if f["missing"]:
            b.append("EXCHANGE_FILTERS_MISSING:" + ",".join(f["missing"]))
        if f.get("status") not in (None, "TRADING"):
            b.append(f"SYMBOL_NOT_TRADING:{f.get('status')}")
        if st.get("config_error"):
            return b + [f"SYMBOL_CONFIG_UNREADABLE:{st['config_error'][:80]}"]
        want_lev = self.want_leverage()
        want_mt = getattr(self.risk_cfg, "margin_mode", "ISOLATED")
        if st["leverage"] is None or want_lev is None or int(st["leverage"]) != int(float(want_lev)):
            b.append(f"LEVERAGE_MISMATCH:{st['leverage']}≠{want_lev}")
        mt = {"CROSS": "CROSSED"}.get(st["margin_type"], st["margin_type"])          # symbolConfig: CROSSED / ISOLATED
        if mt != {"CROSS": "CROSSED"}.get(str(want_mt).upper(), str(want_mt).upper()):
            b.append(f"MARGIN_TYPE_MISMATCH:{st['margin_type']}≠{want_mt}")
        return b

    # ------------------------------------------------------------------ queue
    def ensure_worker(self):
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return False
        if self.queue is None:
            self.queue = asyncio.Queue()
            self.wake = asyncio.Event()
        if self.worker is None or self.worker.done():
            self.worker = loop.create_task(self._work())
            self.poller = loop.create_task(self._poll_loop())
        elif getattr(self, "poller", None) is None or self.poller.done():
            self.poller = loop.create_task(self._poll_loop())
        return True

    def submit(self, kind, **job) -> dict | None:
        """Called synchronously by the Orchestrator / Execution Agent (event loop).  Never blocks (queued).
        Entries need every gate; protective jobs (stop / exit) need only a usable demo link (primary mode)."""
        bl = self.manage_blockers() if (self.primary and kind != "entry") else \
            (self.entry_blockers() if self.primary else self.base_blockers())
        if bl:
            if self.link.environment == "TESTNET" and kind == "entry":
                self.skips.append({"at_ms": now_ms(), "kind": kind, "symbol": job.get("symbol"), "reasons": bl,
                                   "signal_id": (job.get("cand") or {}).get("signal_id")})
            return None
        if not self.ensure_worker():
            return None
        self.queue.put_nowait((kind, job))
        return {"queued": kind}

    async def _work(self):
        while True:
            kind, job = await self.queue.get()
            try:
                await asyncio.to_thread(getattr(self, "_do_" + kind), **job)
            except Exception as e:                                 # noqa: BLE001 - recorded, never silent
                self._log("ERROR", f"{kind}: {type(e).__name__}: {str(e)[:200]}", symbol=job.get("symbol"))
            if self.wake is not None:
                self.wake.set()

    async def _poll_loop(self):
        while True:
            try:
                await self._poll_once()
            except Exception as e:                                 # noqa: BLE001 - the poller must never die
                self._log("POLL_LOOP_ERROR", f"{type(e).__name__}: {str(e)[:200]}")
                await asyncio.sleep(1)

    async def _poll_once(self):
        if True:
            busy = any(t["state"] in ("OPEN", "CLOSING", "SENDING") for t in list(self.trades.values()))
            try:
                await asyncio.wait_for(self.wake.wait(), POLL_S if busy else 10)
            except asyncio.TimeoutError:
                pass
            self.wake.clear()
            if self.primary and not self.manage_blockers() and (self.reconciled_ms is None or busy or
                                                                  self.reconnect_pending()):
                try:
                    if self.reconciled_ms is None:
                        await asyncio.to_thread(self.reconcile)
                    elif self.reconnect_pending():                  # ADIM4: stream reconnected -> reconcile again
                        await asyncio.to_thread(self.reconcile, True)
                except Exception as e:                             # noqa: BLE001
                    self._log("RECONCILE_ERROR", f"{type(e).__name__}: {str(e)[:200]}")
            if self.maintenance_due():
                try:
                    ok = await asyncio.to_thread(self.maintain)
                    # read-only account stream: restarted after a successful check if it is not running
                    if ok and self.link.sync["TESTNET"]["state"] == "STOPPED" and self.link.store.info("TESTNET").get("stored"):
                        self.link.start_sync({"env": "TESTNET"})
                except Exception as e:                             # noqa: BLE001
                    self._log("AUTO_CHECK_ERROR", f"{type(e).__name__}: {str(e)[:200]}")
            if any(t["state"] in ("OPEN", "CLOSING") for t in list(self.trades.values())) and \
                    (not self.primary or not self.manage_blockers()):
                try:
                    await asyncio.to_thread(self.poll)
                except Exception as e:                             # noqa: BLE001
                    self._log("POLL_ERROR", f"{type(e).__name__}: {str(e)[:200]}")
            if self.primary and not self.manage_blockers() and self.cleanup_recheck_due():
                try:
                    await asyncio.to_thread(self.cleanup_recheck)
                except Exception as e:                             # noqa: BLE001
                    self._log("CLEANUP_RECHECK_ERROR", f"{type(e).__name__}: {str(e)[:200]}")
            if self.primary and not self.manage_blockers():
                try:
                    if self.refill_due():
                        await asyncio.to_thread(self.refill)
                    if self.fees_due():
                        await asyncio.to_thread(self.refresh_fees)
                except Exception as e:                             # noqa: BLE001
                    self._log("FEE_REFRESH_ERROR", f"{type(e).__name__}: {str(e)[:200]}")
            lg = getattr(self, "ledger", None)
            if lg is not None and self.primary and not self.manage_blockers() and lg.due(busy):
                try:
                    await asyncio.to_thread(self.ledger_sync)
                except Exception as e:                             # noqa: BLE001
                    self._log("LEDGER_ERROR", f"{type(e).__name__}: {str(e)[:200]}")
            elif lg is not None and self.primary and not self.manage_blockers() and lg.positions_due():
                try:                                               # main screen: positions / margin / balance
                    await asyncio.to_thread(lambda: lg.refresh_positions(self.client()))
                except Exception as e:                             # noqa: BLE001
                    lg.positions_error = f"{type(e).__name__}: {str(e)[:200]}"

    def ledger_sync(self):
        """Trade ledger: Binance fills / income / positions -> trade cycles (read-only REST, worker thread)."""
        cl = self.client()
        try:
            self.filters(cl, "BTCUSDT")
            self.ledger.set_contracts(self._filters)
        except Exception:                                          # noqa: BLE001 - multiplier then unvalidated
            pass
        import copy as _copy
        with self._op_lock:                     # a consistent copy: never a trade in the middle of its entry flow
            trades = _copy.deepcopy(self.trades)
        return self.ledger.sync(cl, trades)

    # ------------------------------------------------------------------ automatic read-only connection check
    def maintenance_due(self) -> bool:
        if self.link.environment != "TESTNET" or not self.auto:
            return False
        t = now_ms()
        last = self.link.last_success_ms.get("TESTNET")
        if last is not None and t - last < RECHECK_MS:
            return False
        return t - self._recheck_try_ms >= RECHECK_RETRY_MS

    def maintain(self):
        """The same read-only 'Bağlantıyı Kontrol Et' with the stored key: no order, cancel or close."""
        self._recheck_try_ms = now_ms()
        code, out = self.link.run_test({"env": "TESTNET"})
        ch = (out or {}).get("checks") or {}
        ok = code == 200 and all((ch.get(k) or {}).get("state") == "OK" for k in ("server", "auth", "account"))
        bad = next((f"{ch[k]['label']}: {ch[k]['detail']}" for k in ("server", "auth", "account")
                    if (ch.get(k) or {}).get("state") != "OK"), None) if not ok else None
        self.auto_checks.append({"at_ms": now_ms(), "ok": ok, "detail": bad or "başarılı"})
        if not ok:
            self._log("AUTO_CHECK_FAILED", f"otomatik bağlantı kontrolü başarısız: {bad or (out or {}).get('error')}")
        return ok

    # ------------------------------------------------------------------ order primitives
    def _place(self, cl, sym, params, cid, algo=False):
        """POST with reconciliation of unknown results by client id.  -> (status, data)
        status: OK | RECONCILED | ABSENT_AFTER_UNKNOWN | UNKNOWN | REJECTED"""
        path = "/fapi/v1/algoOrder" if algo else "/fapi/v1/order"
        qkey = "clientAlgoId" if algo else "origClientOrderId"
        shown = {k: v for k, v in params.items()}
        self._log("REQUEST", path, symbol=sym, client_id=cid, request=shown)
        try:
            r = cl.post(path, params)
            self.order_accepted_ms = now_ms()
            self._log("RESPONSE", "kabul edildi", symbol=sym, client_id=cid, response=_slim(r))
            return "OK", r
        except LinkError as e:
            if not is_unknown(e):
                self._log("REJECTED", str(e), symbol=sym, client_id=cid, binance_code=e.code)
                return "REJECTED", e
            self._log("UNKNOWN", f"{e} → client id ile sorgulanıyor; körlemesine yeniden gönderilmez", symbol=sym,
                      client_id=cid)
        for k in range(3):
            self.sleep(1.0 + k)
            try:
                q = cl.get(path, ({qkey: cid} if algo else {"symbol": sym, qkey: cid}), signed=True)
                self.order_accepted_ms = now_ms()
                self._log("RECONCILED", "emir Binance'te bulundu", symbol=sym, client_id=cid, response=_slim(q))
                return "RECONCILED", q
            except LinkError as e2:
                if e2.code in QUERY_ABSENT_CODES or "not exist" in str(e2).lower():
                    continue
                self._log("UNKNOWN", f"sorgu da başarısız: {e2}", symbol=sym, client_id=cid)
                return "UNKNOWN", e2
        self._log("ABSENT", "3 sorguda emir bulunamadı: gönderilmemiş kabul edildi", symbol=sym, client_id=cid)
        return "ABSENT_AFTER_UNKNOWN", None

    def _withdraw(self, cl, tr, new):
        """An accepted but unverified protective order is cancelled and KEPT in the history, so the cleanup at the
        close cancels it again if this cancel did not reach Binance (never left untracked)."""
        ok = self._cancel_algo(cl, tr["symbol"], new["client_id"])
        tr.setdefault("stop_history", []).append({**new, "status": "CANCELED" if ok else "UNVERIFIED_WITHDRAW_PENDING"})

    def _cancel_algo(self, cl, sym, cid):
        try:
            r = cl.delete("/fapi/v1/algoOrder", {"clientAlgoId": cid})        # documented: algoId or clientAlgoId
            self._log("CANCEL", "koruyucu emir iptal edildi", symbol=sym, client_id=cid, response=_slim(r))
            return True
        except LinkError as e:
            self._log("CANCEL_FAILED", str(e), symbol=sym, client_id=cid, binance_code=e.code)
            return e.code in QUERY_ABSENT_CODES

    def _verify_algo(self, cl, cid, want=OPEN_ALGO, tries=3) -> tuple[bool, str | None, str | None]:
        """GET /fapi/v1/algoOrder?clientAlgoId: is the order really in the wanted state on Binance?
        -> (ok, algoStatus | None, error | None).  An unreadable state is NOT ok (never assumed)."""
        err = None
        for k in range(tries):
            try:
                q = cl.get("/fapi/v1/algoOrder", {"clientAlgoId": cid}, signed=True) or {}
                stt = q.get("algoStatus")
                if stt in want:
                    return True, stt, None
                if stt is not None:
                    return False, stt, None
                err = "algoStatus yok"
            except LinkError as e:
                err = str(e)[:160]
                if e.code in QUERY_ABSENT_CODES:
                    return False, "NOT_FOUND", err
            if k + 1 < tries:
                self.sleep(0.5 + k * 0.5)
        return False, None, err

    @staticmethod
    def next_stop_version(tr) -> int:
        """A stop version (part of the client id) is never used twice for a trade: every placement attempt reserves
        the next number, also when it fails or is withdrawn."""
        seen = [tr.get("stop_seq") or 0, (tr.get("stop") or {}).get("version") or 0]
        seen += [(x or {}).get("version") or 0 for x in tr.get("stop_history") or []]
        v = max(seen) + 1
        tr["stop_seq"] = v
        return v

    def _withdraw_leftover(self, cl, tr, cid):
        ok = self._cancel_algo(cl, tr["symbol"], cid)
        for h in tr.get("stop_history") or []:
            if h.get("client_id") == cid:
                h["status"] = "CANCELED" if ok else "LEFTOVER_CANCEL_PENDING"

    def _protect(self, cl, tr, kind, price, f, version, qty_str=None, _retry=False) -> dict | None:
        """reduce-only STOP_MARKET / TAKE_PROFIT_MARKET for the position quantity (algo API).  The returned order
        carries `verified_ms` only when a GET confirmed it open (algoStatus NEW) on Binance."""
        long_ = tr["direction"] == "LONG"
        tick = f["tick"]
        # stop rounded TOWARD the entry (never more risk than planned); target rounded toward the entry too
        if kind == "STOP":
            p = round_step(price, tick, "up" if long_ else "down")
            typ = "STOP_MARKET"
        else:
            p = round_step(price, tick, "down" if long_ else "up")
            typ = "TAKE_PROFIT_MARKET"
        cid = f"mb{kind[0].lower()}{sha(tr['trade_id'], kind, version)[:20]}v{version}"
        params = {"algoType": "CONDITIONAL", "symbol": tr["symbol"], "side": "SELL" if long_ else "BUY", "type": typ,
                  "quantity": qty_str or tr["qty_str"], "reduceOnly": "true", "triggerPrice": fmt(p),
                  "workingType": self.trigger_source, "clientAlgoId": cid}
        requested_ms = now_ms()
        st, r = self._place(cl, tr["symbol"], params, cid, algo=True)
        if st == "ABSENT_AFTER_UNKNOWN":                # confirmed absent: one resend with the SAME client id
            st, r = self._place(cl, tr["symbol"], params, cid, algo=True)
        if st == "REJECTED" and getattr(r, "code", None) == DUPLICATE_ID:
            # Binance already has an OPEN order with this id (an earlier attempt that was not recorded): adopt it
            # instead of retrying the same id forever
            try:
                q = cl.get("/fapi/v1/algoOrder", {"clientAlgoId": cid}, signed=True) or {}
                if q.get("algoStatus") in OPEN_ALGO:
                    same = (_d(q.get("triggerPrice") or 0) == _d(fmt(p)) and _d(q.get("quantity") or 0) == _d(params["quantity"])
                            and str(q.get("side")) == params["side"])
                    if same:
                        self._log("RECONCILED", "aynı client id ile açık emir Binance'te bulundu ve sahiplenildi",
                                  symbol=tr["symbol"], client_id=cid, response=_slim(q))
                        st, r = "RECONCILED", q
                    elif kind == "STOP" and not _retry:
                        # a left-over of ours with another level / size: withdrawn (kept in the history for the
                        # close-time cleanup) and the wanted stop placed under a NEW, never-used version
                        tr.setdefault("stop_history", []).append({"client_id": cid, "price": float(q.get("triggerPrice") or 0),
                                                                  "version": version, "status": "NEW", "kind": "LEFTOVER"})
                        self._withdraw_leftover(cl, tr, cid)
                        return self._protect(cl, tr, kind, price, f, self.next_stop_version(tr), qty_str, _retry=True)
            except LinkError as e:
                self._log("QUERY_FAILED", f"-4116 sonrası sorgu: {e}", symbol=tr["symbol"], client_id=cid)
        if st in ("OK", "RECONCILED"):
            placed = tr.setdefault("placed_protective", [])
            if cid not in placed:
                placed.append(cid)                       # every order Binance accepted is cleaned up at the close
            accepted_ms = now_ms()
            ok, stt, err = self._verify_algo(cl, cid)
            vms = now_ms() if ok else None
            # verified_ms / first_verified_ms: the FIRST confirmation that the order is open on Binance (never moved
            # later); the periodic re-verification writes last_verified_ms (OPT-003 A1: the 60 s re-check used to
            # overwrite verified_ms, which made 92/113 initial stops look 'placed > 60 s after the fill')
            out = {"client_id": cid, "algo_id": (r or {}).get("algoId"), "price": float(p), "version": version,
                   "status": stt or (r or {}).get("algoStatus"), "requested_ms": requested_ms, "accepted_ms": accepted_ms,
                   "exchange_update_ms": (r or {}).get("updateTime") if isinstance(r, dict) else None,
                   "verified_ms": vms, "first_verified_ms": vms, "qty": params["quantity"], "verify_error": err}
            self._log("VERIFIED" if ok else "NOT_VERIFIED", f"{kind} {fmt(p)} algoStatus={stt}" + (f" ({err})" if err else ""),
                      symbol=tr["symbol"], client_id=cid)
            return out
        tr.setdefault("alarms", []).append({"at_ms": now_ms(), "what": f"{kind}_NOT_PLACED", "detail": str(r)[:200]})
        self.last_reject = {"code": getattr(r, "code", None), "detail": str(r)[:200], "stage": st}
        return None

    def _positions_all(self, cl) -> dict:
        """One GET /fapi/v3/positionRisk (all symbols): amount / mark per symbol; marks cached for the trailing rule."""
        rows = cl.get("/fapi/v3/positionRisk", signed=True) or []
        out, t = {}, now_ms()
        for x in rows:
            if x.get("positionSide") not in ("BOTH", None):
                continue
            sym = x.get("symbol")
            mark = float(x.get("markPrice") or 0) or None
            out[sym] = {"amount": float(x.get("positionAmt") or 0), "mark": mark,
                        "entry": float(x.get("entryPrice") or 0) or None}
            if mark:
                self.marks[sym] = {"mark": mark, "at_ms": t, "source": "BINANCE_DEMO_MARK_PRICE"}
        return out

    # ------------------------------------------------------------------ jobs
    @_serialized
    def _do_entry(self, cand, dec, symbol, paper_order_id=None, test=False):
        tid = "tn-" + sha(cand["signal_id"])[:20]
        if tid in self.trades:
            return                                               # idempotent: one demo trade per signal
        why = self.cancelled.pop(cand["signal_id"], None)
        base = {"trade_id": tid, "signal_id": cand["signal_id"], "symbol": symbol, "direction": cand["direction"],
                "strategy_id": cand.get("owner_strategy"), "paper_order_id": paper_order_id, "order_id": paper_order_id,
                "risk_decision_id": dec.get("record_id"), "risk_qty": dec.get("quantity"), "created_ms": now_ms(),
                "stop_planned": cand.get("stop_price"), "test": test, "fills": [], "stop": None, "target": None,
                "alarms": [], "exit_reason": None, "note": "BINANCE DEMO — gerçek bakiye veya gerçek emir değildir",
                # frozen at the moment the entry is sent (trade ledger entry snapshot); later results never change it
                "strategy_version": cand.get("strategy_version_key"),
                "entry_scores": {"signal_score": cand.get("signal_score"),
                                 "signal_score_components": (cand.get("signal_score_detail") or {}).get("components"),
                                 "signal_score_flags": (cand.get("signal_score_detail") or {}).get("flags"),
                                 "strategy_confidence": cand.get("strategy_confidence"),
                                 "strategy_confidence_n": (cand.get("strategy_confidence_detail") or {}).get("n"),
                                 "strategy_confidence_status": (cand.get("strategy_confidence_detail") or {}).get("status"),
                                 "strategy_version": cand.get("strategy_version_key"),
                                 "signal_score_partial": cand.get("signal_score_partial"),
                                 "signal_score_status": cand.get("signal_score_status"),
                                 "strategy_config": cand.get("strategy_config"),
                                 "news_summary": cand.get("news_summary")},
                # OPT-003 A1/A5: independent lifecycle timestamps (each written once) and reference prices
                "timeline": {k: v for k, v in (("signal_created_at", cand.get("created_ms")),
                                               ("decision_created_at", dec.get("decision_ms"))) if v is not None},
                "signal_reference_price": cand.get("entry_reference_price"),
                "execution_reference_price": dec.get("execution_reference_price"),
                "planned_risk_usdt": dec.get("planned_risk_usdt"),
                "decision_refs": {k: cand.get(k) for k in ("coordinator_decision_id", "evaluation_id", "data_snapshot_id",
                                                           "timeframe", "bar_open_ms") if cand.get(k) is not None}}
        if why:                                                  # cancelled (kill-switch / risk halt) before it was sent
            tr = {**base, "state": "SKIPPED", "blockers": [f"CANCELLED_BEFORE_SEND:{why}"], "qty_str": None}
            self.trades[tid] = tr
            self._save_trade(tr)
            self._log("SKIPPED", f"gönderilmeden iptal: {why}", symbol=symbol, signal_id=cand["signal_id"])
            return
        if self.primary:
            eb = self.entry_blockers()
            if eb:
                tr = {**base, "state": "SKIPPED", "blockers": eb, "qty_str": None}
                self.trades[tid] = tr
                self._save_trade(tr)
                self._log("SKIPPED", ", ".join(eb), symbol=symbol, signal_id=cand["signal_id"])
                return
        cl = self.client()
        f = self.filters(cl, symbol)
        st = self.symbol_state(cl, symbol)
        bl = self.symbol_blockers(cl, symbol, f, st)
        aligned = None
        if (self.auto_align and bl and not st["amount"]
                and all(b.split(":")[0] in ALIGNABLE for b in bl)):
            ok_, out_ = self._align(cl, symbol)
            self._log("AUTO_ALIGN", "; ".join(out_), symbol=symbol, signal_id=cand["signal_id"])
            st = self.symbol_state(cl, symbol)
            bl = self.symbol_blockers(cl, symbol, f, st)
            aligned = {"at_ms": now_ms(), "result": out_, "ok": not bl}
        if not st["amount"]:
            # an earlier Memobot trade on this symbol is still OPEN locally but flat on Binance (its stop / target
            # filled since the last poll): settle it FIRST, so its exit fills / commission are never mixed with
            # the new trade's fills
            for old in [x for x in self.trades.values() if x.get("symbol") == symbol and x.get("state") == "OPEN"]:
                self._settle_flat(cl, old)
                self._log("SETTLED_BEFORE_ENTRY", f"önceki işlem {old['trade_id']} yeni girişten önce kapatıldı",
                          symbol=symbol, signal_id=cand["signal_id"])
        if st["amount"]:
            bl.append("POSITION_ALREADY_OPEN_ON_TESTNET")
        long_ = cand["direction"] == "LONG"
        mark = st["mark"]
        stop = cand.get("stop_price")
        if mark and stop is not None and ((long_ and stop >= mark) or (not long_ and stop <= mark)):
            bl.append("STOP_WRONG_SIDE_ON_TESTNET_PRICE")       # demo prices differ from the main market
        elif mark and stop is not None and f and f.get("tick"):
            # OPT-002/003 P0 root cause of PROTECTION_FAILED (WLFIUSDT 01.12, XRPUSDT): the check above used the RAW
            # stop, but the stop actually sent is rounded TOWARD the entry by one tick step (_protect).  With a stop
            # only a few ticks away the rounded trigger reached the mark -> Binance -2021 "would immediately trigger"
            # after the entry had filled -> emergency close.  The rounded level is what must be on the right side.
            rs = float(round_step(stop, f["tick"], "up" if long_ else "down"))
            if (long_ and rs >= mark) or (not long_ and rs <= mark):
                bl.append(f"STOP_WRONG_SIDE_AFTER_TICK_ROUNDING:{fmt(_d(rs))}")
        qty = round_step(dec.get("quantity") or 0, f["market_step"], "down") if f and not f["missing"] else Decimal(0)
        if f and not f["missing"]:
            if qty < _d(f["market_min_qty"]):
                bl.append(f"QTY_BELOW_MIN:{fmt(qty)}<{f['market_min_qty']}")
            if f.get("market_max_qty") and qty > _d(f["market_max_qty"]):
                # the exchange would reject it (-4005); skipped before sending - the size is the Risk Manager's,
                # it is not cut down here
                bl.append(f"QTY_ABOVE_MAX:{fmt(qty)}>{f['market_max_qty']}")
            if mark and qty * _d(mark) < _d(f["min_notional"]):
                bl.append(f"NOTIONAL_BELOW_MIN:{float(qty * _d(mark)):.2f}<{f['min_notional']}")
        if not bl:
            bal = cl.get("/fapi/v3/balance", signed=True) or []
            usdt = next((b for b in bal if b.get("asset") == "USDT"), {})
            avail = float(usdt.get("availableBalance") or 0)
            lev = st["leverage"] or 1
            need = float(qty) * (mark or 0) / lev
            if need > avail:
                bl.append(f"DEMO_BALANCE_INSUFFICIENT:{need:.2f}>{avail:.2f}")
        tr = {**base, "qty_str": fmt(qty), "target_price_planned": cand.get("target_price"), "target_r": cand.get("target_r"),
              "state": "SKIPPED" if bl else "SENDING", "blockers": bl, "auto_aligned": aligned}
        self.trades[tid] = tr
        if bl:
            self._save_trade(tr)
            self._log("SKIPPED", ", ".join(bl), symbol=symbol, client_id=None, signal_id=cand["signal_id"])
            return
        cid = "mbe" + sha(cand["signal_id"])[:24]
        tr["entry_client_id"] = cid
        self._save_trade(tr)                                     # SENDING persisted: a crash here is reconciled by cid
        params = {"symbol": symbol, "side": "BUY" if long_ else "SELL", "type": "MARKET", "quantity": tr["qty_str"],
                  "newClientOrderId": cid, "newOrderRespType": "RESULT"}
        _tl(tr, "order_submitted_at")
        tr["timeline"]["clock_offset_ms"] = getattr(cl, "offset_ms", None)     # exchange - local (sync_time)
        stt, r = self._place(cl, symbol, params, cid)
        if stt in ("OK", "RECONCILED"):
            _tl(tr, "exchange_acknowledged_at")
            if isinstance(r, dict) and r.get("updateTime"):
                tr["timeline"].setdefault("exchange_ack_update_time", r.get("updateTime"))
        if stt not in ("OK", "RECONCILED"):
            tr["state"] = "NOT_OPENED"
            tr["entry_result"] = stt
            tr["entry_error"] = str(r)[:200] if r is not None else None
            self._save_trade(tr)
            return
        self._after_entry_order(cl, tr, r, f, cand, stop)

    def _after_entry_order(self, cl, tr, r, f, cand, stop):
        symbol, long_ = tr["symbol"], tr["direction"] == "LONG"
        tr["entry_order_id"] = r.get("orderId")
        o = self._wait_filled(cl, symbol, tr["entry_client_id"], r)
        exq = float(o.get("executedQty") or 0)
        if exq <= 0:
            tr.update(state="NOT_OPENED", entry_result=o.get("status"))
            self._save_trade(tr)
            return
        tr.update(state="OPEN", entry_status=o.get("status"), entry_avg=float(o.get("avgPrice") or 0) or None,
                  entry_qty=exq, qty=exq, opened_ms=o.get("updateTime") or now_ms(), qty_str=fmt(_d(o.get("executedQty"))))
        _tl(tr, "entry_filled_seen_at")
        if o.get("status") not in ("FILLED",):
            # partial fill (or a final state with a partial quantity): the stop below covers exactly the executed
            # quantity; the poller re-sizes the reduce-only stop when Binance reports another position amount
            tr["partial_entry"] = {"at_ms": now_ms(), "status": o.get("status"), "executed_qty": exq,
                                   "requested_qty": tr.get("risk_qty")}
            tr["alarms"].append({"at_ms": now_ms(), "what": "PARTIAL_FILL_PROTECTED",
                                 "detail": f"{o.get('status')}: korunan miktar = gerçekleşen {exq}"})
        # OPT-003 A1: protection FIRST.  The fills (userTrades) used to be read before the stop was sent - one more
        # ~1 s demo-host round trip while the position was open without protection (median fill -> stop accepted
        # 4.2 s, 330 demo trades).  Entry commission / VWAP are read right after the stop.
        _tl(tr, "protection_requested_at")
        self.last_reject = None
        tr["stop"] = self._protect(cl, tr, "STOP", stop, f, 1)
        if tr["stop"] is not None and not tr["stop"].get("verified_ms"):
            ok, stt, err = self._verify_algo(cl, tr["stop"]["client_id"])
            if ok:
                tr["stop"].update(verified_ms=now_ms(), first_verified_ms=now_ms(), status=stt)
        if tr["stop"] is not None:
            tr["initial_stop"] = tr["stop"]["price"]
            tr["timeline"].setdefault("protection_acknowledged_at", tr["stop"].get("accepted_ms"))
            _tl_stop_ack(tr, tr["stop"])
            if tr["stop"].get("verified_ms"):
                tr["timeline"].setdefault("protection_active_at", tr["stop"]["verified_ms"])
        else:                                                    # never left without a stop: close FIRST
            lr = self.last_reject or {}
            tr["protection_failure"] = {"at_ms": now_ms(), "stage": "INITIAL_STOP", "category": "OPERATIONAL_SAFETY",
                                        "binance_code": lr.get("code"), "detail": lr.get("detail"),
                                        "planned_stop": stop, "entry_avg_response": tr.get("entry_avg"),
                                        "note": "strateji sonucu değil: koruyucu emir yerleştirilemedi"}
            tr["alarms"].append({"at_ms": now_ms(), "what": "NO_STOP_CLOSING", "detail": "stop yerleştirilemedi; "
                                 "pozisyon reduce-only ile kapatılıyor"})
            tr["protection"] = {"state": "UNPROTECTED", "since_ms": now_ms(), "detail": "ilk stop yerleştirilemedi"}
            self._close(cl, tr, "PROTECTION_FAILED")
            tr["protection_failure"]["emergency_close"] = {"state_after": tr.get("state"), "at_ms": now_ms()}
        tr["fills"] += self._trades_of(cl, symbol, tr["entry_order_id"], "ENTRY")
        _fill_times(tr)
        if not tr["entry_avg"]:
            tr["entry_avg"] = _vwap(tr["fills"], "ENTRY")
        tr["entry_commission_usdt"], tr["entry_commission_status"] = _commission(tr["fills"], "ENTRY", exq)
        if tr.get("funding_status") is None:
            tr["funding_usdt"], tr["funding_status"], tr["funding_checked_ms"] = 0.0, "OK", now_ms()   # nothing accrued yet
        _slippage(tr)
        if tr["stop"] is None:
            self._save_trade(tr)
            return
        # target: fixed price or R from the fill (only once the position is protected)
        tgt = cand.get("target_price")
        if tgt is None and cand.get("target_r") and tr["entry_avg"]:
            r_ = abs(tr["entry_avg"] - stop)
            tgt = tr["entry_avg"] + cand["target_r"] * r_ if long_ else tr["entry_avg"] - cand["target_r"] * r_
        if tgt is not None:
            tr["target"] = self._protect(cl, tr, "TARGET", tgt, f, 1)
        tr["protection"] = _prot_state(tr)
        self._save_trade(tr)

    def _wait_filled(self, cl, sym, cid, r):
        o = r or {}
        for k in range(5):
            if o.get("status") in ("FILLED", "CANCELED", "EXPIRED", "REJECTED", "EXPIRED_IN_MATCH"):
                if float(o.get("executedQty") or 0) > 0 and not float(o.get("avgPrice") or 0):
                    try:                                         # response without avgPrice: read the order once
                        q = cl.get("/fapi/v1/order", {"symbol": sym, "origClientOrderId": cid}, signed=True)
                        if float((q or {}).get("avgPrice") or 0):
                            o = {**o, "avgPrice": q.get("avgPrice")}
                    except LinkError as e:
                        self._log("QUERY_FAILED", str(e), symbol=sym, client_id=cid)
                return o
            self.sleep(0.5 + k * 0.5)
            try:
                o = cl.get("/fapi/v1/order", {"symbol": sym, "origClientOrderId": cid}, signed=True)
            except LinkError as e:
                self._log("QUERY_FAILED", str(e), symbol=sym, client_id=cid)
        return o

    def _trades_of(self, cl, sym, order_id, role, start_ms=None):
        if order_id is None and start_ms is None:
            # Defense in depth (24.12.2026): a trade record missing both opened_ms and created_ms used to crash
            # here with "int() argument ... not NoneType", which aborted reconcile() for EVERY trade, not just
            # this one, and left EXCHANGE_RECONCILIATION_PENDING stuck forever. The real fix is that every trade
            # dict must carry created_ms from creation (see the ROUND_TRIP test-cleanup fix in test_run/_test_steps);
            # this is the second line of defense so a future record defect degrades to "fills unknown" for one
            # trade instead of blocking reconciliation entirely.
            self._log("TRADES_QUERY_FAILED", "no order_id and no start_ms (opened_ms/created_ms missing)", symbol=sym)
            return [{"role": role, "order_id": order_id, "commission": None, "note": "dolum ayrıntısı okunamadı (zaman bilgisi eksik)"}]
        try:
            prm = {"symbol": sym, "orderId": order_id} if order_id is not None else {"symbol": sym, "startTime": int(start_ms)}
            rows = cl.get("/fapi/v1/userTrades", prm, signed=True) or []
        except LinkError as e:
            self._log("TRADES_QUERY_FAILED", str(e), symbol=sym)
            return [{"role": role, "order_id": order_id, "commission": None, "note": "dolum ayrıntısı okunamadı"}]
        return [{"role": role, "order_id": x.get("orderId", order_id), "trade_id": x.get("id"),
                 "price": float(x.get("price") or 0), "side": x.get("side"),
                 "qty": float(x.get("qty") or 0),
                 "commission": None if x.get("commission") in (None, "") else float(x["commission"]),
                 "commission_asset": x.get("commissionAsset"), "realized_pnl": float(x.get("realizedPnl") or 0),
                 "time": x.get("time")} for x in rows]

    def _exit_fills(self, cl, tr):
        """Fills that closed THIS position on Binance (stop / target triggered there): userTrades since the open, in
        time order, on the closing side, excluding fills already recorded and orders that belong to another Memobot
        trade, and only up to this trade's open quantity (a later fill of the same side - e.g. the next trade's entry
        or a manual order - is not counted; a fill that crosses the quantity is split pro rata and marked)."""
        seen = {x.get("trade_id") for x in tr.get("fills") or [] if x.get("trade_id") is not None}
        rows = self._trades_of(cl, tr["symbol"], None, "EXIT", start_ms=tr.get("opened_ms") or tr.get("created_ms"))
        if any(x.get("qty") is None and x.get("commission") is None for x in rows):
            return rows                                     # the read failed: recorded as unknown, never as zero
        side = "SELL" if tr["direction"] == "LONG" else "BUY"
        other = set()
        for o in self.trades.values():
            if o is tr or o.get("symbol") != tr["symbol"]:
                continue
            other.add(o.get("entry_order_id"))
            other.update(x.get("order_id") for x in o.get("fills") or [])
        other.discard(None)
        done = sum(x.get("qty") or 0 for x in tr.get("fills") or [] if x.get("role") == "EXIT")
        need = float(tr.get("entry_qty") or tr.get("qty") or 0) - done
        out = []
        for x in sorted(rows, key=lambda r: (r.get("time") or 0, str(r.get("trade_id")))):
            if need <= 1e-12:
                break
            if x.get("trade_id") in seen or x.get("order_id") == tr.get("entry_order_id") or x.get("order_id") in other:
                continue
            if x.get("side") not in (None, side) or not x.get("qty"):
                continue
            if x["qty"] > need + 1e-12:                     # crosses this trade's quantity: only our part
                k = need / x["qty"]
                x = {**x, "qty": need, "split_of_qty": x["qty"], "share": k,
                     "commission": None if x.get("commission") is None else x["commission"] * k,
                     "realized_pnl": (x.get("realized_pnl") or 0) * k}
            out.append(x)
            need -= x["qty"]
        return out

    def _close(self, cl, tr, reason, _retry=0):
        """reduce-only MARKET for the CURRENT demo position amount: can only reduce / close, never reverse.

        The very first symbol_state() read below can race a fill that just happened a second or two earlier
        (Binance demo's positionRisk can lag): read here as flat, it skips straight to _finish() without ever
        placing a close order - and if _finish()'s OWN fresh re-check then finds a real, nonzero position, that
        used to be the end of it (NOT_FLAT_AFTER_CLOSE logged, nothing retried - 22.12-23 INITUSDT: an entry whose
        initial stop was rejected right after the fill stayed open and unprotected for 2h16m because of exactly
        this).  Now: whenever _finish() didn't actually reach CLOSED (either path - already-flat fast path or a
        placed order that still reads non-flat), retry the whole close a bounded number of times after a short
        delay, so a second, now-caught-up read gets a real chance to flatten the position."""
        st = self.symbol_state(cl, tr["symbol"])
        amt = abs(st["amount"])
        if amt <= 0:
            tr["fills"] += self._exit_fills(cl, tr)
            self._finish(cl, tr, reason, None)
            self._retry_close_if_not_flat(cl, tr, reason, _retry)
            return
        f = self.filters(cl, tr["symbol"])
        q = round_step(amt, f["market_step"], "down")
        long_pos = st["amount"] > 0
        if (tr["direction"] == "LONG") != long_pos:               # never "close" into a reversal
            tr["alarms"].append({"at_ms": now_ms(), "what": "DIRECTION_MISMATCH", "detail": st["amount"]})
            self._save_trade(tr)
            return
        cid = "mbx" + sha(tr["trade_id"], reason, tr.get("version", 0))[:24]
        tr["state"] = "CLOSING"
        tr.setdefault("exit_client_ids", []).append(cid)        # trade ledger: close source = this Memobot order
        self._save_trade(tr)                                     # T10: CLOSING persisted BEFORE the order is sent
        params = {"symbol": tr["symbol"], "side": "SELL" if long_pos else "BUY", "type": "MARKET", "quantity": fmt(q),
                  "reduceOnly": "true", "newClientOrderId": cid, "newOrderRespType": "RESULT"}
        stt, r = self._place(cl, tr["symbol"], params, cid)
        if stt in ("OK", "RECONCILED"):
            o = self._wait_filled(cl, tr["symbol"], cid, r)
            tr["fills"] += self._trades_of(cl, tr["symbol"], o.get("orderId"), "EXIT")
            self._finish(cl, tr, reason, o)
            self._retry_close_if_not_flat(cl, tr, reason, _retry)
        else:
            tr["alarms"].append({"at_ms": now_ms(), "what": "CLOSE_NOT_CONFIRMED", "detail": stt})
            tr["state"] = "OPEN"

    def _retry_close_if_not_flat(self, cl, tr, reason, _retry):
        if tr["state"] == "CLOSED" or _retry >= CLOSE_RETRY_MAX:
            if tr["state"] != "CLOSED" and _retry >= CLOSE_RETRY_MAX:
                tr["alarms"].append({"at_ms": now_ms(), "what": "CLOSE_RETRY_EXHAUSTED",
                                     "detail": f"{CLOSE_RETRY_MAX} deneme sonrası hâlâ kapanmadı - pozisyon açık "
                                               "ve korumasız kalmış olabilir, elle kontrol gerekir"})
            return
        time.sleep(CLOSE_RETRY_DELAY_S)
        self._close(cl, tr, reason, _retry=_retry + 1)

    def _finish(self, cl, tr, reason, o):
        """Position is flat: cancel EVERY protective order Memobot created for this trade (current stop / target and
        replaced trailing stops) and verify on Binance that none of them is still open."""
        st = self.symbol_state(cl, tr["symbol"])
        if abs(st["amount"]) > 0:
            tr["alarms"].append({"at_ms": now_ms(), "what": "NOT_FLAT_AFTER_CLOSE", "detail": st["amount"]})
            return
        left = []
        known = {(x or {}).get("client_id") for x in [tr.get("stop"), tr.get("target")] + list(tr.get("stop_history") or [])}
        extra = [{"client_id": c, "status": None, "kind": "PLACED_UNTRACKED"} for c in tr.get("placed_protective") or []
                 if c not in known]
        if extra:
            tr.setdefault("stop_history", []).extend(extra)
        for x in [tr.get("stop"), tr.get("target")] + list(tr.get("stop_history") or []):
            if not x:
                continue
            if x.get("status") in ("CANCELED", "TRIGGERED", "FINISHED", "EXPIRED", "NOT_FOUND"):
                continue
            acked = self._cancel_algo(cl, tr["symbol"], x["client_id"])
            if acked:
                x["status"] = "CANCELED"
            # a cancel Binance acknowledged can still read NEW for a moment on the demo host (XRPUSDT 01.12: cancel
            # acknowledged, the immediate re-read said NEW -> reported 'still open'): read up to 3 times
            ok, stt, _ = self._verify_algo(cl, x["client_id"], want=("CANCELED", "TRIGGERED", "FINISHED", "EXPIRED",
                                                                      "REJECTED"), tries=3 if acked else 2)
            if stt:
                x["status"] = stt
            if not ok and stt != "NOT_FOUND":
                if acked:
                    x["status"] = "CANCEL_ACKNOWLEDGED_UNVERIFIED"
                left.append(x["client_id"])
        tr["cleanup"] = {"at_ms": now_ms(), "verified": not left, "still_open": left}
        if left:
            tr["alarms"].append({"at_ms": now_ms(), "what": "OLD_PROTECTIVE_ORDER_STILL_OPEN", "detail": left})
        ex = [x for x in tr.get("fills") or [] if x.get("role") == "EXIT" and x.get("qty")]
        tr["exit_commission_usdt"], tr["exit_commission_status"] = _commission(tr.get("fills"), "EXIT", tr.get("entry_qty"))
        tr.update(state="CLOSED", exit_reason=tr.get("exit_reason") or reason, closed_ms=now_ms(),
                  exit_qty=sum(x["qty"] for x in ex) or None, qty=0.0,
                  exit_avg=float((o or {}).get("avgPrice") or 0) or tr.get("exit_avg") or _vwap(tr.get("fills"), "EXIT"),
                  realized_pnl_binance=sum(x.get("realized_pnl") or 0 for x in ex) if ex else None,
                  protection={"state": "CLOSED", "since_ms": now_ms()})
        _tl(tr, "position_closed_seen_at")
        xt = [x.get("time") for x in ex if x.get("time")]
        if xt:
            tr["timeline"].setdefault("position_closed_at", max(xt))          # exchange time of the last exit fill
        _slippage(tr)
        self._save_trade(tr)

    @_serialized
    def _do_exit(self, symbol, reason, strategy_id=None):
        for tr in list(self.trades.values()):
            if tr["symbol"] == symbol and tr["state"] == "OPEN" and (strategy_id is None or tr["strategy_id"] == strategy_id):
                cl = self.client()
                tr["exit_reason"] = reason
                self._close(cl, tr, reason)
                self._save_trade(tr)

    # ------------------------------------------------------------------ OPT-003.1 C8 multi-leg groups
    def group_engine(self, book=None, params=None):
        """Lazily build the GroupExecutor on the REAL Binance Demo adapter.  Its book is the Risk Agent
        (execution_agent.group_engine.RiskAgentBook: news -> Risk Agent -> kill-switch), attached by the app; until
        then every group is refused (NoRiskAgentBook).  Nothing is sent until a PAIR / BASKET signal arrives, and the
        Strategy Agent's `group_gate` only lets one through when `multileg.enabled` is on."""
        if getattr(self, "_group", None) is None:
            import os as _os

            from execution_agent.group_engine import GroupExecutor, Journal, NoRiskAgentBook

            from .group_adapter import DemoGroupAdapter
            self._group_adapter = DemoGroupAdapter(self)
            jd = _os.path.join(_os.path.dirname(self.store.path), "group_journal.jsonl") \
                if getattr(self, "store", None) is not None and getattr(self.store, "path", None) else None
            self._group = GroupExecutor(self._group_adapter, book or NoRiskAgentBook(), now_ms, Journal(jd),
                                        notify=lambda kind, v: self._log(kind, f"grup {v.get('group_id')}: {v.get('state')}",
                                                                          symbol=None),
                                        params=params)
        if book is not None:
            self._group.book = book
        return self._group

    @_serialized
    def _do_group(self, sig, limits=None, params=None):
        """Submit one multi-leg group.  Runs on the adapter's worker thread; every leg order goes through the same
        _place / reconcile path as a single-symbol entry."""
        g = self.group_engine(params=params)
        try:
            grp = g.submit_group(sig)
        except Exception as e:                                    # noqa: BLE001 - recorded, never silent
            self._log("GROUP_ERROR", f"{type(e).__name__}: {str(e)[:200]}", symbol=None)
            return
        self._log("GROUP", f"{sig.get('group_id')}: {grp.state}", symbol=None)
        self._rec("group", grp.view())

    def group_recover(self, limits=None, params=None):
        """A5 restart: compare the group journal with the exchange; any mismatch blocks NEW group entries.

        With NO unfinished group in the journal there is nothing to reconcile, so the exchange is not read at all -
        otherwise a start-up call (connection checks / user stream not up yet) would look like a mismatch and block
        group entries for no reason.  When there IS an unfinished group and the exchange cannot be read, entries stay
        blocked (the safe side) and the caller may try again later."""
        from execution_agent.group_engine import TERMINAL as _GROUP_TERMINAL
        g = self.group_engine(params=params)
        try:
            open_groups = [gid for gid, last in g.journal.last_states().items()
                           if last.get("new_state") not in _GROUP_TERMINAL]
        except Exception as e:                                    # noqa: BLE001 - unreadable journal: block, never guess
            g.blocked_new_entries = True
            return [{"error": f"journal: {type(e).__name__}: {str(e)[:160]}", "blocked": True}]
        if not open_groups:
            g.blocked_new_entries = False
            return []
        try:
            issues = g.recover_on_start(self._group_adapter.positions())
        except Exception as e:                                    # noqa: BLE001
            g.blocked_new_entries = True
            return [{"error": f"{type(e).__name__}: {str(e)[:200]}", "blocked": True}]
        if issues:
            self._log("GROUP_RECOVERY_REQUIRED", f"{len(issues)} uyuşmazlık: yeni grup girişi durduruldu", symbol=None)
        return issues

    def group_view(self):
        g = getattr(self, "_group", None)
        if g is None:
            return {"attached": False, "groups": [], "blocked_new_entries": False,
                    "note": "çok bacaklı motor henüz kurulmadı (PAIR/BASKET sinyali gelmedi)"}
        return {"attached": True, "blocked_new_entries": g.blocked_new_entries,
                "groups": [x.view() for x in g.groups.values()],
                "adapter_calls": list(self._group_adapter.calls)[-60:]}

    @_serialized
    def _do_partial(self, symbol, qty, key, meta=None):
        """OPT-003.1 K4 partial take profit: ONE reduce-only MARKET close of `qty` (never more than the open amount,
        never a reversal).  Idempotent: a trade has at most one partial (client id derived from the trade id + 'ptp1';
        an unknown result is reconciled by that id, never resent blindly).  The fill is recorded as an EXIT fill; the
        protective stop follows the remaining quantity through poll()'s quantity resync.  Done only when the fill is
        confirmed - a sent order alone never marks the partial done."""
        for tr in list(self.trades.values()):
            if tr["symbol"] != symbol or tr["state"] != "OPEN":
                continue
            if tr.get("partial_tp"):
                return                                           # one partial per trade (persisted)
            cl = self.client()
            f = self.filters(cl, symbol)
            st = self.symbol_state(cl, symbol)
            amt = abs(st["amount"])
            long_ = tr["direction"] == "LONG"
            rec = {"requested_ms": now_ms(), "key": key, "requested_qty": qty, "meta": meta}
            if amt <= 0 or (st["amount"] > 0) != long_:
                tr["partial_tp"] = {**rec, "status": "NOT_SENT", "reason": "pozisyon yok veya yön eşleşmiyor"}
                self._save_trade(tr)
                return
            q = round_step(min(float(qty), amt), f["market_step"], "down")
            rem = _d(amt) - q
            if q < _d(f["market_min_qty"]) or (st["mark"] and q * _d(st["mark"]) < _d(f["min_notional"])) or \
                    (rem > 0 and rem < _d(f["market_min_qty"])):
                tr["partial_tp"] = {**rec, "status": "NOT_SENT", "reason": "minQty / minNotional"}
                self._save_trade(tr)
                return
            cid = "mbp" + sha(tr["trade_id"], "ptp1")[:24]
            tr["partial_tp"] = {**rec, "status": "SENDING", "client_id": cid, "qty": fmt(q)}
            tr.setdefault("exit_client_ids", []).append(cid)
            self._save_trade(tr)                                 # SENDING persisted: a crash is reconciled by cid
            params = {"symbol": symbol, "side": "SELL" if long_ else "BUY", "type": "MARKET", "quantity": fmt(q),
                      "reduceOnly": "true", "newClientOrderId": cid, "newOrderRespType": "RESULT"}
            stt, r = self._place(cl, symbol, params, cid)
            if stt not in ("OK", "RECONCILED"):
                tr["partial_tp"].update(status="NOT_FILLED", result=stt, error=str(r)[:200] if r is not None else None)
                self._save_trade(tr)
                return
            o = self._wait_filled(cl, symbol, cid, r)
            fq = float(o.get("executedQty") or 0)
            fills = self._trades_of(cl, symbol, o.get("orderId"), "EXIT") if fq > 0 else []
            tr["fills"] += fills
            tr["partial_tp"].update(status="FILLED" if fq > 0 else "NOT_FILLED", filled_qty=fq,
                                    avg_price=float(o.get("avgPrice") or 0) or None, filled_ms=now_ms(),
                                    order_status=o.get("status"))
            self._log("PARTIAL_TP", f"kısmi kâr alındı: {fq} @ {o.get('avgPrice')}" if fq > 0 else
                      f"kısmi kapanış dolmadı ({o.get('status')})", symbol=symbol, client_id=cid)
            self._save_trade(tr)
            return

    def _fail(self, tr, attempted, stage, reason, code=None, meta=None, source=None):
        old = tr.get("stop") or {}
        rec = {"at_ms": now_ms(), "attempted": attempted, "stage": stage, "reason": str(reason)[:200],
               "binance_code": code, "old_stop": old.get("price"), "old_stop_status": old.get("status"),
               "old_stop_verified_ms": old.get("verified_ms"), "source": source, "meta": meta,
               "id": sha(tr["trade_id"], "fail", attempted, len(tr.get("stop_failures") or []))[:20]}
        tr.setdefault("stop_failures", []).append(rec)
        self._log("STOP_NOT_MOVED", f"{stage}: {reason}; eski stop yerinde bırakıldı", symbol=tr["symbol"],
                  client_id=old.get("client_id"), binance_code=code)

    def _retire_stop(self, cl, tr, old) -> bool:
        """OPT-004 T10: the OLD stop of a replacement (the NEW one is already verified open): cancel it, confirm the
        cancel on Binance, raise OLD_STOP_NOT_CANCELLED if it is not confirmed, keep it in stop_history (the
        close-time cleanup cancels it again).  Used by the stop move, the quantity re-size and the protection restore."""
        if self._cancel_algo(cl, tr["symbol"], old["client_id"]):
            old["status"] = "CANCELED"
        okc, sttc, _ = self._verify_algo(cl, old["client_id"], want=("CANCELED", "TRIGGERED", "FINISHED", "EXPIRED"),
                                         tries=2)
        old["status"] = sttc or old.get("status")
        old["replaced_ms"] = now_ms()
        if not okc and sttc != "NOT_FOUND":
            tr.setdefault("alarms", []).append({"at_ms": now_ms(), "what": "OLD_STOP_NOT_CANCELLED",
                                                "detail": f"{old['client_id']} {sttc}; kapanışta yeniden temizlenir"})
        tr.setdefault("stop_history", []).append(old)
        return okc

    @_serialized
    def _do_stop(self, symbol, new_stop, source, meta=None):
        """New protective stop: create the NEW one, confirm it OPEN on Binance (GET), only then cancel the old one and
        confirm that cancel.  Rejected / unverified -> the old stop stays and the failure is recorded."""
        for tr in list(self.trades.values()):
            if tr["symbol"] != symbol or tr["state"] != "OPEN" or not tr.get("stop"):
                continue
            long_ = tr["direction"] == "LONG"
            old = tr["stop"]
            if (long_ and new_stop <= old["price"]) or (not long_ and new_stop >= old["price"]):
                continue                                         # never loosened
            cl = self.client()
            f = self.filters(cl, symbol)
            st = self.symbol_state(cl, symbol)
            if st["mark"]:
                self.marks[symbol] = {"mark": st["mark"], "at_ms": now_ms(), "source": "BINANCE_DEMO_MARK_PRICE"}
            amt = abs(st["amount"])
            if amt <= 0:
                continue                                         # flat: poll() records the exit
            if (st["amount"] > 0) != long_:
                self._fail(tr, new_stop, "NOT_SENT", "Binance pozisyon yönü uygulamayla eşleşmiyor", meta=meta, source=source)
                self._save_trade(tr)
                continue
            if st["mark"] and ((long_ and new_stop >= st["mark"]) or (not long_ and new_stop <= st["mark"])):
                self._fail(tr, new_stop, "NOT_SENT", f"yeni stop demo mark fiyatının ({st['mark']}) yanlış tarafında "
                           "(hemen tetiklenirdi); mevcut stop korunuyor", meta=meta, source=source)
                self._save_trade(tr)
                continue
            qty_str = fmt(round_step(amt, f["market_step"], "down"))
            if qty_str != tr["qty_str"]:
                tr["qty_str"], tr["qty"] = qty_str, float(qty_str)
            self.last_reject = None
            new = self._protect(cl, tr, "STOP", new_stop, f, self.next_stop_version(tr), qty_str)
            if new is None:
                lr = self.last_reject or {}
                self._fail(tr, new_stop, "REJECTED", lr.get("detail") or "Binance yeni stopu kabul etmedi",
                           lr.get("code"), meta, source)
                self._save_trade(tr)
                continue
            if not new.get("verified_ms"):
                # accepted but not confirmed open: the old stop is NOT cancelled; the unconfirmed one is withdrawn
                self._withdraw(cl, tr, new)
                self._fail(tr, new_stop, "UNVERIFIED", f"yeni stop açık emir olarak doğrulanamadı "
                           f"(algoStatus={new.get('status')}, {new.get('verify_error') or ''})", meta=meta, source=source)
                self._save_trade(tr)
                continue
            new["source"], new["meta"] = source, meta
            new["mark_at_update"] = st["mark"]
            self._retire_stop(cl, tr, old)
            tr["stop"] = new
            tr["exchange_qty_str"] = qty_str
            tr["protection"] = _prot_state(tr)
            tr.setdefault("timeline", {})["stop_updated_at"] = new.get("verified_ms") or now_ms()   # latest move
            tr["stop_modification_count"] = (tr.get("stop_modification_count") or 0) + 1
            self._save_trade(tr)

    def _refresh_funding(self, cl, tr):
        """Accrued funding since the open (GET /fapi/v1/income, incomeType FUNDING_FEE).  Unknown is never zero."""
        try:
            rows = cl.get("/fapi/v1/income", {"symbol": tr["symbol"], "incomeType": "FUNDING_FEE",
                                              "startTime": int(tr.get("opened_ms") or tr["created_ms"])}, signed=True) or []
            assets = {x.get("asset") for x in rows}
            if assets - {"USDT"}:
                tr["funding_status"] = "NON_USDT:" + ",".join(sorted(a for a in assets if a and a != "USDT"))
            else:
                tr["funding_usdt"], tr["funding_status"] = sum(float(x.get("income") or 0) for x in rows), "OK"
        except LinkError as e:
            tr["funding_status"] = "UNAVAILABLE"
            self._log("FUNDING_QUERY_FAILED", str(e)[:160], symbol=tr["symbol"])
        tr["funding_checked_ms"] = now_ms()

    @_serialized
    def poll(self):
        """Exchange state of every open demo trade: mark (trailing input), exits on Binance (stop / target triggered),
        quantity changes (protective stop resized), protection re-verified, funding refreshed."""
        cl = None
        allp = None
        for tr in list(self.trades.values()):
            if tr["state"] not in ("OPEN",):
                continue
            cl = cl or self.client()
            if allp is None:
                try:
                    allp = self._positions_all(cl)
                except LinkError as e:
                    self._log("POLL_ERROR", f"positionRisk: {e}")
                    return
            row = allp.get(tr["symbol"]) or {"amount": 0.0, "mark": None}
            changed = False
            if abs(row["amount"]) <= 0:
                self._settle_flat(cl, tr)
                continue
            f = None
            qs = None
            try:
                f = self.filters(cl, tr["symbol"])
                qs = fmt(round_step(abs(row["amount"]), f["market_step"], "down"))
            except (LinkError, TypeError, KeyError):
                pass
            if qs is not None:
                if tr.get("exchange_qty_str") != qs:
                    tr["exchange_qty_str"] = qs                 # what Binance holds now (protection check uses it)
                    changed = True
            stop_q = (tr.get("stop") or {}).get("qty") or tr.get("qty_str")
            try:
                resize = qs is not None and tr.get("stop") and stop_q is not None and _d(stop_q) != _d(qs)
            except (ArithmeticError, ValueError, TypeError):
                resize = False
            if resize:
                # partial fill / external partial close: the reduce-only stop follows the real open quantity.  The new
                # quantity is stored ONLY after the new stop is verified, so a failed re-size is retried next poll.
                prev = tr["qty_str"]
                old = tr["stop"]
                new = self._protect(cl, tr, "STOP", old["price"], f, self.next_stop_version(tr), qs)
                if new is not None and not new.get("verified_ms"):
                    self._withdraw(cl, tr, new)
                if new is not None and new.get("verified_ms"):
                    new["source"], new["meta"] = old.get("source"), {"kind": "QTY_RESYNC", "from_qty": prev, "to_qty": qs}
                    self._retire_stop(cl, tr, old)
                    tr["stop"] = new
                    tr.setdefault("qty_changes", []).append({"at_ms": now_ms(), "from": prev, "to": qs})
                    tr["qty_str"], tr["qty"] = qs, float(qs)
                else:
                    self._fail(tr, old["price"], "QTY_RESYNC_FAILED", "stop miktarı yeni pozisyon miktarına uyarlanamadı")
                tr["protection"] = _prot_state(tr)
                changed = True
            if now_ms() - self._verify_ms.get(tr["trade_id"], 0) >= VERIFY_EVERY_MS:
                self._verify_ms[tr["trade_id"]] = now_ms()
                changed |= self._check_protection(cl, tr, f)
            if now_ms() - (tr.get("funding_checked_ms") or 0) >= FUNDING_EVERY_MS:
                self._refresh_funding(cl, tr)
                changed = True
            if changed:
                self._save_trade(tr)

    def _settle_flat(self, cl, tr, keep_reason=False):
        """The demo position of an OPEN trade is flat on Binance (stop / target / manual close there): find why, take
        this trade's exit fills and finish it.  keep_reason (T10, restart of a CLOSING trade): a reason already
        recorded for the close stays unless a protective order is seen triggered."""
        why = "EXCHANGE_EXIT"
        for k, lab in (("stop", "STOP"), ("target", "TARGET")):
            x = tr.get(k)
            if not x:
                continue
            try:
                q = cl.get("/fapi/v1/algoOrder", {"clientAlgoId": x["client_id"]}, signed=True)
                x["status"] = q.get("algoStatus")
                if q.get("algoStatus") in ("TRIGGERED", "FINISHED"):
                    why = ("TRAILING_STOP" if x.get("source") == "TRAILING_STOP" else lab)
            except LinkError as e:
                self._log("QUERY_FAILED", str(e), symbol=tr["symbol"], client_id=x["client_id"])
        if not (keep_reason and why == "EXCHANGE_EXIT" and tr.get("exit_reason")):
            tr["exit_reason"] = why
        tr["fills"] += self._exit_fills(cl, tr)
        self._finish(cl, tr, tr["exit_reason"], None)

    # ------------------------------------------------------------------ commission: late / unreadable fills
    FEE_STATES_OPEN = ("UNKNOWN", "INCOMPLETE", "NO_FILLS")
    REFILL_EVERY_MS = 60_000
    REFILL_TRIES = 10
    REFILL_MAX_AGE_MS = 2 * 86_400_000

    def _refill_wanted(self, tr) -> bool:
        if tr.get("test"):
            return False
        ent = tr.get("state") in ("OPEN", "CLOSING", "CLOSED") and tr.get("entry_order_id") is not None and \
            tr.get("entry_commission_status") in self.FEE_STATES_OPEN
        ext = tr.get("state") == "CLOSED" and tr.get("exit_commission_status") in self.FEE_STATES_OPEN
        if not (ent or ext):
            return False
        rf = tr.get("fee_refetch") or {}
        t = now_ms()
        return rf.get("tries", 0) < self.REFILL_TRIES and t - rf.get("at_ms", 0) >= self.REFILL_EVERY_MS and \
            t - (tr.get("created_ms") or t) <= self.REFILL_MAX_AGE_MS

    def refill_due(self) -> bool:
        return any(self._refill_wanted(tr) for tr in list(self.trades.values()))

    @_serialized
    def refill(self):
        """Fills that were not readable yet (Binance lists a fill a moment after the order) or could not be read:
        read again and recompute the commission - until it adds up to the filled quantity (status stays visible)."""
        cl = None
        for tr in list(self.trades.values()):
            if not self._refill_wanted(tr):
                continue
            cl = cl or self.client()
            rf = tr.setdefault("fee_refetch", {"tries": 0})
            rf["tries"] = rf.get("tries", 0) + 1
            rf["at_ms"] = now_ms()
            if tr.get("entry_commission_status") in self.FEE_STATES_OPEN and tr.get("entry_order_id") is not None:
                rows = self._trades_of(cl, tr["symbol"], tr["entry_order_id"], "ENTRY")
                if not any(x.get("qty") is None and x.get("commission") is None for x in rows):
                    tr["fills"] = [x for x in tr.get("fills") or [] if x.get("role") != "ENTRY"] + rows
                tr["entry_commission_usdt"], tr["entry_commission_status"] = _commission(
                    tr["fills"], "ENTRY", tr.get("entry_qty"))
            if tr.get("state") == "CLOSED" and tr.get("exit_commission_status") in self.FEE_STATES_OPEN:
                tr["fills"] = [x for x in tr.get("fills") or [] if not (x.get("role") == "EXIT" and x.get("qty") is None)]
                tr["fills"] += self._exit_fills(cl, tr)
                ex = [x for x in tr["fills"] if x.get("role") == "EXIT" and x.get("qty")]
                tr["exit_commission_usdt"], tr["exit_commission_status"] = _commission(tr["fills"], "EXIT", tr.get("entry_qty"))
                if ex:
                    tr.update(exit_qty=sum(x["qty"] for x in ex), exit_avg=tr.get("exit_avg") or _vwap(tr["fills"], "EXIT"),
                              realized_pnl_binance=sum(x.get("realized_pnl") or 0 for x in ex))
            rf["last"] = {"entry": tr.get("entry_commission_status"), "exit": tr.get("exit_commission_status")}
            self._save_trade(tr)

    # ------------------------------------------------------------------ commission rates (estimates)
    def taker_rate(self, sym):
        """This account's taker commission for `sym` (fraction) or None (unknown -> the caller uses the configured
        rate).  Read from Binance, refreshed every 6 h."""
        return self.fees.taker(sym)

    def fee_rate_symbols(self) -> list[str]:
        syms = set()
        fn = self.fee_symbols
        if fn is not None:
            try:
                syms.update(fn() or [])
            except Exception:                                      # noqa: BLE001 - optional source
                pass
        syms.update(t["symbol"] for t in self.trades.values() if t.get("state") in ("OPEN", "CLOSING", "SENDING"))
        return sorted(s for s in syms if s)

    def fees_due(self) -> bool:
        return bool(self.fees.due(self.fee_rate_symbols()))

    def refresh_fees(self, limit=6):
        """GET /fapi/v1/commissionRate for a few symbols whose rate is missing or older than 6 h (weight 20 each)."""
        cl = self.client()
        for sym in self.fees.due(self.fee_rate_symbols())[:limit]:
            try:
                self.fees.put_response(sym, cl.get("/fapi/v1/commissionRate", {"symbol": sym}, signed=True))
            except LinkError as e:
                self.fees.error(sym, str(e))
                self._log("FEE_RATE_FAILED", str(e)[:160], symbol=sym)

    def _check_protection(self, cl, tr, f) -> bool:
        """The position must have a stop that Binance reports OPEN.  If not: shown UNPROTECTED (new entries stop) and
        re-placed with the same working stop path at the last verified level; failure stays visible."""
        x = tr.get("stop")
        prev = (tr.get("protection") or {}).get("state")
        if x:
            ok, stt, err = self._verify_algo(cl, x["client_id"], tries=2)
            if stt:
                x["status"] = stt
            if ok:
                x["last_verified_ms"] = now_ms()          # re-check time; verified_ms keeps the first confirmation
                if not x.get("verified_ms"):
                    x["verified_ms"] = x["last_verified_ms"]
                    x.setdefault("first_verified_ms", x["last_verified_ms"])
                    _tl_stop_active(tr, x)                # T09: stop verified later -> active time (new records only)
                tr["protection"] = _prot_state(tr)
                return prev != "PROTECTED"
            if stt in ("TRIGGERED", "FINISHED"):
                return False                                   # exit in progress; the next poll sees the flat position
            if stt not in RESTORE_STOP_STATES:
                # OPT-004 T10: unreadable (stt None) or an in-between state (CANCELING / TRIGGERING ...): the stop may
                # still be open, so NOTHING is placed (no second stop); shown UNVERIFIED (blocks entries), retried
                tr["protection"] = {"state": "UNVERIFIED", "since_ms": (tr.get("protection") or {}).get("since_ms")
                                    if prev == "UNVERIFIED" else now_ms(),
                                    "detail": f"stop durumu okunamadı / belirsiz (durum: {stt}, {err or '-'}); "
                                              "yeni stop konmadı"}
                if prev != "UNVERIFIED":
                    tr["alarms"].append({"at_ms": now_ms(), "what": "STOP_UNVERIFIED", "detail": x["client_id"]})
                return True
        tr["protection"] = {"state": "UNPROTECTED", "since_ms": (tr.get("protection") or {}).get("since_ms") if prev ==
                            "UNPROTECTED" else now_ms(), "detail": f"Binance'te açık koruyucu stop yok (durum: "
                            f"{(x or {}).get('status')})"}
        if f is None:
            try:
                f = self.filters(cl, tr["symbol"])
            except LinkError:
                return True
        level = (x or {}).get("price") or tr.get("initial_stop") or tr.get("stop_planned")
        if level is None:
            return True
        ver = self.next_stop_version(tr)
        new = self._protect(cl, tr, "STOP", level, f, ver, tr.get("exchange_qty_str"))
        if new is not None and not new.get("verified_ms"):
            self._withdraw(cl, tr, new)
        if new is not None and new.get("verified_ms"):
            new["source"], new["meta"] = (x or {}).get("source"), {"kind": "PROTECTION_RESTORED"}
            if x:
                self._retire_stop(cl, tr, x)
            tr["stop"] = new
            _tl_stop_active(tr, new)                      # T09: first active time if the initial stop never got one
            tr["protection"] = _prot_state(tr)
            tr["alarms"].append({"at_ms": now_ms(), "what": "PROTECTION_RESTORED", "detail": new["price"]})
            tr.pop("protect_restore_fail_streak", None)
        else:
            tr["alarms"].append({"at_ms": now_ms(), "what": "PROTECTION_NOT_RESTORED",
                                 "detail": str((self.last_reject or {}).get("detail") if getattr(self, "last_reject", None)
                                               else "doğrulanamadı")[:200]})
            if (self.last_reject or {}).get("code") == STOP_PRICE_INVALID:
                # the planned level is on the wrong side of the current market RIGHT NOW: could be a brief wick
                # (a retry a minute later, at the next VERIFY_EVERY_MS, may well succeed at the SAME price once it
                # moves back - see test_missing_protective_stop_blocks_entries_and_is_restored_with_the_same_path),
                # so a single rejection is not escalated.  But if it keeps failing for the SAME reason across
                # several consecutive re-verifies in a row, the price is not coming back (22.12-23 INITUSDT: 126
                # identical PROTECTION_NOT_RESTORED over 2h16m, closed by hand only when a human noticed) - the risk
                # rules never widen a stop past its planned level (see _protect: "never more risk than planned"),
                # so once that level can no longer be honored the only safe option left is the same one a failed
                # INITIAL stop placement already takes in _after_entry_order: close now.
                streak = tr.get("protect_restore_fail_streak", 0) + 1
                tr["protect_restore_fail_streak"] = streak
                if streak >= PROTECT_RESTORE_FAIL_STREAK_MAX:
                    tr["alarms"].append({"at_ms": now_ms(), "what": "PROTECTION_FAILED_CLOSING",
                                         "detail": f"stop fiyatı {streak} ardışık denemede piyasaya göre geçersiz "
                                                   "kaldı; pozisyon acil kapatılıyor"})
                    self._close(cl, tr, "PROTECTION_FAILED_REPEATED")
            else:
                tr.pop("protect_restore_fail_streak", None)
        return True

    @_serialized
    def reconcile(self, after_reconnect=False):
        """After a restart: Binance positions / protective orders vs the app records.  Nothing is invented: an
        unknown Binance position is shown (new entries stop); a trade left SENDING is resolved by its client id.
        after_reconnect (ADIM4): the process kept running, the worker may be sending an entry right now - a SENDING
        trade belongs to the worker and is neither queried nor resolved here; its symbol counts as known."""
        t0 = now_ms()                      # taken first: a stream reconnect during this run stays "pending"
        cl = self.client()
        allp = self._positions_all(cl)
        notes = []
        for tr in list(self.trades.values()):
            if after_reconnect:
                break
            if tr["state"] == "CLOSING":
                # OPT-004 T10: the process stopped while a close was in flight.  Nothing is resent.
                row = allp.get(tr["symbol"]) or {"amount": 0.0}
                if abs(row["amount"]) <= 0:
                    self._settle_flat(cl, tr, keep_reason=True)
                    notes.append(f"{tr['symbol']}: yeniden başlatmada KAPANIYOR işlemi Binance'te kapalı bulundu, kapatıldı")
                else:
                    tr["state"] = "OPEN"
                    tr["alarms"].append({"at_ms": now_ms(), "what": "CLOSE_INTERRUPTED",
                                         "detail": f"kapanış yarım kaldı, pozisyon açık ({row['amount']}); kapanış "
                                                   "yeniden gönderilmedi, koruma yeniden doğrulanacak"})
                    self._verify_ms[tr["trade_id"]] = 0
                    self._save_trade(tr)
                    notes.append(f"{tr['symbol']}: KAPANIYOR işlemi yeniden başlatmada hâlâ açık; AÇIK'a döndürüldü "
                                 "(CLOSE_INTERRUPTED), kapanış yeniden gönderilmedi")
                continue
            if tr["state"] == "SENDING" and tr.get("entry_client_id"):
                try:
                    o = cl.get("/fapi/v1/order", {"symbol": tr["symbol"], "origClientOrderId": tr["entry_client_id"]},
                               signed=True)
                    f = self.filters(cl, tr["symbol"])
                    self._after_entry_order(cl, tr, o, f, {"target_price": tr.get("target_price_planned"),
                                                           "target_r": tr.get("target_r")}, tr["stop_planned"])
                    notes.append(f"{tr['symbol']}: yeniden başlatmada gönderilmiş giriş bulundu ve uzlaştırıldı")
                except LinkError as e:
                    if e.code in QUERY_ABSENT_CODES:
                        tr.update(state="NOT_OPENED", entry_result="ABSENT_AFTER_RESTART")
                        self._save_trade(tr)
                    else:
                        notes.append(f"{tr['symbol']}: giriş durumu okunamadı ({e})")
                        raise
        mine = {t["symbol"] for t in list(self.trades.values())
                if t["state"] in (("OPEN", "CLOSING", "SENDING") if after_reconnect else ("OPEN", "CLOSING"))
                and not self._stale_sending(t)}
        self.unknown_positions = {s: r["amount"] for s, r in allp.items() if abs(r["amount"]) > 0 and s not in mine}
        for s, a in self.unknown_positions.items():
            notes.append(f"{s}: Binance Demo'da uygulamanın bilmediği pozisyon ({a}); yeni girişler durdu")
        for tr in list(self.trades.values()):
            if tr["state"] == "OPEN":
                self._verify_ms[tr["trade_id"]] = 0                 # verify protection at the next poll
        if not after_reconnect:
            # OPT-004 T10: ONE read-only look at the open conditional orders.  Memobot leftovers (ORPHAN) are only
            # reported + block new entries (PROTECTIVE_CLEANUP_PENDING); nothing is cancelled here.
            try:
                rows = cl.get("/fapi/v1/openAlgoOrders", {"algoType": "CONDITIONAL"}, signed=True) or []
                orph = {x["client_id"]: x["symbol"] for x in self._classify_open_algo(rows) if x["class"] == "ORPHAN"}
                self.reconcile_orphans = orph
                for cid, s in sorted(orph.items()):
                    notes.append(f"{s}: kayıtlarda güncel olmayan Memobot koruyucu emri açık ({cid}); yeni girişler "
                                 "durdu, iptal edilmedi (Orphan taraması + kullanıcı onayı gerekir)")
            except LinkError as e:
                notes.append(f"açık koşullu emirler okunamadı ({str(e)[:120]}); kalıntı kontrolü yapılamadı")
        self.reconciled_ms = t0
        for n in notes:
            self.reconcile_notes.append({"at_ms": now_ms(), "note": n})
            self._log("RECONCILE", n)
        self.poll()

    # ------------------------------------------------------------------ left-over protective orders
    def _classify_open_algo(self, rows):
        """Which open conditional orders on the demo account are Memobot leftovers.  Only ids Memobot itself creates
        (mbs... stop, mbt... target) can be ORPHAN; anything else (your own orders) is FOREIGN and never touched.
        A Memobot order is in use only if it is the CURRENT stop / target of an OPEN demo trade."""
        live = {}
        for tr in self.trades.values():
            if tr.get("state") in ("OPEN", "CLOSING", "SENDING"):
                for k in ("stop", "target"):
                    x = tr.get(k)
                    if x and x.get("client_id"):
                        live[x["client_id"]] = tr["trade_id"]
        owner = {}
        for tr in self.trades.values():
            for x in [tr.get("stop"), tr.get("target")] + list(tr.get("stop_history") or []):
                if x and x.get("client_id"):
                    owner.setdefault(x["client_id"], tr)
            for c in tr.get("placed_protective") or []:
                owner.setdefault(c, tr)
        open_syms = {t["symbol"] for t in self.trades.values() if t.get("state") in ("OPEN", "CLOSING", "SENDING")}
        out = []
        for o in rows or []:
            cid = str(o.get("clientAlgoId") or "")
            mine = cid.startswith(("mbs", "mbt"))
            tr = owner.get(cid)
            if not mine:
                cls, why = "FOREIGN", "Memobot'un oluşturmadığı emir (dokunulmaz)"
            elif cid in live:
                cls, why = "IN_USE", f"açık işlemin güncel koruyucu emri ({live[cid]})"
            elif tr is not None:
                cls, why = "ORPHAN", (f"işlem {tr['trade_id']} {tr.get('state')}: bu emir artık güncel stop/hedef değil")
            else:
                cls, why = "ORPHAN", "Memobot kimliği taşıyor ama bu kurulumun kayıtlarında yok (eski kurulum / kayıt kaybı)"
            out.append({"client_id": cid, "algo_id": o.get("algoId"), "symbol": o.get("symbol"), "side": o.get("side"),
                        "type": o.get("orderType") or o.get("type"), "trigger_price": o.get("triggerPrice"),
                        "quantity": o.get("quantity"), "reduce_only": o.get("reduceOnly"), "status": o.get("algoStatus"),
                        "created_ms": o.get("createTime"), "class": cls, "why": why,
                        "symbol_has_open_trade": o.get("symbol") in open_syms,
                        "trade_id": tr["trade_id"] if tr is not None else None})
        return out

    def _clear_cleanup_pending(self, cid):
        """T10: `cid` is confirmed not open any more: drop it from the cleanup lists that block new entries."""
        self.reconcile_orphans.pop(cid, None)
        for t in self.trades.values():
            cu = t.get("cleanup")
            if t.get("state") == "CLOSED" and cu and cid in (cu.get("still_open") or []):
                cu["still_open"] = [c for c in cu["still_open"] if c != cid]
                cu["verified"] = not cu["still_open"]
                cu.setdefault("cleared", []).append({"client_id": cid, "at_ms": now_ms()})
                self._save_trade(t)

    def cleanup_pending_ids(self) -> set:
        """Client ids that currently hold PROTECTIVE_CLEANUP_PENDING (restart orphans + closed-trade leftovers)."""
        ids = set(self.reconcile_orphans)
        for t in list(self.trades.values()):
            if t.get("state") == "CLOSED":
                ids |= set((t.get("cleanup") or {}).get("still_open") or [])
        return ids

    def _clear_closed_cleanup(self, rows):
        """A pending-cleanup id that a FRESH openAlgoOrders read no longer lists is gone on Binance (cancelled,
        triggered or expired): the block it held is lifted.  Ids still listed keep blocking - nothing is cancelled."""
        open_ids = {str(o.get("clientAlgoId") or "") for o in rows or []}
        gone = sorted(self.cleanup_pending_ids() - open_ids)
        for cid in gone:
            self._clear_cleanup_pending(cid)
        if gone:
            self._log("CLEANUP_CLEARED", f"Binance'te artık açık olmayan koruyucu emir(ler) kalıntı listesinden "
                                         f"düşürüldü: {', '.join(gone)}")
        return gone

    def cleanup_recheck_due(self) -> bool:
        return bool(self.cleanup_pending_ids()) and now_ms() - getattr(self, "_cleanup_check_ms", 0) > 60_000

    @_serialized
    def cleanup_recheck(self):
        """Poller: re-read the open conditional orders (read-only) while a cleanup block exists, at most once a
        minute, so a leftover that is already gone on Binance does not stop new entries until a restart."""
        self._cleanup_check_ms = now_ms()
        rows = self.client().get("/fapi/v1/openAlgoOrders", {"algoType": "CONDITIONAL"}, signed=True) or []
        return self._clear_closed_cleanup(rows)

    @_serialized
    def orphan_scan(self):
        """READ-ONLY: GET /fapi/v1/openAlgoOrders (all symbols) on the DEMO account and classify.  Sends no order."""
        if self.link.environment != "TESTNET":
            return 409, {"error": "çalışma ortamı TESTNET değil"}
        cl = self.client()
        try:
            rows = cl.get("/fapi/v1/openAlgoOrders", {"algoType": "CONDITIONAL"}, signed=True) or []
        except LinkError as e:
            return 502, {"error": f"açık koşullu emirler okunamadı: {e}"}
        self._clear_closed_cleanup(rows)
        items = self._classify_open_algo(rows)
        scan = {"at_ms": now_ms(), "scan_id": sha("orph", now_ms(), len(items))[:16], "items": items,
                "counts": {k: sum(1 for x in items if x["class"] == k) for k in ("ORPHAN", "IN_USE", "FOREIGN")}}
        self.orphan_scans.append(scan)
        self._log("ORPHAN_SCAN", f"{scan['counts']}")
        return 200, scan

    @_serialized
    def orphan_cancel(self, scan_id, client_ids, confirm):
        """User-confirmed: cancel the listed ids that a FRESH scan still classifies ORPHAN.  IN_USE / FOREIGN ids,
        or ids no longer open, are skipped (never cancelled)."""
        if confirm is not True:
            return 400, {"error": "confirm: true gerekli (kullanıcı onayı olmadan iptal edilmez)"}
        if self.link.environment != "TESTNET":
            return 409, {"error": "çalışma ortamı TESTNET değil"}
        if not any(x["scan_id"] == scan_id for x in self.orphan_scans):
            return 409, {"error": "tarama bulunamadı; önce yeniden tara"}
        cl = self.client()
        try:
            rows = cl.get("/fapi/v1/openAlgoOrders", {"algoType": "CONDITIONAL"}, signed=True) or []
        except LinkError as e:
            return 502, {"error": f"açık koşullu emirler okunamadı: {e}"}
        now = {x["client_id"]: x for x in self._classify_open_algo(rows)}
        res = []
        for cid in client_ids or []:
            x = now.get(cid)
            if x is None:
                res.append({"client_id": cid, "result": "SKIPPED", "detail": "artık açık değil"})
                self._clear_cleanup_pending(cid)             # confirmed not open on a fresh read
                continue
            if x["class"] != "ORPHAN":
                res.append({"client_id": cid, "result": "SKIPPED", "detail": f"sınıf {x['class']}: iptal edilmez"})
                continue
            ok = self._cancel_algo(cl, x["symbol"], cid)
            okv, stt, _ = self._verify_algo(cl, cid, want=("CANCELED", "TRIGGERED", "FINISHED", "EXPIRED", "REJECTED"), tries=2)
            res.append({"client_id": cid, "symbol": x["symbol"], "result": "CANCELED" if (ok or okv or stt == "NOT_FOUND") else "FAILED",
                        "status": stt})
            if okv or stt == "NOT_FOUND":
                self._clear_cleanup_pending(cid)             # T10: only ids CONFIRMED gone leave the blocker
            tr = next((t for t in self.trades.values() if t["trade_id"] == x.get("trade_id")), None)
            if tr is not None:
                for h in [tr.get("stop"), tr.get("target")] + list(tr.get("stop_history") or []):
                    if h and h.get("client_id") == cid:
                        h["status"] = stt or h.get("status")
                self._save_trade(tr)
        self._log("ORPHAN_CANCEL", f"{sum(1 for r in res if r['result'] == 'CANCELED')} iptal, "
                                   f"{sum(1 for r in res if r['result'] != 'CANCELED')} atlandı/başarısız")
        return 200, {"results": res}

    # ------------------------------------------------------------------ user actions (TESTNET only)
    @_serialized
    def manual_close(self, trade_id):
        tr = self.trades.get(trade_id)
        if tr is None or tr["state"] != "OPEN":
            return 404, {"error": "açık demo işlemi bulunamadı"}
        if self.link.environment != "TESTNET":
            return 409, {"error": "çalışma ortamı TESTNET değil"}
        tr["exit_reason"] = "MANUAL_CLOSE"
        cl = self.client()
        self._close(cl, tr, "MANUAL_CLOSE")
        self._save_trade(tr)
        return 200, {"ok": True, "trade": tr}

    @_serialized
    def align_symbol(self, symbol, confirm):
        """User-approved only: set the demo symbol's margin type / leverage to the Risk Manager's settings."""
        if confirm is not True:
            return 400, {"error": "confirm: true gerekli (kullanıcı onayı olmadan değiştirilmez)"}
        if self.link.environment != "TESTNET":
            return 409, {"error": "çalışma ortamı TESTNET değil"}
        cl = self.client()
        ok, out = self._align(cl, symbol)
        self._log("ALIGN", "; ".join(out), symbol=symbol)
        return 200, {"ok": ok, "result": out}

    def _align(self, cl, symbol):
        """POST /fapi/v1/marginType + /fapi/v1/leverage on the DEMO host only (client is host-locked)."""
        want_mt = str(getattr(self.risk_cfg, "margin_mode", "ISOLATED")).upper()
        want_mt = {"CROSS": "CROSSED"}.get(want_mt, want_mt)
        want_lev = int(float(self.want_leverage()))
        out, ok = [], True
        try:
            cl.post("/fapi/v1/marginType", {"symbol": symbol, "marginType": want_mt})
            out.append(f"marjin tipi {want_mt}")
        except LinkError as e:
            if e.code == -4046:
                out.append(f"marjin tipi zaten {want_mt}")
            else:
                ok = False
                out.append(f"marjin tipi değiştirilemedi: {e}")
        try:
            cl.post("/fapi/v1/leverage", {"symbol": symbol, "leverage": want_lev})
            out.append(f"kaldıraç {want_lev}x")
        except LinkError as e:
            ok = False
            out.append(f"kaldıraç değiştirilemedi: {e}")
        return ok, out

    # ------------------------------------------------------------------ controlled test order
    def test_plan(self, symbol, kind):
        try:
            return self._test_plan(symbol, kind)
        except LinkError as e:
            self._log("TEST_PLAN_FAILED", str(e), symbol=symbol, binance_code=e.code)
            raise

    def group_test_plan(self, symbols, limits=None, params=None):
        """OPT-003.1 C8 Demo grup emir testi: planı gösterir, hiçbir şey göndermez.  İki bacaklı (biri LONG biri SHORT)
        en küçük izinli büyüklükte bir PAIR grubu; onaylanırsa gerçek GroupExecutor + DemoGroupAdapter üzerinden
        gönderilir, bacak başına felaket stopu doğrulanır ve grup reduce-only kapatılır."""
        try:
            return self._group_test_plan(symbols, limits, params)
        except LinkError as e:
            self._log("GROUP_TEST_PLAN_FAILED", str(e), symbol=None, binance_code=e.code)
            raise

    def _group_test_plan(self, symbols, limits=None, params=None):
        from execution_agent.group_engine import validate_signal
        if self.link.environment != "TESTNET":
            return 409, {"error": "grup testi yalnızca TESTNET/DEMO ortamında"}
        syms = [s.strip().upper() for s in (symbols or []) if s and s.strip()]
        if len(syms) != 2 or syms[0] == syms[1]:
            return 400, {"error": "iki ayrı sembol gerekli (PAIR)"}
        bl = self.base_blockers()
        if bl:
            return 409, {"error": "demo bağlantısı hazır değil: " + ", ".join(bl)}
        cl = self.client()
        legs, total_risk, total_notional = [], 0.0, 0.0
        for i, sym in enumerate(syms):
            f = self.filters(cl, sym)
            if f is None or f["missing"]:
                return 409, {"error": f"{sym} demo exchangeInfo filtreleri eksik/yok"}
            mark = float(cl.get("/fapi/v1/premiumIndex", {"symbol": sym}).get("markPrice") or 0)
            if not mark:
                return 409, {"error": f"{sym} demo mark fiyatı okunamadı"}
            q = round_step(max(_d(f["market_min_qty"]),
                               round_step(float(_d(f["min_notional"]) * Decimal("1.1")) / mark, f["market_step"], "up")),
                           f["market_step"], "up")
            side = "BUY" if i == 0 else "SELL"                 # bir bacak LONG, bir bacak SHORT (hedge gibi)
            stop = float(round_step(mark * (0.97 if side == "BUY" else 1.03), f["tick"],
                                    "down" if side == "BUY" else "up"))
            qf = float(q)
            legs.append({"symbol": sym, "side": side, "requested_quantity": qf, "target_notional": qf * mark,
                         "expected_entry_price": mark, "catastrophic_stop": stop,
                         "expected_cost": qf * mark * 0.0005, "client_order_id": None,
                         "execution_cycle_id": None, "min_qty": float(_d(f["market_min_qty"]))})
            total_risk += abs(mark - stop) * qf
            total_notional += qf * mark
        gid = "gtest-" + sha("grouptest", syms, now_ms())[:12]
        for lg in legs:
            lg["client_order_id"] = "mbg" + sha(gid, lg["symbol"])[:21]
            lg["execution_cycle_id"] = gid + "-c1"
        sig = {"group_id": gid, "strategy_id": "GROUP_TEST", "strategy_version": "group-test-1",
               "signal_id": gid, "model_versions": {}, "legs": legs,
               "target_weights": {legs[0]["symbol"]: 0.5, legs[1]["symbol"]: -0.5}, "hedge_ratio": 1.0,
               "group_risk_budget": round(total_risk * 1.2 + 0.5, 4),
               "expected_group_cost": round(sum(lg["expected_cost"] for lg in legs), 4),
               "required_margin": round(total_notional, 4), "required_position_slots": 2,
               "maximum_execution_delay": 3000, "execution_constraints": {},
               "recovery_policy": "CLOSE_REDUCE_ONLY"}
        errs = validate_signal(sig)
        if errs:
            return 409, {"error": "test sinyali geçersiz: " + "; ".join(errs)}
        plan = {"kind": "GROUP_PAIR", "plan_id": sha(sig, now_ms())[:16], "symbols": syms,
                "legs": [{k: lg[k] for k in ("symbol", "side", "requested_quantity", "target_notional",
                                             "expected_entry_price", "catastrophic_stop")} for lg in legs],
                "group_risk_budget": sig["group_risk_budget"], "required_margin": sig["required_margin"],
                "label": "TESTNET/DEMO — gerçek bakiye veya gerçek emir değildir",
                "steps": ["haber politikası + Risk Ajanı rezervasyonu (limitler, giriş korumaları) + kill-switch",
                          "iki bacağı MARKET ile aç (gerçek adaptör, aynı emir yolu)",
                          "her bacağa reduce-only STOP_MARKET koruyucu emir koy ve açık olduğunu doğrula",
                          "grup durumunu ve hedge hatasını oku",
                          "grubu reduce-only MARKET ile kapat", "iki pozisyonun da sıfır olduğunu doğrula"],
                "warning": "Demo hesabında iki küçük pozisyon açılıp kapatılır; demo komisyonu oluşur. "
                           "Bu test strateji kapısını (multileg.enabled) atlar ama Haber, Risk Ajanı ve kill-switch "
                           "kontrollerinden geçer; reddedilirse hiçbir emir gönderilmez. Stratejiler açılmaz."}
        self.pending_group_test = {**plan, "sig": sig, "limits": limits, "params": params, "created_ms": now_ms()}
        return 200, plan

    @_serialized
    def group_test_run(self, plan_id, confirm):
        """Planı onaylanmış grup testini çalıştırır.  Her adım kaydedilir; hata olsa bile pozisyon bırakılmaz."""
        p = self.pending_group_test
        if confirm is not True or p is None or plan_id != p["plan_id"] or now_ms() - p["created_ms"] > 120_000:
            return 400, {"error": "önce plan gösterilip onaylanmalı (plan 2 dakika geçerli)"}
        self.pending_group_test = None
        res = {"plan": {k: v for k, v in p.items() if k not in ("sig", "limits", "params")}, "steps": [],
               "at_ms": now_ms()}

        def step(name, ok, detail):
            res["steps"].append({"step": name, "ok": bool(ok), "detail": str(detail)[:300]})
            return ok

        g = self.group_engine(params=p["params"])    # book = Risk Agent (news -> risk -> kill-switch)
        gid = p["sig"]["group_id"]
        grp = None
        try:
            grp = g.submit_group(p["sig"])
            step("grup gönderildi", grp.state not in ("FAILED",), f"durum {grp.state}")
            v = grp.view()
            for lg in v.get("legs", []):
                step(f"bacak {lg.get('symbol')} dolum", (lg.get("filled_qty") or 0) > 0,
                     f"istenen {lg.get('requested_quantity')} · dolan {lg.get('filled_qty')} · "
                     f"ort fiyat {lg.get('avg_price')}")
                step(f"bacak {lg.get('symbol')} koruyucu emir", lg.get("stop_status") in ("NEW", "PLACED"),
                     f"durum {lg.get('stop_status')}")
            step("hedge durumu", True, f"{v.get('hedge_state')} · hata {v.get('hedge_error_pct')}")
        except Exception as e:                                    # noqa: BLE001 - kaydedilir, sessiz kalmaz
            step("hata", False, f"{type(e).__name__}: {e}")
        finally:
            try:                                                  # temizlik: asla test pozisyonu bırakma
                out = g.exit_group(gid, reason="GROUP_TEST_CLEANUP")
                step("grup kapatıldı", True, f"{out}")
            except Exception as e:                                # noqa: BLE001
                step("temizlik", False, f"grup kapatılamadı — Binance demo ekranından kontrol edin: {e}")
            try:
                pos = self._group_adapter.positions()
                left = {s: a for s, a in pos.items() if s in p["symbols"] and abs(a) > 0}
                step("pozisyonlar sıfır", not left, f"kalan {left}" if left else "iki sembol de sıfır")
            except Exception as e:                                # noqa: BLE001
                step("pozisyon doğrulaması", False, f"{type(e).__name__}: {e}")
        res["ok"] = all(s["ok"] for s in res["steps"]) and bool(res["steps"])
        res["group"] = grp.view() if grp is not None else None
        self._log("GROUP_TEST", f"{gid}: {'başarılı' if res['ok'] else 'başarısız'}", symbol=None)
        self._rec("tn_group_test", {"record_id": sha("grouptest", p["plan_id"])[:24], **res})
        return 200, res

    def _test_plan(self, symbol, kind):
        if self.link.environment != "TESTNET":
            return 409, {"error": "test emri yalnızca TESTNET/DEMO ortamında"}
        if kind not in ("LIMIT_CANCEL", "ROUND_TRIP"):
            return 400, {"error": "tür LIMIT_CANCEL veya ROUND_TRIP olmalı"}
        cl = self.client()
        f = self.filters(cl, symbol)
        if f is None or f["missing"]:
            return 409, {"error": f"{symbol} demo exchangeInfo filtreleri eksik/yok"}
        mark = float(cl.get("/fapi/v1/premiumIndex", {"symbol": symbol}).get("markPrice") or 0)
        if not mark:
            return 409, {"error": "demo mark fiyatı okunamadı"}
        if kind == "LIMIT_CANCEL":
            price = round_step(mark * 0.95, f["tick"], "down")
            q = max(_d(f["min_qty"]), round_step(float(_d(f["min_notional"]) * Decimal("1.1")) / float(price), f["step"], "up"))
            q = round_step(q, f["step"], "up")
            plan = {"symbol": symbol, "kind": kind, "side": "BUY", "type": "LIMIT", "time_in_force": "GTC",
                    "quantity": fmt(q), "price": fmt(price), "mark": mark,
                    "steps": ["LIMIT emir oluştur (piyasanın %5 altında, dolmaması beklenir)", "durumunu sorgula",
                              "iptal et", "iptal durumunu sorgula"]}
        else:
            q = max(_d(f["market_min_qty"]), round_step(float(_d(f["min_notional"]) * Decimal("1.1")) / mark, f["market_step"], "up"))
            q = round_step(q, f["market_step"], "up")
            stop = round_step(mark * 0.97, f["tick"], "down")
            plan = {"symbol": symbol, "kind": kind, "side": "BUY", "type": "MARKET", "quantity": fmt(q), "mark": mark,
                    "stop_trigger": fmt(stop),
                    "steps": ["MARKET ile küçük LONG aç", "durumunu ve dolumu sorgula",
                              "reduce-only STOP_MARKET koruyucu emir (algo) oluştur", "koruyucu emri sorgula",
                              "koruyucu emri iptal et", "reduce-only MARKET ile kapat", "pozisyonun sıfır olduğunu doğrula"],
                    "warning": "Demo hesabında küçük bir pozisyon açılıp kapatılır; demo ücreti oluşur."}
        plan["plan_id"] = sha(plan, now_ms())[:16]
        plan["label"] = "TESTNET/DEMO — gerçek bakiye veya gerçek emir değildir"
        self.pending_test = {**plan, "created_ms": now_ms()}
        return 200, plan

    @_serialized
    def test_run(self, plan_id, confirm):
        p = self.pending_test
        if confirm is not True or p is None or plan_id != p["plan_id"] or now_ms() - p["created_ms"] > 120_000:
            return 400, {"error": "önce plan gösterilip onaylanmalı (plan 2 dakika geçerli)"}
        if self.link.environment != "TESTNET":
            return 409, {"error": "çalışma ortamı TESTNET değil"}
        self.pending_test = None
        res = {"plan": p, "steps": [], "at_ms": now_ms(), "host": None}

        def step(name, ok, detail):
            res["steps"].append({"step": name, "ok": ok, "detail": detail})
            return ok
        try:
            cl = self.client()
            res["host"] = cl.host
            self._test_steps(cl, p, step)
        except LinkError as e:
            step("hata", False, f"{e}" + (f" (Binance kodu {e.code})" if e.code is not None else ""))
            self._log("TEST_FAILED", str(e), symbol=p["symbol"], binance_code=e.code)
            if p["kind"] == "ROUND_TRIP" and res["host"]:          # never leave a test position behind
                try:
                    cl2 = self.client()
                    if self.symbol_state(cl2, p["symbol"])["amount"]:
                        # 24.12.2026: created_ms required - see the matching note at the other ROUND_TRIP _close()
                        # call below; this dict is built independently (the try-block above may have failed before
                        # `tr` existed) so it needs its own created_ms, not just the one on `tr`.
                        self._close(cl2, {"trade_id": "test-" + p["plan_id"], "symbol": p["symbol"], "direction": "LONG",
                                          "qty_str": p["quantity"], "state": "OPEN", "fills": [], "alarms": [],
                                          "created_ms": now_ms()}, "TEST")
                        step("temizlik: test pozisyonu kapatıldı", True, "")
                except LinkError as e2:
                    step("temizlik", False, f"test pozisyonu kapatılamadı — Binance demo ekranından kontrol edin: {e2}")
        res["ok"] = all(s["ok"] for s in res["steps"]) and bool(res["steps"])
        self.test_runs.append(res)
        self._rec("tn_test", {"record_id": sha("tntest", p["plan_id"])[:24], **res})
        return 200, res

    def _test_steps(self, cl, p, step):
        sym = p["symbol"]
        if p["kind"] == "LIMIT_CANCEL":
            cid = "mbt" + sha(p["plan_id"])[:20]
            st, r = self._place(cl, sym, {"symbol": sym, "side": "BUY", "type": "LIMIT", "timeInForce": "GTC",
                                          "quantity": p["quantity"], "price": p["price"], "newClientOrderId": cid}, cid)
            if step("oluştur", st in ("OK", "RECONCILED"), f"{st} · orderId {(r or {}).get('orderId') if isinstance(r, dict) else r}"):
                try:
                    q = cl.get("/fapi/v1/order", {"symbol": sym, "origClientOrderId": cid}, signed=True)
                    step("sorgula", True, f"durum {q.get('status')}")
                    c = cl.delete("/fapi/v1/order", {"symbol": sym, "origClientOrderId": cid})
                    step("iptal", True, f"durum {c.get('status')}")
                    q2 = cl.get("/fapi/v1/order", {"symbol": sym, "origClientOrderId": cid}, signed=True)
                    step("iptal doğrulama", q2.get("status") == "CANCELED", f"durum {q2.get('status')}")
                except LinkError as e:
                    step("sorgu/iptal", False, str(e))
        else:
            st0 = self.symbol_state(cl, sym)
            if st0["amount"]:
                step("ön kontrol", False, "bu sembolde demo pozisyonu var; tur testi yapılmadı")
            else:
                # 24.12.2026: created_ms must be set here - this dict is what _close() persists (via _save_trade)
                # into the same tn_trade ledger real entries use, both on the success path below (line ~2095) and
                # in the ROUND_TRIP failure cleanup above (~line 2046, via {**tr, ...}); missing it crashed every
                # later reconcile() for this trade with "int() argument ... not NoneType" (_exit_fills ->
                # _trades_of's startTime=int(opened_ms or created_ms)), which blocked EXCHANGE_RECONCILIATION_PENDING
                # from ever clearing.
                tr = {"trade_id": "test-" + p["plan_id"], "symbol": sym, "direction": "LONG", "qty_str": p["quantity"],
                      "created_ms": now_ms()}
                cid = "mbt" + sha(p["plan_id"], "o")[:20]
                st, r = self._place(cl, sym, {"symbol": sym, "side": "BUY", "type": "MARKET", "quantity": p["quantity"],
                                              "newClientOrderId": cid, "newOrderRespType": "RESULT"}, cid)
                if step("MARKET aç", st in ("OK", "RECONCILED"), st):
                    o = self._wait_filled(cl, sym, cid, r)
                    avg = float(o.get("avgPrice") or 0) or _vwap(self._trades_of(cl, sym, o.get("orderId"), "T"), "T")
                    step("dolum", float(o.get("executedQty") or 0) > 0,
                         f"{o.get('status')} · {o.get('executedQty')} @ {avg if avg else 'ortalama fiyat okunamadı'}")
                    f = self.filters(cl, sym)
                    pr = self._protect(cl, tr, "STOP", float(p["stop_trigger"]), f, 1)
                    if step("koruyucu stop (algo)", pr is not None, str(pr)):
                        try:
                            q = cl.get("/fapi/v1/algoOrder", {"clientAlgoId": pr["client_id"]}, signed=True)
                            step("koruyucu sorgula", True, f"algoStatus {q.get('algoStatus')}")
                        except LinkError as e:
                            step("koruyucu sorgula", False, str(e))
                        step("koruyucu iptal", self._cancel_algo(cl, sym, pr["client_id"]), "")
                    self._close(cl, {**tr, "state": "OPEN", "fills": [], "alarms": []}, "TEST")
                    st1 = self.symbol_state(cl, sym)
                    step("kapandı (pozisyon 0)", st1["amount"] == 0, f"pozisyon {st1['amount']}")

    # ------------------------------------------------------------------ view
    def view(self):
        tr = sorted(self.trades.values(), key=lambda x: x.get("created_ms") or 0, reverse=True)
        last = self.link.last_success_ms.get("TESTNET")
        mt = str(getattr(self.risk_cfg, "margin_mode", "ISOLATED")).upper()
        lev = self.want_leverage()
        return {"version": VERSION, "auto": self.auto, "auto_align": self.auto_align,
                "align_target": {"margin_type": {"CROSS": "CROSSED"}.get(mt, mt),
                                 "leverage": int(float(lev)) if lev is not None else None},
                "auto_checks": list(self.auto_checks)[-5:], "recheck_minutes": RECHECK_MS // 60_000,
                "check_max_age_hours": CHECK_MAX_AGE_MS // 3600_000,
                "check_expires_ms": (last + CHECK_MAX_AGE_MS) if last else None,
                "order_accepted_ms": self.order_accepted_ms,
                "environment": self.link.environment,
                "active": not self.base_blockers(), "blockers": self.base_blockers(),
                "trigger_source": self.trigger_source, "trades": tr[:100], "log": list(self.log)[-80:],
                "skips": list(self.skips)[-30:], "tests": list(self.test_runs)[-5:],
                "primary": self.primary, "entry_blockers": self.entry_blockers() if self.primary else None,
                "manage_blockers": self.manage_blockers() if self.primary else None,
                "marks": dict(self.marks), "unknown_positions": dict(self.unknown_positions),
                "commission_rates": self.fees.view(),
                "reconciled_ms": self.reconciled_ms, "reconcile_notes": list(self.reconcile_notes)[-10:],
                "readiness": self.readiness() if self.primary else None,
                "label": "BINANCE DEMO — gerçek bakiye veya gerçek para değildir. Tek emir yürütme modu (PAPER kapalı).",
                "decision_source": "Koordinatör + Risk Ajanı onayı; Risk emirden hemen önce yeniden denetler."}


def _commission(fills, role, expect_qty=None):
    """(USDT amount | None, status).  A non-USDT commission asset is not converted and never read as zero; a fill list
    that could not be read (UNKNOWN) or does not add up to the filled quantity (INCOMPLETE) has no amount."""
    rows = [x for x in (fills or []) if x.get("role") == role]
    if any(x.get("qty") is None and x.get("commission") is None for x in rows):
        return None, "UNKNOWN"                              # "dolum ayrıntısı okunamadı" row
    rows = [x for x in rows if x.get("qty")]
    if not rows:
        return None, "NO_FILLS"
    if any(x.get("commission") is None for x in rows):
        return None, "UNKNOWN"
    if expect_qty and sum(float(x["qty"]) for x in rows) < float(expect_qty) * (1 - 1e-9) - 1e-12:
        return None, "INCOMPLETE"
    assets = {x.get("commission_asset") for x in rows}
    if assets != {"USDT"}:
        return None, "NON_USDT:" + ",".join(sorted(str(a) for a in assets if a != "USDT"))
    return sum(float(x["commission"]) for x in rows), "OK"


def _tl(tr, key, ms=None):
    """Lifecycle timestamp, written ONCE (a later step never moves it).  Local wall-clock ms unless given."""
    tl = tr.setdefault("timeline", {})
    if tl.get(key) is None:
        tl[key] = ms if ms is not None else now_ms()
    return tl[key]


CLOCK_BASIS = {"first_fill_at": "EXCHANGE", "final_fill_at": "EXCHANGE", "exchange_ack_update_time": "EXCHANGE",
               "protection_exchange_ack_at": "EXCHANGE", "other_fields": "LOCAL",
               "clock_offset_ms": "exchange_minus_local"}


def _tl_stop_ack(tr, stop):
    """T09: Binance's own acknowledgement time of the stop (exchange clock) + the clock basis of the timeline.
    Written once (setdefault); only records that already carry a protection timeline are touched."""
    tl = tr.get("timeline")
    if not isinstance(tl, dict) or not tl.get("protection_requested_at"):
        return
    tl.setdefault("clock_basis", dict(CLOCK_BASIS))
    if stop and stop.get("exchange_update_ms"):
        tl.setdefault("protection_exchange_ack_at", stop["exchange_update_ms"])


def _tl_stop_active(tr, stop):
    """T09: stop confirmed open later than the initial placement (poller / re-placement): protection_active_at."""
    tl = tr.get("timeline")
    if not isinstance(tl, dict) or not tl.get("protection_requested_at") or not stop or not stop.get("verified_ms"):
        return
    _tl_stop_ack(tr, stop)
    tl.setdefault("protection_acknowledged_at", stop.get("accepted_ms"))
    tl.setdefault("protection_active_at", stop["verified_ms"])


def _fill_times(tr):
    """first_fill_at / final_fill_at: Binance trade times of the ENTRY fills (exchange clock)."""
    ts = [x.get("time") for x in tr.get("fills") or [] if x.get("role") == "ENTRY" and x.get("time")]
    if ts:
        tl = tr.setdefault("timeline", {})
        tl.setdefault("first_fill_at", min(ts))
        tl.setdefault("final_fill_at", max(ts))


def _bps(adverse, ref):
    return round(adverse / ref * 10_000, 3) if ref else None


def _slippage(tr):
    """Entry / exit slippage in bps, positive = against the position.  Informational only: the realised PnL already
    contains it through the fill prices and it is never deducted a second time.  Unknown stays None (never 0)."""
    long_ = tr.get("direction") == "LONG"
    sgn = 1 if long_ else -1
    fill = tr.get("entry_avg")
    ref = tr.get("execution_reference_price")
    sref = tr.get("signal_reference_price")
    tr["entry_slippage_bps"] = _bps(sgn * (fill - ref), ref) if (fill and ref) else None
    tr["entry_slippage_vs_signal_bps"] = _bps(sgn * (fill - sref), sref) if (fill and sref) else None
    xp = tr.get("exit_avg")
    why = str(tr.get("exit_reason") or "")
    lvl = None
    if xp and tr.get("state") == "CLOSED":
        if why in ("STOP", "TRAILING_STOP") and tr.get("stop"):
            lvl = (tr.get("stop") or {}).get("price")
        elif why == "TARGET" and tr.get("target"):
            lvl = (tr.get("target") or {}).get("price")
    # exit: selling a LONG below the level (or buying back a SHORT above it) is adverse
    tr["exit_slippage_bps"] = _bps(sgn * (lvl - xp), lvl) if (xp and lvl) else None
    tr["exit_slippage_reference"] = ("stop trigger" if why in ("STOP", "TRAILING_STOP") else
                                     "target trigger" if why == "TARGET" else None) if lvl else None


def _prot_state(tr) -> dict:
    x = tr.get("stop") or {}
    if x.get("verified_ms") and x.get("status") in OPEN_ALGO:
        # OPT-004 T10: a stop smaller than the position (partial fill / growth) does not protect all of it; a LARGER
        # reduce-only stop is harmless (it can only close what is open)
        try:
            pq, sq = tr.get("exchange_qty_str") or tr.get("qty_str"), x.get("qty")
            if pq and sq and _d(sq) < _d(pq):
                return {"state": "UNPROTECTED", "since_ms": now_ms(), "detail": "STOP_UNDERSIZED",
                        "stop_qty": str(sq), "position_qty": str(pq)}
        except (ArithmeticError, ValueError, TypeError):
            pass
        return {"state": "PROTECTED", "since_ms": x.get("verified_ms"), "stop": x.get("price"), "client_id": x.get("client_id")}
    return {"state": "UNPROTECTED", "since_ms": now_ms(), "detail": f"stop doğrulanmadı (durum: {x.get('status')})"}


def _protected(tr) -> bool:
    return (tr.get("protection") or {}).get("state") == "PROTECTED" or (
        tr.get("protection") is None and bool((tr.get("stop") or {}).get("client_id")))


def _vwap(fills, role):
    rows = [x for x in (fills or []) if x.get("role") == role and x.get("qty") and x.get("price")]
    q = sum(x["qty"] for x in rows)
    return (sum(x["qty"] * x["price"] for x in rows) / q) if q > 0 else None


def _slim(r):
    if not isinstance(r, dict):
        return r
    keep = ("orderId", "clientOrderId", "status", "executedQty", "avgPrice", "origQty", "price", "type", "side",
            "reduceOnly", "updateTime", "algoId", "clientAlgoId", "algoStatus", "triggerPrice", "orderType", "quantity")
    return {k: r.get(k) for k in keep if k in r}
