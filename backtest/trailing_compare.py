"""Backtest Laboratuvarı → takip stopu karşılaştırması.

For every selected strategy (alone, its own saved time frame and symbols) the SAME backtest is run with
  * the common trailing stop OFF (reference), and
  * each grid cell activation_r x atr_mult (spec grid 0.5/0.75/1.0 R x 0.75/1.0/1.25/1.5 ATR).
Everything else (data, costs, risk, execution model) is identical.  Results are shown per chronological
window of the test period - no parameter is fitted on these windows and NOTHING is chosen automatically:
the table is not sorted by profit and no cell is marked "best".  If you pick a setting after looking at
these results, the choice itself is in-sample (stated in the result)."""
from __future__ import annotations

import copy

from risk_agent.trailing import ACTIVATION_CHOICES, MULT_CHOICES

IV = 900_000
WINDOWS = 4
PREFIX = "TSCMP|"


def jobs(p) -> list[tuple[str, list]]:
    if not p.get("trailing_compare"):
        return []
    out = []
    for sid in p["strategies"]:
        out.append((f"{PREFIX}{sid}|OFF", [sid]))
        for a in ACTIVATION_CHOICES:
            for m in MULT_CHOICES:
                out.append((f"{PREFIX}{sid}|{a}|{m}", [sid]))
    return out


def variant_params(p, label):
    """Copy of the run params whose frozen trailing settings differ ONLY for this strategy."""
    _, sid, *rest = label.split("|")
    snap = copy.deepcopy(p.get("trailing") or {"version": 0, "general": {"enabled": True, "activation_r": 0.5,
                                                                         "atr_mult": 0.75, "atr_period": 14,
                                                                         "management_interval": "15m"},
                                               "strategies": {}})
    o = dict((snap.get("strategies") or {}).get(sid) or {})
    if rest == ["OFF"]:
        snap.setdefault("strategies", {})[sid] = {"mode": "OFF"}
        snap["general"] = dict(snap["general"], enabled=True)
    else:
        a, m = float(rest[0]), float(rest[1])
        v = {"mode": "CUSTOM", "activation_r": a, "atr_mult": m}
        if o.get("atr_timeframe"):
            v["atr_timeframe"] = o["atr_timeframe"]           # ATR time frame stays the strategy's setting
        snap.setdefault("strategies", {})[sid] = v
        snap["general"] = dict(snap["general"], enabled=True)
    q = dict(p)
    q["trailing"] = snap
    q["trailing_compare"] = False
    return q


def _mfe(t, bars):
    """Largest unrealised gain (USDT) while the trade was open, from closed 15m candles that opened at or
    after the entry and before the exit (the entry candle before the fill is unknown and not used)."""
    if not t.get("entry_ms") or not t.get("exit_ms") or not t.get("qty") or t.get("entry_price") is None:
        return None
    hi = lo = None
    for o, h, l in bars:
        if o < t["entry_ms"] or o >= t["exit_ms"]:
            continue
        hi = h if hi is None else max(hi, h)
        lo = l if lo is None else min(lo, l)
    if hi is None:
        return 0.0
    q = float(t["qty"])
    return max(0.0, (hi - t["entry_price"]) * q) if t["direction"] == "LONG" else max(0.0, (t["entry_price"] - lo) * q)


def stats(trades, bars_by_sym):
    cl = [t for t in trades if t.get("status") == "CLOSED" and t.get("net_usdt") is not None]
    cl.sort(key=lambda t: t["exit_ms"] or 0)
    wins = [t["net_usdt"] for t in cl if t["net_usdt"] > 0]
    losses = [t["net_usdt"] for t in cl if t["net_usdt"] <= 0]
    cum = peak = mdd = 0.0
    for t in cl:
        cum += t["net_usdt"]
        peak = max(peak, cum)
        mdd = max(mdd, peak - cum)
    gb, gb_n = 0.0, 0
    for t in cl:
        m = _mfe(t, bars_by_sym.get(t["symbol"]) or [])
        g = t.get("gross_usdt")
        if m is None or g is None:
            continue
        gb_n += 1
        gb += max(0.0, m - max(0.0, g))
    fees = sum(t.get("fees_usdt") or 0.0 for t in cl)
    fund = sum(t.get("funding_usdt") or 0.0 for t in cl)
    slip = sum(t.get("slippage_effect_usdt") or 0.0 for t in cl)
    n = len(cl)
    return {"trades": n, "net_usdt": round(sum(t["net_usdt"] for t in cl), 4),
            "profit_factor": round(sum(wins) / -sum(losses), 4) if losses and sum(losses) < 0 else None,
            "expectancy_usdt": round(sum(t["net_usdt"] for t in cl) / n, 4) if n else None,
            "avg_win_usdt": round(sum(wins) / len(wins), 4) if wins else None,
            "avg_loss_usdt": round(sum(losses) / len(losses), 4) if losses else None,
            "win_share": round(len(wins) / n, 4) if n else None,
            "max_drawdown_usdt": round(mdd, 4), "fees_usdt": round(fees, 4), "funding_usdt": round(fund, 4),
            "slippage_effect_usdt": round(slip, 4), "costs_usdt": round(fees + abs(slip) - fund, 4),
            "given_back_usdt": round(gb, 4), "given_back_trades": gb_n,
            "trailing_exits": sum(1 for t in cl if t.get("exit_reason") == "TRAILING_STOP")}


