"""Doğrulama: statlib'in ZATEN VAR olan SM31 (Deflated Sharpe Ratio) ve SM32 (PBO/CSCV) çekirdeklerini sarar -
yeniden yazılmaz.  Ayrıca "dilim sağlamlığı" (fold robustness): backtest.engine.by_period ile AYNI kronolojik
dilim mantığı (varsayılan 4 dilim), ama yeniden optimize ETMEZ - yalnızca tek bir (zaten seçilmiş) parametre
setinin işlemlerini dilimlere ayırıp her dilimde ayrı metrik gösterir.  Bu, gerçek "nested" (her dilimde yeniden
arama yapan) bir walk-forward DEĞİLDİR; UI'da ve raporda hep "dilim tutarlılığı" olarak adlandırılır, "walk-forward
optimizasyonu" denmez - abartılı iddiadan kaçınmak, projenin geri kalanıyla aynı dürüstlük kuralı."""
from __future__ import annotations

from statlib.core import deflated_sharpe
from statlib.core2 import pbo_cscv


def dsr_of_best(best_daily_returns: list[float], n_trials: int) -> dict:
    """SM31: en iyi (objective'e göre seçilen) denemenin DSR'ı, n_trials ile düzeltilmiş (çoklu deneme cezası)."""
    return deflated_sharpe(best_daily_returns, n_trials=max(1, int(n_trials)))


def pbo_of_top(trials_daily_returns: list[list[float]], n_partitions: int = 8) -> dict:
    """SM32: en iyi N denemenin (aynı tarih aralığı -> aynı günler) günlük getiri matrisinden Olasılıklı Aşırı
    Uyum (PBO).  trials_daily_returns: her biri aynı sayıda günlük getiri içeren liste listesi (N konfigürasyon)."""
    if len(trials_daily_returns) < 4:
        return {"status": "INSUFFICIENT", "reason": "PBO için en az 4 konfigürasyon (en iyi deneme) gerekir"}
    n = min(len(r) for r in trials_daily_returns)
    if n < 40:
        return {"status": "INSUFFICIENT", "reason": f"günlük getiri sayısı yetersiz ({n} < 40)"}
    M = [[r[i] for r in trials_daily_returns] for i in range(n)]
    return pbo_cscv(M, n_partitions=n_partitions, metric="sharpe")


def fold_consistency(trades: list[dict], start_ms: int, end_ms: int, folds: int = 4) -> dict:
    """Seçilen (zaten sabit) parametre setinin işlemlerini kronolojik dilimlere ayırır (by_period ile aynı
    bölme), her dilimde net PnL ve basit bir dilim-içi Sharkpe benzeri skor hesaplar.  Parametre YENİDEN
    aranmaz; yalnızca aynı set her dilimde ayrı ayrı test edilmiş gibi gösterilir (tutarlılık / sağlamlık)."""
    closed = [t for t in trades if t.get("status") == "CLOSED" and t.get("net_usdt") is not None]
    w = max(1, (end_ms - start_ms) // folds)
    rows = []
    for k in range(folds):
        a, b = start_ms + k * w, (end_ms if k == folds - 1 else start_ms + (k + 1) * w)
        ts = [t for t in closed if a <= (t.get("entry_ms") or 0) < b]
        net = sum(t["net_usdt"] for t in ts)
        pnls = [t["net_usdt"] for t in ts]
        sd = (sum((x - (net / len(pnls) if pnls else 0)) ** 2 for x in pnls) / (len(pnls) - 1)) ** 0.5 \
            if len(pnls) > 1 else 0.0
        score = (net / len(pnls)) / sd if (pnls and sd > 0) else None
        rows.append({"fold": k + 1, "start_ms": a, "end_ms": b, "trades": len(ts), "net_usdt": net,
                     "per_trade_score": score})
    active = [r for r in rows if r["trades"]]
    positive = sum(1 for r in active if r["net_usdt"] > 0)
    return {"folds": rows, "consistency": (positive / len(active)) if active else None,
            "note": "Kronolojik dilimler (by_period ile aynı mantık); parametre bu dilimlerde YENİDEN ARANMAZ - "
                    "yalnızca zaten seçilmiş tek bir set her dilimde ayrı test edilir (dilim tutarlılığı, nested "
                    "walk-forward optimizasyonu değil)."}


def verdict(dsr: dict | None, pbo: dict | None, consistency: float | None) -> str:
    """UI rozeti: Anlamlı / Şüpheli / Gürültü.  Eşikler sabit ve muhafazakâr (ileride ayarlanabilir yapılabilir)."""
    dsr_v = (dsr or {}).get("dsr")
    pbo_v = (pbo or {}).get("pbo")
    if dsr_v is None and pbo_v is None:
        return "YETERSİZ_VERİ"
    bad = (dsr_v is not None and dsr_v < 0.5) or (pbo_v is not None and pbo_v > 0.5) \
        or (consistency is not None and consistency < 0.4)
    if bad:
        return "GÜRÜLTÜ"
    borderline = (dsr_v is not None and dsr_v < 0.75) or (pbo_v is not None and pbo_v > 0.25) \
        or (consistency is not None and consistency < 0.6)
    return "ŞÜPHELİ" if borderline else "ANLAMLI"
