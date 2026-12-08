"""Backtest Laboratuvarı service: validates the request, prepares REAL historical Binance data
(local storage first, missing 15m candles via public REST /fapi/v1/klines), runs
backtest.engine.run_lab in a separate process (the live paper loop is not slowed down) and keeps
the results.  Historical data only - no order is ever sent.

Nothing is invented: missing candles stay missing (the strategies reset on a gap and the count is
reported), missing funding makes net PnL "funding not included", missing OI history makes S8
report OI_DATA_MISSING.  There is no historical news archive, so the news filter is NOT used.
"""
from __future__ import annotations

import asyncio
import copy
import json
import os
import threading
import time
import uuid
from datetime import datetime, timezone

from data_agent import common as DC
from data_agent.normalize import candle_from_rest, parse_exchange_info
from data_agent.rest import klines_weight
from strategy_agent.suite.settings import TRADING_SYMBOLS
from strategy_agent.suite.strategies import CLASSES, ORDER

IV = DC.INTERVAL_MS
DAY = 86_400_000
MAX_RANGE_DAYS = 400
S11_ID = "S11_CROSS_CRYPTO_LEAD_LAG"
S11_MAX_RANGE_DAYS = 14          # 1m history of up to 100 symbols per run (REST weight / memory on a home PC)
EARLIEST_MS = int(datetime(2019, 9, 1, tzinfo=timezone.utc).timestamp() * 1000)
MAX_TRADES_PER_RUN = 5000
KEEP_RESULTS = 100       # older result files are deleted only beyond this count (never overwritten)

ASSUMPTIONS = [
    "Sinyaller yalnızca KAPANMIŞ mumlardan üretilir; giriş ve strateji çıkışı bir sonraki 15m mumun açılışında "
    "(+ ayarlanan kayma) varsayılır.",
    "Aynı 15m mum içinde hem stop hem hedef görülürse önce STOP varsayılır (temkinli).",
    "Mum stopun ötesinde açılırsa (gap) çıkış açılış fiyatından yapılır.",
    "Emir defteri / spread / derinlik yok: onaylanan miktarın tamamı dolmuş varsayılır (kısmi dolum yok).",
    "Stop/hedef tetikleme için contract OHLC kullanılır (mark price geçmişi kullanılmaz).",
    "Haber filtresi KULLANILMAZ: geçmiş haber arşivi yok; geçmişe dönük haber üretilmez.",
    "Risk Ajanı limitleri (işlem başı risk, toplam risk, nominal, kaldıraç, günlük kayıp, düşüş kilidi) aynı kodla "
    "uygulanır; fiyat tabanı CANDLE_CLOSE_APPROX olarak etiketlenir.",
    "Tek strateji koşuları tam başlangıç sermayesini ayrı ayrı kullanır; PORTFÖY koşusu seçili stratejileri aynı "
    "Risk Ajanı limitleriyle birlikte çalıştırır.",
]
NOT_INCLUDED = [
    "Gerçek emir defteri etkisi ve piyasa etkisi (market impact)",
    "Spread (yalnızca sabit kayma bps)",
    "Kısmi dolum ve likidite yetersizliği",
    "Tasfiye (likidasyon) motoru: yalnızca Risk Ajanı'nın giriş öncesi tampon kontrolü",
    "Ağ / borsa kesintileri, emir reddi",
    "Haber kaynaklı engeller (geçmiş haber arşivi yok)",
]
DISCLAIMER = "Geçmiş sonuçlar geleceği garanti etmez. Bu bir simülasyondur; kâr veya optimal strateji iddiası değildir."


AUTO_WORKER_CAP = 4                                 # MQTP_DONANIM.md: ağır yerel iş en çok 4 işçi (iki bot + günlük kullanım)


def now_ms() -> int:
    return int(time.time() * 1000)


def parse_day(s, end=False):
    try:
        d = datetime.strptime(str(s), "%Y-%m-%d").replace(tzinfo=timezone.utc)
    except ValueError:
        return None
    ms = int(d.timestamp() * 1000)
    return ms + DAY if end else ms


MAX_SYMBOLS = 10        # one backtest: at most this many symbols (CPU / REST weight on a home PC)


def allowed_symbols(cfg, extra=None) -> list:
    """Core (BTC/ETH) + verified top-100 USDⓈ-M symbols (when the list is available)."""
    core = [s for s in TRADING_SYMBOLS if s in cfg.symbols]
    return core + sorted(set(extra or ()) - set(core))


# ---------------------------------------------------------------- T31: Backtest ayarı (strategy override)
OVERRIDE_FILE = "backtest_strategy_settings.json"      # its own file; backtest_settings.json is rewritten by every start()
OVERRIDE_BODY_KEYS = ("strategy_id", "params", "opt_filters", "base_revision")


def _same(a, b) -> bool:
    if isinstance(a, bool) or isinstance(b, bool):
        return type(a) is type(b) and a == b
    return a == b


def merge_override(live: dict, ov: dict | None) -> dict:
    """Effective entry = deepcopy(live) + override.params (update) + override.opt_filters (merged per filter, the same
    rule as SettingsStore.update).  Without an override the result equals the live entry exactly."""
    e = copy.deepcopy(live)
    ov = ov or {}
    if ov.get("params"):
        e["params"] = {**(e.get("params") or {}), **copy.deepcopy(ov["params"])}
    if ov.get("opt_filters"):
        of = copy.deepcopy(e.get("opt_filters") or {})
        for fid, v in ov["opt_filters"].items():
            of[fid] = {**(of.get(fid) or {}), **copy.deepcopy(v)} if isinstance(v, dict) else v
        e["opt_filters"] = of
    return e


def diff_override(live: dict, eff: dict) -> dict:
    """Only the fields of `eff` that differ from what the live entry effectively uses (a filter field missing in the
    live entry counts as its catalogue default).  Empty dict = follows live."""
    from strategy_agent.suite import optfilters as OF
    out = {}
    lp, ep = live.get("params") or {}, eff.get("params") or {}
    p = {k: copy.deepcopy(v) for k, v in ep.items() if k not in lp or not _same(lp[k], v)}
    if p:
        out["params"] = p
    lo, eo = live.get("opt_filters") or {}, eff.get("opt_filters") or {}
    of = {}
    for fid, v in eo.items():
        if not isinstance(v, dict):
            of[fid] = copy.deepcopy(v)
            continue
        base = {**(OF.defaults().get(fid) or {}), **(lo.get(fid) if isinstance(lo.get(fid), dict) else {})}
        d = {k: copy.deepcopy(x) for k, x in v.items() if k not in base or not _same(base[k], x)}
        if d:
            of[fid] = d
    if of:
        out["opt_filters"] = of
    return out


def override_fields(ov: dict | None) -> list[str]:
    out = [f"params.{k}" for k in sorted((ov or {}).get("params") or {})]
    for fid, v in sorted(((ov or {}).get("opt_filters") or {}).items()):
        out += [f"opt_filters.{fid}.{k}" for k in sorted(v)] if isinstance(v, dict) else [f"opt_filters.{fid}"]
    return out


def validate_entry(settings, sid, e) -> list[str]:
    """Same validator as the live store (strategy_agent.suite.settings.validate)."""
    from strategy_agent.suite import settings as SS
    syms = getattr(settings, "symbols", None) or TRADING_SYMBOLS
    ex = settings.extra() if hasattr(settings, "extra") else None
    return SS.validate(sid, e, syms, ex, keep=[x for x in (e.get("symbols") or []) if isinstance(x, str)])


def read_overrides(path) -> tuple[dict, str | None]:
    """({sid: {params, opt_filters, updated_at_ms}}, error).  A missing file is fine (no overrides); an unreadable
    / malformed one is an ERROR - never silently treated as 'no override'."""
    if not path or not os.path.exists(path):
        return {}, None
    try:
        with open(path, encoding="utf-8") as fh:
            d = json.load(fh)
        s = d.get("strategies") if isinstance(d, dict) else None
        if not isinstance(s, dict) or any(not isinstance(v, dict) for v in s.values()):
            return {}, "OVERRIDE_FILE_MALFORMED"
        return s, None
    except (OSError, ValueError):
        return {}, "OVERRIDE_FILE_UNREADABLE"


