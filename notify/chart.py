"""Decision chart (PNG) for Telegram, drawn ONLY from recorded data.

Inputs are the chart payload frozen in the decision (plan["chart"] - closed bars + the values the strategy
itself computed at that moment + its recorded levels / zones), the plan, and, for later stages, the position
record of that moment and closed candles up to that moment.  Nothing is estimated: a value that was not
recorded is not drawn and the chart says so.  A chart drawn for an event is never redrawn later with newer
data (each stage is its own image; the render uses only data up to the event time).

Rendering is synchronous (matplotlib Agg, object API - thread safe) and runs in the notification worker
thread; it never touches trading state and never blocks the decision / order loop.
"""
from __future__ import annotations

import io
import math
from datetime import datetime, timedelta, timezone

TSI = timezone(timedelta(hours=3))                   # Türkiye: UTC+3 all year
DAY = 86_400_000.0
TF_LABEL = {900_000: "15m", 1_800_000: "30m", 3_600_000: "1h", 7_200_000: "2h", 14_400_000: "4h", 86_400_000: "1d"}
UP, DN = "#26a69a", "#ef5350"
ENTRY, STOP, TARGET = "#1e63d6", "#d32f2f", "#2e7d32"
DECISION_BG = "#b3e5fc"
STAGE_TR = {"SIGNAL": "SİNYAL (emir değildir)", "REJECTED": "RİSK AJANI REDDETTİ — pozisyon yok",
            "OPENED": "POZİSYON AÇILDI", "STOP": "STOP GÜNCELLENDİ (Binance doğrulandı)", "CLOSED": "POZİSYON KAPANDI"}
EXIT_TR = {"TRAILING_STOP": "takip eden stop", "STOP": "stop", "TARGET": "hedef", "MANUAL": "manuel",
           "STRATEGY_EXIT": "strateji çıkışı", "EXCHANGE_EXIT": "borsada kapandı"}


class ChartUnavailable(Exception):
    """The decision has no recorded chart data (text fallback; the reason is shown)."""


def _x(ms):
    return ms / DAY


def _ts(ms):
    return datetime.fromtimestamp(ms / 1000, TSI).strftime("%d.%m %H:%M")


def _num(v):
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _px(v):
    v = _num(v)
    if v is None:
        return "—"
    a = abs(v)
    return f"{v:,.2f}" if a >= 100 else f"{v:.4f}" if a >= 1 else f"{v:.6g}"


