"""Takip eden stop ayarları (GET/POST /api/trailing).  Settings live in the Risk Manager's common
trailing policy; a change applies to positions opened afterwards (open positions keep their frozen
parameters).  Nothing here touches an order."""
from __future__ import annotations

from execution_agent.stop_adapters import adapters_view
from risk_agent import trailing as TS
from strategy_agent.suite.strategies import CLASSES, ORDER


def _settings(ctx):
    tr = getattr(getattr(ctx, "risk", None), "trailing", None)
    return None if tr is None else tr.settings


def view(ctx, t):
    s = _settings(ctx)
    if s is None:
        return 503, {"error": "Risk Yöneticisi bu süreçte çalışmıyor; takip stopu ayarları okunamadı"}
    snap = s.snapshot()
    st = getattr(ctx, "settings", None)
    rows = []
    for sid in ORDER:
        tf = None
        if st is not None:
            try:
                tf = st.get(sid)["timeframe"]
            except Exception:                                  # noqa: BLE001
                tf = None
        rows.append({"strategy_id": sid, "name": CLASSES[sid].name, "strategy_timeframe": tf,
                     "override": (snap["strategies"] or {}).get(sid) or {"mode": "DEFAULT"},
                     "effective": s.effective(sid, tf, snap)})
    ex = getattr(ctx, "execution", None)
    open_pos = []
    if ex is not None:
        from memobot.trades import trail_view
        for p in ex.positions.values():
            if p.get("state") in ("OPEN", "CLOSE_PENDING"):
                open_pos.append({"position_id": p["position_id"], "symbol": p["symbol"], "direction": p["direction"],
                                 "strategy_id": p.get("strategy_id"), "stop": p.get("stop"),
                                 "stop_source": p.get("stop_source"), "trail": trail_view(p)})
    return 200, {"now_ms": t, "version": snap["version"], "general": snap["general"], "strategies": rows,
                 "fields": TS.GENERAL_FIELDS, "problems": s.problems(), "adapters": adapters_view(),
                 # OPT-003.1 K: selectable methods + the extended (method / partial TP) fields and their defaults,
                 # so the page is not the only place that knows them
                 "methods": list(TS.TRAIL_METHODS), "ext_fields": TS.EXT_FIELDS, "ext_defaults": TS.EXT_DEFAULTS,
                 "not_implemented_methods": list(TS.NOT_IMPLEMENTED_METHODS),
                 "comparison_grid": {"activation_r": TS.ACTIVATION_CHOICES, "atr_mult": TS.MULT_CHOICES},
                 "open_positions": open_pos,
                 "component": "risk_agent/trailing.py (Risk Yöneticisi ortak politikası) → execution_agent/stop_adapters.py",
                 "rules": ["R = gerçekleşmiş ortalama giriş fiyatı ile işlem açılırken belirlenen ilk stop arasındaki mesafe.",
                           "En iyi lehine fiyat: girişten sonra açılan kapanmış 15 dk mumların en yüksek (LONG) / en düşük "
                           "(SHORT) değeri; giriş mumunun girişten önceki kısmı kullanılmaz.",
                           "Etkinleşme: lehine hareket ≥ etkinleşme × R. Aday stop = en iyi fiyat ∓ ATR × katsayı "
                           "(ATR stratejinin mum aralığında).",
                           "Stop yalnızca pozisyon lehine sıkılaşır; maliyetli başabaştan daha kötü bir seviyeye taşınmaz "
                           "(başabaş bir seviye; kayma ve boşluklarda dolum fiyatını garanti etmez).",
                           "Yeni seviye kapanmış mumdan hesaplanır ve sonraki fiyattan / mumdan itibaren geçerlidir; "
                           "geriye dönük uygulanmaz. Aynı mumda stop ve hedef birlikte görülürse (alt zaman aralığı verisi "
                           "olmadığından) stop önce kabul edilir.",
                           "İlk stop ve hedef korunur; takip stopu ters yönde işlem açmaz; manuel kapatma ve risk "
                           "sınırları değişmez.",
                           "Ayar değişikliği yeni açılan pozisyonlara uygulanır; açık pozisyon başladığı parametrelerle sürer."]}


def update(ctx, body, t):
    s = _settings(ctx)
    if s is None:
        return 503, {"error": "Risk Yöneticisi bu süreçte çalışmıyor"}
    if not isinstance(body, dict):
        return 400, {"error": "JSON nesnesi bekleniyor"}
    strategies = body.get("strategies")
    if strategies is not None:
        if not isinstance(strategies, dict) or any(k not in CLASSES for k in strategies):
            return 400, {"error": "geçersiz strateji kimliği"}
    ok, errs, snap = s.update(body.get("general"), strategies)
    if not ok:
        return 400, {"error": "geçersiz takip stopu ayarı", "errors": errs}
    return 200, {"ok": True, "version": snap["version"],
                 "effective": "bundan sonra açılan pozisyonlara uygulanır; açık pozisyonlar başladıkları ayarla sürer"}