def validate_params(raw: dict, cfg, settings, t: int, extra=None, overrides=None):
    """Returns (params, errors).  No silent defaults: every field must be present.
    `overrides` ({sid: override}) = the Backtest ayarı layer; without it (or for a strategy without one) the entry is
    the live saved entry, exactly as before."""
    err = []
    if not isinstance(raw, dict):
        return None, ["istek gövdesi bir JSON nesnesi olmalı"]
    need = ("symbols", "start", "end", "strategies", "capital", "fee_bps", "slippage_bps", "include_fees",
            "include_slippage", "include_funding")
    miss = [k for k in need if k not in raw]
    if miss:
        return None, [f"eksik alan: {', '.join(miss)}"]
    syms = raw["symbols"]
    allowed = allowed_symbols(cfg, extra)
    if not isinstance(syms, list) or not syms or any(s not in allowed for s in syms) or len(set(syms)) != len(syms):
        err.append("semboller BTC/ETH veya doğrulanmış ilk 100 vadeli coin içinden en az bir tane olmalı"
                   + ("" if extra else " (ilk 100 listesi şu an doğrulanmış değil: yalnızca BTCUSDT / ETHUSDT)"))
    elif len(syms) > MAX_SYMBOLS:
        err.append(f"bir backtestte en fazla {MAX_SYMBOLS} sembol seçilebilir")
    strs = raw["strategies"]
    if not isinstance(strs, list) or not strs or any(s not in ORDER for s in strs) or len(set(strs)) != len(strs):
        err.append("en az bir geçerli strateji seçilmeli")
    else:
        for sid in strs:
            if not CLASSES[sid].available:
                err.append(f"{CLASSES[sid].name} backtest edilemez: {CLASSES[sid].unavailable_reason}")
        if S11_ID in strs:
            if not extra:
                err.append("Strateji 11: ilk 100 listesi doğrulanamadı; 1 dakikalık evren verisi kurulamaz")
            s0, e0 = parse_day(raw["start"]), parse_day(raw["end"], end=True)
            if s0 is not None and e0 is not None and e0 - s0 > S11_MAX_RANGE_DAYS * DAY:
                err.append(f"Strateji 11 seçiliyken en fazla {S11_MAX_RANGE_DAYS} gün seçilebilir (1 dk evren verisi)")
    start, end = parse_day(raw["start"]), parse_day(raw["end"], end=True)
    if start is None or end is None:
        err.append("tarih YYYY-AA-GG biçiminde olmalı")
    else:
        last_closed = DC.align_bar_open(t)
        end = min(end, last_closed)
        if start < EARLIEST_MS:
            err.append("başlangıç 2019-09-01'den önce olamaz")
        if end <= start:
            err.append("bitiş başlangıçtan sonra olmalı (ve geçmişte, kapanmış mumlarda)")
        elif end - start > MAX_RANGE_DAYS * DAY:
            err.append(f"en fazla {MAX_RANGE_DAYS} gün seçilebilir")
    for k, lo, hi in (("capital", 100, 10_000_000), ("fee_bps", 0, 50), ("slippage_bps", 0, 100)):
        v = raw[k]
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not (lo <= v <= hi):
            err.append(f"{k}: {lo} – {hi} aralığında sayı olmalı")
    for k in ("include_fees", "include_slippage", "include_funding"):
        if not isinstance(raw[k], bool):
            err.append(f"{k}: true/false olmalı")
    if "trailing_compare" in raw and not isinstance(raw["trailing_compare"], bool):
        err.append("trailing_compare: true/false olmalı")
    if "proof_desk" in raw and not isinstance(raw["proof_desk"], bool):
        err.append("proof_desk: true/false olmalı")
    # OPT-004 T32 (optional; absent -> behaviour identical to before)
    for k in ("include_spread", "opt004_report"):
        if k in raw and not isinstance(raw[k], bool):
            err.append(f"{k}: true/false olmalı")
    if "spread_bps" in raw:
        v = raw["spread_bps"]
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not (0 <= v <= 50):
            err.append("spread_bps: 0 – 50 aralığında sayı olmalı")
    if "entry_fill" in raw and raw["entry_fill"] not in ("NEXT_BAR_OPEN", "NEXT_BAR_CLOSE"):
        err.append("entry_fill: NEXT_BAR_OPEN veya NEXT_BAR_CLOSE olmalı")
    if err:
        return None, err
    # every strategy uses its own SAVED settings (time frame, symbols, parameters); no global override
    entries, per = {}, {}
    used_ov, live_entries = {}, {}
    for sid in strs:
        e = settings.get(sid)
        ov = (overrides or {}).get(sid)
        if ov and (ov.get("params") or ov.get("opt_filters")):
            m = merge_override(e, ov)
            verr = validate_entry(settings, sid, m)        # re-validated at run time; never falls back to live silently
            if verr:
                err.append(f"BACKTEST_OVERRIDE_INVALID:{sid}")
                err += [f"{CLASSES[sid].name}: {x}" for x in verr]
                continue
            live_entries[sid], used_ov[sid], e = e, copy.deepcopy(ov), m
        use = [s for s in e["symbols"] if s in syms]
        if not use:
            err.append(f"{CLASSES[sid].name}: kayıtlı sembolleri ({', '.join(e['symbols']) or 'yok'}) seçili "
                       f"sembollerle kesişmiyor")
        entries[sid] = e
        per[sid] = {"timeframe": e["timeframe"], "symbols": use, "hours": e["hours"], "params": e["params"]}
    if err:
        return None, err
    p = {"symbols": list(syms), "start_ms": start, "end_ms": end, "strategies": [s for s in ORDER if s in strs],
         "capital": float(raw["capital"]), "fee_bps": float(raw["fee_bps"]), "slippage_bps": float(raw["slippage_bps"]),
         "include_fees": raw["include_fees"], "include_slippage": raw["include_slippage"],
         "include_funding": raw["include_funding"], "start": raw["start"], "end": raw["end"],
         # optional (older saved forms do not have it): explicit False = no comparison runs
         "trailing_compare": bool(raw.get("trailing_compare", False)),
         # Kanıt Masası (backtest/proof.py): extra variant runs + report cards; nothing is changed by it
         "proof_desk": bool(raw.get("proof_desk", False)),
         "proof_budget": _proof_budget(cfg)}
    for k in ("include_spread", "opt004_report", "entry_fill"):        # T32: stored only when the form sent them
        if k in raw:
            p[k] = raw[k]
    if "spread_bps" in raw:
        p["spread_bps"] = float(raw["spread_bps"])
    out = {"p": p, "entries": entries, "per_strategy": per, "settings_version": settings.version}
    if used_ov:                                   # keys exist only when an override is in use
        out["overrides"], out["live_entries"] = used_ov, live_entries
    return out, []


def _proof_budget(cfg) -> int:
    v = getattr(getattr(cfg, "performance", None), "proof_max_variants", 40)
    try:
        return max(0, min(500, int(v)))
    except (TypeError, ValueError):
        return 40


EXECUTION_ASSUMPTIONS = {
    "signal_source": "yalnızca KAPANMIŞ 15m mumlar (üst zaman dilimleri bunlardan kurulur)",
    "entry_fill": "NEXT_BAR_OPEN: sinyal mumundan sonraki 15m mumun açılışı + ayarlanan kayma",
    "strategy_exit_fill": "NEXT_BAR_OPEN + kayma",
    "stop_target_same_bar": "STOP_FIRST: aynı mumda ikisi de görülürse önce stop (temkinli)",
    "gap": "mum stopun ötesinde açılırsa çıkış açılış fiyatından (gap etiketi)",
    "trigger_price": "contract OHLC (mark price geçmişi kullanılmaz)",
    "partial_fills": "YOK - onaylanan miktarın tamamı dolar",
    "order_book_spread_market_impact": "KAPSAM DIŞI - yalnızca sabit kayma bps",
    "liquidation_engine": "KAPSAM DIŞI - yalnızca Risk Ajanının giriş öncesi tasfiye tamponu kontrolü",
    "news_filter": "KULLANILMAZ - geçmiş haber arşivi yok (politika TECHNICAL_ONLY)",
    "open_interest": "S8: OI geçmişi yalnızca son ~30 gün; daha eskide OI_DATA_MISSING (sinyal yok, sıfır sayılmaz)",
    "unrealized_valuation": "dönem sonu açık pozisyon son 15m kapanışıyla değerlenir (CANDLE_CLOSE_APPROX)",
    "symbol_universe": "SURVIVORSHIP BIAS RİSKİ: semboller bugün doğrulanmış ilk 100 listesinden seçilir; geçmiş tarihlere ait "
                       "ilk 100 sıralaması projede yok, bu yüzden o dönemde listede olmayan / sonradan düşen coinler temsil "
                       "edilmez",
    "s11": "Strateji 11: 1 dk evren verisiyle (bugünkü ilk 100 listesi) aynı model kodu; model her karar sınırından 5 dk önce "
           "o ana kadarki veriyle yeniden eğitilir (yürüyen pencere); giriş kararı izleyen ilk 15 dk mumun açılışında "
           "(motor 15 dk adımla ilerler, 0–10 dk gecikme); işlem yalnızca backtest sembolleri ∩ S11 coinlerinde",
    "walk_forward": "test aralığı kronolojik 4 dilime ayrılır (by_period); stratejilerde eğitilen parametre yoktur, sonuçlardan "
                    "parametre/eşik seçilmez",
    "trailing_stop": "ortak Risk Yöneticisi takip stopu (BINANCE DEMO ile aynı kural, trailing-2): masraflar sonrası net "
                     "PnL > 0 → masraf ayarlı başabaş; MFE ≥ 0,5R → en iyi fiyat ∓ 0,75×ATR(14). Backtestte mark yerine "
                     "kapanmış 15m mumun kapanışı, en iyi fiyat için yüksek/düşük kullanılır; seviye SONRAKİ mumdan itibaren "
                     "geçerli (gelecek mum kullanılmaz); aynı mumda stop ve hedef → önce stop (muhafazakâr, alt zaman aralığı "
                     "verisi yok). Ücret, kayma ve funding backtest ayarlarından; funding verisi yoksa başabaş uygulanmaz.",
}


