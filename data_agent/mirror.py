"""MQTP DATA-011 2. dilim, adım 1: veri işçisinin ana sürece gönderdiği sembol özeti ve ana süreçteki AYNA.

Çok çekirdekli düzende her sembolün Engine'i (defter, mum, işlem toplamı, kalite) bir veri işçisinde çalışır.
Ana süreçteki ajanlar (risk, yürütme, strateji, arayüz) bugün `engine.syms[sym].<alan>` ve `engine.health(st, t)`
okur.  Ayna bu okuma arayüzünü AYNEN sunar; işçi her ~250 ms'de sembol başına `snapshot()` gönderir, ana süreç
`EngineMirror.apply()` ile uygular.  Ajan kodu değişmez: aynı alan adları, aynı değer türleri (Decimal korunur).

Ana sürecin okuduğu alanlar (kaynak taraması, 20.12.2026):
  risk      : info, mark, last_trade, bt, funding_hist, health()
  yürütme   : book (state, last_event_recv_ms, synced_at_ms, last_u, last_event_ms, levels()), bt, mark,
              last_trade, health()
  strateji  : bt, funding_hist, funding_history_ready, info
  arayüz    : conn_state, saat, sembol listesi, mutabakat, yayınlanan barlar

Defter: aynaya en iyi BOOK_DEPTH seviye gönderilir (tam defter işçide kalır).  `book.truncated` işaretlenir; daha
derin seviye gereken iş (çok büyük emir) işçiden istenir (adım 2).  Bir özetin değerleri işçinin o anki durumudur;
yaşı `snapshot_ms` ile bilinir (ayna ESKİ veriyi taze göstermez: tazelik alanları kaynak zamanlarını taşır).
"""
from __future__ import annotations

BOOK_DEPTH = 50
SYM_FIELDS = ("info", "bt", "last_trade", "mark", "funding_history_ready", "conn_market", "conn_public",
              "scan", "scan_active", "data_status", "invalid_symbol",
              # arayüz / metrik ekranları (metrics_view, view, scan): küçük sayaç ve durumlar
              "backfill_done", "backfill_error", "backfill_info", "chan_last", "last_health", "gap_count",
              "late_count", "dup_closed", "dup_agg", "agg_missing", "source_error", "source_conflicts",
              "rest_errors", "cross_source_confirmed", "immutable_conflicts", "open_bar", "archive", "last_error",
              "incident", "ever_ready", "oi", "funding_info", "cvd", "cvd_bars", "flow_last",
              "out_of_order")        # 23.12.2026: memobot/pipeline_view.py:symbol_rows() reads st.out_of_order
                                      # unconditionally (Veri/Ajan Durumu > Sembol/Veri Tazeliği panel); missing
                                      # from this list meant a SymMirror never had the attribute at all (not even
                                      # None), so AttributeError("'SymMirror' object has no attribute
                                      # 'out_of_order'") under performance.data_worker_transport: process. Added
                                      # here (not a getattr() guard at the read site) because out_of_order is a
                                      # genuine field the main process needs to display, same as gap_count/
                                      # late_count/dup_closed right above it - it belongs in the mirror contract.


def snapshot(eng, st, now_ms: int, depth: int = BOOK_DEPTH) -> dict:
    """İşçi tarafı: bir sembolün ana sürecin ihtiyaç duyduğu özeti (seçilebilir / pickle edilebilir)."""
    bk = st.book
    if bk.state == "SYNCED":
        bids, asks = bk.top(depth + 1) if hasattr(bk, "top") else bk.levels()
    else:
        bids, asks = [], []
    return {
        "symbol": st.symbol, "snapshot_ms": now_ms,
        **{k: _copy(getattr(st, k, None)) for k in SYM_FIELDS},
        "funding_hist": dict(st.funding_hist),
        "book": {"state": bk.state, "last_event_recv_ms": bk.last_event_recv_ms, "synced_at_ms": bk.synced_at_ms,
                 "last_u": bk.last_u, "last_event_ms": bk.last_event_ms, "bids": bids[:depth], "asks": asks[:depth],
                 "truncated": len(bids) > depth or len(asks) > depth, "status": bk.status()},
        "health": eng.health(st, now_ms),
        "published": list(st.published)[-8:],
        "recon": dict(st.recon), "recon_last": list(st.recon_last[-5:]),
        # NOT in SYM_FIELDS on purpose: st.candles is every closed candle object kept in memory for this symbol
        # (data_agent/state.py: dict[open_ms, object]) - mirroring it whole every ~250ms would ship and re-pickle
        # the bot's entire candle history per symbol, exactly the per-process memory/GC cost DATA-011 fought to
        # bring down elsewhere.  memobot/pipeline_view.py:symbol_rows() only ever needs the single most recent
        # open_ms out of it (23.12.2026 fix, alongside the out_of_order fix above), so only that scalar is shipped.
        "last_closed_candle_open_ms": max(st.candles) if st.candles else None,
    }