def build(p, candles, results: dict, entries: dict | None = None) -> dict:
    """results: {label: run_one result} for every label of jobs(p)."""
    start, end = p["start_ms"], p["end_ms"]
    span = (end - start) / WINDOWS
    wins = [(int(start + i * span), int(start + (i + 1) * span) if i < WINDOWS - 1 else end) for i in range(WINDOWS)]
    bars = {s: [(c.open_time_ms, float(c.h), float(c.l)) for c in cs if start <= c.open_time_ms < end]
            for s, cs in candles.items()}
    out = {"windows": [{"index": i, "start_ms": a, "end_ms": b} for i, (a, b) in enumerate(wins)],
           "grid": {"activation_r": list(ACTIVATION_CHOICES), "atr_mult": list(MULT_CHOICES)}, "strategies": {},
           "notes": ["Hiçbir ayar otomatik seçilmez veya uygulanmaz; tablo kâra göre sıralanmaz.",
                     f"Dönem {WINDOWS} eşit kronolojik pencereye bölünür (işlem çıkış zamanına göre). Parametreler bu "
                     "pencerelerde uydurulmaz; sonuçlara bakarak ayar seçerseniz seçim örneklem içi olur.",
                     "Ücret, kayma ve (açıksa) funding dahil net sonuçlar; aynı veri, risk ve yürütme modeli.",
                     "Geri verilen = işlem açıkken görülen en büyük gerçekleşmemiş kâr (kapanmış 15 dk mumlardan) − "
                     "gerçekleşen brüt kâr; mum içi sıralama bilinmediği için yaklaşıktır.",
                     "Komşu tutarlılığı: bir hücrenin her penceredeki net sonuç işaretinin, ızgaradaki komşu "
                     "hücrelerle (±1 adım) aynı olma oranı."]}
    for sid in p["strategies"]:
        rows = {}
        for label, r in results.items():
            if not label.startswith(f"{PREFIX}{sid}|"):
                continue
            key = label.split("|", 2)[2]
            tr = r.get("trades") or []
            rows[key] = {"total": stats(tr, bars),
                         "windows": [stats([t for t in tr if t.get("exit_ms") and a <= t["exit_ms"] < b], bars)
                                     for a, b in wins],
                         "integrity_failed": [c["id"] for c in r.get("integrity") or [] if not c.get("ok")]}
        A, M = list(ACTIVATION_CHOICES), list(MULT_CHOICES)
        for i, a in enumerate(A):
            for j, m in enumerate(M):
                k = f"{a}|{m}"
                if k not in rows:
                    continue
                me = rows[k]
                pos_w = [w for w in me["windows"] if w["trades"]]
                me["positive_windows"] = sum(1 for w in pos_w if w["net_usdt"] > 0)
                me["evaluable_windows"] = len(pos_w)
                same = tot = 0
                for di, dj in ((-1, 0), (1, 0), (0, -1), (0, 1)):
                    ii, jj = i + di, j + dj
                    if not (0 <= ii < len(A) and 0 <= jj < len(M)):
                        continue
                    nb = rows.get(f"{A[ii]}|{M[jj]}")
                    if nb is None:
                        continue
                    for w0, w1 in zip(me["windows"], nb["windows"]):
                        if not w0["trades"] or not w1["trades"]:
                            continue
                        tot += 1
                        same += (w0["net_usdt"] > 0) == (w1["net_usdt"] > 0)
                me["neighbour_sign_agreement"] = round(same / tot, 4) if tot else None
                me["neighbour_pairs"] = tot
        tf = ((entries or {}).get(sid) or {}).get("timeframe")
        ov = ((p.get("trailing") or {}).get("strategies") or {}).get(sid) or {}
        out["strategies"][sid] = {"timeframe": tf, "atr_timeframe": ov.get("atr_timeframe") or tf,
                                  "atr_period": ((p.get("trailing") or {}).get("general") or {}).get("atr_period"),
                                  "order": ["OFF"] + [f"{a}|{m}" for a in ACTIVATION_CHOICES for m in MULT_CHOICES],
                                  "rows": rows}
    return out