def render(ctx) -> bytes:
    """ctx: stage, symbol, strategy_name, plan (with plan["chart"]), position (later stages), post_bars
    ([open_ms, o, h, l, c] in the strategy time frame, closed, up to the event), event, reasons, at_ms."""
    import matplotlib
    matplotlib.use("Agg", force=False)
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.figure import Figure
    from matplotlib.patches import Rectangle
    import matplotlib.dates as mdates

    plan = ctx.get("plan") or {}
    ch = plan.get("chart") or {}
    if not ch or ch.get("error") or not ch.get("bars"):
        raise ChartUnavailable(ch.get("error") or "bu kararda grafik verisi kaydedilmemiş")
    stage = ctx.get("stage") or "SIGNAL"
    pos = ctx.get("position") or {}
    d = plan.get("direction") or pos.get("direction")
    tf_ms = int(ch.get("tf_ms") or 900_000)
    bars = [b for b in ch["bars"] if all(_num(x) is not None for x in b[1:5])]
    at_ms = ctx.get("at_ms")
    post = [b for b in (ctx.get("post_bars") or []) if b[0] > bars[-1][0] and (at_ms is None or b[0] + tf_ms <= at_ms)]
    allb = bars + post
    dec_open = ch.get("decision_bar_open_ms") or bars[-1][0]
    meta = ch.get("meta") or {}
    series = ch.get("series") or {}
    has_sub = any(m.get("pane") == "sub" and any(v is not None for v in series.get(k) or []) for k, m in meta.items())

    fig = Figure(figsize=(9.0, 7.8 if has_sub else 6.9), dpi=130)
    TOP = 0.80
    FigureCanvasAgg(fig)
    if has_sub:
        gs = fig.add_gridspec(2, 1, height_ratios=[3.3, 1], hspace=0.05, left=0.03, right=0.88, top=TOP, bottom=0.17)
        ax, axs = fig.add_subplot(gs[0]), None
        axs = fig.add_subplot(gs[1], sharex=ax)
    else:
        gs = fig.add_gridspec(1, 1, left=0.03, right=0.88, top=TOP, bottom=0.17)
        ax, axs = fig.add_subplot(gs[0]), None
    w = _x(tf_ms) * 0.68
    first_x = _x(allb[0][0])
    pad_bars = 10 if stage in ("SIGNAL", "REJECTED", "OPENED") else 4
    right_x = _x(allb[-1][0] + tf_ms * (1 + pad_bars))

    # ---------------------------------------------------------------- candles
    for b in allb:
        t, o, h, l, c = b[0], *[float(v) for v in b[1:5]]
        xc = _x(t + tf_ms / 2)
        col = UP if c >= o else DN
        later = t > dec_open
        a = 0.55 if later else 1.0
        ax.vlines(xc, l, h, color=col, linewidth=0.9, alpha=a, zorder=3)
        ax.add_patch(Rectangle((xc - w / 2, min(o, c)), w, max(abs(c - o), (h - l) * 0.002 or 1e-12),
                               facecolor=col, edgecolor=col, linewidth=0.5, alpha=a, zorder=4))
    ax.axvspan(_x(dec_open), _x(dec_open + tf_ms), color=DECISION_BG, alpha=0.75, zorder=1, label="Karar mumu")
    if post:
        ax.axvline(_x(dec_open + tf_ms), color="#90a4ae", linestyle=":", linewidth=0.9, zorder=2)

    # ---------------------------------------------------------------- strategy indicators (recorded values)
    xs = [_x(b[0] + tf_ms / 2) for b in bars]
    for k, m in meta.items():
        vals = series.get(k) or []
        if not any(v is not None for v in vals):
            continue
        ys = [float("nan") if v is None else float(v) for v in vals]
        tgt = ax if m.get("pane") == "price" else axs
        if tgt is None:
            continue
        if m.get("style") == "bar":
            tgt.bar(xs, [0 if v != v else v for v in ys], width=w, color=m.get("color"), alpha=0.6, label=m["label"])
        else:
            tgt.plot(xs, ys, color=m.get("color"), linestyle=m.get("style") or "-", linewidth=1.3, label=m["label"], zorder=5)
    if axs is not None:
        for r in ch.get("sub_refs") or []:
            axs.axhline(r, color="#b0bec5", linewidth=0.7, linestyle=":")
        axs.yaxis.tick_right()
        axs.tick_params(labelsize=7.5)
        axs.legend(loc="upper left", fontsize=7, framealpha=0.8)
        axs.grid(alpha=0.25)

    # ---------------------------------------------------------------- recorded levels / zones / structures
    def tx(ms):
        return max(first_x, _x(ms)) if ms else first_x

    for mk in ch.get("marks") or []:
        k = mk.get("kind")
        if k == "zone":
            x0 = tx(mk.get("t0"))
            ax.add_patch(Rectangle((x0, mk["lo"]), right_x - x0, mk["hi"] - mk["lo"], facecolor=mk.get("color"),
                                   alpha=0.30 if mk.get("strong") else 0.15, edgecolor=mk.get("color") if mk.get("strong") else "none",
                                   linewidth=1.0, zorder=2, label=mk["label"] + (" (seçilen)" if mk.get("strong") else "")))
        elif k == "hline":
            x0 = tx(mk.get("t0"))
            ax.hlines(mk["y"], x0, right_x, colors=mk.get("color"), linestyles=mk.get("style") or "--", linewidth=1.0,
                      zorder=5, label=mk["label"])
        elif k == "point":
            ax.scatter([_x(mk["t"] + tf_ms / 2)], [mk["y"]], color=mk.get("color"), marker=mk.get("marker") or "o", s=36,
                       zorder=7, label=mk["label"])
        elif k in ("bar",) and mk.get("t0") is not None and mk.get("h") is not None:
            x0 = _x(mk["t0"])
            if x0 >= first_x - 1e-9:
                ax.add_patch(Rectangle((x0, mk["l"]), _x(tf_ms), mk["h"] - mk["l"], fill=False, edgecolor=mk.get("color"),
                                       linewidth=1.2, linestyle="-", zorder=6))
                ax.annotate(mk["label"], (x0 + _x(tf_ms) / 2, mk["h"]), xytext=(0, 6), textcoords="offset points",
                            ha="center", fontsize=7, color=mk.get("color"), zorder=8)

    # ---------------------------------------------------------------- entry / stop / target / RR box
    is_pos = stage in ("OPENED", "STOP", "CLOSED") and pos
    entry = _num(pos.get("avg_entry")) if is_pos else None
    entry_note = "gerçek dolum (ortalama)" if entry is not None else "giriş referansı (dolum değil)"
    if entry is None:
        entry = _num(plan.get("entry_ref"))
    init_stop = _num(pos.get("initial_stop")) if is_pos else None
    init_stop = init_stop if init_stop is not None else _num(plan.get("stop"))
    target = _num(pos.get("target")) if is_pos else _num(plan.get("target_price"))
    t_entry = pos.get("opened_ms") if is_pos and pos.get("opened_ms") else dec_open + tf_ms
    xe = _x(t_entry)
    tgt_note = None
    if target is None:
        tgt_note = (f"Hedef: {plan.get('target_r')}R (gerçekleşen girişe göre; fiyat dolumda belirlenir)" if plan.get("target_r")
                    else "Hedef yok (ortak takip eden stop)")
    if stage == "REJECTED":
        for y, c, lab in ((entry, ENTRY, "Planlanan giriş ref. (reddedildi)"), (init_stop, STOP, "Planlanan stop (reddedildi)"),
                          (target, TARGET, "Planlanan hedef (reddedildi)")):
            if y is not None:
                ax.hlines(y, xe, right_x, colors=c, linestyles=":", linewidth=1.0, alpha=0.8, label=lab, zorder=6)
    elif entry is not None:
        xend = _x(pos["closed_ms"]) if stage == "CLOSED" and pos.get("closed_ms") else right_x
        if init_stop is not None:
            ax.add_patch(Rectangle((xe, min(entry, init_stop)), xend - xe, abs(entry - init_stop), facecolor=STOP,
                                   alpha=0.16, edgecolor="none", zorder=2))
        if target is not None:
            ax.add_patch(Rectangle((xe, min(entry, target)), xend - xe, abs(target - entry), facecolor=TARGET,
                                   alpha=0.16, edgecolor="none", zorder=2))
        ax.hlines(entry, xe, xend, colors=ENTRY, linewidth=1.6, label=f"Giriş {_px(entry)} — {entry_note}", zorder=7)
        if init_stop is not None:
            ax.hlines(init_stop, xe, xend, colors=STOP, linewidth=1.4,
                      label=f"{'İlk stop' if is_pos else 'Stop'} {_px(init_stop)}", zorder=7)
        if target is not None:
            rr = abs(target - entry) / abs(entry - init_stop) if init_stop is not None and entry != init_stop else None
            ax.hlines(target, xe, xend, colors=TARGET, linewidth=1.4,
                      label=f"Hedef {_px(target)}" + (f" ({rr:.2f}R)" if rr else ""), zorder=7)
    # direction marker on the decision bar
    db = next((b for b in bars if b[0] == dec_open), bars[-1])
    span = max(float(b[2]) for b in allb) - min(float(b[3]) for b in allb) or 1.0
    xm = _x(dec_open + tf_ms / 2)
    if d == "LONG":
        ax.scatter([xm], [float(db[3]) - span * 0.035], marker="^", s=90, color=UP, edgecolor="#004d40", zorder=9,
                   label="Sinyal: LONG")
    elif d == "SHORT":
        ax.scatter([xm], [float(db[2]) + span * 0.035], marker="v", s=90, color=DN, edgecolor="#b71c1c", zorder=9,
                   label="Sinyal: SHORT")

    # ---------------------------------------------------------------- trailing: realized vs planned, exit
    hist = [h for h in (pos.get("level_history") or []) if _num(h.get("stop")) is not None and h.get("at_ms") is not None]
    if is_pos and hist:
        xs_, ys_ = [], []
        for i, h in enumerate(hist):
            x0 = _x(h["at_ms"])
            x1 = _x(hist[i + 1]["at_ms"]) if i + 1 < len(hist) else (_x(pos["closed_ms"]) if pos.get("closed_ms") else right_x)
            xs_ += [x0, x1]
            ys_ += [float(h["stop"]), float(h["stop"])]
        if len(hist) > 1:
            ax.plot(xs_, ys_, color=STOP, linewidth=2.0, drawstyle="default", zorder=8,
                    label="Gerçekleşen stop (Binance'te doğrulanan)")
        ups = ((pos.get("trail") or {}).get("updates") or [])
        used = set()
        px_, py_ = [], []
        for u in ups:
            cand = _num(u.get("candidate"))
            new = _num(u.get("new_stop"))
            m = next((j for j, h in enumerate(hist) if j not in used and j > 0 and new is not None
                      and abs(float(h["stop"]) - new) < 1e-12), None)
            if m is None or cand is None:
                continue
            used.add(m)
            px_.append(_x(hist[m]["at_ms"]))
            py_.append(cand)
        if px_:
            ax.scatter(px_, py_, marker="x", s=40, color="#ff8a65", zorder=9,
                       label="Planlanan (hesaplanan) trailing seviyesi")
        rej = ((pos.get("trail") or {}).get("stages") or {}).get("rejected") or {}
        if _num(rej.get("level")) is not None and rej.get("at_ms") and (at_ms is None or rej["at_ms"] <= at_ms):
            ax.scatter([_x(rej["at_ms"])], [float(rej["level"])], marker="X", s=46, color="#9e9e9e", zorder=9,
                       label="Reddedilen stop denemesi (eski stop yerinde)")
    if stage == "CLOSED" and _num(pos.get("avg_exit")) is not None and pos.get("closed_ms"):
        why = pos.get("exit_reason")
        ax.scatter([_x(pos["closed_ms"])], [float(pos["avg_exit"])], marker="D", s=60, color="#212121", zorder=10,
                   label=f"Gerçek çıkış {_px(pos['avg_exit'])} — {EXIT_TR.get(why, why or 'neden kaydedilmemiş')}")

    # ---------------------------------------------------------------- axes, titles, legend, notes
    ys_all = [float(b[2]) for b in allb] + [float(b[3]) for b in allb] + [v for v in (entry, init_stop, target) if v is not None]
    lo, hi = min(ys_all), max(ys_all)
    padv = (hi - lo) * 0.08 or abs(hi) * 0.01 or 1.0
    ax.set_ylim(lo - padv, hi + padv)
    ax.set_xlim(first_x - _x(tf_ms), right_x)
    ax.yaxis.tick_right()
    ax.yaxis.set_label_position("right")
    ax.tick_params(labelsize=8)
    ax.grid(alpha=0.22)
    loc = mdates.AutoDateLocator(minticks=3, maxticks=7, tz=TSI)
    loc.intervald[mdates.HOURLY] = [1, 2, 3, 4, 6, 8, 12, 24]
    (axs or ax).xaxis.set_major_locator(loc)
    (axs or ax).xaxis.set_major_formatter(mdates.DateFormatter("%d.%m\n%H:%M", tz=TSI))
    if axs is not None:
        for lbl in ax.get_xticklabels():
            lbl.set_visible(False)
    hs, ls = ax.get_legend_handles_labels()
    seen, H, L = set(), [], []
    for h_, l_ in zip(hs, ls):
        if l_ not in seen:
            seen.add(l_)
            H.append(h_)
            L.append(l_)
    ax.legend(H, L, loc="upper left", fontsize=6.8, framealpha=0.85, ncol=2 if len(L) > 7 else 1)

    tf = TF_LABEL.get(tf_ms, f"{tf_ms // 60000}m")
    name = ctx.get("strategy_name") or ch.get("strategy_id") or "?"
    sym = ctx.get("symbol") or "?"
    st = STAGE_TR.get(stage, stage)
    if stage == "CLOSED":
        st += f" — {EXIT_TR.get(pos.get('exit_reason'), pos.get('exit_reason') or '')}"
    fig.text(0.03, 0.955, f"{sym} · {tf} · {name}", fontsize=12.5, fontweight="bold", color="#212121")
    fig.text(0.03, 0.915, f"{d or ''} · {st} · karar mumu {_ts(dec_open)}–{_ts(dec_open + tf_ms)} TSİ"
             + (f" · olay {_ts(at_ms)}" if at_ms and stage != "SIGNAL" else ""), fontsize=9,
             color="#b71c1c" if stage == "REJECTED" else "#37474f")
    box = []
    if ch.get("htf_text"):
        box.append("HTF filtresi: " + ch["htf_text"])
    if stage == "REJECTED":
        box.append("Ret gerekçesi: " + (", ".join(ctx.get("reasons") or []) or "kaydedilmemiş"))
    if stage == "STOP" and ctx.get("event"):
        e = ctx["event"]
        box.append(f"Stop {_px(e.get('old_stop'))} → {_px(e.get('new_stop'))} ({e.get('change_kind') or e.get('source') or '—'})")
    if tgt_note and stage != "REJECTED":
        box.append(tgt_note)
    long_info = [x for x in (ch.get("info") or []) if len(x) > 120]
    box += [x for x in (ch.get("info") or []) if len(x) <= 120]
    if box:
        fig.text(0.03, 0.875, "\n".join(x[:130] for x in box[:3]), fontsize=8, color="#263238", va="top",
                 bbox={"boxstyle": "round,pad=0.35", "facecolor": "#f5f7f8", "edgecolor": "#cfd8dc"})
    notes = long_info + list(ch.get("notes") or [])
    if post:
        notes.append("Karar sonrası mumlar soluk; göstergeler yalnızca karar anına kadar kayıtlıdır.")
    if stage in ("OPENED", "STOP", "CLOSED") and not ctx.get("post_bars_available", True):
        notes.append("Karar sonrası mumlar kayıtta bulunamadı (çizilmedi).")
    foot = "Kaynak: " + (ch.get("source") or "karar kaydı") + ". Kapanmış mumlar. Kârlılık iddiası değildir."
    import textwrap
    lines = []
    for x in [foot] + notes:
        lines += textwrap.wrap(x, 150)
    fig.text(0.03, 0.008, "\n".join(lines[:5]), fontsize=6.6, color="#607d8b", va="bottom")
    buf = io.BytesIO()
    fig.savefig(buf, format="png")
    return buf.getvalue()
