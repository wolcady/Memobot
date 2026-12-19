"""MQTP DATA-011 2. dilim: sembollerin veri işçilerine dağıtımı ve kayıt yönlendirme (taşıma katmanından bağımsız).

Engine sembol bazında bağımsız tasarlandı (engine.process: "bir sembolün kaydı yalnız o sembolün durumunu değiştirir").
Bu yüzden semboller ayrı Engine örneklerine (veri işçilerine) bölünebilir:
  * sembollü kayıt (ws.*, rest.* sembollü)  -> yalnız o sembolün işçisi
  * sembolsüz kayıt (sys.*, rest.exchangeInfo, rest.time, ...) -> BÜTÜN işçiler (her işçi kendi motorunu günceller)
Eşdeğerlik: aynı kayıt akışı tek motorda ve işçilere bölünmüş motorlarda aynı paketleri üretmeli (altın test).
"""
from __future__ import annotations


def assign(symbols: list[str], core: list[str], workers: int, weights: dict | None = None) -> dict[str, int]:
    """Çekirdek semboller işçi 0'da; diğerleri 1..workers-1'e ağırlığa (mesaj hızı) göre dengeli (en hafif işçiye)."""
    if workers < 1:
        raise ValueError("workers >= 1")
    out = {s: 0 for s in core if s in symbols}
    rest = [s for s in symbols if s not in out]
    if workers == 1:
        out.update({s: 0 for s in rest})
        return out
    load = {w: 0.0 for w in range(1, workers)}
    w8 = weights or {}
    for s in sorted(rest, key=lambda x: (-float(w8.get(x, 1.0)), x)):
        k = min(load, key=lambda w: (load[w], w))
        out[s] = k
        load[k] += float(w8.get(s, 1.0))
    return out


def targets(rec, assignment: dict[str, int], workers: int) -> list[int]:
    """Kaydı hangi işçi(ler) işler.  Bilinmeyen sembol: hiçbiri (izlenmeyen coin, ör. tüm piyasa likidasyonu)."""
    if rec.symbol:
        w = assignment.get(rec.symbol)
        return [] if w is None else [w]
    return list(range(workers))
