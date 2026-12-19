"""DATA-007 çevrimdışı kontrol: arşiv aggTrades -> 15m kova toplamı, id sürekliliği, kline ile karşılaştırma."""
import hashlib
import io
import os
import zipfile
from decimal import Decimal

from data_agent import bulk as B
from tools import data007_check as K

DAY = "2026-12-18"
LO = B._day_ms(DAY)


def _put(dest, rel, name, text):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr(name, text)
    data = buf.getvalue()
    p, ck = B.local_paths(str(dest), rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    open(p, "wb").write(data)
    open(ck, "w").write(f"{hashlib.sha256(data).hexdigest()}  {os.path.basename(p)}\n")


def _agg(rows):
    return "agg_trade_id,price,quantity,first_trade_id,last_trade_id,transact_time,is_buyer_maker\n" + \
        "\n".join(",".join(map(str, r)) for r in rows) + "\n"


def _kl(v, n, tb):
    o = LO
    return f"{o},100,101,99,100,{v},{o + 899999},{v * 100},{n},{tb},{tb * 100},0\n"


def test_buckets_and_id_continuity():
    rows = [[1, "100", "1.5", 10, 12, LO + 5, "false"], [2, "100", "0.5", 13, 13, LO + 9, "true"],
            [4, "100", "1", 15, 16, LO + 900_001, "false"]]           # agg id 3 and trade id 14 missing
    b, st = K.agg_buckets([[str(x) for x in r] for r in rows])
    assert b[LO] == [Decimal("2.0"), 4, Decimal("1.5")]
    assert st["agg_id_gaps"] == 1 and st["trade_id_gaps"] == 1


def test_check_day_match_and_mismatch(tmp_path):
    ra = B.rel_path("daily", "aggTrades", None, "XUSDT", DAY)
    rk = B.rel_path("daily", "klines", "15m", "XUSDT", DAY)
    _put(tmp_path, ra, "a.csv", _agg([[1, "100", "2", 1, 3, LO + 1, "false"]]))
    _put(tmp_path, rk, "k.csv", _kl(2, 3, 2))
    r = K.check_day(str(tmp_path), "XUSDT", DAY)
    assert r["verdict"] == "BİREBİR" and r["matched"] == 1
    _put(tmp_path, rk, "k.csv", _kl(2, 2, 2))                          # kline counts one trade less
    r = K.check_day(str(tmp_path), "XUSDT", DAY)
    assert r["mismatched"] == 1 and r["trades_diff_agg_minus_kline"]["positive"] == 1


def test_missing_files_reported(tmp_path):
    assert "error" in K.check_day(str(tmp_path), "XUSDT", DAY)
