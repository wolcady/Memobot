"""HTTP katmanı: Bulut (GitHub Actions) Otomatik Backtest senkronu (memobot/cloud_sync.py)."""
from __future__ import annotations


def _svc(ctx):
    s = getattr(ctx, "cloud", None)
    if s is None:
        return None, (503, {"error": "bulut senkronu bu süreçte çalışmıyor"})
    return s, None


def status(ctx, t):
    s, e = _svc(ctx)
    return e or (200, s.status_view())


def save_settings(ctx, body, t):
    s, e = _svc(ctx)
    return e or s.save_settings(body)


def save_token(ctx, body, t):
    s, e = _svc(ctx)
    return e or s.save_token((body or {}).get("token"))


def generate_key(ctx, body, t):
    s, e = _svc(ctx)
    return e or s.generate_key()


def reveal_key(ctx, body, t):
    s, e = _svc(ctx)
    if e:
        return e
    if (body or {}).get("confirm") is not True:
        return 400, {"error": "confirm: true gerekli"}
    return s.reveal_key()


def save_plan(ctx, body, t):
    s, e = _svc(ctx)
    return e or s.save_plan(body)


async def sync_now(ctx, body, t):
    import asyncio
    s, e = _svc(ctx)
    if e:
        return e
    if s.busy:
        return 409, {"error": "senkron zaten çalışıyor"}
    r = await asyncio.to_thread(s.sync_once)
    return (502 if r.get("error") else 200), {**r, "status": s.status_view()}