def _copy(v):
    return dict(v) if isinstance(v, dict) else v


def engine_snapshot(eng, now_ms: int) -> dict:
    """İşçi tarafı: motor geneli (bağlantılar, saat)."""
    return {"conn_state": {k: dict(v) for k, v in eng.conn_state.items()}, "clock_offset_ms": eng.clock_offset_ms,
            "clock_synced": eng.clock_synced, "rtt_ms": eng.rtt_ms, "snapshot_ms": now_ms}


class BookView:
    """LocalBook'un ana süreçte okunan kısmı (salt okunur)."""
    __slots__ = ("state", "last_event_recv_ms", "synced_at_ms", "last_u", "last_event_ms", "_bids", "_asks",
                 "truncated", "_status")

    def __init__(self, d: dict):
        for k in ("state", "last_event_recv_ms", "synced_at_ms", "last_u", "last_event_ms", "truncated"):
            setattr(self, k, d.get(k))
        self._bids, self._asks = list(d.get("bids") or []), list(d.get("asks") or [])
        self._status = d.get("status") or {"state": self.state}

    def levels(self):
        return list(self._bids), list(self._asks)

    def status(self) -> dict:
        return dict(self._status)


class SymMirror:
    def __init__(self, symbol: str):
        self.symbol = symbol
        for k in SYM_FIELDS:
            setattr(self, k, None)
        self.funding_hist: dict = {}
        self.book = BookView({"state": "SYNCING"})
        self.health_cached: dict | None = None
        self.published: list = []
        self.recon: dict = {}
        self.recon_last: list = []
        self.snapshot_ms: int | None = None
        self.last_close = None
        self.last_closed_candle_open_ms: int | None = None

    def apply(self, d: dict) -> None:
        for k in SYM_FIELDS:
            setattr(self, k, d.get(k))
        self.funding_hist = d.get("funding_hist") or {}
        if d.get("book") is not None:                # None: defter son özetten beri değişmedi
            self.book = BookView(d["book"])
        self.health_cached = d.get("health")
        self.published = d.get("published") or []
        self.recon, self.recon_last = d.get("recon") or {}, d.get("recon_last") or []
        self.snapshot_ms = d.get("snapshot_ms")
        self.last_closed_candle_open_ms = d.get("last_closed_candle_open_ms")


class EngineMirror:
    """Ana süreçte Engine'in okuma arayüzü.  Yazma (process/tick) YOK: veri işçilerde işlenir."""

    def __init__(self):
        self.syms: dict[str, SymMirror] = {}
        self.conn_state: dict = {}
        self.clock_offset_ms, self.clock_synced, self.rtt_ms = 0, False, None
        self.snapshot_ms: int | None = None

    def apply(self, sym_snaps: list[dict], eng_snap: dict | None = None) -> None:
        for d in sym_snaps:
            s = self.syms.get(d["symbol"])
            if s is None:
                s = self.syms[d["symbol"]] = SymMirror(d["symbol"])
            s.apply(d)
        if eng_snap:
            self.conn_state.update(eng_snap.get("conn_state") or {})
            self.clock_offset_ms = eng_snap.get("clock_offset_ms", 0)
            self.clock_synced = bool(eng_snap.get("clock_synced"))
            self.rtt_ms = eng_snap.get("rtt_ms")
            self.snapshot_ms = eng_snap.get("snapshot_ms")

    def drop(self, symbols) -> None:
        for s in symbols:
            self.syms.pop(s, None)

    def health(self, st, now: int) -> dict:
        """İşçinin özet anındaki sağlık kararı.  Özet yoksa NOT_READY (bilinmeyen hazır sayılmaz)."""
        h = getattr(st, "health_cached", None)
        if h is None:
            return {"state": "NOT_READY", "reasons": ["MIRROR_NO_SNAPSHOT"]}
        return h
