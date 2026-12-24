"""Deterministic event engine.

The engine is a pure state machine: it consumes raw records (``Rec``) in
ingest order and returns frozen packets.  It never reads the wall clock and
never touches the network or the disk, so LIVE and REPLAY run exactly the same
normalisation, quality and feature code.  Time only advances through the
``recv_ms`` of records and explicit ``tick(now_ms)`` calls.
"""
from __future__ import annotations

from decimal import Decimal

import copy
import logging

from . import common as C
from .assemble import live_features, make_ctx
from .features import Candle, feat, kline_features, validate_candle
from .normalize import Rec, candle_from_rest, candle_from_ws, parse_exchange_info
from .quality import data_status, evaluate, order_env_coverage
from .book import SYNCED
from .state import Pending, SymState

_log = logging.getLogger("data_agent.engine")

KLINE_FEATURES = ["ohlcv", "returns", "volatility", "volume_ratio", "taker_imbalance"]
LIVE_ONLY = ["quote", "spread_bar", "book_bands", "mark_basis", "funding_current",
             "funding_settled", "open_interest", "open_interest_change_15m", "liquidations", "trade_flow"]


def aggressor_side(buyer_is_maker: bool) -> str:
    """aggTrade ``m`` = "Was the buyer the maker?" (official docs).  If the buyer was the
    resting maker, the seller crossed the spread: an aggressive SELL.  m=false => BUY."""
    return "sell" if buyer_is_maker else "buy"