def _trail_effective(snap, sid, tf):
    if not snap:
        return None
    from risk_agent.trailing import TrailingSettings
    return TrailingSettings.from_snapshot(snap).effective(sid, tf)


def _opt004_meta(p, entries, bc):
    """OPT-004 T32: config hash, strategy / model versions, data period, cost assumptions of THIS run (a copy; the live
    config is never touched).  Failure -> UNRATED + reason, never a silent omission."""
    try:
        from backtest import opt004 as OPT
        from backtest.engine import risk_snapshot
        return OPT.run_meta(p, entries, risk_snapshot(bc).get("hash"))
    except Exception as e:                                       # noqa: BLE001 - reported
        return {"status": "UNRATED", "reason": f"OPT004_META_FAILED:{type(e).__name__}"}


def build_run_snapshot(cfg, v, jid, t, universe_ok=None):
    """Everything this run uses, copied ONCE when it starts.  The result and every text shown for it
    are produced from this snapshot - never from config.yaml or the (later changed) form."""
    import hashlib
    from backtest.engine import bt_config, risk_snapshot
    from coordinator.scoring import config_version
    p = copy.deepcopy(v["p"])
    run_id = "bt-" + jid
    strategies = []
    for sid in p["strategies"]:
        e = v["entries"][sid]
        strategies.append({"strategy_id": sid, "name": CLASSES[sid].name, "timeframe": e["timeframe"],
                           "symbols_saved": list(e["symbols"]), "symbols_in_run": v["per_strategy"][sid]["symbols"],
                           "hours": copy.deepcopy(e["hours"]), "params": copy.deepcopy(e["params"]),
                           "active_in_live_settings": e.get("active"), "config_version": config_version(e),
                           "trailing_stop": _trail_effective(p.get("trailing"), sid, e["timeframe"])})
        ov = (v.get("overrides") or {}).get(sid)       # T31: which settings layer this strategy ran with
        live_e = (v.get("live_entries") or {}).get(sid, e)
        strategies[-1]["settings_source"] = "BACKTEST_OVERRIDE" if ov else "LIVE_SAVED"
        strategies[-1]["override"] = None if not ov else {k: copy.deepcopy(ov[k]) for k in ("params", "opt_filters") if ov.get(k)}
        strategies[-1]["live_config_version"] = config_version(live_e)
        if "opt_filters" not in strategies[-1]:     # OPT-004 T18: enabled filters are part of the run record (none -> key absent)
            _of = {k: copy.deepcopy(x) for k, x in (e.get("opt_filters") or {}).items()
                   if isinstance(x, dict) and x.get("enabled") is True}
            if _of:
                strategies[-1]["opt_filters"] = _of
    bc = bt_config(cfg, p)
    snap = {
        "run_id": run_id, "result_id": jid,
        "mode": "BACKTEST · geçmiş veri · izole simülasyon (Binance'e emir göndermez)",
        "symbols": list(p["symbols"]), "strategies": strategies,
        "settings_version": v["settings_version"],
        "range": {"start": p["start"], "end": p["end"], "start_ms": p["start_ms"], "end_ms": p["end_ms"],
                  "start_utc": DC.iso(p["start_ms"]), "end_utc": DC.iso(p["end_ms"]),
                  "semantics": "[başlangıç, bitiş): açılış zamanı başlangıç günü 00:00 UTC (dahil) ile bitiş "
                               "gününün ertesi 00:00 UTC'si veya son kapanmış mum (hariç) arasındaki 15m mumlar"},
        "capital_usdt": p["capital"],
        "sizing_capital_usdt": bc.risk.bot_capital_usdt,
        "global_risk_capital_usdt": getattr(cfg.risk, "bot_capital_usdt", None),
        "capital_note": ("Pozisyon boyutlandırması, kilitler ve getiri bu koşunun başlangıç sermayesiyle yapılır. "
                         "config.yaml risk.bot_capital_usdt canlı BINANCE DEMO risk hesabı içindir ve bu koşuyu etkilemez."),
        "costs": {"include_fees": p["include_fees"], "fee_bps": p["fee_bps"] if p["include_fees"] else 0.0,
                  "fee_bps_form": p["fee_bps"], "include_slippage": p["include_slippage"],
                  "slippage_bps": p["slippage_bps"] if p["include_slippage"] else 0.0,
                  "slippage_bps_form": p["slippage_bps"], "include_funding": p["include_funding"]},
        "risk": risk_snapshot(bc),
        "opt004": _opt004_meta(p, v["entries"], bc),
        "risk_limits_profile": copy.deepcopy(p.get("risk_limits_info")) or {"env": "BACKTEST", "source": "config.yaml"},
        "execution_assumptions": dict(EXECUTION_ASSUMPTIONS),
        "trailing_stop": {"settings": copy.deepcopy(p.get("trailing")), "compare": p.get("trailing_compare"),
                          "component": "risk_agent/trailing.py (BINANCE DEMO ile aynı kural: decide())"},
        "universe_verified_at_start": universe_ok,
        "requested_at_ms": t,
    }
    snap["snapshot_hash"] = hashlib.sha256(json.dumps(snap, sort_keys=True, default=str).encode()).hexdigest()[:16]
    return snap


REQUIRED_RUN_FIELDS = ("run_id", "symbols", "strategies", "range", "capital_usdt", "sizing_capital_usdt", "costs",
                       "risk", "execution_assumptions", "snapshot_hash")


PROOF_LINK_FILE = "proof_results.json"


def link_proof(bt_dir, job_id, p, entries, proof_out, t):
    """OPT-003 U7: keep the LATEST Kanıt Masası card summary per strategy (data/backtests/proof_results.json), keyed
    by the strategy's config version, so the strategy card shows which settings the proof belongs to.  A proof of an
    older config version stays visible but is marked as not matching the current settings by the reader."""
    if not bt_dir or not proof_out:
        return None
    from coordinator.scoring import config_version
    path = os.path.join(bt_dir, PROOF_LINK_FILE)
    cur = read_proof_links(bt_dir)
    for sid, c in (proof_out.get("cards") or {}).items():
        e = entries.get(sid) or {}
        cur[sid] = {"job_id": job_id, "at_ms": t, "config_version": config_version(e),
                    "period": {"start_ms": p.get("start_ms"), "end_ms": p.get("end_ms")}, "symbols": p.get("symbols"),
                    "passed": c.get("passed"), "total": c.get("total"), "unrated": c.get("unrated"),
                    "gates": {g["id"]: g["status"] for g in c.get("gates") or []}, "headline": c.get("headline")}
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(cur, fh, ensure_ascii=False, default=str)
    os.replace(tmp, path)
    return cur


def read_proof_links(bt_dir) -> dict:
    path = os.path.join(bt_dir, PROOF_LINK_FILE) if bt_dir else None
    if not path or not os.path.exists(path):
        return {}
    try:
        with open(path, encoding="utf-8") as fh:
            d = json.load(fh)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def proof_for(bt_dir, sid, entry) -> dict | None:
    """Latest proof of a strategy with `matches_current_settings` (config version equality)."""
    r = read_proof_links(bt_dir).get(sid)
    if not r:
        return None
    from coordinator.scoring import config_version
    return {**r, "matches_current_settings": r.get("config_version") == config_version(entry or {})}


def _low_priority():
    """Backtest worker processes run below the live process: live streams, strategy evaluation
    and the UI always get the CPU first (Windows: BELOW_NORMAL_PRIORITY_CLASS; POSIX: nice +10)."""
    try:
        if os.name == "nt":
            import ctypes
            k = ctypes.windll.kernel32
            k.SetPriorityClass(k.GetCurrentProcess(), 0x00004000)
        else:
            os.nice(10)
    except Exception:                                # noqa: BLE001 - priority is best effort
        pass


