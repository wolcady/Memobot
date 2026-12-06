"""Kanıt Masası (proof desk): a strategy's backtest result is attacked before it is believed.

Runs inside a Backtest Laboratuvarı job (option "Kanıt Masası"), on the SAME candles, with the SAME engine
(backtest.engine.run_one - no second backtest system).  Two kinds of tests:

re-runs (variant jobs, label prefix PROOF|):
  LATE         entry one bar later (execution.candle.entry_fill NEXT_BAR_CLOSE instead of NEXT_BAR_OPEN)
  SHIFT_S/E    the test window shortened at the start / at the end (dates shifted)
  ABL          one rule removed / switched: a yes/no setting flipped, the other choice of a choice setting,
               the fixed target removed (target_r = 0) - only where the strategy exposes the rule as a setting
  PARAM +/-    every numeric parameter moved +20 % and -20 % (neighbourhood: "no cliff")
trade-level (from the base run's own trades, no re-run):
  cost x2      fees and slippage doubled
  best 5 out   the 5 best trades removed
  random       the same number of trades, same coins, directions, stop / target distances and holding time,
               entered at random bars (300 draws) -> where does the strategy fall in that distribution
  buy & hold   the strategy's coins held long over the same window (equal split, fees once in and out)
  Monte Carlo  1000 bootstrap re-orderings of the trades -> worst-5 % drawdown, chance of ending negative
  DSR          deflated Sharpe: the per-trade Sharpe corrected for how many variants were tried (variant log)

Nothing here changes a strategy, a setting or the bot's behaviour: the result is a report card.
Variants are capped per job (budget) - the ones left out are shown as "not measured", never as passed.
"""
from __future__ import annotations

import copy
import math
import random
import statistics
from statistics import NormalDist

from data_agent import common as DC

IV = DC.INTERVAL_MS
DAY = 86_400_000
PREFIX = "PROOF|"
RANDOM_DRAWS = 300
MC_DRAWS = 1000
SAMPLE_MIN = 100
SAMPLE_MIN_SLOW = 50                     # 4h and slower strategies (EV desk rule: 50+ for slow swing systems)
SLOW_TFS = ("4h", "8h", "12h", "1d")
_N = NormalDist()


# ============================================================================================== variants
def _numeric_params(cls, cur):
    out = []
    for k, d in cls.PARAMS.items():
        if d["type"] in ("int", "float") and k != "target_r":
            v = cur.get(k, d["default"])
            if isinstance(v, (int, float)) and not isinstance(v, bool) and v != 0:
                out.append(k)
    return out


def _ablations(cls, cur):
    out = []
    for k, d in cls.PARAMS.items():
        v = cur.get(k, d["default"])
        if d["type"] == "bool":
            out.append((k, "flip"))
        elif d["type"] == "choice" and d.get("choices"):
            out += [(k, c) for c in d["choices"] if c != v]
        elif k == "target_r" and isinstance(v, (int, float)) and v:
            out.append((k, "0"))
    return out


def _enabled_filters(entry) -> list[str]:
    """OPT-004 T32: enabled external filters (optfilters, OFF by default) of one strategy entry; '*' = all off (baseline).
    No enabled filter -> no variant, so default runs plan exactly the jobs they planned before."""
    on = sorted(k for k, v in ((entry or {}).get("opt_filters") or {}).items()
                if isinstance(v, dict) and v.get("enabled") is True)
    return (on + ["*"]) if len(on) > 1 else on


