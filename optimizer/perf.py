"""run_one'ın döndürdüğü equity curve'den (ledger'ın zaten ürettiği `curve`: [(t_ms, equity_usdt), ...]) QuantStats
tarzı oranlar.  trades/win_rate/profit_factor zaten backtest.engine.metrics() içinde var - burada TEKRAR
HESAPLANMAZ; yalnızca o fonksiyonun üretmediği dağılım tabanlı oranlar (Sharpe, Sortino, Calmar, VaR, CVaR)
eklenir.  quantstats kütüphanesinin kendisi kurulu değil (numpy zaten var olan bir bağımlılık) - burada aynı
standart formüllerin küçük, bağımsız bir uygulaması var; harici pakete ihtiyaç yok."""
from __future__ import annotations

import math
import statistics

DAY_MS = 86_400_000
PERIODS_PER_YEAR = 365.0        # kripto: 7/24 işlem, takvim günü


def _daily_equity(curve: list[tuple]) -> list[tuple]:
    """(t_ms, equity) noktalarını UTC takvim gününe göre son değeriyle örnekler."""
    by_day = {}
    for t, eq in curve:
        by_day[t // DAY_MS] = eq
    return sorted(by_day.items())


def quantstats_like(curve: list[tuple], start_equity: float) -> dict:
    if not curve or len(curve) < 2:
        return {"status": "INSUFFICIENT"}
    daily = _daily_equity(curve)
    if len(daily) < 3:
        return {"status": "INSUFFICIENT", "reason": "en az 3 farklı takvim günü gerekir"}
    eq = [e for _, e in daily]
    rets = [(eq[i] / eq[i - 1] - 1.0) for i in range(1, len(eq)) if eq[i - 1] > 0]
    if len(rets) < 2:
        return {"status": "INSUFFICIENT"}
    mu, sd = statistics.mean(rets), statistics.stdev(rets)
    sharpe = (mu / sd * math.sqrt(PERIODS_PER_YEAR)) if sd > 0 else None
    downs = [r for r in rets if r < 0]
    dsd = statistics.stdev(downs) if len(downs) > 1 else (abs(downs[0]) if downs else 0.0)
    sortino = (mu / dsd * math.sqrt(PERIODS_PER_YEAR)) if dsd > 0 else None
    # max drawdown, tam (gün örneklemesiz) eğriden - daha hassas
    peak, mdd = curve[0][1], 0.0
    for _, e in curve:
        peak = max(peak, e)
        if peak > 0:
            mdd = min(mdd, e / peak - 1.0)
    n_days = (daily[-1][0] - daily[0][0]) or 1
    total_return = eq[-1] / start_equity - 1.0 if start_equity else None
    ann_return = ((eq[-1] / eq[0]) ** (PERIODS_PER_YEAR / n_days) - 1.0) if eq[0] > 0 else None
    calmar = (ann_return / abs(mdd)) if (ann_return is not None and mdd < 0) else None
    srt = sorted(rets)
    var95 = srt[max(0, int(0.05 * len(srt)) - 1)]
    tail = [r for r in srt if r <= var95] or [var95]
    cvar95 = statistics.mean(tail)
    return {"status": "OK", "sharpe": sharpe, "sortino": sortino, "calmar": calmar, "max_drawdown_pct": mdd * 100,
            "annual_return_pct": None if ann_return is None else ann_return * 100,
            "total_return_pct": None if total_return is None else total_return * 100,
            "var_95_pct": var95 * 100, "cvar_95_pct": cvar95 * 100,
            "n_days": int(n_days), "n_return_obs": len(rets), "daily_returns": rets,
            "note": "Sharpe/Sortino yıllıklaştırılırken 365 takvim günü (7/24 kripto) varsayılır; risksiz getiri 0 alınır."}