class BacktestService:
    def __init__(self, cfg, rest, storage, engine, settings, data_dir, clock=now_ms, use_process=True, universe=None,
                 trailing=None):
        self.cfg, self.rest, self.storage, self.engine, self.settings = cfg, rest, storage, engine, settings
        self.universe = universe                  # callable -> verified top-100 symbols or None
        self.clock, self.use_process = clock, use_process
        self.dir = os.path.join(data_dir, "backtests") if data_dir else None
        self.settings_path = os.path.join(data_dir, "backtest_settings.json") if data_dir else None
        self.limits_path = os.path.join(data_dir, "risk_limits.json") if data_dir else None   # Risk Ayarları (BACKTEST)
        self.override_path = os.path.join(data_dir, OVERRIDE_FILE) if data_dir else None      # T31 Backtest ayarı
        self._ov_lock = threading.Lock()
        if self.dir:
            os.makedirs(self.dir, exist_ok=True)
        self.job = None
        self.last_result = None
        self.task = None
        self.pool = None
        if trailing is None:                       # same defaults as the live Risk Manager (config.yaml)
            from risk_agent.trailing import TrailingSettings
            tc = getattr(cfg, "trailing_stop", None)
            trailing = TrailingSettings({k: getattr(tc, k) for k in ("enabled", "activation_r", "atr_mult", "atr_period",
                                                                     "management_interval") if tc is not None and hasattr(tc, k)})
        self.trailing = trailing                   # live runner passes the UI-saved settings

    # ----------------------------------------------------------------- config
    def config_view(self):
        extra = self.universe() if self.universe is not None else None
        core = [s for s in TRADING_SYMBOLS if s in self.cfg.symbols]
        selected = self.settings.selected(active_only=False) if hasattr(self.settings, "selected") else set()
        # offered: core + coins selected in any strategy (still in the verified list)
        allowed = core + sorted(s for s in selected - set(core) if extra and s in extra)
        cov = {}
        for s in allowed:
            r = self.storage.candle_range(s) if self.storage else None
            cov[s] = {"local_first_ms": r["first_ms"], "local_last_ms": r["last_ms"], "local_count": r["count"]} if r else None
        x = self.cfg.execution
        strategies = []
        ovs, ov_err = read_overrides(self.override_path)
        for sid in ORDER:
            e = self.settings.get(sid)
            c = CLASSES[sid]
            strategies.append({"strategy_id": sid, "number": ORDER.index(sid) + 1, "name": c.name,
                               "timeframe": e["timeframe"], "symbols": e["symbols"], "active": e["active"],
                               "data_needs": c.data_needs, "research": c.research, "available": c.available,
                               "unavailable_reason": c.unavailable_reason, "htf": c.htf,
                               "has_override": bool(ovs.get(sid) and (ovs[sid].get("params") or ovs[sid].get("opt_filters")))})
        return {"exchange": "Binance USDⓈ-M (perpetual)", "symbols": allowed, "strategies": strategies,
                "max_symbols": MAX_SYMBOLS, "universe_verified": bool(extra),
                "defaults_from_config": {"capital": self.cfg.risk.bot_capital_usdt,
                                         "fee_bps": None if x.taker_fee_rate is None else round(x.taker_fee_rate * 10000, 4),
                                         "fee_source": x.fee_rate_source,
                                         "slippage_bps": x.candle.slippage_bps},
                "limits": {"max_range_days": MAX_RANGE_DAYS, "earliest": "2019-09-01", "capital": [100, 10_000_000],
                           "fee_bps": [0, 50], "slippage_bps": [0, 100]},
                "local_coverage": cov, "assumptions": ASSUMPTIONS, "not_included": NOT_INCLUDED,
                "news_note": "Haber filtresi backtestte kullanılmaz: geçmiş haber arşivi yok.",
                "oi_note": "S8 için açık pozisyon (OI) geçmişi Binance'te yalnızca son ~30 gün için var; daha eski "
                           "aralıklarda S8 sinyal üretmez (OI_DATA_MISSING).",
                "saved": self.load_saved(), "disclaimer": DISCLAIMER, "override_error": ov_err,
                "label": "Geçmiş veri · emir göndermez"}

    # ------------------------------------------------- T31: Backtest ayarı (params + opt_filters only)
    def _revision(self, sid, live, ov) -> str:
        import hashlib
        body = {"ov": ov or {}, "live_params": live.get("params"), "live_of": live.get("opt_filters")}
        return hashlib.sha256(json.dumps(body, sort_keys=True, default=str).encode()).hexdigest()[:16]

    def strategy_override_view(self, sid) -> dict:
        if sid not in CLASSES:
            return {"status": "UNRATED", "reasons": ["UNKNOWN_STRATEGY"], "errors": ["bilinmeyen strateji"]}
        live = self.settings.get(sid)
        ovs, rerr = read_overrides(self.override_path)
        ov = {k: x for k, x in (ovs.get(sid) or {}).items() if k in ("params", "opt_filters") and x}
        eff = merge_override(live, ov)
        errors = ([rerr] if rerr else []) + (validate_entry(self.settings, sid, eff) if ov else [])
        return {"strategy_id": sid, "override": ov, "updated_at_ms": (ovs.get(sid) or {}).get("updated_at_ms"),
                "effective": {"params": eff.get("params"), "opt_filters": eff.get("opt_filters") or {}},
                "live": {"params": live.get("params"), "opt_filters": live.get("opt_filters") or {}},
                "differs": bool(ov), "diff_fields": override_fields(ov), "revision": self._revision(sid, live, ov),
                "locked_from_live": {"timeframe": live.get("timeframe"), "symbols": live.get("symbols"),
                                     "hours": live.get("hours")},
                "errors": errors, "scope": ["params", "opt_filters"], "settings_file": OVERRIDE_FILE}

    def _write_override(self, sid, ov):
        """Atomic (tmp + os.replace); the entry of `sid` is replaced / deleted, the others stay."""
        if not self.override_path:
            raise OSError("data dizini yok")
        cur, _ = read_overrides(self.override_path)
        cur = dict(cur)
        if ov:
            cur[sid] = {**ov, "updated_at_ms": self.clock()}
        else:
            cur.pop(sid, None)
        ver = 0
        try:
            with open(self.override_path, encoding="utf-8") as fh:
                ver = int((json.load(fh) or {}).get("version", 0))
        except (OSError, ValueError, TypeError, AttributeError):
            pass
        tmp = self.override_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump({"version": ver + 1, "updated_at_ms": self.clock(), "strategies": cur}, fh, ensure_ascii=False, indent=1)
        os.replace(tmp, self.override_path)

    def _override_guard(self, sid, base_revision):
        if sid not in CLASSES:
            return 404, {"error": "bilinmeyen strateji"}
        if not self.override_path:
            return 503, {"error": "backtest veri dizini yok"}
        if not CLASSES[sid].available:
            return 400, {"error": f"{CLASSES[sid].name} backtest edilemez: {CLASSES[sid].unavailable_reason}",
                         "errors": ["STRATEGY_NOT_AVAILABLE"]}
        if not isinstance(base_revision, str) or not base_revision:
            return 400, {"error": "base_revision gerekli", "errors": ["BASE_REVISION_REQUIRED"]}
        return None

    def save_strategy_override(self, sid, body, base_revision):
        """Only params + opt_filters.  effective = current effective entry (live + stored override) + body (params.update,
        opt_filters merged per filter) -> settings.validate; invalid -> 400 and nothing is written.  Only fields that
        differ from the live entry are stored.  The live SettingsStore is never touched."""
        g = self._override_guard(sid, base_revision)
        if g:
            return g
        if not isinstance(body, dict):
            return 400, {"error": "JSON nesnesi bekleniyor"}
        unknown = sorted(set(body) - set(OVERRIDE_BODY_KEYS))
        if unknown:
            return 400, {"error": "geçersiz ayar", "errors": [f"bilinmeyen alan (kapsam yalnız params + opt_filters): {unknown}"]}
        for k in ("params", "opt_filters"):
            if k in body and not isinstance(body[k], dict):
                return 400, {"error": "geçersiz ayar", "errors": [f"{k} bir nesne olmalı"]}
        with self._ov_lock:
            live = self.settings.get(sid)
            ovs, rerr = read_overrides(self.override_path)
            if rerr:
                return 400, {"error": "override dosyası okunamadı", "errors": [rerr]}
            cur = {k: x for k, x in (ovs.get(sid) or {}).items() if k in ("params", "opt_filters") and x}
            if base_revision != self._revision(sid, live, cur):
                return 409, {"error": "override başka bir yerde değişti; yeniden yükleyin", "errors": ["REVISION_MISMATCH"],
                             "revision": self._revision(sid, live, cur)}
            eff = merge_override(live, cur)
            patch = {k: body[k] for k in ("params", "opt_filters") if k in body}
            eff = merge_override(eff, patch)
            if not getattr(CLASSES[sid], "bar_driven", True):
                if any(isinstance(v, dict) and v.get("enabled") is True for v in (eff.get("opt_filters") or {}).values()):
                    return 400, {"error": "geçersiz ayar", "errors": ["FILTERS_NOT_CONNECTED: bu strateji mum tabanlı değil"]}
            err = validate_entry(self.settings, sid, eff)
            if err:
                return 400, {"error": "geçersiz ayar", "errors": err}
            ov = diff_override(live, eff)
            try:
                self._write_override(sid, ov)
            except OSError as e:
                return 500, {"error": "override yazılamadı", "errors": [type(e).__name__]}
            return 200, {"ok": True, **self.strategy_override_view(sid),
                         "note": "yalnız Backtest ayarı; canlı strateji ayarı değişmedi, koşu başlatılmadı"}

    def reset_strategy_override(self, sid, base_revision):
        g = self._override_guard(sid, base_revision)
        if g:
            return g
        with self._ov_lock:
            live = self.settings.get(sid)
            ovs, rerr = read_overrides(self.override_path)
            if rerr:
                return 400, {"error": "override dosyası okunamadı", "errors": [rerr]}
            cur = {k: x for k, x in (ovs.get(sid) or {}).items() if k in ("params", "opt_filters") and x}
            if base_revision != self._revision(sid, live, cur):
                return 409, {"error": "override başka bir yerde değişti; yeniden yükleyin", "errors": ["REVISION_MISMATCH"],
                             "revision": self._revision(sid, live, cur)}
            try:
                self._write_override(sid, None)
            except OSError as e:
                return 500, {"error": "override silinemedi", "errors": [type(e).__name__]}
            return 200, {"ok": True, **self.strategy_override_view(sid), "note": "override silindi; canlı ayar izleniyor"}

    def load_saved(self):
        if not self.settings_path or not os.path.exists(self.settings_path):
            return None
        try:
            with open(self.settings_path, encoding="utf-8") as fh:
                return json.load(fh)
        except (OSError, ValueError):
            return None

    def save_settings(self, raw):
        if not isinstance(raw, dict):
            return 400, {"error": "JSON nesnesi bekleniyor"}
        keep = {k: raw[k] for k in ("symbols", "start", "end", "strategies", "capital", "fee_bps", "slippage_bps",
                                    "include_fees", "include_slippage", "include_funding") if k in raw}
        if self.settings_path:
            tmp = self.settings_path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump({**keep, "saved_at_ms": self.clock()}, fh, ensure_ascii=False)
            os.replace(tmp, self.settings_path)
        return 200, {"ok": True, "saved": keep}

    # ------------------------------------------------------------------- run
    def start(self, raw):
        if self.job and self.job["state"] in ("QUEUED", "LOADING_DATA", "RUNNING"):
            return 409, {"error": "bir backtest zaten çalışıyor", "job": self.status_view()}
        ovs, ov_err = read_overrides(self.override_path)
        if ov_err:                                   # never run silently on live settings when the override layer is unreadable
            return 400, {"error": "geçersiz backtest ayarı", "errors": [f"BACKTEST_OVERRIDE_FILE_INVALID:{ov_err}"]}
        v, err = validate_params(raw, self.cfg, self.settings, self.clock(),
                                 self.universe() if self.universe is not None else None, overrides=ovs)
        if err:
            return 400, {"error": "geçersiz backtest ayarı", "errors": err}
        self.save_settings(raw)
        v["p"]["trailing"] = self.trailing.snapshot()           # frozen: later UI changes do not affect this run
        from risk_agent.manager import RiskManager
        profs, lerr = RiskManager.read_profiles(self.limits_path)
        v["p"]["risk_limits"] = dict(((profs.get("BACKTEST") or {}).get("limits")) or {})   # frozen copy
        v["p"]["risk_limits_info"] = {"env": "BACKTEST", "overrides": dict(v["p"]["risk_limits"]), "load_error": lerr,
                                      "version": (profs.get("BACKTEST") or {}).get("version"),
                                      "source": "Risk Ayarları · BACKTEST profili (data/risk_limits.json)"
                                      if v["p"]["risk_limits"] else "config.yaml (BACKTEST profilinde değişiklik yok)"}
        jid = time.strftime("%Y%m%d-%H%M%S", time.gmtime(self.clock() / 1000)) + "-" + uuid.uuid4().hex[:6]
        try:
            run = build_run_snapshot(self.cfg, v, jid, self.clock(),
                                     None if self.universe is None else self.universe() is not None)
        except Exception as e:                       # noqa: BLE001 - no run without a complete snapshot
            return 500, {"error": "koşu kaydı oluşturulamadı", "errors": [repr(e)[:300]]}
        v["p"]["run_id"] = run["run_id"]
        v["run"] = run
        self.job = {"id": jid, "run_id": run["run_id"], "state": "QUEUED", "progress": 0.0, "message": "sırada",
                    "created_ms": self.clock(), "params": v["p"], "per_strategy": v["per_strategy"], "error": None,
                    "data": {}}
        self.task = asyncio.ensure_future(self._run(v))
        return 202, {"ok": True, "job": self.status_view()}

    def status_view(self):
        j = self.job
        if j is None:
            return {"state": "IDLE"}
        out = {k: j.get(k) for k in ("id", "run_id", "state", "progress", "message", "created_ms", "params", "error", "data")}
        if j["state"] == "RUNNING" and self.dir:
            try:
                with open(os.path.join(self.dir, j["id"], "progress.json"), encoding="utf-8") as fh:
                    pr = json.load(fh)
                out["progress"], out["message"] = 0.3 + 0.7 * pr["progress"], pr["message"]
            except (OSError, ValueError):
                pass
        return out

    def _set(self, **kw):
        self.job.update(kw)

    async def _run(self, v):
        p = v["p"]
        try:
            self._set(state="LOADING_DATA", message="geçmiş mumlar hazırlanıyor", progress=0.02, started_ms=self.clock())
            warm = self._warm_need(v)
            candles, cov = {}, {}
            for i, s in enumerate(p["symbols"]):
                cs, c = await self._candles(s, p["start_ms"] - warm * IV, p["end_ms"], p["start_ms"])
                candles[s], cov[s] = cs, c
                self._set(progress=0.05 + 0.15 * (i + 1) / len(p["symbols"]))
            if not any(c["test_bars"] for c in cov.values()):
                errs = sorted({e for c in cov.values() for e in c["rest_errors"]})
                raise RuntimeError("seçilen aralık için hiç doğrulanmış mum yok; Binance REST: "
                                   + ("; ".join(errs[:3]) if errs else "veri dönmedi"))
            filters, fprob = await self._filters(p["symbols"])
            if fprob:
                raise RuntimeError("; ".join(fprob))
            minute_stat = None
            s11_arrays = None
            if S11_ID in p["strategies"]:
                s11_arrays, minute_stat = await self._s11_minutes(p, v["entries"][S11_ID])
            need_market = "S08_FUNDING_OI" in p["strategies"]
            funding_exec, market, fstat = None, None, {"included": False, "note": "funding hariç tutuldu (ayar)"}
            if p["include_funding"] or need_market:
                self._set(message="funding geçmişi alınıyor", progress=0.22)
                fund, fst = {}, {}
                for s in p["symbols"]:
                    fund[s], fst[s] = await self._funding(s, p["start_ms"] - 40 * DAY, p["end_ms"])
                ok = all(x["ok"] for x in fst.values())
                if p["include_funding"]:
                    funding_exec = {s: [{"t": r["t"], "rate": r["rate"], "mark_price": r["mark_price"]} for r in fund[s]]
                                    for s in p["symbols"]} if ok else None
                    fstat = {"included": ok, "per_symbol": fst,
                             "note": "gerçek Binance funding kayıtları" if ok else
                             "funding alınamadı: net PnL 'funding dahil değil' olarak işaretlenir (sıfır varsayılmaz)"}
                if need_market:
                    market = {s: {"funding": {r["t"]: {"rate": r["rate"], "recv_ms": r["t"]} for r in fund[s]}, "oi": {}}
                              for s in p["symbols"]}
            oistat = None
            if need_market:
                self._set(message="OI geçmişi alınıyor (yalnızca son ~30 gün mevcut)", progress=0.26)
                oistat = {}
                for s in p["symbols"]:
                    oi, st = await self._oi(s)
                    market[s]["oi"], oistat[s] = oi, st
            if s11_arrays is not None:
                market = dict(market or {})
                market["__s11__"] = s11_arrays             # 1m universe history for Strategy 11 (not a symbol)
            self._set(state="RUNNING", message="stratejiler çalışıyor", progress=0.3,
                      data={"candles": cov, "funding": fstat, "open_interest": oistat, "warmup_bars": warm,
                            "s11_minutes": minute_stat})
            job_dir = os.path.join(self.dir, self.job["id"]) if self.dir else None
            if job_dir:
                os.makedirs(job_dir, exist_ok=True)
            res = await self._execute(job_dir, p, candles, market, filters, funding_exec, v["entries"])
            for r in [res["portfolio"]] + list(res["singles"].values()):
                if len(r["trades"]) > MAX_TRADES_PER_RUN:
                    r["trades_truncated"] = len(r["trades"])
                    r["trades"] = r["trades"][-MAX_TRADES_PER_RUN:]
            run = v["run"]
            import hashlib
            run_now = {k: x for k, x in run.items() if k != "snapshot_hash"}
            same = hashlib.sha256(json.dumps(run_now, sort_keys=True, default=str).encode()).hexdigest()[:16] \
                == run["snapshot_hash"]
            run = {**run, "started_ms": self.job.get("started_ms"), "finished_ms": self.clock(),
                   "data_coverage": self.job["data"]}
            res["portfolio"]["integrity"].append({"id": "RUN_SNAPSHOT_UNCHANGED", "ok": same,
                                                  "detail": "koşu parametreleri başlangıçta dondurulan kayıtla aynı"
                                                  if same else "koşu parametreleri koşu sırasında değişti"})
            miss = [k for k in REQUIRED_RUN_FIELDS if run.get(k) in (None, "", [])]
            res["portfolio"]["integrity"].append({"id": "RUN_SNAPSHOT_COMPLETE", "ok": not miss,
                                                  "detail": "eksik alan: " + ", ".join(miss) if miss else "tüm alanlar var"})
            out = {"id": self.job["id"], "run_id": run["run_id"], "run": run, "created_ms": self.job["created_ms"],
                   "finished_ms": self.clock(),
                   "params": p, "per_strategy": v["per_strategy"], "settings_version": v["settings_version"],
                   "strategy_names": {sid: CLASSES[sid].name for sid in p["strategies"]},
                   "data": self.job["data"], "assumptions": ASSUMPTIONS, "not_included": NOT_INCLUDED,
                   "news_filter": "KULLANILMADI (geçmiş haber arşivi yok)",
                   "costs": {"fees": p["include_fees"], "fee_bps": p["fee_bps"] if p["include_fees"] else 0,
                             "slippage": p["include_slippage"],
                             "slippage_bps": p["slippage_bps"] if p["include_slippage"] else 0,
                             "funding": fstat},
                   "disclaimer": DISCLAIMER, "label": "Geçmiş veri · emir göndermez", **res}
            bad = [c["id"] for r_ in [res["portfolio"]] + list(res["singles"].values()) for c in r_.get("integrity") or []
                   if not c["ok"]]
            out["integrity_status"] = "OK" if not bad else "INCONSISTENT"
            out["integrity_failed"] = sorted(set(bad))
            out["result_format"] = 2
            out["opt004"] = self._opt004_summary(p, run, res)
            if self.dir:
                path = os.path.join(self.dir, self.job["id"] + ".json")
                with open(path + ".tmp", "w", encoding="utf-8") as fh:
                    json.dump(out, fh, ensure_ascii=False, default=str)
                os.replace(path + ".tmp", path)
                self._prune()
            self.last_result = out
            self._set(state="DONE", progress=1.0, message=f"tamamlandı ({res['elapsed_s']} sn)")
            if getattr(self, "on_done", None):
                try:
                    self.on_done()                  # coordinator scores are refreshed from the new result
                except Exception:                   # noqa: BLE001 - the result itself is already saved
                    pass
        except Exception as e:                                  # visible, never a fake result
            self._set(state="ERROR", message="hata", error=str(e)[:500])

    def _opt004_summary(self, p, run, res) -> dict:
        """Run-level T32 block: the frozen meta, historical-universe coverage (UNRATED + reason when the archive does not
        reach the period) and the portfolio run's OPT-004 report (only when `opt004_report` was on)."""
        from backtest import opt004 as OPT
        try:
            cov = OPT.universe_coverage(os.path.dirname(self.dir) if self.dir else None, p["start_ms"], p["end_ms"],
                                        p["symbols"])
        except Exception as e:                                   # noqa: BLE001
            cov = {"status": "UNRATED", "reason": f"UNIVERSE_COVERAGE_FAILED:{type(e).__name__}"}
        return {"meta": run.get("opt004"), "universe": cov,
                "report": (res.get("portfolio") or {}).get("opt004") if p.get("opt004_report") else
                {"status": "NOT_REQUESTED", "reason": "opt004_report=false"},
                "model_compat": OPT.model_compat(),
                "tools": {"proof_desk": bool(p.get("proof_desk")), "walk_forward": "by_period (4 dilim) + Kanıt Masası WF",
                          "oos": "Kanıt Masası kapıları", "baseline": "rastgele giriş + al-tut (Kanıt Masası)",
                          "filter_ablation": "Kanıt Masası FABL (yalnız açık filtre varsa)"}}

    def workers(self) -> int:
        """performance.backtest_workers: a number (1..16), or "auto" = CPU cores - 1 but at most AUTO_WORKER_CAP:
        the target PC is shared with the stock bot and daily use, heavy local work gets <= 4 workers
        (MQTP_DONANIM.md rule 1).  An explicit number is the user's choice and is kept."""
        w = getattr(getattr(self.cfg, "performance", None), "backtest_workers", 1)
        if w == "auto":
            w = min(AUTO_WORKER_CAP, (os.cpu_count() or 2) - 1)
        try:
            return max(1, min(16, int(w)))
        except (TypeError, ValueError):
            return 1

    async def _execute(self, job_dir, p, candles, market, filters, funding, entries):
        """Every strategy run of the lab (+ the portfolio run) is independent: they run in parallel
        worker processes (performance.backtest_workers).  Each run has its own fresh agents, so
        nothing is shared between them; the result is the same as the sequential path."""
        base = copy.deepcopy(self.cfg)
        from backtest.engine import lab_jobs, run_job, run_lab, run_trailing_compare
        if self.use_process and job_dir:
            import concurrent.futures as cf
            import multiprocessing as mp
            try:
                n = self.workers()
                if self.pool is None or getattr(self, "_pool_n", None) != n:
                    if self.pool is not None:
                        self.pool.shutdown(wait=False, cancel_futures=True)
                    self.pool = cf.ProcessPoolExecutor(max_workers=n, mp_context=mp.get_context("spawn"),
                                                       initializer=_low_priority)
                    self._pool_n = n
                loop = asyncio.get_running_loop()
                from backtest import proof as PF
                from backtest import trailing_compare as TCMP
                jobs = lab_jobs(p) + TCMP.jobs(p) + PF.jobs(p, entries, int(p.get("proof_budget") or 40))
                futs = {asyncio.wrap_future(self.pool.submit(run_job, base, p, candles, market, filters, funding,
                                                             entries, label, active)): label for label, active in jobs}
                results, done = {}, 0
                self._set(message=f"{len(jobs)} koşu, {n} paralel süreç")
                for f in asyncio.as_completed(list(futs)):
                    try:
                        r = await f
                    except ValueError:                  # a Kanıt Masası variant that cannot run: recorded there
                        done += 1
                        continue
                    results[r["label"]] = r
                    done += 1
                    self._set(progress=0.3 + 0.65 * done / len(jobs), message=f"{done}/{len(jobs)} koşu tamamlandı ({n} paralel süreç)")
                self.job["data"]["parallel_workers"] = n
                res = await asyncio.to_thread(run_lab, base, p, candles, market, filters, funding, entries, None,
                                              {k: v for k, v in results.items()
                                               if not k.startswith(TCMP.PREFIX) and not k.startswith(PF.PREFIX)})
                res["trailing_compare"] = await asyncio.to_thread(run_trailing_compare, base, p, candles, market, filters,
                                                                  funding, entries, results)
                res["proof"] = await self._proof(base, p, candles, market, filters, funding, entries, res, results)
                return json.loads(json.dumps(res, default=str))
            except (cf.process.BrokenProcessPool, OSError, PermissionError, ImportError) as e:
                self.pool = None
                self.job["data"]["process_fallback"] = f"ayrı süreç başlatılamadı ({type(e).__name__}); iş parçacığında çalıştı"

        def prog(x, msg):
            self._set(progress=0.3 + 0.7 * x, message=msg)
        res = await asyncio.to_thread(run_lab, base, p, candles, market, filters, funding, entries, prog)
        res["trailing_compare"] = await asyncio.to_thread(run_trailing_compare, base, p, candles, market, filters,
                                                          funding, entries, None, prog)
        res["proof"] = await self._proof(base, p, candles, market, filters, funding, entries, res, None, prog)
        return json.loads(json.dumps(res, default=str))

    async def _proof(self, base, p, candles, market, filters, funding, entries, res, results, prog=None):
        """Kanıt Masası cards + the variant log (data/backtests/variant_log.jsonl: every run of every strategy, so the
        luck check knows how many variants were tried)."""
        if not p.get("proof_desk"):
            return None
        from backtest import proof as PF
        from backtest.engine import run_proof
        log = os.path.join(self.dir, "variant_log.jsonl") if self.dir else None
        ledger = PF.read_ledger(log)
        lim = (p.get("risk_limits") or {}).get("drawdown_lock_pct") or getattr(self.cfg.risk, "drawdown_lock_pct", 6.0)
        tz = getattr(self.cfg.risk, "day_timezone", "Europe/Istanbul")
        per = {sid: {"timeframe": e.get("timeframe"), "symbols": [s for s in e.get("symbols") or [] if s in p["symbols"]]}
               for sid, e in entries.items()}
        out = await asyncio.to_thread(run_proof, base, p, candles, market, filters, funding, entries, res["singles"],
                                      results, ledger, float(lim), per, prog, tz)
        if out is None:
            return None
        vres = out.pop("_variant_results", {})
        if log:
            try:
                with open(log, "a", encoding="utf-8") as fh:
                    for row in PF.log_rows(self.job["id"] if self.job else None, p, res["singles"], vres, self.clock()):
                        fh.write(json.dumps(row, ensure_ascii=False) + "\n")
            except OSError as e:
                out["variant_log_error"] = str(e)[:200]
        out["variant_log"] = "data/backtests/variant_log.jsonl" if log else None
        try:                                                 # OPT-003 U7: proof result linked to the strategy card
            link_proof(self.dir, self.job["id"] if self.job else None, p, entries, out, self.clock())
        except (OSError, ValueError, TypeError) as e:
            out["proof_link_error"] = str(e)[:200]
        return out

    def _prune(self):
        fs = sorted(f for f in os.listdir(self.dir) if f.endswith(".json"))
        for f in fs[:-KEEP_RESULTS]:
            try:
                os.remove(os.path.join(self.dir, f))
            except OSError:
                pass

    def list_results(self):
        if not self.dir:
            return []
        out = []
        for f in sorted((f for f in os.listdir(self.dir) if f.endswith(".json")), reverse=True):
            try:
                with open(os.path.join(self.dir, f), encoding="utf-8") as fh:
                    d = json.load(fh)
                out.append({"id": d["id"], "run_id": d.get("run_id"), "created_ms": d["created_ms"], "params": d["params"],
                            "capital": (d.get("run") or {}).get("capital_usdt", d["params"].get("capital")),
                            "integrity_status": d.get("integrity_status", "LEGACY_UNVERIFIED"),
                            "portfolio": (d.get("portfolio") or {}).get("metrics")})
            except (OSError, ValueError, KeyError):
                continue
        return out

    def result(self, jid):
        if not self.dir or not jid or "/" in jid or "\\" in jid or ".." in jid:
            return None
        path = os.path.join(self.dir, jid + ".json")
        if not os.path.exists(path):
            return None
        with open(path, encoding="utf-8") as fh:
            d = json.load(fh)
        if d.get("result_format", 1) < 2:
            # produced before the run ledger: counters may only cover the agents' last 5000 records,
            # the card texts may come from the current config -> shown, but never as a verified result
            d["integrity_status"] = "LEGACY_UNVERIFIED"
            d["legacy_note"] = ("Bu sonuç tutarlılık düzeltmesinden önce üretildi: akış sayaçları koşunun yalnızca son "
                                "bölümünü kapsayabilir, koşu parametre kaydı (run snapshot) ve ledger mutabakatı yok. "
                                "Güvenilir sonuç için aynı ayarlarla yeniden çalıştırın.")
        return d

    # ------------------------------------------------------------------ OPT-OTO: Otomatik Backtest / Parametre Optimizasyonu
    async def load_for_optimizer(self, v):
        """optimizer.runner için ek, tamamen katkısal (additive) metot: normal backtest işi (start/_run) ile AYNI
        veri yolunu (yerel depo önce, sonra REST) kullanarak mumları/filtreleri/funding'i yükler - ama iş
        kuyruğuna (self.job) dokunmaz, sonuç dosyası yazmaz, ilerleme yayınlamaz.  Canlı/demo akışını veya
        kullanıcının başlattığı normal bir backtest işini ETKİLEMEZ (ayrı bir iş kuyruğu adımı değildir; Optuna
        denemeleri bu veriyi BİR KEZ yükleyip bellekte tekrar tekrar backtest.engine.run_one çağırmak için kullanır).
        v: backtest_service.validate_params()'ın döndürdüğü aynı sözlük (p/entries)."""
        p = v["p"]
        warm = self._warm_need(v)
        candles, cov = {}, {}
        for s in p["symbols"]:
            cs, c = await self._candles(s, p["start_ms"] - warm * IV, p["end_ms"], p["start_ms"])
            candles[s], cov[s] = cs, c
        if not any(c["test_bars"] for c in cov.values()):
            errs = sorted({e for c in cov.values() for e in c["rest_errors"]})
            raise RuntimeError("seçilen aralık için hiç doğrulanmış mum yok; Binance REST: "
                               + ("; ".join(errs[:3]) if errs else "veri dönmedi"))
        filters, fprob = await self._filters(p["symbols"])
        if fprob:
            raise RuntimeError("; ".join(fprob))
        funding_exec = None
        if p["include_funding"]:
            fund, fst = {}, {}
            for s in p["symbols"]:
                fund[s], fst[s] = await self._funding(s, p["start_ms"] - 40 * DAY, p["end_ms"])
            ok = all(x["ok"] for x in fst.values())
            funding_exec = {s: [{"t": r["t"], "rate": r["rate"], "mark_price": r["mark_price"]} for r in fund[s]]
                            for s in p["symbols"]} if ok else None
        return {"candles": candles, "filters": filters, "funding": funding_exec, "coverage": cov, "warmup_bars": warm}

    # ------------------------------------------------------------------ data
    def _warm_need(self, v):
        from strategy_agent.suite.agent import SuiteStrategyAgent
        from strategy_agent.suite.settings import SettingsStore
        st = SettingsStore(None, v["p"]["symbols"])
        for sid, e in v["entries"].items():
            st.update(sid, {k: e[k] for k in ("timeframe", "params")})
        ag = SuiteStrategyAgent(copy.deepcopy(self.cfg), "REPLAY", run_id="bt-need", settings=st)
        need = 0
        for ss in ag.ss.values():
            for sid, i in ss.inst.items():
                if sid in v["entries"]:
                    need = max(need, i.obj.need_15m())
        return need + 50

    async def _s11_minutes(self, p, entry):
        """1m closes + quote volumes of the verified top-100 list for [start - model history, end) (REST, shared
        rate gate, on-disk cache data/minute_cache).  Missing minutes stay missing (NaN) - never synthesised."""
        from array import array

        from data_agent.minute import MinuteFeed
        from strategy_agent import leadlag as LL
        uni = sorted(self.universe() or ()) if self.universe is not None else []
        if not uni:
            raise RuntimeError("Strateji 11: ilk 100 listesi doğrulanamadı")
        prm = {**LL.DEFAULTS, **{k: entry["params"][k] for k in entry["params"] if k in LL.DEFAULTS}}
        back = max(LL.history_minutes(prm), int(prm["volume_window_minutes"])) + int(prm["fit_lead_minutes"]) + 30
        lo = p["start_ms"] - p["start_ms"] % LL.MIN - back * LL.MIN
        hi = p["end_ms"] - p["end_ms"] % LL.MIN
        feed = MinuteFeed(self.cfg, self.rest, lambda: None, keep_minutes=(hi - lo) // LL.MIN + 2000, clock=self.clock)
        cdir = os.path.join(os.path.dirname(self.dir), "minute_cache") if self.dir else None
        if cdir:
            os.makedirs(cdir, exist_ok=True)
        out, stat = {}, {"symbols": len(uni), "from_cache": 0, "rest_calls": 0, "missing_minutes": {}, "errors": [],
                         "range": [lo, hi], "universe_source": "bugünkü doğrulanmış ilk 100 listesi (survivorship riski)"}
        for i, s in enumerate(uni):
            self._set(message=f"S11 1 dk geçmiş: {s} ({i + 1}/{len(uni)})", progress=0.02 + 0.2 * i / len(uni))
            path = os.path.join(cdir, f"{s}.json") if cdir else None
            if path and os.path.exists(path):
                try:
                    with open(path, encoding="utf-8") as fh:
                        for tau, c, q in json.load(fh):
                            if lo <= tau <= hi:
                                feed.store.add(s, tau, c, q)
                    stat["from_cache"] += 1
                except (OSError, ValueError):
                    pass
            ranges = [(lo, hi)]
            if s in feed.store.s:
                miss, ranges = feed.store.missing(s, lo, hi), []
                if miss:
                    a = miss[0]
                    for x, y in zip(miss, miss[1:] + [None]):
                        if y is None or y != x + LL.MIN:
                            ranges.append((a, x))
                            a = y
            for a, b in ranges[:50]:
                await feed.fetch(s, a, b)
            if s not in feed.store.s:
                stat["errors"].append(f"{s}: veri yok")
                continue
            c, q = feed.store.series(s, lo, hi), feed.store.series(s, lo, hi, "q")
            n_miss = int((c != c).sum())
            if n_miss:
                stat["missing_minutes"][s] = n_miss
            out[s] = (lo, array("d", c.tolist()).tobytes(), array("d", q.tolist()).tobytes())
            if path:
                try:
                    keep = [[lo + k * LL.MIN, float(c[k]), float(q[k])] for k in range(len(c)) if c[k] == c[k]]
                    with open(path + ".tmp", "w", encoding="utf-8") as fh:
                        json.dump(keep, fh)
                    os.replace(path + ".tmp", path)
                except OSError:
                    pass
        stat["rest_calls"] = feed.stats["rest_calls"]
        stat["rest_errors"] = feed.stats["rest_errors"]
        if len(out) < int(prm["min_symbols"]):
            raise RuntimeError(f"Strateji 11: yalnızca {len(out)} sembolün 1 dk verisi alınabildi "
                               f"(en az {prm['min_symbols']} gerekli)")
        return out, stat

    async def _candles(self, sym, lo, hi, start):
        lo = DC.align_bar_open(lo)
        have = {c.open_time_ms for c in self.storage.load_candles_between(sym, lo, hi)} if self.storage else set()
        want = range(lo, hi, IV)
        missing = [t for t in want if t not in have]
        fetched, errors = 0, []
        # contiguous missing ranges -> REST pages of 1000
        ranges, cur = [], None
        for t in missing:
            if cur and t == cur[1]:
                cur[1] = t + IV
            else:
                cur = [t, t + IV]
                ranges.append(cur)
        tnow = self.clock()
        for a, b in ranges:
            s = a
            while s < b:
                try:
                    data, _, _, recv = await self.rest.get("/fapi/v1/klines", {"symbol": sym, "interval": DC.INTERVAL,
                                                                               "startTime": s, "endTime": b - 1,
                                                                               "limit": 1000}, klines_weight(1000))
                except Exception as e:
                    from memobot.market import _err
                    errors.append(f"{DC.iso(s)}: {_err(e)}")
                    break
                rows = [r for r in data if isinstance(r, list) and len(r) >= 11 and int(r[6]) < min(recv, tnow)]
                for r in rows:
                    try:
                        c = candle_from_rest(r, "rest_backtest")
                    except (TypeError, ValueError, KeyError):
                        continue
                    if self.storage is not None and self.storage.save_candle(sym, c):
                        fetched += 1
                if not rows:
                    break
                s = int(rows[-1][0]) + IV
                if len(errors) > 5:
                    break
        cs = self.storage.load_candles_between(sym, lo, hi) if self.storage else []
        test = [c for c in cs if c.open_time_ms >= start]
        from data_agent.features import validate_candle
        bad = sum(1 for c in cs if validate_candle(c))
        n_want = len(want)
        return cs, {"requested_bars": n_want, "available_bars": len(cs), "missing_bars": n_want - len(cs),
                    "fetched_from_rest": fetched, "invalid_bars": bad, "rest_errors": errors[:5],
                    "first_ms": cs[0].open_time_ms if cs else None, "last_ms": cs[-1].open_time_ms if cs else None,
                    "test_bars": len(test), "source": "yerel depo + Binance /fapi/v1/klines (15m)",
                    "note": "eksik mumlar uydurulmaz; boşlukta göstergeler sıfırlanır"}

    async def _filters(self, syms):
        out, probs = {}, []
        for s in syms:
            st = self.engine.syms.get(s) if self.engine is not None else None
            if st is not None and st.info and st.info.get("ok"):
                out[s] = st.info
        miss = [s for s in syms if s not in out]
        if miss:
            try:
                info, _, _, _ = await self.rest.get("/fapi/v1/exchangeInfo", None, 1)
                parsed = parse_exchange_info(info, miss)
                for s in miss:
                    if parsed.get(s, {}).get("ok"):
                        out[s] = parsed[s]
            except Exception as e:
                probs.append(f"exchangeInfo alınamadı: {getattr(e, 'kind', type(e).__name__)}")
        for s in syms:
            if s not in out:
                probs.append(f"{s}: kademe/adım filtreleri (exchangeInfo) doğrulanamadı; backtest çalıştırılmadı")
        return out, probs

    # ---------------------------------------------------------------- S17 / S19 multi-leg backtest (same data path)
    def start_multileg(self, body):
        """OPT-UNIFIED: S17 / S19 multi-symbol backtest on THIS service's data path (verified 15m candles of the shared
        storage / REST loader + real funding history) - no separate downloader.  One run at a time, in background."""
        b = body if isinstance(body, dict) else {}
        syms = [str(x).strip().upper() for x in (b.get("symbols") or []) if str(x).strip()]
        if not syms and self.universe is not None:
            syms = sorted(self.universe() or [])[:int(b.get("n_symbols") or 40)]
        days = b.get("days", 180)
        if not syms or not isinstance(days, int) or isinstance(days, bool) or not 30 <= days <= 365:
            return 400, {"error": "symbols (veya doğrulanmış universe) ve days 30–365 gerekli"}
        if getattr(self, "ml_task", None) is not None and not self.ml_task.done():
            return 409, {"error": "çok bacaklı backtest zaten çalışıyor"}
        self.ml_strict = b.get("strict_universe") is True        # T32: refuse instead of falling back to today's list
        self.ml_job = {"state": "RUNNING", "symbols": syms, "days": days, "started_ms": self.clock(), "result": None,
                       "error": None}
        self.ml_task = asyncio.ensure_future(self._run_multileg(syms, days, b.get("s17_params"), b.get("s19_params")))
        return 202, {"ok": True, "job": {k: v for k, v in self.ml_job.items() if k != "result"}}

    async def _run_multileg(self, syms, days, s17p, s19p):
        from backtest import multileg_bt as M
        try:
            end = self.clock() // M.H * M.H
            lo = end - days * DAY
            bars, fund, cov = {}, {}, {}
            for s in syms:
                cs, c = await self._candles(s, lo, end, lo)
                b = M.bars_from_candles(cs)
                if b:
                    bars[s] = b
                rows, st = await self._funding(s, lo, end)
                if st["ok"]:
                    fund[s] = rows                     # missing funding -> no entry: trades marked, never zero
                cov[s] = {"hours": len(b), "rest_errors": c.get("rest_errors", [])[:3], "funding": st}
            if len(bars) < 2:
                raise RuntimeError("en az iki sembolde doğrulanmış mum gerekli")
            info = {"bars_per_symbol": cov, "universe": "tarihsel arşiv (varsa) / yoksa bugünkü liste: sonuçtaki "
                                                         "universe.mode ve coverage alanlarına bakın",
                    "funding_symbols": len(fund), "symbols_requested": len(syms)}
            self.ml_job["result"] = await asyncio.to_thread(M.run, os.path.dirname(self.dir) if self.dir else None,
                                                            bars, fund, lo, end, info, s17p, s19p,
                                                            bool(getattr(self, "ml_strict", False)))
            self.ml_job["state"] = "DONE"
        except Exception as e:                       # noqa: BLE001 - reported, never silent
            self.ml_job.update(state="FAILED", error=f"{type(e).__name__}: {str(e)[:300]}")

    def multileg_view(self):
        j = getattr(self, "ml_job", None)
        return {"state": "IDLE"} if j is None else j

    async def _funding(self, sym, lo, hi):
        rows, s, err = [], lo, None
        while s < hi:
            try:
                data, _, _, _ = await self.rest.get("/fapi/v1/fundingRate", {"symbol": sym, "startTime": s, "endTime": hi,
                                                                             "limit": 1000}, 1, ("funding", 500, 300.0))
            except Exception as e:
                err = getattr(e, "kind", type(e).__name__)
                break
            got = []
            for r in data if isinstance(data, list) else []:
                try:
                    got.append({"t": int(r["fundingTime"]), "rate": float(r["fundingRate"]),
                                "mark_price": float(r["markPrice"]) if r.get("markPrice") not in (None, "") else None})
                except (KeyError, TypeError, ValueError):
                    continue
            rows += got
            if len(data) < 1000 or not got:
                break
            s = got[-1]["t"] + 1
        rows = sorted({r["t"]: r for r in rows}.values(), key=lambda r: r["t"])
        missing_mark = sum(1 for r in rows if r["mark_price"] is None)
        ok = err is None and bool(rows) and missing_mark == 0
        return rows, {"ok": ok, "records": len(rows), "error": err, "missing_mark_price": missing_mark,
                      "source": "GET /fapi/v1/fundingRate"}

    async def _oi(self, sym):
        out, s, err = {}, self.clock() - 30 * DAY + 3_600_000, None
        while True:
            try:
                data, _, _, recv = await self.rest.get("/futures/data/openInterestHist",
                                                       {"symbol": sym, "period": DC.INTERVAL, "limit": 500, "startTime": s},
                                                       0, ("oihist", 1000, 300.0))
            except Exception as e:
                err = getattr(e, "kind", type(e).__name__)
                break
            if not isinstance(data, list) or not data:
                break
            for r in data:
                try:
                    out[int(r["timestamp"])] = {"sum_oi": float(r["sumOpenInterest"]), "recv_ms": int(r["timestamp"])}
                except (KeyError, TypeError, ValueError):
                    continue
            if len(data) < 500:
                break
            s = max(int(r["timestamp"]) for r in data) + 1
        ks = sorted(out)
        return out, {"ok": err is None and bool(out), "records": len(out), "error": err,
                     "first_ms": ks[0] if ks else None, "last_ms": ks[-1] if ks else None,
                     "source": "GET /futures/data/openInterestHist (yalnızca son ~30 gün)"}