class Engine:
    def __init__(self, cfg, data_mode: str = "LIVE"):
        self.cfg = cfg
        self.mode = data_mode
        self.syms = {s: SymState(s, cfg) for s in cfg.symbols}
        self.now_ms = 0
        self.processing_lag_ms = 0          # local lag (backlog or a recent loop stall), set by runner.ticker
        self.processing_backlog_ms = 0      # age of the oldest received-but-unprocessed message
        self.clock_offset_ms = 0
        self.clock_synced = False
        self.rtt_ms = None
        self.conn_state = {"market": {"state": "unknown"}, "public": {"state": "unknown"}}
        self.rate_limited_until = 0
        self.source_error = None                          # symbol-less REST failure (engine level, shown only)
        self.incidents: list[dict] = []                   # data incidents per symbol (see _incident)
        self.dropped_syms: list[str] = []                  # tamamen silinen (tarama-dışı, süresi dolmuş) semboller
        self.conn_reconnects: dict[str, int] = {}
        # DATA-001: kopma geçmişi (neden, kapanış kodu, bağlı kalınan süre) - yalnız gözlem
        self.ws_downs: list[dict] = []
        self.last_rate_limit = None
        self.storage_failed = False
        self.global_malformed_ms = None
        self.weight_limit = None
        self.info_symbols: dict | None = None             # data env exchangeInfo: symbol -> raw entry (last answer)
        self.info_payload_meta: dict | None = None
        self.order_env: dict | None = None                # order env (Binance Demo) coverage, see sys.order_env_info
        self.data_env = str(getattr(getattr(cfg, "market_data", None), "source_environment", "UNSPECIFIED"))
        self.actions: list[dict] = []
        self._next_health_ms = 0
        self._h = {
            "ws.kline": self._h_kline, "ws.aggTrade": self._h_agg, "ws.markPrice": self._h_mark,
            "ws.bookTicker": self._h_bt, "ws.depth": self._h_depth,
            "rest.depth": self._h_snapshot, "rest.klines": self._h_rest_klines,
            "archive.klines": self._h_archive_klines, "archive.manifest": self._h_archive_manifest,
            "rest.time": self._h_time, "rest.exchangeInfo": self._h_info,
            "ws.forceOrder": self._h_liq, "rest.premiumIndex": self._h_premium, "rest.openInterest": self._h_oi,
            "rest.openInterestHist": self._h_oihist, "rest.fundingRate": self._h_funding,
            "rest.fundingInfo": self._h_fundinginfo, "rest.aggTrades": self._h_rest_agg,
            "sys.ws_state": self._h_wsstate, "sys.error": self._h_error,
            "sys.malformed": self._h_malformed, "sys.storage": self._h_storage,
            "sys.scan_set": self._h_scan_set, "sys.backfill_state": self._h_backfill_state,
            "sys.order_env_info": self._h_order_env,
        }
        self.core = tuple(cfg.symbols)
        # 24.12.2026: a scanned (non-core) symbol is only mirrored to the main process every ~1s
        # (workerproc.py SLOW_EVERY), vs ~250ms for core - the real-time WS data inside this worker is unaffected,
        # but execution_agent's trigger/book/quote reads (and unrealized PnL) in the main process are that stale
        # for any symbol that isn't in `core`, which is almost every symbol actually traded (core is normally just
        # a couple of majors). `boosted` lets the main process (on an open/pending position) temporarily give a
        # scanned symbol the same mirror cadence as core, without touching every other scanned symbol's cost.
        self.boosted: set[str] = set()
        self.touched: set[str] = set()                    # symbols with evicted / ingested candles in this step

    # ------------------------------------------------------------- plumbing
    def request(self, kind: str, **kw) -> None:
        self.actions.append({"kind": kind, **kw})

    def drain_actions(self) -> list[dict]:
        a, self.actions = self.actions, []
        return a

    def snapshot_failed(self, symbol: str) -> None:
        self.syms[symbol].book.snapshot_requested = False

    def boost(self, symbol: str) -> None:
        """Give a scanned (non-core) symbol the same ~250ms mirror cadence as core - see the comment on
        `boosted` in __init__. No-op if already core or already boosted. Safe to call for a symbol this
        worker doesn't own (nothing to add to)."""
        if symbol in self.syms:
            self.boosted.add(symbol)

    def unboost(self, symbol: str) -> None:
        self.boosted.discard(symbol)

    def seed_closed_candles(self, symbol: str, candles: list[Candle]) -> None:
        st = self.syms[symbol]
        for c in candles:
            st.candles[c.open_time_ms] = c
        self._trim(st)

    def release_gap(self, symbol: str, start: int, end: int) -> None:
        """Başarısız boşluk onarımı: bu barlar daha sonra yeniden istenebilsin (runner çağırır)."""
        st = self.syms.get(symbol)
        if st is None:
            return
        b = start
        while b <= end:
            st.gap_requested.discard(b)
            b += C.INTERVAL_MS

    def mark_known(self, symbol: str, event_type: str, bar_open: int) -> None:
        self.syms[symbol].known_packets.add((event_type, bar_open))

    def _clear_step(self) -> None:
        """Candles trimmed / ingested in the previous step are persisted by now.  Only the symbols that were
        touched are cleared (was a loop over every symbol on every message)."""
        for sym in self.touched:
            s = self.syms.get(sym)
            if s is not None:
                s.evicted.clear()
                s.ingested.clear()
        self.touched.clear()

    def process(self, rec: Rec) -> list[dict]:
        self._clear_step()
        st = self.syms.get(rec.symbol) if rec.symbol else None
        # freeze anything due BEFORE applying rec.  A stream / REST record of ONE symbol changes only that
        # symbol's state, so only that symbol is advanced here; every other symbol is advanced by the next
        # symbol-less record, by tick() (every 200 ms) or by its own next record - its packet content is the
        # same (built from its own state, which nothing else changed).  System records advance everything.
        own = st is not None and rec.channel.startswith(("ws.", "rest.", "archive."))
        out = self.advance_time(rec.recv_ms, only=st if own else None)
        if st is not None:
            st.chan_last[rec.channel] = rec.recv_ms
            if rec.event_ms and rec.channel.startswith("ws."):
                # ordering check per (symbol, stream): an event older than one already processed is counted and
                # logged (sampled); it is still handled by its own handler (dedup by id / open time / update id)
                last = st.ev_last.get(rec.channel)
                if last is not None and rec.event_ms < last:
                    n = st.out_of_order[rec.channel] = st.out_of_order.get(rec.channel, 0) + 1
                    if n <= 3 or n % 100 == 0:
                        _log.warning("OUT_OF_ORDER symbol=%s stream=%s event_ms=%s newest_seen_ms=%s count=%s",
                                     st.symbol, rec.channel, rec.event_ms, last, n)
                else:
                    st.ev_last[rec.channel] = rec.event_ms
            b = st.bar_refs.setdefault(C.align_bar_open(rec.recv_ms), {})
            e = b.setdefault(rec.channel, [rec.seq, rec.seq, 0])
            e[1] = rec.seq
            e[2] += 1
            st.last_seq[rec.channel] = rec.seq
            while len(st.bar_refs) > 6:
                st.bar_refs.popitem(last=False)
        if rec.channel.startswith("rest."):
            self.source_error = None
            if st is not None:
                st.source_error = None                  # this symbol's REST source answered again
        h = self._h.get(rec.channel)
        if h is not None:
            out += h(rec, st) or []
        return out

    def tick(self, now_ms: int) -> list[dict]:
        self._clear_step()
        return self.advance_time(now_ms)

    def advance_time(self, now_ms: int, only=None) -> list[dict]:
        out: list[dict] = []
        if now_ms > self.now_ms:
            self.now_ms = now_ms
        now = self.now_ms
        for st in ((only,) if only is not None else self.syms.values()):
            if not st.scan_active:
                continue
            if st.pending:
                for p in sorted(st.pending.values(), key=lambda x: (x.cutoff_ms, x.bar_open)):
                    if p.cutoff_ms <= now:
                        out.append(self._freeze(st, p))
            self._check_missing_close(st, now)
            self._check_funding_due(st, now)
        if now >= self._next_health_ms:
            self._next_health_ms = now + 1000
            out += self._health_changes(now)
        return out

    # -------------------------------------------------------------- klines
    def _h_kline(self, rec, st):
        if st is None:
            return []
        try:
            c = candle_from_ws(rec.payload["k"])
        except (KeyError, ValueError, TypeError):
            return self._h_malformed(rec, st)
        if st.first_live_bar is None:
            st.first_live_bar = C.align_bar_open(rec.recv_ms)
        if not c.closed:
            st.open_bar = c
            return []
        return self._on_closed_ws(st, c, rec)

    def _on_closed_ws(self, st, c, rec):
        bo = c.open_time_ms
        if bo in st.candles or bo in st.published or bo in st.pending:
            st.dup_closed += 1                         # duplicate close message: no second packet
            old = st.candles.get(bo)
            if old is not None and old.key() != c.key():
                return self._correct_candle(st, old, c, rec.recv_ms, "ws_duplicate_differs")
            return []
        issues = validate_candle(c)
        c.flags = issues
        prev = bo - C.INTERVAL_MS
        if st.candles and prev not in st.candles:
            st.gap_count += 1
            st.kline_gap_seen = True
            newest = max(st.candles)
            self.request("fetch_klines", symbol=st.symbol, start=newest + C.INTERVAL_MS, end=prev)
        st.candles[bo] = c
        if rec.recv_ms - (bo + C.INTERVAL_MS) <= self.cfg.live_close_window_ms:
            st.pending[bo] = Pending(bo, rec.recv_ms, rec.recv_ms + self.cfg.close_grace_ms, rec.seq)
            self.request("fetch_klines", symbol=st.symbol, start=bo, end=bo, verify=True,
                         not_before_ms=rec.recv_ms + self.cfg.close_grace_ms + 3000)
            out = []
        else:
            out = [p for p in [self._backfill_packet(st, bo, rec.recv_ms)] if p]
        self._trim(st)
        return out

    def _h_rest_klines(self, rec, st):
        return self._ingest_history(rec, st, "rest")

    def _h_archive_klines(self, rec, st):
        return self._ingest_history(rec, st, "archive")

    def _h_archive_manifest(self, rec, st):
        if st is not None and isinstance(rec.payload, dict):
            m = rec.payload.get("manifest") or []
            st.archive = {"files_ok": sum(1 for x in m if x.get("ok")),
                          "files_failed": sum(1 for x in m if not x.get("ok")),
                          "issues": sorted({x["issue"] for x in m if x.get("issue")}),
                          "rest_ranges": rec.payload.get("rest_ranges"), "recv_ms": rec.recv_ms}
        return []

    def _ingest_history(self, rec, st, source):
        """REST / archive history.  The same bar from several sources is idempotent;
        differing values are recorded as ``source_inconsistency`` and never overwrite."""
        if st is None or not isinstance(rec.payload, list):
            return []
        server_now = rec.recv_ms + self.clock_offset_ms
        out = []
        for row in rec.payload:
            try:
                c = candle_from_rest(row, source)
            except (ValueError, TypeError, IndexError):
                out += self._h_malformed(rec, st)
                continue
            if c.close_time_ms >= server_now:
                continue                                # not closed yet
            c.flags = validate_candle(c)
            bo = c.open_time_ms
            if bo in st.candles:
                old = st.candles[bo]
                if old.key() == c.key():
                    if old.source != source:
                        st.cross_source_confirmed += 1
                    continue
                if bo in st.published or bo in st.pending:
                    out += self._correct_candle(st, old, c, rec.recv_ms, f"{source}_verification")
                else:
                    out.append(self._inconsistency(st, old, c, rec))
                continue
            st.candles[bo] = c
            st.ingested.append(bo)
            self.touched.add(st.symbol)
            if bo in st.pending:
                continue
            p = self._backfill_packet(st, bo, rec.recv_ms)
            if p:
                out.append(p)
        if rec.meta.get("final"):
            st.backfill_done = True
        self._trim(st)
        return out

    def _inconsistency(self, st, kept: Candle, other: Candle, rec) -> dict:
        st.source_conflicts += 1
        bo = kept.open_time_ms
        return {
            "schema_version": C.SCHEMA_VERSION, "feature_version": C.FEATURE_VERSION,
            "venue": C.VENUE, "market": C.MARKET, "symbol": st.symbol, "interval": C.INTERVAL,
            "data_mode": self.mode, "event_type": "source_inconsistency",
            "snapshot_id": C.sha_id("inconsistency", st.symbol, bo, kept.source, other.source,
                                    str(other.key())),
            "bar_open_time_ms": bo, "available_at_ms": rec.recv_ms, "available_at_utc": C.iso(rec.recv_ms),
            "kept": kept.to_dict(), "rejected": other.to_dict(),
            "kept_source": kept.source, "rejected_source": other.source, "raw_ref_seq": rec.seq,
            "note": "values differ between sources; the first stored value is kept, nothing overwritten",
            "quality": {"state": C.DEGRADED, "reason_codes": [C.SOURCE_MISMATCH]},
        }

    def _trim(self, st):
        keep = self.cfg.storage.memory_klines
        if len(st.candles) > keep:
            for k in sorted(st.candles)[: len(st.candles) - keep]:
                if k not in st.pending:
                    # memory window only: the packet built for this candle must still be able to
                    # persist it (history pages are larger than the memory window)
                    st.evicted[k] = st.candles.pop(k)
                    self.touched.add(st.symbol)
        while len(st.published) > self.cfg.storage.memory_packets:
            st.published.popitem(last=False)
        st.spread.prune(C.align_bar_open(self.now_ms) - 8 * C.INTERVAL_MS)

    def _check_missing_close(self, st, now):
        if st.first_live_bar is None:
            return
        b = C.align_bar_open(now - self.cfg.kline_close_wait_ms) - C.INTERVAL_MS
        if (b >= st.first_live_bar and b not in st.candles and b not in st.pending
                and b not in st.gap_requested):
            st.gap_requested.add(b)
            st.gap_count += 1
            st.kline_gap_seen = True
            self.request("fetch_klines", symbol=st.symbol, start=b, end=b)

    # ------------------------------------------------------- live channels
    def _h_agg(self, rec, st):
        p = rec.payload
        try:
            a, price, q = int(p["a"]), C.D(p["p"]), C.D(p["q"])
        except (ValueError, TypeError):
            return self._h_malformed(rec, st)
        if price is None or q is None or price <= 0 or q < 0 or not isinstance(p.get("m"), bool):
            return self._h_malformed(rec, st)
        if st.agg_last_id is not None:
            if a <= st.agg_last_id:
                st.dup_agg += 1
                return []
            if a > st.agg_last_id + 1:
                miss = a - st.agg_last_id - 1
                st.agg_missing += miss
                self.request("fetch_aggtrades", symbol=st.symbol, from_id=st.agg_last_id + 1, upto=a - 1)
        st.agg_last_id = a
        self._acc_trade(st, p)
        st.last_trade = {"price": price, "qty": q, "trade_ms": p["T"], "recv_ms": rec.recv_ms,
                         "agg_id": a, "buyer_is_maker": p["m"], "aggressor_side": aggressor_side(p["m"])}
        return []

    def _h_rest_agg(self, rec, st):
        if st is None or not isinstance(rec.payload, list):
            return []
        lo, hi = rec.meta.get("from_id"), rec.meta.get("upto")
        got = 0
        for r in rec.payload:
            if lo is not None and lo <= r.get("a", -1) <= hi:
                got += 1
                self._acc_trade(st, r)                 # onarılan işlemler mutabakata da girer (kimlik aralığı tekil)
        st.agg_missing = max(0, st.agg_missing - got)
        return []

    # ----------------------------------------------------- DATA-007 trade reconciliation
    def _acc_trade(self, st, p) -> None:
        """aggTrade'i bar toplamına ekle: q, kapsadığı işlem sayısı (l - f + 1), taker alış (m == False)."""
        try:
            t, q, n = int(p["T"]), C.D(p["q"]), int(p["l"]) - int(p["f"]) + 1
        except (KeyError, ValueError, TypeError):
            return
        if q is None or n < 1:
            return
        if st.agg_first_ms is None:
            st.agg_first_ms = t
        if st.agg_max_ms is None or t > st.agg_max_ms:
            st.agg_max_ms = t
            while st.recon_wait and t >= st.recon_wait[0] + C.INTERVAL_MS:
                self._reconcile(st, st.recon_wait.pop(0), final=True)   # akış bar sonunu geçti: şimdi karşılaştır
        acc = st.bar_trades.get(t - t % C.INTERVAL_MS)
        if acc is None:
            acc = st.bar_trades[t - t % C.INTERVAL_MS] = [C.D("0"), 0, C.D("0")]
        acc[0] += q
        acc[1] += n
        if p.get("m") is False:
            acc[2] += q

    RECON_WAIT_MAX = 4                                  # en çok bu kadar bar işlem akışını bekler

    def _reconcile(self, st, bo: int, final: bool = False) -> str | None:
        """Kapanan barın kline'ı (Binance: v, n, V) ile o barda alınan aggTrade toplamları birebir eşit mi?
        MATCH / BOUNDARY / MISMATCH / PARTIAL (oturum bar ortasında başladı) / REPAIR_PENDING (eksik işlem onarılıyor)
        / AGG_BEHIND (işlem akışı bar sonunu en geç RECON_WAIT_MAX bar içinde geçmedi).
        İşlem akışı (public bağlantısı) kline'dan (market bağlantısı) geride olabilir: o zaman bar BEKLER ve akış bar
        sonunu geçince (_acc_trade) sırayla karşılaştırılır - geç gelen işlemler de sayılır, sıra (birikim) bozulmaz.
        Yalnız GÖZLEM: paketi, hazır olma durumunu ya da kararı değiştirmez."""
        c = st.candles.get(bo)
        if c is None or st.agg_first_ms is None:
            st.bar_trades.pop(bo, None)
            return None
        behind = st.agg_max_ms is None or st.agg_max_ms < bo + C.INTERVAL_MS
        if not final and (behind or st.recon_wait) and st.agg_first_ms < bo and st.agg_missing == 0:
            st.recon_wait.append(bo)                     # sıra korunur: önce bekleyenler biter
            if len(st.recon_wait) > self.RECON_WAIT_MAX:
                self._reconcile(st, st.recon_wait.pop(0), final=True)
            return "WAIT"
        acc = st.bar_trades.pop(bo, None)
        for k in [k for k in st.bar_trades if k < bo and k not in st.recon_wait]:
            del st.bar_trades[k]
        if st.agg_first_ms >= bo:                        # ilk alınan işlem bu barda: öncesini bilemeyiz
            res = "PARTIAL"
        elif st.agg_missing > 0:
            res = "REPAIR_PENDING"
        elif behind:
            res = "AGG_BEHIND"                           # beklendi ama akış gelmedi: karşılaştırılmaz
        else:
            # Kural (hedef PC, Binance arşiviyle kanıtlandı - tools/data007_check, 18.12.2026 BTC/INIT):
            #  * işlem SAYISI karşılaştırılmaz: aggTrade'in kapsadığı id aralığı (l-f+1) kline'ın saydığı işlemle aynı
            #    değil (arşivin kendisinde de fark var);
            #  * bar sınırına denk gelen aggTrade'in bir kısmını kline sonraki bara yazar -> hacim farkı bir sonraki
            #    barda ters işaretle kapanır.  Bu yüzden hacim ve taker alış BİRİKİMLİ farkla izlenir:
            #    birikimli fark 0 -> MATCH; ilk kez açıldı -> BOUNDARY (bir sonraki barda kapanması beklenir);
            #    iki bar üst üste açık -> MISMATCH (gerçek fark / kayıp), birikim sıfırlanır.
            v, n, tb = acc if acc is not None else (C.D("0"), 0, C.D("0"))
            prev_open = st.recon_carry[0] != 0 or st.recon_carry[1] != 0
            st.recon_carry = [st.recon_carry[0] + (v - c.v_base), st.recon_carry[1] + (tb - c.taker_buy_base)]
            if n != c.trades:
                st.recon_trades_diff += 1
            if st.recon_carry[0] == 0 and st.recon_carry[1] == 0:
                res = "MATCH"
            elif not prev_open:
                res = "BOUNDARY"
            else:
                res = "MISMATCH"
                diff = {"volume_carry": str(st.recon_carry[0]), "taker_buy_carry": str(st.recon_carry[1]),
                        "bar_volume": [str(v), str(c.v_base)]}
                st.recon_last = (st.recon_last + [{"bar_open_ms": bo, "diff": diff}])[-20:]
                _log.warning("TRADE_RECONCILE_MISMATCH symbol=%s bar=%s diff=%s", st.symbol, bo, diff)
                st.recon_carry = [C.D("0"), C.D("0")]
        if res in ("PARTIAL", "REPAIR_PENDING", "AGG_BEHIND"):
            st.recon_carry = [C.D("0"), C.D("0")]          # zincir koptu: birikim yeniden başlar
        st.recon[res] += 1
        # DATA-010: delta = alıcı agresif - satıcı agresif hacim (2 x taker_buy - volume), aggTrade'den.  CVD zinciri
        # yalnız kline ile BİREBİR (MATCH) barlarla uzar; başka bir sonuç zinciri sıfırlar (yanlış birikim yok).
        if res == "MATCH":
            delta = 2 * tb - v
            st.cvd = delta if st.cvd is None else st.cvd + delta
            st.cvd_bars += 1
        else:
            delta, st.cvd, st.cvd_bars = None, None, 0
        st.flow_last = {"bar_open_ms": bo, "recon": res, "delta": delta, "cvd": st.cvd, "cvd_bars": st.cvd_bars}
        return res

    def _h_mark(self, rec, st):
        p = rec.payload
        mark, idx = C.D(p["p"]), C.D(p["i"])
        rate = C.D(p["r"])
        if mark is None or idx is None or mark <= 0 or idx <= 0 or rate is None:
            return self._h_malformed(rec, st)
        st.mark = {"mark": mark, "index": idx, "rate": rate, "next_funding_ms": int(p["T"]),
                   "event_ms": p.get("E"), "recv_ms": rec.recv_ms, "source": "ws"}
        self._set_next_funding(st, int(p["T"]))
        return []

    def _h_liq(self, rec, st):
        """DATA-010 likidasyon (!forceOrder@arr).  S=SELL: uzun pozisyon tasfiyesi; BUY: kısa.  Tutar = ap x z (ortalama
        fiyat x dolan miktar).  Binance sembol başına 1000 ms'de yalnız SON tasfiyeyi iter -> değerler ALT SINIRdır."""
        if st is None:
            return []                                   # izlenmeyen coin: tüm piyasa akışında normal
        o = (rec.payload or {}).get("o") or {}
        try:
            side, t = o["S"], int(o["T"])
            px, qty = C.D(o.get("ap") or o.get("p")), C.D(o.get("z") or o.get("q"))
        except (KeyError, ValueError, TypeError):
            return self._h_malformed(rec, st)
        if side not in ("BUY", "SELL") or px is None or qty is None or px <= 0 or qty < 0:
            return self._h_malformed(rec, st)
        bo = t - t % C.INTERVAL_MS
        acc = st.liq_bars.get(bo)
        if acc is None:
            acc = st.liq_bars[bo] = [0, C.D("0"), 0, C.D("0")]
            for k in [k for k in st.liq_bars if k < bo - 4 * C.INTERVAL_MS]:
                del st.liq_bars[k]
        i = 0 if side == "SELL" else 2
        acc[i] += 1
        acc[i + 1] += px * qty
        return []

    def _h_premium(self, rec, st):
        p = rec.payload
        if st is None or not isinstance(p, dict) or st.mark is not None and st.mark["source"] == "ws" \
                and rec.recv_ms - st.mark["recv_ms"] < self.cfg.freshness_ms.mark_price:
            return []
        mark, idx = C.D(p.get("markPrice")), C.D(p.get("indexPrice"))
        rate = C.D(p.get("lastFundingRate"))
        if mark and idx and rate is not None and p.get("nextFundingTime"):
            st.mark = {"mark": mark, "index": idx, "rate": rate, "next_funding_ms": int(p["nextFundingTime"]),
                       "event_ms": p.get("time"), "recv_ms": rec.recv_ms, "source": "rest_premiumIndex"}
            self._set_next_funding(st, int(p["nextFundingTime"]))
        return []

    def _h_bt(self, rec, st):
        p = rec.payload
        bid, ask, bq, aq = C.D(p["b"]), C.D(p["a"]), C.D(p["B"]), C.D(p["A"])
        if None in (bid, ask, bq, aq) or bid <= 0 or ask <= 0 or bq < 0 or aq < 0:
            return self._h_malformed(rec, st)
        if bid > ask:                                   # crossed top of book: do not use it
            st.malformed_last_ms = rec.recv_ms
            return []
        st.bt = {"bid": bid, "ask": ask, "bid_qty": bq, "ask_qty": aq, "event_ms": rec.event_ms,
                 "trade_ms": rec.trade_ms, "recv_ms": rec.recv_ms, "u": p.get("u")}
        mid = (bid + ask) / 2
        st.spread.observe(rec.recv_ms, float(10000 * (ask - bid) / mid))
        return []

    def _h_depth(self, rec, st):
        p = rec.payload
        try:
            # every level is parsed ONCE here (validation) and the book applies the parsed values (before: parsed
            # twice - once to validate, once more in the book).  A level that is not a finite number makes the whole
            # message malformed, as before; nothing is rounded or skipped.
            if st.book.state == SYNCED:
                ev = {"E": p.get("E"), "U": int(p["U"]), "u": int(p["u"]), "pu": int(p["pu"]),
                      "b": _levels(p["b"]), "a": _levels(p["a"]), "parsed": True}
            else:
                # not synced: the event is only buffered (and may be dropped by the snapshot), so it is validated
                # the same way and kept as received; the book parses it if it is applied
                ev = {"E": p.get("E"), "U": int(p["U"]), "u": int(p["u"]), "pu": int(p["pu"]), "b": p["b"], "a": p["a"]}
                _validate_levels(ev["b"])
                _validate_levels(ev["a"])
        except (ValueError, TypeError, KeyError, IndexError, ArithmeticError):
            return self._h_malformed(rec, st)
        st.book.on_event(ev, rec.recv_ms)
        if st.book.needs_snapshot:
            st.book.snapshot_requested = True
            self.request("fetch_snapshot", symbol=st.symbol)
        return []

    def _h_snapshot(self, rec, st):
        if st is None or not isinstance(rec.payload, dict):
            return []
        st.snapshot_seq = rec.seq
        st.book.on_snapshot(rec.payload, rec.recv_ms)
        if st.book.needs_snapshot:
            st.book.snapshot_requested = True
            self.request("fetch_snapshot", symbol=st.symbol)
        return []

    # ------------------------------------------------------- rest channels
    def _h_time(self, rec, st):
        send_ms = rec.meta.get("send_ms", rec.recv_ms)
        rtt = max(0, rec.recv_ms - send_ms)
        server = rec.payload.get("serverTime")
        if server is None:
            return []
        if self.rtt_ms is None or rtt <= self.rtt_ms * 2 + 50 or rtt < self.rtt_ms:
            self.clock_offset_ms = int(server - (send_ms + rtt / 2))
            self.rtt_ms = rtt
            self.clock_synced = True
        return []

    def _h_info(self, rec, st):
        info = parse_exchange_info(rec.payload, list(self.syms))
        self.weight_limit = info.get("_weight_limit")
        if isinstance(rec.payload, dict) and isinstance(rec.payload.get("symbols"), list):
            # kept so a coin added later gets its contract facts without another request (shared answer)
            self.info_symbols = {x.get("symbol"): x for x in rec.payload["symbols"] if isinstance(x, dict)}
            self.info_payload_meta = {"recv_ms": rec.recv_ms, "symbols": len(self.info_symbols), "env": self.data_env}
        for s, v in info.items():
            if s in self.syms:
                self.syms[s].info = v
        return []

    def _h_oi(self, rec, st):
        p = rec.payload
        v = C.D(p.get("openInterest")) if st else None
        if st is None or v is None or v < 0:
            return []
        st.oi = {"value": v, "time_ms": p.get("time"), "recv_ms": rec.recv_ms,
                 "raw": {"openInterest": p.get("openInterest"), "time": p.get("time"), "symbol": p.get("symbol")},
                 "source": "GET /fapi/v1/openInterest", "seq": rec.seq}
        return []

    def _h_oihist(self, rec, st):
        if st is None or not isinstance(rec.payload, list):
            return []
        added = False
        for r in rec.payload:
            v, ts = C.D(r.get("sumOpenInterest")), r.get("timestamp")
            if v is None or ts is None or ts in st.oi_hist:
                continue
            st.oi_hist[ts] = {"sum_oi": v, "sum_value": C.D(r.get("sumOpenInterestValue")),
                              "recv_ms": rec.recv_ms, "source": "GET /futures/data/openInterestHist",
                              "raw": {k: r.get(k) for k in ("sumOpenInterest", "sumOpenInterestValue", "timestamp")}}
            added = True
        out = []
        if added:                                       # late data => separate correction record
            for bo, pkt in list(st.published.items()):
                if pkt["event_type"] != "bar_closed":
                    continue
                if pkt["features"]["open_interest_change_15m"]["valid"]:
                    continue
                from .assemble import oi_change
                f = oi_change(st, bo, rec.recv_ms + 1)
                if f["valid"]:
                    out.append(self._correction_packet(st, pkt, {"open_interest_change_15m": f},
                                                       rec.recv_ms, "late_open_interest_history"))
        return out

    def _h_funding(self, rec, st):
        if st is None or not isinstance(rec.payload, list):
            return []
        for r in rec.payload:
            ts, rate = r.get("fundingTime"), C.D(r.get("fundingRate"))
            if ts is None or rate is None:
                continue
            st.funding_hist[ts] = {"rate": rate, "funding_time_ms": ts, "mark_price": C.D(r.get("markPrice")),
                                   "rate_type": r.get("rateType"), "recv_ms": rec.recv_ms}
        if rec.meta.get("initial"):
            st.funding_history_ready = True
        return []

    def _h_fundinginfo(self, rec, st):
        if isinstance(rec.payload, list):
            for r in rec.payload:
                s = self.syms.get(r.get("symbol"))
                if s is not None:
                    s.funding_info = r
        return []

    def _set_next_funding(self, st, nf):
        """The stream moves nextFundingTime forward AT the funding time; the passed time is kept
        as due until its funding record has actually been received."""
        prev = st.last_next_funding_ms
        if prev is not None and nf > prev:
            st.funding_due.setdefault(prev, {"attempts": 0, "next_try_ms": prev + 5000})
        st.last_next_funding_ms = nf

    def _check_funding_due(self, st, now):
        srv = now + self.clock_offset_ms
        nf = st.last_next_funding_ms
        if nf and srv >= nf + 5000:                 # no stream update yet: the time itself is due
            st.funding_due.setdefault(nf, {"attempts": 0, "next_try_ms": nf + 5000})
        for ft in sorted(st.funding_due):
            if any(abs(int(k) - ft) <= 60_000 for k in st.funding_hist):
                del st.funding_due[ft]              # record received
                continue
            d = st.funding_due[ft]
            if srv >= d["next_try_ms"]:
                d["attempts"] += 1
                # Binance may publish a few seconds late: retry every 60 s, later every 10 min
                d["next_try_ms"] = srv + (60_000 if d["attempts"] < 30 else 600_000)
                st.funding_fetch_for = ft
                self.request("fetch_funding", symbol=st.symbol, start=ft - 1)

    # -------------------------------------------------------------- system
    def _h_wsstate(self, rec, st):
        p = rec.payload or {}
        conn, state = p.get("conn"), p.get("state")
        if conn not in self.conn_state:
            return []
        prev = (self.conn_state.get(conn) or {}).get("state")
        if state == "up" and prev == "down":
            self.conn_reconnects[conn] = self.conn_reconnects.get(conn, 0) + 1
        if state == "down" and prev != "down":
            up = self.conn_state.get(conn) or {}
            self.ws_downs.append({"conn": conn, "at_ms": rec.recv_ms, "detail": p.get("detail"),
                                  "close_code": p.get("close_code"), "stage": (p.get("diag") or {}).get("stage"),
                                  "was_connected": p.get("was_connected"),
                                  "up_for_ms": rec.recv_ms - up["since_ms"] if up.get("state") == "up"
                                  and up.get("since_ms") is not None else None,
                                  "silent_ms": rec.recv_ms - p["last_msg_ms"] if p.get("last_msg_ms") else None,
                                  "next_backoff_s": p.get("next_backoff_s"), "host": p.get("host")})
            del self.ws_downs[:-200]
        self.conn_state[conn] = {"state": state, "since_ms": rec.recv_ms, "detail": p.get("detail"),
                                 "diag": p.get("diag"), "reconnects": self.conn_reconnects.get(conn, 0),
                                 "close_code": p.get("close_code"), "last_msg_ms": p.get("last_msg_ms"),
                                 "streams": p.get("streams"), "url": p.get("url")}
        for s in self.syms.values():
            if conn not in (s.conn_public, s.conn_market):
                continue
            if state == "down":
                if conn == s.conn_public:
                    s.book.invalidate("DISCONNECT")
                    s.spread.invalidate_hold()
            elif state == "up":
                if conn == s.conn_public:
                    s.book.reset("reconnect")
                else:
                    if s.candles and s.backfill_done:
                        self.request("fetch_klines", symbol=s.symbol,
                                     start=max(s.candles) + C.INTERVAL_MS,
                                     end=C.align_bar_open(rec.recv_ms))
                self.source_error = None
        return []

    def _h_scan_set(self, rec, st):
        """Scanner symbol set (recorded like any other input, so REPLAY rebuilds the same set).
        payload: {"symbols": {SYM: {"market": conn, "public": conn}}}.  Core symbols are never
        changed; scanned symbols missing from the payload become inactive (frozen, kept for a while so a
        short flap back into the scan list is cheap - see _evict_frozen for when "kept" ends)."""
        p = (rec.payload or {}).get("symbols") or {}
        for sym, conns in p.items():
            if sym in self.core:
                continue
            s = self.syms.get(sym)
            if s is None:
                s = self.syms[sym] = SymState(sym, self.cfg)
                s.scan = True
            if not s.scan_active:
                s.book.reset("scan reactivated")
                s.last_health = None
                s.scan_inactive_since = None
            if s.info is None and self.info_symbols is not None:
                s.info = parse_exchange_info({"symbols": [self.info_symbols[sym]]} if sym in self.info_symbols
                                             else {"symbols": []}, [sym]).get(sym)
            s.scan_active = True
            s.conn_market, s.conn_public = conns.get("market", s.conn_market), conns.get("public", s.conn_public)
            for c in (s.conn_market, s.conn_public):
                self.conn_state.setdefault(c, {"state": "unknown"})
        for sym, s in self.syms.items():
            if s.scan and sym not in p and s.scan_active:
                s.scan_active = False
                s.scan_inactive_since = rec.recv_ms
                s.book.invalidate("SCAN_STOPPED")
        self._evict_frozen(rec.recv_ms)
        used = {c for s in self.syms.values() if s.scan_active for c in (s.conn_market, s.conn_public)}
        for c in [c for c in self.conn_state if c not in ("market", "public") and c not in used]:
            del self.conn_state[c]
        return []

    def _h_backfill_state(self, rec, st):
        if st is None:
            return []
        p = rec.payload or {}
        if p.get("state") == "FAILED":
            st.backfill_error = {k: p.get(k) for k in ("error_class", "http_status", "binance_code", "binance_msg",
                                                        "stage", "proxy_status", "endpoint", "attempts", "retryable",
                                                        "range", "at_ms")}
            _log.warning("BACKFILL_FAILED symbol=%s interval=%s class=%s http=%s code=%s endpoint=%s",
                         st.symbol, C.INTERVAL, p.get("error_class"), p.get("http_status"), p.get("binance_code"),
                         p.get("endpoint"))
        else:
            st.backfill_error = None
            st.backfill_info = {"source": p.get("source"), "range": p.get("range"), "at_ms": rec.recv_ms}
        return []

    def _h_order_env(self, rec, st):
        """Order environment (Binance Demo) coverage from ITS exchangeInfo (public, no key).  payload:
        {env, fetched_ms, symbols: {SYM: {status, contract_type, quote_asset}} | None, error}."""
        self.order_env = dict(rec.payload or {})
        return []

    def _h_error(self, rec, st):
        p = rec.payload or {}
        kind = p.get("kind")
        if st is not None and kind not in ("poller_exception", "ingest_exception"):
            st.last_error = {k: p.get(k) for k in ("kind", "endpoint", "conn", "http_status", "proxy_status", "stage",
                                                    "binance_code", "binance_msg", "error_class", "retryable",
                                                    "retry_after_s", "retry_after_source", "used_weight_1m", "detail")}
            st.last_error["at_ms"] = rec.recv_ms
            if p.get("error_class") == "INVALID_SYMBOL":
                st.invalid_symbol = True
        if kind == "rate_limited":
            ra = p.get("retry_after_s")
            self.rate_limited_until = rec.recv_ms + int(float(60 if ra is None else ra) * 1000)
            self.last_rate_limit = {k: p.get(k) for k in ("http_status", "retry_after_s", "retry_after_source",
                                                          "endpoint")} | {"since_ms": rec.recv_ms}
        elif kind == "source_unavailable":
            err = {"detail": p.get("detail"), "since_ms": rec.recv_ms, "stage": p.get("stage", "unknown"),
                   "http_status": p.get("http_status", p.get("status")), "proxy_status": p.get("proxy_status"),
                   "endpoint": p.get("endpoint"), "conn": p.get("conn"), "symbol": rec.symbol}
            # Scope (root-cause fix): the error belongs to the symbol of the request.  A WebSocket connection
            # failure is reflected per symbol through conn_state (conns_down); a symbol-less REST call
            # (time / exchangeInfo / fundingInfo) is shown at engine level and no longer turns every symbol STALE.
            if st is not None:
                st.source_error = err
            else:
                self.source_error = err
        if st is not None:
            st.rest_errors += 1
        return []

    def _h_malformed(self, rec, st):
        if st is not None:
            st.malformed_last_ms = rec.recv_ms
        else:
            self.global_malformed_ms = rec.recv_ms
        return []

    def _h_storage(self, rec, st):
        self.storage_failed = (rec.payload or {}).get("state") == "failed"
        return []

    # ------------------------------------------------------------- packets
    def _freeze(self, st, p: Pending) -> dict:
        del st.pending[p.bar_open]
        self._reconcile(st, p.bar_open)
        pkt = self._build(st, "bar_closed", p.bar_open, p.cutoff_ms, p.cutoff_ms, live=True,
                          close_seq=p.close_seq)
        st.published[p.bar_open] = pkt
        st.known_packets.add(("bar_closed", p.bar_open))
        return pkt

    def _backfill_packet(self, st, bo, recv_ms):
        if ("historical_backfill", bo) in st.known_packets or ("bar_closed", bo) in st.known_packets:
            return None
        st.known_packets.add(("historical_backfill", bo))
        return self._build(st, "historical_backfill", bo, bo + C.INTERVAL_MS, recv_ms, live=False)

    def _build(self, st, event_type, bar_open, cutoff, available_at, live, close_seq=None,
               extra_flags=None) -> dict:
        cfg = self.cfg
        kf = kline_features(st.candles, bar_open, cfg.review.large_move_log_ret_1)
        review = kf.pop("_review_flags", [])
        feats = dict(kf)
        if live:
            feats.update(live_features(self, st, cutoff, bar_open))
            required = list(cfg.required_features)
            ctx = make_ctx(self, st, cutoff)
        else:
            for n in LIVE_ONLY:
                feats[n] = feat(reason=C.HISTORICAL_NOT_LIVE)
            required = [n for n in cfg.required_features if n in KLINE_FEATURES]
            ctx = {"backfill_done": True, "kline_gap_seen": st.kline_gap_seen}
        quality = evaluate(required, feats, ctx)
        if live:
            quality["data_status"] = self.data_status(st, quality)
        # scope makes explicit what the state covers: a historical packet only vouches for
        # the kline-derived features, never for live connectivity.
        quality["scope"] = "live" if live else "historical_kline_only"
        cand = st.candles.get(bar_open)
        refs = {}
        if live:
            for ch, e in st.bar_refs.get(bar_open, {}).items():
                refs[ch] = {"first_seq": e[0], "last_seq": st.last_seq.get(ch), "count": e[2]}
            refs["kline_close_seq"] = close_seq
            refs["book_snapshot_seq"] = st.snapshot_seq
        sb = feats.get("spread_bar", {})
        return {
            "schema_version": C.SCHEMA_VERSION, "feature_version": C.FEATURE_VERSION,
            "venue": C.VENUE, "market": C.MARKET, "symbol": st.symbol, "interval": C.INTERVAL,
            "data_mode": self.mode, "event_type": event_type,
            "snapshot_id": C.sha_id(st.symbol, C.INTERVAL, bar_open, event_type, C.FEATURE_VERSION, 0),
            "revision": 0,
            "bar_open_time_ms": bar_open, "bar_end_time_exclusive_ms": bar_open + C.INTERVAL_MS,
            "bar_open_time_utc": C.iso(bar_open),
            "decision_cutoff_at_ms": cutoff, "available_at_ms": available_at,
            "decision_cutoff_at_utc": C.iso(cutoff), "available_at_utc": C.iso(available_at),
            "decision_cutoff_semantics": "exclusive upper bound on record recv_ms",
            "candle": cand.to_dict() if cand else None,
            "features": {k: v for k, v in feats.items()},
            "feature_validity": {k: {"valid": v["valid"], "reason": v["reason"],
                                     "source_times": v.get("source_times")} for k, v in feats.items()},
            "quality": quality,
            "book_sync": st.book.status(),
            "coverage": {"missing_agg_trade_records": st.agg_missing, "kline_gap_count": st.gap_count,
                         "duplicate_close_messages": st.dup_closed, "duplicate_agg_trades": st.dup_agg,
                         "spread_bar_coverage": sb.get("coverage") if isinstance(sb, dict) else None},
            "clock": {"offset_ms": self.clock_offset_ms, "rtt_ms": self.rtt_ms, "synced": self.clock_synced},
            "raw_refs": refs,
            "review_flags": review + (extra_flags or []) + (cand.flags if cand else []),
        }

    # ---------------------------------------------------------- corrections
    def _correction_packet(self, st, orig: dict, fields: dict, available_at: int, why: str) -> dict:
        rev = st.corrections.get(orig["snapshot_id"], 0) + 1
        st.corrections[orig["snapshot_id"]] = rev
        return {
            "schema_version": C.SCHEMA_VERSION, "feature_version": C.FEATURE_VERSION,
            "venue": C.VENUE, "market": C.MARKET, "symbol": st.symbol, "interval": C.INTERVAL,
            "data_mode": self.mode, "event_type": "data_correction",
            "snapshot_id": C.sha_id("correction", orig["snapshot_id"], rev), "revision": rev,
            "corrects_snapshot_id": orig["snapshot_id"],
            "bar_open_time_ms": orig["bar_open_time_ms"],
            "bar_end_time_exclusive_ms": orig["bar_end_time_exclusive_ms"],
            "decision_cutoff_at_ms": orig["decision_cutoff_at_ms"],
            "available_at_ms": available_at, "available_at_utc": C.iso(available_at),
            "reason": why, "corrected_fields": fields,
            "note": "The original packet is immutable; apply this record on top of it.",
            "quality": {"state": C.DEGRADED, "reason_codes": [C.LATE_CORRECTION]},
        }

    def _correct_candle(self, st, old: Candle, new: Candle, recv_ms: int, why: str) -> list[dict]:
        bo = old.open_time_ms
        pkt = st.published.get(bo)
        st.late_count += 1
        new.flags = validate_candle(new) + ["CORRECTED_" + why.upper()]
        corrected = copy.copy(st.candles)
        corrected[bo] = new
        fields = {"candle": new.to_dict()}
        kf = kline_features(corrected, bo, self.cfg.review.large_move_log_ret_1)
        kf.pop("_review_flags", None)
        fields.update(kf)
        st.candles[bo] = new                            # later windows use the exchange's final values
        if pkt is None:
            return []
        return [self._correction_packet(st, pkt, fields, recv_ms, why)]

    # --------------------------------------------------------------- health
    def health(self, st, now: int) -> dict:
        bo = max(st.candles) if st.candles else None
        feats = kline_features(st.candles, bo, self.cfg.review.large_move_log_ret_1) if bo is not None \
            else {"ohlcv": feat(reason=C.NOT_OBSERVED)}
        feats.pop("_review_flags", None)
        ref_bar = bo if bo is not None else C.align_bar_open(now) - C.INTERVAL_MS
        feats.update(live_features(self, st, now, ref_bar))
        required = [n for n in self.cfg.required_features if n != "spread_bar"]
        q = evaluate(required, feats, make_ctx(self, st, now))
        q["data_status"] = self.data_status(st, q)
        return q | {"_features": feats}

    def data_status(self, st, q) -> dict:
        return data_status(q, info=st.info, invalid_symbol=st.invalid_symbol,
                           order_cov=order_env_coverage(self.order_env, st.symbol),
                           backfill_done=st.backfill_done, backfill_error=st.backfill_error, data_env=self.data_env)

    INCIDENTS_MAX = 300
    SCAN_EVICT_TTL_MS = 24 * 3600_000     # bu kadar kesintisiz tarama-dışı kalan sembol tamamen silinir
    SCAN_EVICT_MAX_FROZEN = 150           # tarama-dışı (ama henüz silinmemiş) sembol sayısının üst sınırı

    def pop_dropped(self) -> list[str]:
        """_h_scan_set'in bu tur sildiği semboller (ana sürecin aynasını temizlemesi için); tüketilince boşalır."""
        out, self.dropped_syms = self.dropped_syms, []
        return out

    def _evict_frozen(self, now) -> None:
        """Tarama-dışı kalan sembolleri eninde sonunda tamamen siler (DATA-001 kabulünde görülen: GC duraklaması
        uptime ile birlikte büyüyordu, çünkü tarama listesine girmiş her sembol sonsuza kadar hafızada kalıyordu)."""
        frozen = sorted((s.scan_inactive_since, sym) for sym, s in self.syms.items()
                        if s.scan and not s.scan_active and s.scan_inactive_since is not None)
        cut = len(frozen) - self.SCAN_EVICT_MAX_FROZEN
        for i, (since, sym) in enumerate(frozen):
            if now - since >= self.SCAN_EVICT_TTL_MS or i < cut:
                del self.syms[sym]
                self.dropped_syms.append(sym)
        del self.dropped_syms[:-1000]      # pop_dropped() tüketmiyorsa bile (tek süreç düzeni) sınırlı kalsın

    def _incident(self, st, q, now):
        """Data incident log per symbol: opens when a symbol that was READY leaves READY, closes when it is
        READY again (time, duration, worst state, every reason seen, source, REST retries, reconnects)."""
        state = q["state"]
        conns = (st.conn_market, st.conn_public)
        ws_now = sum(self.conn_reconnects.get(c, 0) for c in conns)
        if state == C.READY:
            st.ever_ready = True
            st.ready_counters = (st.rest_errors, ws_now)  # baseline: errors between this check and the drop count
            inc = st.incident
            if inc is not None:
                inc.update(end_ms=now, duration_ms=now - inc["start_ms"], status="RECOVERED",
                           rest_retries=st.rest_errors - inc.pop("_rest0"),
                           ws_reconnects=sum(self.conn_reconnects.get(c, 0) for c in conns) - inc.pop("_ws0"))
                st.incident = None
            return
        if not st.ever_ready:
            return                                       # start-up warm-up is not an incident
        reasons = list(q["reason_codes"])
        if st.incident is None:
            st.incident = {"symbol": st.symbol, "interval": C.INTERVAL, "start_ms": now, "end_ms": None,
                           "duration_ms": None, "status": "OPEN", "worst_state": state, "reasons": reasons,
                           "first_reasons": reasons, "source": _incident_source(reasons, st, self),
                           "rest_retries": 0, "ws_reconnects": 0}
            base = getattr(st, "ready_counters", None) or (st.rest_errors, ws_now)
            st.incident["_rest0"], st.incident["_ws0"] = base
            st.incident["rest_retries"] = st.rest_errors - base[0]
            self.incidents.append(st.incident)
            del self.incidents[:-self.INCIDENTS_MAX]
        else:
            inc = st.incident
            order = [C.READY, C.DEGRADED, C.WARMING_UP, C.STALE, C.INVALID]
            if order.index(state) > order.index(inc["worst_state"]) if state in order and inc["worst_state"] in order else False:
                inc["worst_state"] = state
            inc["reasons"] = sorted(set(inc["reasons"]) | set(reasons))
            inc["source"] = _incident_source(inc["reasons"], st, self)
            inc["rest_retries"] = st.rest_errors - inc["_rest0"]
            inc["ws_reconnects"] = sum(self.conn_reconnects.get(c, 0) for c in conns) - inc["_ws0"]

    def incidents_view(self, now, symbol=None, limit=50):
        rows = [x for x in reversed(self.incidents) if symbol is None or x["symbol"] == symbol][:limit]
        out = []
        for x in rows:
            d = {k: v for k, v in x.items() if not k.startswith("_")}
            if d["status"] == "OPEN":
                d["duration_ms"] = now - d["start_ms"]
            out.append(d)
        return out

    def _health_changes(self, now: int) -> list[dict]:
        out = []
        for st in self.syms.values():
            if not st.scan_active:
                continue
            q = self.health(st, now)
            self._incident(st, q, now)
            ds = q.get("data_status") or {}
            if ds.get("code") != st.data_status:
                _log.info("DATA_STATUS symbol=%s interval=%s %s -> %s why=%s data_env=%s order_env=%s",
                          st.symbol, C.INTERVAL, st.data_status, ds.get("code"), ",".join(ds.get("why") or []),
                          ds.get("data_env"), (ds.get("order_env") or {}).get("state"))
                st.data_status = ds.get("code")
            key = (q["state"], tuple(q["reason_codes"]), ds.get("code"))
            if st.last_health != key:
                st.last_health = key
                out.append({
                    "schema_version": C.SCHEMA_VERSION, "feature_version": C.FEATURE_VERSION,
                    "venue": C.VENUE, "market": C.MARKET, "symbol": st.symbol, "interval": C.INTERVAL,
                    "data_mode": self.mode, "event_type": "health_update",
                    "snapshot_id": C.sha_id(st.symbol, "health", now, q["state"]),
                    "available_at_ms": now, "available_at_utc": C.iso(now),
                    "quality": {k: v for k, v in q.items() if not k.startswith("_")},
                    "book_sync": st.book.status(),
                })
        return out


