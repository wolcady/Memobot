"""Three independent technical strategies.  Each returns a RAW technical result per closed
bar: LONG / SHORT / NONE (plus HOLD when its inputs are invalid), with condition-by-
condition pass/fail and a candidate plan.  News is not looked at here.

All thresholds are configurable starting assumptions, not optimised values.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from .indicators import Bar

VERSION = {"S1_EMA_PULLBACK": "1.0.0", "S2_EMA_CROSS": "1.0.0", "S4_TD9_PULLBACK": "1.0.0"}


def cond(name, passed, value=None, rule=None):
    return {"name": name, "passed": bool(passed), "value": value, "rule": rule}


@dataclass
class Raw:
    strategy_id: str
    result: str                      # LONG | SHORT | NONE | HOLD
    conditions: list = field(default_factory=list)
    reason_codes: list = field(default_factory=list)
    plan: dict | None = None         # {direction, entry_ref, stop, target_r, setup_id, frozen{...}}
    setup: dict | None = None
    filtered_by: list = field(default_factory=list)    # technical add-ons that removed a signal
    events: list = field(default_factory=list)         # setup lifecycle notes

    def to_dict(self):
        return {"strategy_id": self.strategy_id, "strategy_version": VERSION[self.strategy_id],
                "result": self.result, "conditions": self.conditions, "reason_codes": self.reason_codes,
                "plan": self.plan, "setup": self.setup, "filtered_by": self.filtered_by, "events": self.events}


def _invalid(sid, snap, need):
    miss = [k for k in need if snap.get(k) is None]
    if miss:
        return Raw(sid, "HOLD", [cond(f"{k}_valid", False, None, "indicator available") for k in miss],
                   ["INDICATORS_INVALID"])
    if snap.get("atr14") is not None and snap["atr14"] <= 0 and "atr14" in need:
        return Raw(sid, "HOLD", [cond("atr14_positive", False, snap["atr14"], "> 0")], ["ATR_ZERO"])
    return None


# --------------------------------------------------------------------------- S1
class S1:
    """EMA20/50 pullback.  Setup: in trend (EMA20>EMA50 long), the bar's range intersects
    the EMA20-EMA50 zone.  Confirmation within at most 4 bars counting the setup bar:
    close > EMA20, close > previous high, trend intact.  Distance filter (default on):
    |close - EMA20| / ATR14 <= 1.0.  Stop: lowest low from the setup bar (start of the
    pullback, by definition here) to the confirmation bar - 0.25*ATR14.  Short symmetric.
    Re-arm rule: after a signal, expiry or cancel, a new setup requires at least one bar
    that does not touch the zone first (price left the zone)."""
    sid = "S1_EMA_PULLBACK"

    def __init__(self, symbol, cfg):
        self.symbol, self.c = symbol, cfg
        self.setup = {"long": None, "short": None}
        self.armed = {"long": True, "short": True}

    def reset(self):
        self.__init__(self.symbol, self.c)

    def on_bar(self, b: Bar, prev: Bar | None, s: dict) -> Raw:
        bad = _invalid(self.sid, s, ("ema20", "ema50", "atr14"))
        if bad or prev is None:
            return bad or Raw(self.sid, "HOLD", [], ["INSUFFICIENT_HISTORY"])
        e20, e50, atr = s["ema20"], s["ema50"], s["atr14"]
        zlo, zhi = min(e20, e50), max(e20, e50)
        touches = b.l <= zhi and b.h >= zlo
        out = Raw(self.sid, "NONE")
        for side in ("long", "short"):
            trend = e20 > e50 if side == "long" else e20 < e50
            st = self.setup[side]
            if st is not None and not trend:
                out.events.append({"setup_id": st["setup_id"], "event": "CANCELLED_TREND_BROKEN"})
                self.setup[side], st = None, None
            if not touches:
                self.armed[side] = True
            if st is None and trend and touches and self.armed[side]:
                st = self.setup[side] = {"setup_id": f"{self.symbol}:S1:{side}:{b.open_ms}", "start_open_ms": b.open_ms,
                                         "bars": 0, "lo": b.l, "hi": b.h}
                self.armed[side] = False
                out.events.append({"setup_id": st["setup_id"], "event": "SETUP_FORMED"})
            if st is None:
                continue
            st["bars"] += 1
            st["lo"], st["hi"] = min(st["lo"], b.l), max(st["hi"], b.h)
            if side == "long":
                cs = [cond("trend_ema20_gt_ema50", e20 > e50, [e20, e50], "EMA20 > EMA50"),
                      cond("close_above_ema20", b.c > e20, [b.c, e20], "close > EMA20"),
                      cond("close_above_prev_high", b.c > prev.h, [b.c, prev.h], "close > previous high")]
            else:
                cs = [cond("trend_ema20_lt_ema50", e20 < e50, [e20, e50], "EMA20 < EMA50"),
                      cond("close_below_ema20", b.c < e20, [b.c, e20], "close < EMA20"),
                      cond("close_below_prev_low", b.c < prev.l, [b.c, prev.l], "close < previous low")]
            dist = abs(b.c - e20) / atr
            dc = cond("entry_distance_atr", dist <= self.c.max_entry_distance_atr, dist,
                      f"|close-EMA20|/ATR14 <= {self.c.max_entry_distance_atr}")
            confirmed = all(x["passed"] for x in cs)
            if confirmed and self.c.distance_filter and not dc["passed"]:
                out.filtered_by.append({"addon": "S1_DISTANCE", "side": side, "setup_id": st["setup_id"],
                                        "distance_atr": dist})
                confirmed = False
            cs.append(dc if self.c.distance_filter else dict(dc, rule=dc["rule"] + " (filter disabled)"))
            cs.append(cond("within_confirm_window", st["bars"] <= self.c.confirm_bars, st["bars"],
                           f"<= {self.c.confirm_bars} bars incl. setup bar"))
            if confirmed:
                buf = self.c.stop_atr_buffer * atr
                stop = st["lo"] - buf if side == "long" else st["hi"] + buf
                out.result = "LONG" if side == "long" else "SHORT"
                out.conditions = cs
                out.setup = dict(st)
                out.plan = {"direction": out.result, "entry_ref": b.c, "stop": stop, "setup_id": st["setup_id"],
                            "frozen": {"ema20": e20, "atr14": atr, "max_entry_distance_atr":
                                       self.c.max_entry_distance_atr if self.c.distance_filter else None},
                            "stop_rule": f"extreme since setup {'-' if side == 'long' else '+'} {self.c.stop_atr_buffer}*ATR14"}
                out.events.append({"setup_id": st["setup_id"], "event": "CONFIRMED"})
                self.setup[side] = None
                break
            if st["bars"] >= self.c.confirm_bars:
                out.events.append({"setup_id": st["setup_id"], "event": "EXPIRED"})
                self.setup[side] = None
            if not out.conditions:
                out.conditions = cs
                out.setup = dict(st)
        if not out.conditions:
            out.conditions = [cond("trend_ema20_vs_ema50", e20 != e50, [e20, e50], "EMA20 > EMA50 (long) / < (short)"),
                              cond("pullback_setup_active", False, None,
                                   "bar range touched the EMA20-EMA50 zone (re-armed after leaving it)")]
        return out


# --------------------------------------------------------------------------- S2
class S2:
    """EMA9/21 cross with EMA50 side filter and ADX (>= 18 OR rising 3 steps).  One
    candidate per cross; staying crossed produces nothing new."""
    sid = "S2_EMA_CROSS"

    def __init__(self, symbol, cfg):
        self.symbol, self.c = symbol, cfg

    def reset(self):
        pass

    def on_bar(self, b: Bar, prev: Bar | None, s: dict) -> Raw:
        bad = _invalid(self.sid, s, ("ema9", "ema21", "ema50", "atr14"))
        if bad:
            return bad
        p9, p21 = s["prev"].get("ema9"), s["prev"].get("ema21")
        if p9 is None or p21 is None:
            return Raw(self.sid, "HOLD", [cond("previous_ema_valid", False)], ["INSUFFICIENT_HISTORY"])
        e9, e21, e50, atr = s["ema9"], s["ema21"], s["ema50"], s["atr14"]
        adx, h = s.get("adx14"), [x for x in s.get("adx_hist", []) if x is not None]
        adx_level = adx is not None and adx >= self.c.adx_min
        n = self.c.adx_rising_bars
        rising = len(h) >= n + 1 and all(h[-1 - i] > h[-2 - i] for i in range(n))
        adx_ok = adx_level or rising
        out = Raw(self.sid, "NONE")
        for side in ("long", "short"):
            if side == "long":
                cs = [cond("prev_ema9_le_ema21", p9 <= p21, [p9, p21], "EMA9[t-1] <= EMA21[t-1]"),
                      cond("ema9_gt_ema21", e9 > e21, [e9, e21], "EMA9[t] > EMA21[t]"),
                      cond("close_above_ema50", b.c > e50, [b.c, e50], "close > EMA50")]
            else:
                cs = [cond("prev_ema9_ge_ema21", p9 >= p21, [p9, p21], "EMA9[t-1] >= EMA21[t-1]"),
                      cond("ema9_lt_ema21", e9 < e21, [e9, e21], "EMA9[t] < EMA21[t]"),
                      cond("close_below_ema50", b.c < e50, [b.c, e50], "close < EMA50")]
            cross = cs[0]["passed"] and cs[1]["passed"]
            ac = cond("adx_level_or_rising", adx_ok, {"adx": adx, "hist": h[-4:]},
                      f"ADX14 >= {self.c.adx_min} OR ADX rising {n} steps")
            if not self.c.adx_filter:
                ac["rule"] += " (filter disabled)"
            cs.append(ac)
            if cross:
                out.conditions = cs
                if not cs[2]["passed"]:
                    continue
                if self.c.adx_filter and not adx_ok:
                    out.filtered_by.append({"addon": "S2_ADX", "side": side, "adx": adx})
                    continue
                d = self.c.stop_atr * atr
                out.result = "LONG" if side == "long" else "SHORT"
                sid = f"{self.symbol}:S2:{side}:{b.open_ms}"
                out.setup = {"setup_id": sid, "cross_bar_open_ms": b.open_ms}
                out.plan = {"direction": out.result, "entry_ref": b.c,
                            "stop": b.c - d if side == "long" else b.c + d, "setup_id": sid,
                            "frozen": {"atr14": atr, "ema9": e9, "ema21": e21},
                            "stop_rule": f"{self.c.stop_atr} x ATR14 from the reference close"}
                break
        if not out.conditions:
            out.conditions = [cond("ema9_21_cross", False, [p9, p21, e9, e21], "EMA9 crosses EMA21")]
        return out


# --------------------------------------------------------------------------- S4
class S4:
    """EMA50/200 trend + TD Setup 9 (SETUP_9_V1).  On completion the setup low (high) of the
    nine bars is stored as a FIXED level.  Within the next 4 bars: close > previous high
    (long) with EMA50 > EMA200.  Structural invalidation (default on): a close below the
    fixed level cancels.  Stop: lowest low of setup + confirmation bars - 0.25*ATR14.
    perfected_only (experiment, default off) requires perfection known by the
    confirmation bar.  Expired / cancelled setups are never reused."""
    sid = "S4_TD9_PULLBACK"

    def __init__(self, symbol, cfg):
        self.symbol, self.c = symbol, cfg
        self.armed: dict[str, dict | None] = {"long": None, "short": None}

    def reset(self):
        self.armed = {"long": None, "short": None}

    def on_bar(self, b: Bar, prev: Bar | None, s: dict) -> Raw:
        bad = _invalid(self.sid, s, ("ema50", "ema200", "atr14"))
        if bad or prev is None:
            return bad or Raw(self.sid, "HOLD", [], ["INSUFFICIENT_HISTORY"])
        e50, e200, atr = s["ema50"], s["ema200"], s["atr14"]
        out = Raw(self.sid, "NONE")
        # arm on completion (the completion bar itself is not a confirmation bar)
        for setup in s["td"]["completed"]:
            side = "long" if setup.side == "buy" else "short"
            trend = e50 > e200 if side == "long" else e50 < e200
            out.events.append({"setup_id": setup.setup_id, "event": "TD9_COMPLETED", "trend_ok": trend,
                               "perfected": setup.perfected})
            if trend:
                self.armed[side] = {"setup": setup, "bars": 0, "fixed": setup.low if side == "long" else setup.high,
                                    "lo": setup.low, "hi": setup.high, "setup_id": setup.setup_id}
            continue
        for side in ("long", "short"):
            a = self.armed[side]
            if a is None or a["setup"].completed_ms == b.close_ms:
                continue
            a["bars"] += 1
            a["lo"], a["hi"] = min(a["lo"], b.l), max(a["hi"], b.h)
            trend = e50 > e200 if side == "long" else e50 < e200
            if side == "long":
                inval = b.c < a["fixed"]
                confirm = b.c > prev.h
                cs = [cond("trend_ema50_gt_ema200", trend, [e50, e200], "EMA50 > EMA200"),
                      cond("close_above_prev_high", confirm, [b.c, prev.h], "close > previous high")]
            else:
                inval = b.c > a["fixed"]
                confirm = b.c < prev.l
                cs = [cond("trend_ema50_lt_ema200", trend, [e50, e200], "EMA50 < EMA200"),
                      cond("close_below_prev_low", confirm, [b.c, prev.l], "close < previous low")]
            cs.append(cond("not_invalidated_fixed_level", not inval, [b.c, a["fixed"]],
                           "close beyond the level fixed at Setup 9 completion"
                           + ("" if self.c.structural_invalidation else " (filter disabled)")))
            pf = a["setup"].perfected and (a["setup"].perfected_at_ms or 0) <= b.close_ms
            cs.append(cond("perfected", pf, a["setup"].perfected_at_ms,
                           "perfected Setup 9 (required)" if self.c.perfected_only else "recorded only"))
            out.conditions, out.setup = cs, {**a["setup"].to_dict(), "fixed_level": a["fixed"],
                                             "bars_since_completion": a["bars"]}
            if self.c.structural_invalidation and inval:
                out.events.append({"setup_id": a["setup_id"], "event": "INVALIDATED_FIXED_LEVEL"})
                out.filtered_by.append({"addon": "S4_STRUCTURAL", "side": side, "setup_id": a["setup_id"]})
                self.armed[side] = None
                continue
            if not trend:
                out.events.append({"setup_id": a["setup_id"], "event": "CANCELLED_TREND_BROKEN"})
                self.armed[side] = None
                continue
            if confirm:
                if self.c.perfected_only and not pf:
                    out.filtered_by.append({"addon": "S4_PERFECTED_ONLY", "side": side, "setup_id": a["setup_id"]})
                    self.armed[side] = None
                    continue
                buf = self.c.stop_atr_buffer * atr
                out.result = "LONG" if side == "long" else "SHORT"
                out.plan = {"direction": out.result, "entry_ref": b.c,
                            "stop": a["lo"] - buf if side == "long" else a["hi"] + buf,
                            "setup_id": a["setup_id"], "frozen": {"atr14": atr, "fixed_level": a["fixed"]},
                            "stop_rule": f"setup+confirmation extreme {'-' if side == 'long' else '+'} "
                                         f"{self.c.stop_atr_buffer}*ATR14"}
                out.events.append({"setup_id": a["setup_id"], "event": "CONFIRMED"})
                self.armed[side] = None
                break
            if a["bars"] >= self.c.confirm_bars:
                out.events.append({"setup_id": a["setup_id"], "event": "EXPIRED"})
                self.armed[side] = None
        if not out.conditions:
            out.conditions = [cond("td9_setup_armed", False, {"buy_count": s["td"]["buy_count"],
                                                              "sell_count": s["td"]["sell_count"]},
                                   "TD Setup 9 completed in trend direction")]
        return out


CLASSES = {"S1_EMA_PULLBACK": S1, "S2_EMA_CROSS": S2, "S4_TD9_PULLBACK": S4}
