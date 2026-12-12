"""MQTP DATA-002: karşılaştırma aracının kendisi (ek kütüphane gerekmez; yalnız native yol)."""
import json

from tools import data002_bench as B


def test_synthetic_corpus_is_valid_and_book_syncs():
    fr = B.synthetic(3000)
    st = B.corpus_stats(fr)
    assert st["n"] == 3000 and set(st["events"]) >= {"bookTicker", "aggTrade", "depthUpdate"}
    r = B.bench_native(fr)
    assert r["us_per_msg"] > 0
    assert set(r["book_state"].values()) == {"SYNCED"}          # defter gerçekten uygulanıyor (adil ölçüm)


def test_frame_lengths():
    for n in (10, 300, 70_000):
        f = B._frame("x" * n)
        assert f[0] == 0x81 and f.endswith(b"x" * n)
        assert {10: 2, 300: 4, 70_000: 10}[n] == len(f) - n


def test_missing_library_is_reported_not_faked(monkeypatch):
    import builtins
    real = builtins.__import__

    def imp(name, *a, **k):
        if name.startswith(("ccxt", "cryptofeed", "binance_sdk", "orjson", "msgspec")):
            raise ImportError(name)
        return real(name, *a, **k)
    monkeypatch.setattr(builtins, "__import__", imp)
    res = {r["name"]: r for r in B.decode_stage(B.synthetic(500))}
    assert res["native"]["x_native"] == 1.0
    for k in ("native+orjson", "native+msgspec", "ccxt", "cryptofeed", "binance_sdk"):
        assert res[k].get("error") == "kurulu değil"
    json.dumps(res)