def _validate_levels(side) -> None:
    for lv in side:
        if not (Decimal(lv[0]).is_finite() and Decimal(lv[1]).is_finite()):
            raise ValueError("non-finite level")


def _levels(side) -> list:
    """[[price, qty], ...] strings -> FLAT [price, qty, price, qty, ...] Decimals; raises on a malformed or non-finite
    level.  Flat on purpose: one list per side instead of one tuple per level - Decimals are not tracked by the
    garbage collector, tuples are, and more tracked objects per message means more (full) collections."""
    out = []
    ap = out.append
    for lv in side:
        pr, q = Decimal(lv[0]), Decimal(lv[1])
        if not (pr.is_finite() and q.is_finite()):
            raise ValueError("non-finite level")
        ap(pr)
        ap(q)
    return out


def _incident_source(reasons, st, eng) -> str:
    """Which source the incident came from (from the reason codes; nothing guessed beyond them)."""
    src = []
    down = [c for c in (st.conn_market, st.conn_public) if (eng.conn_state.get(c) or {}).get("state") == "down"]
    if down:
        src.append("WebSocket bağlantısı koptu: " + ", ".join(down))
    if st.source_error is not None:
        src.append(f"REST {st.source_error.get('endpoint') or ''} ({st.source_error.get('stage')})".strip())
    rs = set(reasons)
    if rs & {C.BOOK_SYNCING, C.BOOK_SEQUENCE_GAP, C.BOOK_STALE}:
        src.append("emir defteri (depth) senkronu")
    if C.LOCAL_PROCESSING_LAG in rs:
        src.append("yerel işlem gecikmesi (bot alınmış mesajların gerisinde; Binance akışı değil)")
    if rs & {C.MARK_STALE}:
        src.append("markPrice akışı")
    if rs & {C.QUOTE_STALE}:
        src.append("bookTicker akışı")
    if rs & {C.KLINE_STREAM_STALE, C.KLINE_GAP, C.INSUFFICIENT_HISTORY}:
        src.append("kline (mum) akışı / eksik mum")
    if C.RATE_LIMITED in rs:
        src.append("REST hız sınırı")
    if C.CLOCK_SKEW in rs:
        src.append("sistem saati sapması")
    if C.MALFORMED_PAYLOAD in rs:
        src.append("bozuk mesaj")
    if C.OI_STALE in rs:
        src.append("open interest (REST)")
    return "; ".join(src) or "diğer: " + ", ".join(sorted(rs))[:120]
