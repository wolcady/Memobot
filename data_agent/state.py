"""Per-symbol mutable state used by the Engine."""
from __future__ import annotations

from collections import OrderedDict

from . import common as C
from .book import LocalBook
from .spread import SpreadStats


from decimal import Decimal as _Dec
D0 = _Dec("0")


class Pending:
    """A closed bar waiting for the collection window to end."""
    __slots__ = ("bar_open", "first_recv_ms", "cutoff_ms", "close_seq")

    def __init__(self, bar_open, first_recv_ms, cutoff_ms, close_seq):
        self.bar_open, self.first_recv_ms = bar_open, first_recv_ms
        self.cutoff_ms, self.close_seq = cutoff_ms, close_seq


class SymState:
    def __init__(self, symbol: str, cfg):
        self.symbol = symbol
        self.candles: dict[int, object] = {}          # closed candles by open time
        self.evicted: dict[int, object] = {}          # trimmed from memory in the current step (still to persist)
        self.ingested: list[int] = []                 # history bars added in the current step (persisted as candles)
        self.open_bar = None                          # latest unfinished kline update
        self.pending: dict[int, Pending] = {}
        self.published: "OrderedDict[int, dict]" = OrderedDict()   # bar_open -> frozen packet
        self.known_packets: set[tuple] = set()        # (event_type, bar_open) already persisted
        self.corrections: dict[str, int] = {}         # snapshot_id -> revision counter
        self.book = LocalBook(cfg.book.buffer_max)
        self.spread = SpreadStats(cfg.freshness_ms.book_ticker, C.INTERVAL_MS, cfg.spread.min_coverage)
        self.info: dict | None = None
        self.bt: dict | None = None                   # best bid/ask
        self.last_trade: dict | None = None
        self.mark: dict | None = None
        self.oi: dict | None = None
        self.oi_hist: dict[int, dict] = {}
        self.funding_hist: dict[int, dict] = {}
        self.funding_info: dict | None = None
        self.funding_history_ready = False
        self.funding_fetch_for: int | None = None
        self.last_next_funding_ms: int | None = None
        self.funding_due: dict[int, dict] = {}      # passed funding times whose record is not here yet
        self.backfill_done = False
        self.first_live_bar: int | None = None
        self.gap_requested: set[int] = set()
        self.kline_gap_seen = False
        self.chan_last: dict[str, int] = {}           # channel -> last recv_ms
        self.last_seq: dict[str, int] = {}
        self.bar_refs: "OrderedDict[int, dict]" = OrderedDict()
        self.snapshot_seq: int | None = None
        self.malformed_last_ms: int | None = None
        # errors scoped to THIS symbol (a REST failure of another symbol / endpoint never degrades this one)
        self.source_error: dict | None = None
        self.last_error: dict | None = None           # last failed request of this symbol (any kind), kept for display
        self.invalid_symbol = False                   # Binance -1121 for this symbol in the data environment
        self.backfill_error: dict | None = None       # last failed history load (cleared when a load completes)
        self.backfill_info: dict | None = None        # source + range of the completed history load
        self.ev_last: dict = {}                       # channel -> newest event time seen (ordering check)
        self.out_of_order: dict = {}                  # channel -> events older than an already seen one
        self.data_status: str | None = None           # last per-symbol DATA STATUS code (C.DATA_STATUSES)
        self.rest_errors = 0                          # failed REST requests for this symbol (incl. retries)
        self.ever_ready = False
        self.incident: dict | None = None             # open data incident (state left READY)
        self.ready_counters: tuple | None = None      # (rest_errors, ws reconnects) at the last READY check
        # counters shown in the UI / packets
        self.dup_closed = 0
        self.dup_agg = 0
        self.agg_last_id: int | None = None
        self.agg_missing = 0
        # DATA-007 işlem mutabakatı: bar açılışı -> [taban hacim, işlem sayısı, taker alış hacmi] (aggTrade'lerden)
        self.bar_trades: dict[int, list] = {}
        self.agg_first_ms: int | None = None          # bu oturumda ilk aggTrade'in işlem zamanı (öncesi kısmi)
        self.recon = {"MATCH": 0, "MISMATCH": 0, "PARTIAL": 0, "REPAIR_PENDING": 0, "AGG_BEHIND": 0, "BOUNDARY": 0}
        self.recon_carry = [D0, D0]                  # birikimli (agg - kline): hacim, taker alış
        self.recon_wait: list[int] = []              # işlem akışını bekleyen kapanmış barlar (sıralı)
        self.recon_trades_diff = 0                   # işlem sayısı farklı barlar (yalnız bilgi; tanım farkı)
        self.agg_max_ms: int | None = None            # alınan en geç aggTrade zamanı (bar sonu görüldü mü?)
        self.recon_last: list[dict] = []              # son uyuşmazlıklar (en çok 20)
        # DATA-010 likidasyon: bar açılışı -> [uzun_adet, uzun_usdt, kısa_adet, kısa_usdt] (Binance anlık görüntüsü)
        self.liq_bars: dict[int, list] = {}
        # DATA-010 işlem akışı: son barın aggTrade tabanlı delta'sı ve kesintisiz CVD (yalnız MATCH barlarla birikir)
        self.flow_last: dict | None = None
        self.cvd: object = None                       # Decimal | None (zincir koptu / başlamadı)
        self.cvd_bars = 0
        self.gap_count = 0
        self.late_count = 0
        self.source_conflicts = 0
        self.cross_source_confirmed = 0
        self.archive = None
        self.last_health: tuple | None = None
        # top-100 scanner: symbols beyond the configured core get their own WS connections;
        # an inactive scanned symbol is frozen (no requests, no health packets) so a short flap back into the
        # scan list is cheap; the engine evicts it for good after SCAN_EVICT_TTL_MS or past SCAN_EVICT_MAX_FROZEN
        # (see Engine._h_scan_set) - frozen state used to be kept forever, growing GC pause time with uptime (DATA-001
        # acceptance 22.12: GC avg 715 ms -> 1592 ms over ~20 h as the scan rotated through hundreds of symbols)
        self.scan = False
        self.scan_active = True
        self.scan_inactive_since: int | None = None   # recv_ms when scan_active last turned False (None while active)
        self.conn_market = "market"
        self.conn_public = "public"
