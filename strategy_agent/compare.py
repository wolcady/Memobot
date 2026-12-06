"""Comparative evaluation (backtest) with the SAME decision code as LIVE / REPLAY.

    python -m strategy_agent.compare --db data/agent.db --out reports/compare
    python -m strategy_agent.compare --archive-dir data/archive_zips --news-raw data/raw --out reports/compare

Runs, with every other parameter, period and cost assumption fixed:
  A. technical add-ons (single strategy, TECHNICAL_ONLY):
       S1 distance filter off/on, S2 ADX filter off/on, S4 structural invalidation off/on,
       S4 all TD9 setups / perfected only
  B. news scenarios (S1+S2+S4 joint, one position per symbol, merged candidates):
       1 TECHNICAL_ONLY  2 CALENDAR_ONLY  3 CALENDAR_DIRECTIONAL  4 EVENT_GATED_V1
No parameter sweep and no "pick the best".  Fill model: OHLC NEXT_BAR_CLOSE (labelled);
stop-first when stop and target share a bar; gap-aware stops; taker fees both sides;
slippage once; funding only from records (missing funding is reported, not zero).
News: only recorded news (raw news.* records with their real first_seen / analysis times)
are used.  Without such records the news scenarios are reported as NOT VERIFIED.
"""
from __future__ import annotations

import argparse
import copy
import json
import os
import sys
from collections import Counter, defaultdict
from types import SimpleNamespace

from data_agent import common as DC
from data_agent.config import load_config

from .agent import StrategyAgent
from .indicators import Bar
from .policy import SCENARIOS

IV = DC.INTERVAL_MS


def cfg_variant(cfg, **over):
    c = copy.deepcopy(cfg)
    for path, val in over.items():
        obj = c.strategy
        parts = path.split(".")
        for p in parts[:-1]:
            obj = getattr(obj, p)
        setattr(obj, parts[-1], val)
    return c


def run_backtest(cfg, bars_by_sym: dict, scenario: str, strategies=None, news_recs=None, funding=None,
                 run_id=None):
    news = None
    if news_recs is not None:
        from news_agent.engine import NewsEngine
        news = NewsEngine(cfg, "REPLAY")
    ag = StrategyAgent(cfg, "REPLAY", run_id=run_id or f"bt-{scenario}", news=news, scenario=scenario,
                       strategies=strategies, fill_model="ohlc", funding=funding)
    timeline = sorted((b.open_ms, sym, b) for sym, bs in bars_by_sym.items() for b in bs)
    nrecs = sorted(news_recs or [], key=lambda r: (r.recv_ms, r.seq))
    ni = 0
    out = []
    grace = cfg.close_grace_ms
    for _, sym, b in timeline:
        cutoff = b.close_ms + grace
        while ni < len(nrecs) and nrecs[ni].recv_ms <= cutoff:
            r = nrecs[ni]
            for p in news.process(r):
                out += ag.on_news(p, r.recv_ms)
            ni += 1
        out += ag.ohlc_step(sym, b)
        out += ag.on_bar(sym, {"open_time_ms": b.open_ms, "open": b.o, "high": b.h, "low": b.l, "close": b.c,
                               "closed": True}, {"decision_cutoff_ms": cutoff, "available_ms": cutoff, "live": True})
    return ag, out