def jobs(p, entries, budget=40) -> list[tuple[str, list]]:
    """Variant jobs for every selected strategy, round-robin by kind so a small budget still covers every strategy
    with the most informative tests first (late entry, date shifts, rule removal, then parameter moves)."""
    if not p.get("proof_desk"):
        return []
    from strategy_agent.suite.strategies import CLASSES
    per = {}
    for sid in p["strategies"]:
        cls = CLASSES.get(sid)
        if cls is None or not getattr(cls, "bar_driven", True):
            continue                                   # S11 has its own clock / model: not varied here
        cur = (entries.get(sid) or {}).get("params") or {}
        lst = [f"{PREFIX}{sid}|LATE||", f"{PREFIX}{sid}|SHIFT_S||", f"{PREFIX}{sid}|SHIFT_E||"]
        lst += [f"{PREFIX}{sid}|ABL|{k}|{v}" for k, v in _ablations(cls, cur)]
        lst += [f"{PREFIX}{sid}|FABL|{k}|off" for k in _enabled_filters(entries.get(sid))]     # T32: filter ablation + baseline
        for k in _numeric_params(cls, cur):
            d, v = cls.PARAMS[k], cur.get(k, cls.PARAMS[k]["default"])
            lst += [f"{PREFIX}{sid}|PARAM|{k}|{sg}" for sg in "+-" if _moved(d, v, sg) != v]   # at a limit: none
        per[sid] = lst
    out, i = [], 0
    while len(out) < budget and any(i < len(v) for v in per.values()):
        for sid, lst in per.items():
            if i < len(lst) and len(out) < budget:
                out.append((lst[i], [sid]))
        i += 1
    return out


def planned(p, entries) -> dict:
    """All variants that WOULD be run without a budget (to report what was not measured)."""
    return {sid: [lab for lab, _ in jobs({**p, "strategies": [sid]}, entries, budget=10 ** 6)] for sid in p["strategies"]}


def parse(label):
    _, sid, kind, key, val = label.split("|", 4)
    return sid, kind, key, val


def _moved(d, v, sign):
    nv = v * (1.2 if sign == "+" else 0.8)
    if d["type"] == "int":
        nv = int(round(nv))
        if nv == v:
            nv = v + (1 if sign == "+" else -1)
    elif d.get("step"):
        st = float(d["step"])
        nv = round(round(nv / st) * st, 10)
    if d.get("min") is not None:
        nv = max(d["min"], nv)
    if d.get("max") is not None:
        nv = min(d["max"], nv)
    return nv


def variant(p, entries, label):
    """(params, settings entries) of one variant run; raises ValueError when the variant does not exist."""
    from strategy_agent.suite.strategies import CLASSES
    sid, kind, key, val = parse(label)
    p2, e2 = copy.deepcopy(p), copy.deepcopy(entries)
    cls = CLASSES[sid]
    prm = e2[sid].setdefault("params", {})
    if kind == "LATE":
        p2["entry_fill"] = "NEXT_BAR_CLOSE"
    elif kind in ("SHIFT_S", "SHIFT_E"):
        cut = shift_ms(p)
        if kind == "SHIFT_S":
            p2["start_ms"] = p["start_ms"] + cut
        else:
            p2["end_ms"] = p["end_ms"] - cut
    elif kind == "ABL":
        d = cls.PARAMS[key]
        v = prm.get(key, d["default"])
        prm[key] = (not v) if val == "flip" else (0.0 if key == "target_r" and val == "0" else val)
    elif kind == "FABL":
        flt = e2[sid].get("opt_filters") or {}
        names = [k for k, v in flt.items() if isinstance(v, dict) and v.get("enabled") is True] if key == "*" else [key]
        if not names or any(k not in flt for k in names):
            raise ValueError(f"{key}: filtre yok")
        for k in names:
            flt[k]["enabled"] = False
    elif kind == "PARAM":
        d = cls.PARAMS[key]
        v = prm.get(key, d["default"])
        nv = _moved(d, v, val)
        if nv == v:
            raise ValueError(f"{key}: sınırda, değişmiyor")
        prm[key] = nv
    else:
        raise ValueError(label)
    p2["strategies"] = [sid]
    return p2, e2


