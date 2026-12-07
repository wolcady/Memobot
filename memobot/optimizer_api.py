"""Otomatik Backtest API (GET/POST /api/optimizer/...).  memobot/trailing_api.py ile aynı kalıp: view/update
fonksiyonları, servisin kendisi memobot/optimizer_service.py (ctx.optimizer)."""
from __future__ import annotations

from strategy_agent.suite.strategies import CLASSES


def _svc(ctx):
    return getattr(ctx, "optimizer", None)


def status(ctx, t):
    s = _svc(ctx)
    if s is None:
        return 503, {"error": "optimizasyon servisi bu süreçte çalışmıyor"}
    return 200, s.status_view()


def list_results(ctx, t):
    s = _svc(ctx)
    if s is None:
        return 503, {"error": "optimizasyon servisi bu süreçte çalışmıyor"}
    return 200, {"items": s.list_results()}


def result(ctx, jid, t):
    s = _svc(ctx)
    if s is None:
        return 503, {"error": "optimizasyon servisi bu süreçte çalışmıyor"}
    r = s.result(jid)
    return (200, r) if r else (404, {"error": "sonuç bulunamadı"})


def options(ctx, t):
    """UI'nin seçim listeleri için: tüm strateji kimlikleri/adları (coin listesi zaten /api/market/universe'de)."""
    return 200, {"strategies": [{"strategy_id": sid, "name": CLASSES[sid].name,
                                 "available": bool(getattr(CLASSES[sid], "available", True)),
                                 "reason": getattr(CLASSES[sid], "unavailable_reason", None)} for sid in CLASSES]}


def save_settings(ctx, body, t):
    s = _svc(ctx)
    if s is None:
        return 503, {"error": "optimizasyon servisi bu süreçte çalışmıyor"}
    if not isinstance(body, dict):
        return 400, {"error": "JSON nesnesi bekleniyor"}
    return s.save_settings(body)


def start(ctx, body, t):
    s = _svc(ctx)
    if s is None:
        return 503, {"error": "optimizasyon servisi bu süreçte çalışmıyor"}
    return s.start(body if isinstance(body, dict) else None)


def stop(ctx, body, t):
    s = _svc(ctx)
    if s is None:
        return 503, {"error": "optimizasyon servisi bu süreçte çalışmıyor"}
    return s.stop_requested()