def metrics(records, symbol, strategy=None):
    ev = [r for r in records if r["record_kind"] == "evaluation" and r["symbol"] == symbol]
    tr = [r for r in records if r["record_kind"] == "sim_trade" and r["status"] == "CLOSED" and r["symbol"] == symbol
          and (strategy is None or strategy in r["supporting_strategies"])]
    sig = [r for r in records if r["record_kind"] == "signal" and r["symbol"] == symbol
           and (strategy is None or strategy in r["supporting_strategies"])]
    chk = [r for r in records if r["record_kind"] == "permission_check" and r["symbol"] == symbol]
    valid = [e for e in ev if not {"WARMUP", "DATA_INVALID"} & set(e["reason_codes"])]
    unev, ranges, cur = Counter(), [], None
    for e in ev:
        bad = [x for x in ("WARMUP", "DATA_INVALID") if x in e["reason_codes"]]
        if bad:
            unev[bad[0]] += 1
            if cur and cur["reason"] == bad[0] and e["bar_open_ms"] == cur["to_ms"] + IV:
                cur["to_ms"] = e["bar_open_ms"]
            else:
                cur = {"reason": bad[0], "from_ms": e["bar_open_ms"], "to_ms": e["bar_open_ms"]}
                ranges.append(cur)
    strats = [strategy] if strategy else sorted({s for e in ev for s in e["raw_technical_results"]})
    raw = Counter()
    addon = Counter()
    for e in valid:
        for s in strats:
            r = e["raw_technical_results"].get(s)
            if not r:
                continue
            if r["result"] in ("LONG", "SHORT"):
                raw[s] += 1
            for f in r.get("filtered_by", []):
                addon[f["addon"]] += 1
    blocked = Counter()
    for e in valid:
        for b in e["blocked"]:
            if strategy and strategy not in b["strategies"]:
                continue
            kinds = {c["kind"] for c in e["policy"]["constraints"]}
            key = ("HALT" if "HALT" in kinds else "COVERAGE" if "COVERAGE" in kinds else
                   "CONFLICT" if "CONFLICT" in kinds else "CALENDAR" if "SCHEDULED_WAIT" in kinds else
                   "DIRECTION" if "DIRECTION" in kinds else "OTHER")
            blocked[key] += 1
    rs = [t["net_r"] for t in tr]
    wins, losses = [x for x in rs if x > 0], [x for x in rs if x <= 0]
    eq = peak = dd = 0.0
    for x in rs:
        eq += x
        peak = max(peak, eq)
        dd = min(dd, eq - peak)
    gaps, last = [], None
    for e in valid:
        if e["final_result"] in ("LONG", "SHORT"):
            if last is not None:
                gaps.append(e["bar_open_ms"] - last)
            last = e["bar_open_ms"]
    fstat = Counter(t["funding_status"] for t in tr)
    return {
        "valid_evaluations": len(valid), "unevaluated_bars": dict(unev), "unevaluated_ranges": [
            {**r, "from_utc": DC.iso(r["from_ms"]), "to_utc": DC.iso(r["to_ms"])} for r in ranges],
        "raw_signals": dict(raw), "addon_filtered": dict(addon),
        "raw_signals_before_addons": sum(raw.values()) + sum(addon.values()), "blocked_by_news": dict(blocked),
        "signals_after_policy": len(sig),
        "prefill_rejections": dict(Counter(c["reason"] for c in chk if c["check"] == "PRE_FILL" and c["result"] == "REJECTED")),
        "revocations": sum(1 for c in chk if c["result"] == "REVOKED"),
        "trades": len(tr), "net_avg_r": (sum(rs) / len(rs)) if rs else None,
        "win_rate": (len(wins) / len(rs)) if rs else None,
        "profit_factor": (sum(wins) / -sum(losses)) if losses and sum(losses) < 0 else None,
        "max_drawdown_r": dd, "avg_duration_min": (sum(t["duration_ms"] for t in tr) / len(tr) / 60000) if tr else None,
        "longest_no_signal_bars": (max(gaps) // IV) if gaps else None,
        "funding_status": dict(fstat),
        "costs_complete": bool(tr) and set(fstat) == {"REALIZED_FROM_RECORDS"},
        "trade_keys": sorted((t["ref_id"], round(t["net_r"], 6)) for t in tr),
        "_trades": tr,
    }


def news_effect(base: dict, other: dict):
    """Trades present without news but absent with the news policy: prevented losses AND
    blocked gains, plus the remaining trade count (keys = signal bars & direction)."""
    def key(t):
        return (t["symbol"], t["entry_ms"] // IV, t["direction"])
    b = {key(t): t for t in base["_trades"]}
    o = {key(t): t for t in other["_trades"]}
    gone = [b[k] for k in b if k not in o]
    new = [o[k] for k in o if k not in b]
    return {"removed_trades": len(gone), "prevented_losses_r": sum(t["net_r"] for t in gone if t["net_r"] <= 0),
            "blocked_gains_r": sum(t["net_r"] for t in gone if t["net_r"] > 0),
            "trades_only_with_policy": len(new), "remaining_trades": len(o)}


def load_bars_from_db(path, symbols, limit=200000):
    from data_agent.storage import Storage
    st = Storage(path)
    return {s: [Bar(c.open_time_ms, float(c.o), float(c.h), float(c.l), float(c.c))
                for c in st.load_candles(s, limit)] for s in symbols}


def load_bars_from_archive(d, symbols):
    import zipfile
    from data_agent.archive import parse_csv
    out = defaultdict(list)
    for fn in sorted(os.listdir(d)):
        sym = fn.split("-")[0]
        if sym not in symbols or not fn.endswith(".zip"):
            continue
        with zipfile.ZipFile(os.path.join(d, fn)) as z:
            raw = z.read(z.namelist()[0])
        cs, _, _ = parse_csv(raw, 0, 2 ** 62)
        out[sym] += [Bar(c.open_time_ms, float(c.o), float(c.h), float(c.l), float(c.c)) for c in cs]
    return {s: sorted({b.open_ms: b for b in out[s]}.values(), key=lambda b: b.open_ms) for s in symbols}


def compare(cfg, bars, news_recs=None, funding=None) -> dict:
    rep = {"generated_by": "strategy_agent.compare", "symbols": list(bars),
           "period": {s: [DC.iso(bs[0].open_ms), DC.iso(bs[-1].open_ms)] if bs else None for s, bs in bars.items()},
           "bars": {s: len(bs) for s, bs in bars.items()},
           "assumptions": {"fill": "OHLC NEXT_BAR_CLOSE (+slippage_bps_ohlc), STOP_FIRST, gap-aware stops, "
                                   "target without gap bonus", "taker_fee_bps": cfg.strategy.sim.taker_fee_bps,
                           "slippage_bps_ohlc": cfg.strategy.sim.slippage_bps_ohlc,
                           "funding": "records only" if funding else "NO FUNDING RECORDS: funding cost unknown (not zero)",
                           "warmup_bars": cfg.strategy.warmup_bars, "target_r": cfg.strategy.target_r,
                           "note": "thresholds are configurable starting assumptions; no optimisation was run"},
           "technical_addons": {}, "news_scenarios": {}}
    addons = [("S1_EMA_PULLBACK", "s1.distance_filter"), ("S2_EMA_CROSS", "s2.adx_filter"),
              ("S4_TD9_PULLBACK", "s4.structural_invalidation")]
    for sid, path in addons:
        res = {}
        for val in (False, True):
            ag, recs = run_backtest(cfg_variant(cfg, **{path: val}), bars, "TECHNICAL_ONLY", [sid], None, funding,
                                    f"bt-{sid}-{path}-{val}")
            res[f"{path}={val}"] = {s: strip(metrics(recs, s, sid)) for s in bars}
        rep["technical_addons"][sid] = res
    res = {}
    for val in (False, True):
        ag, recs = run_backtest(cfg_variant(cfg, **{"s4.perfected_only": val}), bars, "TECHNICAL_ONLY",
                                ["S4_TD9_PULLBACK"], None, funding, f"bt-S4-perf-{val}")
        res[f"s4.perfected_only={val}"] = {s: strip(metrics(recs, s, "S4_TD9_PULLBACK")) for s in bars}
    rep["technical_addons"]["S4_TD9_PULLBACK_perfected_experiment"] = res
    base = None
    for sc in SCENARIOS:
        ag, recs = run_backtest(cfg, bars, sc, None, news_recs if sc != "TECHNICAL_ONLY" else None, funding,
                                f"bt-joint-{sc}")
        m = {s: metrics(recs, s) for s in bars}
        per_strat = {s: {sid: strip(metrics(recs, s, sid)) for sid in cfg.strategy.strategies} for s in bars}
        if sc == "TECHNICAL_ONLY":
            base = m
        rep["news_scenarios"][sc] = {
            "joint": {s: strip(m[s]) for s in bars}, "by_owner_or_supporting_strategy": per_strat,
            "vs_technical_only": {s: news_effect(base[s], m[s]) for s in bars} if base else None}
    rep["news_verification"] = ("recorded news with real availability times was used" if news_recs else
                                "NOT VERIFIED: no recorded historical news availability; scenarios 2-4 ran without "
                                "news (calendar/direction/halt inactive, EVENT_GATED_V1 waits for unknown coverage). "
                                "The economic contribution of news is not established.")
    return rep


def strip(m):
    return {k: v for k, v in m.items() if not k.startswith("_")}


def markdown(rep) -> str:
    L = ["# Strateji karşılaştırma raporu", "", f"Dönem: {rep['period']}", "",
         "Varsayımlar: " + json.dumps(rep["assumptions"], ensure_ascii=False), "",
         f"Haber: {rep['news_verification']}", "", "## Teknik ekler", ""]
    hdr = "| sembol | koşu | geçerli değ. | ham sinyal (ekler öncesi) | ek eleme | işlem | ort. net R | kazanma | PF | maks DD R |"
    for sid, runs in rep["technical_addons"].items():
        L += [f"### {sid}", hdr, "|" + "---|" * 10]
        for name, per in runs.items():
            for s, m in per.items():
                L.append(f"| {s} | {name} | {m['valid_evaluations']} | {m['raw_signals_before_addons']} | "
                         f"{sum(m['addon_filtered'].values())} | {m['trades']} | {fmt(m['net_avg_r'])} | "
                         f"{fmt(m['win_rate'])} | {fmt(m['profit_factor'])} | {fmt(m['max_drawdown_r'])} |")
        L.append("")
    L += ["## Haber senaryoları (ortak simülasyon)", "",
          "| senaryo | sembol | işlem | ort. net R | engellenen (takvim/yön/durdurma/kapsam) | önlenen kayıp R | "
          "engellenen kazanç R | kalan işlem |", "|" + "---|" * 8]
    for sc, d in rep["news_scenarios"].items():
        for s, m in d["joint"].items():
            ve = (d["vs_technical_only"] or {}).get(s) or {}
            b = m["blocked_by_news"]
            L.append(f"| {sc} | {s} | {m['trades']} | {fmt(m['net_avg_r'])} | {b.get('CALENDAR', 0)}/"
                     f"{b.get('DIRECTION', 0)}/{b.get('HALT', 0)}/{b.get('COVERAGE', 0)} | "
                     f"{fmt(ve.get('prevented_losses_r'))} | {fmt(ve.get('blocked_gains_r'))} | "
                     f"{ve.get('remaining_trades', m['trades'])} |")
    L += ["", "Bağımsız strateji sonuçları toplanarak portföy getirisi olarak sunulmaz."]
    return "\n".join(L) + "\n"


def fmt(x):
    return "—" if x is None else f"{x:.3f}"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="strategy_agent.compare")
    ap.add_argument("--config", default=None)
    ap.add_argument("--db", default=None, help="data agent SQLite (data/agent.db)")
    ap.add_argument("--archive-dir", default=None, help="directory with Binance Public Data kline ZIPs")
    ap.add_argument("--news-raw", default=None, help="recorded raw directory containing news.* records")
    ap.add_argument("--out", default="reports/compare")
    a = ap.parse_args(argv)
    cfg = load_config(a.config)
    if a.db:
        bars = load_bars_from_db(a.db, cfg.symbols)
    elif a.archive_dir:
        bars = load_bars_from_archive(a.archive_dir, cfg.symbols)
    else:
        print("need --db or --archive-dir (real closed candles); no synthetic data is generated", file=sys.stderr)
        return 2
    news_recs = None
    if a.news_raw:
        from data_agent.rawstore import iter_raw
        news_recs = [r for r in iter_raw(a.news_raw) if r.channel.startswith("news.")] or None
    rep = compare(cfg, bars, news_recs)
    os.makedirs(os.path.dirname(a.out) or ".", exist_ok=True)
    with open(a.out + ".json", "w", encoding="utf-8") as fh:
        json.dump(rep, fh, indent=2, default=str)
    with open(a.out + ".md", "w", encoding="utf-8") as fh:
        fh.write(markdown(rep))
    print(json.dumps({"report": a.out + ".json", "markdown": a.out + ".md", "news": rep["news_verification"]},
                     ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())


__all__ = ["run_backtest", "compare", "metrics", "SimpleNamespace"]