def shift_ms(p):
    """10 % of the window, at least one day, rounded to whole 15m bars."""
    w = p["end_ms"] - p["start_ms"]
    return max(DAY, (w // 10) // IV * IV)


# ============================================================================================== trade-level tests
def closed(trades):
    return [t for t in trades if t.get("status") == "CLOSED" and t.get("net_usdt") is not None]


def cost_x2(trades) -> float:
    return sum(t["net_usdt"] - (t.get("fees_usdt") or 0.0) - (t.get("slippage_effect_usdt") or 0.0) for t in closed(trades))


def drop_best(trades, k=5) -> float:
    ts = sorted((t["net_usdt"] for t in closed(trades)), reverse=True)
    return sum(ts[k:])


def _bars(candles, sym, start, end):
    return [c for c in candles.get(sym, []) if start <= c.open_time_ms < end]


def random_baseline(trades, candles, p, draws=RANDOM_DRAWS, seed=7) -> dict | None:
    """Same trades, random entry bars.  Exits: the trade's initial stop / target distance (stop first inside a bar,
    gap at the open) or its holding time (exit at that bar's close).  Costs: the run's fee and slippage.
    Funding left out on BOTH sides (strategy value compared = gross - fees).  The strategy's trailing stop is not
    replayed for the random trades (stated)."""
    ts = [t for t in closed(trades) if t.get("entry_price") and t.get("initial_stop")]
    if not ts:
        return None
    fee = float(p["fee_bps"]) / 10000 if p.get("include_fees") else 0.0
    slip = float(p["slippage_bps"]) / 10000 if p.get("include_slippage") else 0.0
    bars = {s: _bars(candles, s, p["start_ms"], p["end_ms"]) for s in {t["symbol"] for t in ts}}
    rng = random.Random(seed)
    specs = []
    for t in ts:
        e = float(t["entry_price"])
        sd = abs(e - float(t["initial_stop"])) / e
        td = abs(float(t["target"]) - e) / e if t.get("target") else None
        hold = max(1, math.ceil(((t["exit_ms"] or t["entry_ms"]) - t["entry_ms"]) / IV))
        specs.append((t["symbol"], 1 if t["direction"] == "LONG" else -1, float(t.get("notional_usdt") or 0), sd, td, hold))
    totals = []
    for _ in range(draws):
        tot = 0.0
        for sym, side, notional, sd, td, hold in specs:
            bs = bars[sym]
            if len(bs) <= hold + 1 or notional <= 0:
                continue
            i = rng.randrange(0, len(bs) - hold)
            e = float(bs[i].o) * (1 + side * slip)
            stop = e * (1 - side * sd)
            tgt = None if td is None else e * (1 + side * td)
            x = None
            for b in bs[i:i + hold]:
                o, h, lo = float(b.o), float(b.h), float(b.l)
                if b is not bs[i] and ((side == 1 and o <= stop) or (side == -1 and o >= stop)):
                    x = o
                    break
                if (side == 1 and lo <= stop) or (side == -1 and h >= stop):
                    x = stop
                    break
                if tgt is not None and ((side == 1 and h >= tgt) or (side == -1 and lo <= tgt)):
                    x = tgt
                    break
            if x is None:
                x = float(bs[i + hold - 1].c)
            x *= (1 - side * slip)
            q = notional / e
            tot += side * q * (x - e) - fee * q * (e + x)
        totals.append(tot)
    strat = sum((t.get("gross_usdt") or 0.0) - (t.get("fees_usdt") or 0.0) for t in ts)
    totals.sort()
    better = sum(1 for v in totals if v >= strat)
    return {"draws": draws, "strategy_usdt": strat, "random_median_usdt": statistics.median(totals),
            "random_p90_usdt": totals[int(0.9 * (len(totals) - 1))], "random_p10_usdt": totals[int(0.1 * (len(totals) - 1))],
            "p_value": (better + 1) / (len(totals) + 1), "trades": len(specs),
            "note": "rastgele giriş, aynı coin / yön / stop-hedef mesafesi / tutma süresi; komisyon ve kayma dahil, fonlama "
                    "iki tarafta da hariç; takip stopu rastgele işlemlerde uygulanmadı"}


def buy_hold(candles, symbols, p) -> dict | None:
    syms = [s for s in symbols if _bars(candles, s, p["start_ms"], p["end_ms"])]
    if not syms:
        return None
    cap = float(p["capital"])
    fee = float(p["fee_bps"]) / 10000 if p.get("include_fees") else 0.0
    net = 0.0
    for s in syms:
        bs = _bars(candles, s, p["start_ms"], p["end_ms"])
        a, b = float(bs[0].o), float(bs[-1].c)
        part = cap / len(syms)
        q = part / a
        net += q * (b - a) - fee * q * (a + b)
    return {"symbols": syms, "net_usdt": net, "note": "eşit paylı, kaldıraçsız al-tut; giriş ve çıkış komisyonu dahil"}


def _max_dd(nets, cap):
    eq, peak, mdd = cap, cap, 0.0
    for v in nets:
        eq += v
        peak = max(peak, eq)
        mdd = min(mdd, (eq - peak) / peak if peak > 0 else 0.0)
    return -mdd * 100


def monte_carlo(trades, cap, draws=MC_DRAWS, seed=11) -> dict | None:
    nets = [t["net_usdt"] for t in sorted(closed(trades), key=lambda t: t["entry_ms"])]
    if len(nets) < 2:
        return None
    rng = random.Random(seed)
    dds, ends = [], []
    for _ in range(draws):
        s = [nets[rng.randrange(len(nets))] for _ in nets]
        dds.append(_max_dd(s, cap))
        ends.append(sum(s))
    dds.sort()
    return {"draws": draws, "actual_max_dd_pct": _max_dd(nets, cap), "dd_p95_pct": dds[int(0.95 * (len(dds) - 1))],
            "dd_median_pct": statistics.median(dds), "p_end_negative": sum(1 for x in ends if x <= 0) / len(ends),
            "note": "işlemler yerine koyarak yeniden örneklendi (bootstrap); en kötü %5 düşüş = 95. yüzdelik"}


def sharpe_stats(trades, cap):
    rs = [t["net_usdt"] / cap for t in closed(trades)]
    if len(rs) < 3:
        return None
    m, sd = statistics.mean(rs), statistics.pstdev(rs)
    if sd <= 0:
        return None
    n = len(rs)
    g3 = sum(((r - m) / sd) ** 3 for r in rs) / n
    g4 = sum(((r - m) / sd) ** 4 for r in rs) / n
    return {"sr": m / sd, "n": n, "skew": g3, "kurt": g4}


def deflated_sharpe(st, n_trials, trial_srs=None) -> dict | None:
    """Bailey & López de Prado (2014).  st: per-trade Sharpe stats; n_trials: variants tried for this strategy
    (variant log, this job included); trial_srs: their Sharpe values (spread of the trials)."""
    if not st or st["n"] < 3:
        return None
    sr, n, g3, g4 = st["sr"], st["n"], st["skew"], st["kurt"]
    var = (1 - g3 * sr + (g4 - 1) / 4 * sr * sr) / (n - 1)
    if var <= 0:
        return None
    se = math.sqrt(var)
    N = max(1, int(n_trials))
    if N == 1:
        sr0 = 0.0
    else:
        vals = [x for x in (trial_srs or []) if isinstance(x, (int, float))]
        spread = statistics.pstdev(vals) if len(vals) >= 3 else se
        gamma = 0.5772156649
        sr0 = spread * ((1 - gamma) * _N.inv_cdf(1 - 1 / N) + gamma * _N.inv_cdf(1 - 1 / (N * math.e)))
    return {"sharpe_per_trade": sr, "trials": N, "sr0": sr0, "dsr": _N.cdf((sr - sr0) / se),
            "note": "işlem başı Sharpe; denenen varyant sayısına göre düzeltildi (varyant günlüğü)"}


# ============================================================================================== card
# ============================================================================================== OPT-003 U6/U7
WF_FOLDS = 5
BUCKET_MIN = 10                          # trades a regime / coin bucket needs to be judged


def walk_forward(trades, p, folds=WF_FOLDS) -> dict | None:
    """Walk-forward with FIXED parameters (Memobot never optimises - choosing parameters per window would be the
    automatic optimisation the rules forbid).  The window is cut into `folds` consecutive out-of-sample blocks by
    time; every block is judged alone.  Pass: >= 60 % of the blocks with trades are positive AND the most recent
    block is positive (the strategy did not stop working at the end)."""
    cl = closed(trades)
    if not cl:
        return None
    a, b = p["start_ms"], p["end_ms"]
    span = (b - a) / folds
    out = []
    for i in range(folds):
        lo, hi = a + i * span, a + (i + 1) * span
        ts = [t for t in cl if lo <= (t.get("entry_ms") or 0) < hi or (i == folds - 1 and (t.get("entry_ms") or 0) == b)]
        nets = [t["net_usdt"] for t in ts]
        gw, gl = sum(x for x in nets if x > 0), -sum(x for x in nets if x < 0)
        out.append({"fold": i + 1, "start_ms": int(lo), "end_ms": int(hi), "trades": len(ts), "net_usdt": round(sum(nets), 4),
                    "profit_factor": None if gl == 0 else round(gw / gl, 3)})
    withn = [f for f in out if f["trades"]]
    pos = sum(1 for f in withn if f["net_usdt"] > 0)
    last = withn[-1] if withn else None
    st = "UNRATED" if len(withn) < 3 else ("PASS" if pos / len(withn) >= 0.6 and last["net_usdt"] > 0 else "FAIL")
    return {"status": st, "folds": out, "positive_folds": pos, "folds_with_trades": len(withn),
            "method": "sabit parametre, ardışık 5 zaman bloğu (örneklem dışı, yeniden uydurma yok)"}


def _regime_at(candles, sym, t_ms, n=96, _idx={}):
    """Market regime (statlib SM18) of the closed bars BEFORE the entry - never the entry bar itself."""
    import bisect
    from statlib.core import market_regime
    cs = candles.get(sym) or []
    key = (id(cs), len(cs))
    if _idx.get(sym, (None,))[0] != key:
        _idx[sym] = (key, [c.open_time_ms for c in cs])
    j = bisect.bisect_right(_idx[sym][1], t_ms - IV)              # bars whose close <= entry time
    bs = cs[max(0, j - n * 6):j]
    if len(bs) < n * 2 + 2:
        return None
    r = market_regime([float(c.c) for c in bs], window=n, vol_window=n, vol_hist=min(n * 5, len(bs) - n - 1))
    if r.get("status") != "OK":
        return None
    return f"{r.get('market_regime')}/{r.get('volatility_regime')}"


def _buckets(ts, key):
    out = {}
    for t in ts:
        k = key(t)
        d = out.setdefault(k if k is not None else "BİLİNMİYOR", {"trades": 0, "net_usdt": 0.0, "wins": 0})
        d["trades"] += 1
        d["net_usdt"] = round(d["net_usdt"] + t["net_usdt"], 4)
        d["wins"] += 1 if t["net_usdt"] > 0 else 0
    return out


def _bucket_gate(bk, what):
    judged = {k: v for k, v in bk.items() if v["trades"] >= BUCKET_MIN and k != "BİLİNMİYOR"}
    if len(judged) < 2:
        return "UNRATED", judged
    return ("PASS" if all(v["net_usdt"] > 0 for v in judged.values()) else "FAIL"), judged


def regime_split(trades, candles) -> dict | None:
    cl = [t for t in closed(trades) if t.get("entry_ms")]
    if not cl:
        return None
    bk = _buckets(cl, lambda t: _regime_at(candles, t["symbol"], t["entry_ms"]))
    st, judged = _bucket_gate(bk, "regime")
    return {"status": st, "buckets": bk, "judged": sorted(judged),
            "method": f"girişten önceki 96 kapanmış 15 dk mum: trend (eğim+R²) / volatilite (geçmiş yüzdelik); "
                      f"en az {BUCKET_MIN} işlemli her rejimde net > 0 olmalı"}


def coin_split(trades) -> dict | None:
    cl = closed(trades)
    if not cl:
        return None
    bk = _buckets(cl, lambda t: t.get("symbol"))
    st, judged = _bucket_gate(bk, "coin")
    return {"status": st, "buckets": bk, "judged": sorted(judged),
            "method": f"aynı ayarlar, farklı coinler: en az {BUCKET_MIN} işlemli her coinde net > 0 olmalı "
                      "(tek coinle test edildiyse UNRATED - başka coin seçerek tekrar koşun)"}


def _g(gid, title, status, value, detail=""):
    return {"id": gid, "title": title, "status": status, "value": value, "detail": detail}


def _net(res):
    return sum(t["net_usdt"] for t in closed((res or {}).get("trades") or []))


def card(sid, base, variants, candles, p, per_strategy, dd_limit_pct, trials, trial_srs, planned_labels, guards_tz):
    """One strategy's report card.  base: its single run; variants: {label: run} for this strategy."""
    from risk_agent.guards import whatif
    cap = float(p["capital"])
    trades = base.get("trades") or []
    cl = closed(trades)
    net = _net(base)
    tf = (per_strategy.get(sid) or {}).get("timeframe")
    need = SAMPLE_MIN_SLOW if tf in SLOW_TFS else SAMPLE_MIN
    gates = []
    # 1 sample
    gates.append(_g("SAMPLE", "Örneklem", "PASS" if len(cl) >= need else "FAIL", f"{len(cl)} işlem",
                    f"gereken ≥ {need} ({tf or '?'}); az işlemle sonuç şansa çok açık"))
    # 2 cost x2
    c2 = cost_x2(trades)
    gates.append(_g("COST_X2", "Maliyet ×2", "UNRATED" if not cl else ("PASS" if c2 > 0 else "FAIL"),
                    f"{c2:+.2f} USDT", f"komisyon ve kayma iki katına çıkınca net (şu an {net:+.2f})"))
    # 3 baseline
    rb = random_baseline(trades, candles, p)
    bh = buy_hold(candles, (per_strategy.get(sid) or {}).get("symbols") or [], p)
    if rb is None or bh is None:
        gates.append(_g("BASELINE", "Kıyas (rastgele + al-tut)", "UNRATED", "ölçülemedi", "işlem veya mum yok"))
    else:
        ok = rb["p_value"] <= 0.10 and net > bh["net_usdt"]
        gates.append(_g("BASELINE", "Kıyas (rastgele + al-tut)", "PASS" if ok else "FAIL",
                        f"rastgeleden iyi olasılığı p={rb['p_value']:.2f} · al-tut {bh['net_usdt']:+.2f}",
                        f"strateji (fonlama hariç) {rb['strategy_usdt']:+.2f}, rastgele medyan {rb['random_median_usdt']:+.2f}; "
                        f"geçme: p ≤ 0,10 ve net > al-tut"))
    # 4 skeptic
    late = variants.get(f"{PREFIX}{sid}|LATE||")
    ss, se = variants.get(f"{PREFIX}{sid}|SHIFT_S||"), variants.get(f"{PREFIX}{sid}|SHIFT_E||")
    b5 = drop_best(trades)
    parts = {"bir mum geç giriş": None if late is None else _net(late), "en iyi 5 işlem çıkarılınca": b5 if cl else None,
             "başı kısaltılmış dönem": None if ss is None else _net(ss), "sonu kısaltılmış dönem": None if se is None else _net(se)}
    known = {k: v for k, v in parts.items() if v is not None}
    if not cl or len(known) < len(parts):
        st = "UNRATED" if not known or not cl else ("FAIL" if any(v <= 0 for v in known.values()) else "UNRATED")
    else:
        st = "PASS" if all(v > 0 for v in known.values()) else "FAIL"
    gates.append(_g("SKEPTIC", "Şüpheci testleri", st,
                    " · ".join(f"{k} {v:+.2f}" if v is not None else f"{k} ölçülmedi" for k, v in parts.items()),
                    "hepsi pozitif kalmalı (ölçülmeyen varsa sonuç 'ölçülmedi')"))
    # rule removal (information; a rule whose removal does not hurt adds nothing)
    abl = []
    for lab, r in variants.items():
        _, kind, key, val = parse(lab)
        if kind in ("ABL", "FABL"):
            v = _net(r)
            abl.append({"setting": key, "value": val, "net_usdt": v, "trades": len(closed(r.get("trades") or [])),
                        "rule_adds_value": v < net})
    # 5 robustness
    nb = [(parse(lab)[2], parse(lab)[3], _net(r)) for lab, r in variants.items() if parse(lab)[1] == "PARAM"]
    want = [lab for lab in planned_labels if parse(lab)[1] == "PARAM"]
    if not want:
        gates.append(_g("ROBUST", "Sağlamlık (±%20 parametre)", "UNRATED", "sayısal parametre yok", ""))
    elif not nb:
        gates.append(_g("ROBUST", "Sağlamlık (±%20 parametre)", "UNRATED", "ölçülmedi (varyant bütçesi)", ""))
    else:
        pos = sum(1 for *_, v in nb if v > 0) / len(nb)
        med = statistics.median(v for *_, v in nb)
        ok = net > 0 and pos >= 0.75 and med >= 0.5 * net and len(nb) == len(want)
        st = "PASS" if ok else ("UNRATED" if len(nb) < len(want) and net > 0 and pos >= 0.75 else "FAIL")
        gates.append(_g("ROBUST", "Sağlamlık (±%20 parametre)", st,
                        f"{len(nb)}/{len(want)} komşu · pozitif %{pos * 100:.0f} · medyan {med:+.2f}",
                        "geçme: komşuların ≥ %75'i pozitif ve medyan ≥ ana sonucun yarısı (uçurum yok)"))
    # 6 luck
    mc = monte_carlo(trades, cap)
    ds = deflated_sharpe(sharpe_stats(trades, cap), trials, trial_srs)
    if mc is None or ds is None:
        gates.append(_g("LUCK", "Şans kontrolü", "UNRATED", "ölçülemedi", "en az 3 işlem gerekir"))
    else:
        ok = mc["dd_p95_pct"] <= dd_limit_pct and ds["dsr"] >= 0.95
        gates.append(_g("LUCK", "Şans kontrolü", "PASS" if ok else "FAIL",
                        f"en kötü %5 düşüş %{mc['dd_p95_pct']:.2f} (sınır %{dd_limit_pct:g}) · DSR {ds['dsr']:.2f} ({ds['trials']} deneme)",
                        "geçme: Monte Carlo en kötü %5 düşüş ≤ düşüş kilidi ve düzeltilmiş Sharpe olasılığı ≥ 0,95"))
    # 7-9 OPT-003: walk-forward (fixed params), regime split, other-coin split
    wf, rg, cs = walk_forward(trades, p), regime_split(trades, candles), coin_split(trades)
    gates.append(_g("WALK_FORWARD", "Walk-forward (5 blok, sabit parametre)", "UNRATED" if wf is None else wf["status"],
                    "işlem yok" if wf is None else f"{wf['positive_folds']}/{wf['folds_with_trades']} blok pozitif · son blok "
                    f"{(([f for f in wf['folds'] if f['trades']] or [{'net_usdt': 0}])[-1]['net_usdt']):+.2f}",
                    "geçme: işlemli blokların ≥ %60'ı pozitif ve son blok pozitif; parametre bloklarda yeniden seçilmez"))
    gates.append(_g("REGIME", "Rejim testi", "UNRATED" if rg is None else rg["status"],
                    "işlem yok" if rg is None else " · ".join(f"{k}: {v['trades']} işlem {v['net_usdt']:+.2f}"
                                                              for k, v in sorted(rg["buckets"].items())),
                    f"geçme: en az {BUCKET_MIN} işlemli her rejimde net > 0 (en az iki rejim gerekir)"))
    gates.append(_g("OTHER_COINS", "Diğer coin testi", "UNRATED" if cs is None else cs["status"],
                    "işlem yok" if cs is None else " · ".join(f"{k}: {v['trades']} işlem {v['net_usdt']:+.2f}"
                                                              for k, v in sorted(cs["buckets"].items())),
                    f"geçme: en az {BUCKET_MIN} işlemli her coinde net > 0 (en az iki coin gerekir)"))
    m = base.get("metrics") or {}
    headline = {   # report order (7): worst drawdown first, then the result after costs, the return last
        "max_drawdown_pct": None if m.get("max_drawdown_pct") is None else abs(m["max_drawdown_pct"]), "mc_dd_p95_pct": None if mc is None else mc["dd_p95_pct"],
        "net_after_costs_usdt": net, "net_cost_x2_usdt": c2 if cl else None,
        "net_return_pct": m.get("net_return_pct"), "trades": len(cl)}
    measured = [g for g in gates if g["status"] != "UNRATED"]
    return {"strategy_id": sid, "gates": gates, "passed": sum(1 for g in gates if g["status"] == "PASS"),
            "total": len(gates), "unrated": len(gates) - len(measured), "headline": headline,
            "ablations": sorted(abl, key=lambda x: x["net_usdt"]), "random": rb, "buy_hold": bh, "monte_carlo": mc,
            "deflated_sharpe": ds, "variants_run": sorted(variants), "variants_not_run": sorted(set(planned_labels) - set(variants)),
            "entry_guards_whatif": {**whatif(trades, None, guards_tz), "settings_source": "DEFAULTS"},
            "walk_forward": wf, "regime_split": rg, "coin_split": cs,
            "in_sample_note": "Parametreler bu verinin kendisinde seçildiyse bu kart örneklem İÇİ sonuçtur; örneklem dışı "
                              "(kaydırmalı) test ayrı bir adımdır."}


def build(p, candles, singles, variant_results, per_strategy, dd_limit_pct, ledger, entries, tz="Europe/Istanbul"):
    """Cards for every single-strategy run of the job.  ledger: {sid: {"n": earlier runs, "srs": their Sharpe}}
    from the variant log."""
    plan = planned(p, entries)
    out = {}
    for sid, base in singles.items():
        vs = {k: v for k, v in variant_results.items() if k.startswith(f"{PREFIX}{sid}|")}
        own = [sharpe_stats(r.get("trades") or [], float(p["capital"])) for r in [base] + list(vs.values())]
        prev = ledger.get(sid) or {"n": 0, "srs": []}
        srs = list(prev["srs"]) + [x["sr"] for x in own if x]
        trials = prev["n"] + 1 + len(vs)                # every run counts as a trial, also one without trades
        out[sid] = card(sid, base, vs, candles, p, per_strategy, dd_limit_pct, trials, srs, plan.get(sid) or [], tz)
    return {"cards": out, "budget": p.get("proof_budget"), "variants_run": len(variant_results),
            "variants_planned": sum(len(v) for v in plan.values()),
            "method": __doc__}


def log_rows(job_id, p, singles, variant_results, t):
    """Variant log rows (one per run) - the luck check counts every variant ever tried per strategy."""
    rows = []
    for sid, r in singles.items():
        st = sharpe_stats(r.get("trades") or [], float(p["capital"]))
        rows.append({"at_ms": t, "job": job_id, "strategy_id": sid, "label": "BASE", "start_ms": p["start_ms"],
                     "end_ms": p["end_ms"], "symbols": p["symbols"], "net_usdt": _net(r),
                     "trades": len(closed(r.get("trades") or [])), "sharpe_per_trade": st["sr"] if st else None})
    for lab, r in variant_results.items():
        sid = parse(lab)[0]
        st = sharpe_stats(r.get("trades") or [], float(p["capital"]))
        rows.append({"at_ms": t, "job": job_id, "strategy_id": sid, "label": lab, "start_ms": p["start_ms"],
                     "end_ms": p["end_ms"], "symbols": p["symbols"], "net_usdt": _net(r),
                     "trades": len(closed(r.get("trades") or [])), "sharpe_per_trade": st["sr"] if st else None})
    return rows


def read_ledger(path) -> dict:
    """{sid: {"n": rows, "srs": [sharpe ...]}} from the variant log (missing file = no earlier trials)."""
    import json
    import os
    out = {}
    if not path or not os.path.exists(path):
        return out
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            try:
                r = json.loads(line)
            except ValueError:
                continue
            d = out.setdefault(r.get("strategy_id"), {"n": 0, "srs": []})
            d["n"] += 1
            if isinstance(r.get("sharpe_per_trade"), (int, float)):
                d["srs"].append(r["sharpe_per_trade"])
    return out
