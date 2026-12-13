"""MQTP DATA-009: fonlama / OI (metrics) / mark-index-prim geçmişi veri gölüne (backtest); başlığa göre okuma,
beklenmeyen biçimde tahmin yok; prim (negatif) mumları kabul."""
import io
import zipfile

import pytest

from data_agent import archive as A
from data_agent import bulk as B

from .test_mqtp_data005 import T0, _put, minutes

pytest.importorskip("duckdb")
pytest.importorskip("pyarrow")
from data_agent import lake as L  # noqa: E402

NOW = T0 + 40 * 86_400_000


def _zip(name, text):
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        z.writestr(name[:-4] + ".csv", text)
    return b.getvalue()


def test_metrics_and_funding_to_lake(tmp_path):
    arch, lake = str(tmp_path / "a"), str(tmp_path / "l")
    met = ("create_time,symbol,sum_open_interest,sum_open_interest_value,count_toptrader_long_short_ratio,"
           "sum_toptrader_long_short_ratio,count_long_short_ratio,sum_taker_long_short_vol_ratio\n"
           "2026-11-01 00:05:00,BTCUSDT,80000.5,7.8e9,1.2,1.1,1.3,0.9\n"
           "2026-11-01 00:10:00,BTCUSDT,80010.0,7.81e9,1.2,1.1,1.3,\n")
    _put(arch, B.rel_path("daily", "metrics", None, "BTCUSDT", "2026-11-01"), _zip("BTCUSDT-metrics-2026-11-01.zip", met))
    fr = "calc_time,funding_interval_hours,last_funding_rate\n1793491200000,8,0.0001\n1793520000000,8,-0.00002\n"
    _put(arch, B.rel_path("monthly", "fundingRate", None, "BTCUSDT", "2026-11"), _zip("BTCUSDT-fundingRate-2026-11.zip", fr))
    r1 = L.build_table(arch, lake, "metrics", "BTCUSDT", T0, T0 + 86_400_000, NOW)
    r2 = L.build_table(arch, lake, "fundingRate", "BTCUSDT", T0, T0 + 30 * 86_400_000, NOW)
    assert r1["written"] == 1 and r1["rows"] == 2 and r2["written"] == 1 and r2["rows"] == 2
    assert L.build_table(arch, lake, "metrics", "BTCUSDT", T0, T0 + 86_400_000, NOW)["skipped_same_source"] == 1
    con = L.connect(lake, 1, 2)
    m = L.table(con, lake, "metrics", "BTCUSDT", T0, T0 + 86_400_000)
    assert m[0][0] == T0 + 300_000 and m[0][1] == 80000.5 and m[1][-1] is None        # empty cell -> NULL, not 0
    f = L.table(con, lake, "fundingRate", "BTCUSDT", 0, 2 ** 62)
    assert [x[0] for x in f] == [1793491200000, 1793520000000] and f[1][2] == -0.00002


def test_unexpected_header_is_an_error_not_a_guess(tmp_path):
    arch, lake = str(tmp_path / "a"), str(tmp_path / "l")
    _put(arch, B.rel_path("daily", "metrics", None, "BTCUSDT", "2026-11-01"),
         _zip("BTCUSDT-metrics-2026-11-01.zip", "time,oi\n1,2\n"))
    r = L.build_table(arch, lake, "metrics", "BTCUSDT", T0, T0 + 86_400_000, NOW)
    assert r["written"] == 0 and "beklenen sütun yok" in r["errors"][0]


def test_premium_index_klines_allow_negative_values(tmp_path):
    arch, lake = str(tmp_path / "a"), str(tmp_path / "l")
    rows = "\n".join(f"{T0 + i * 60_000},-0.0001,0.0002,-0.0003,0.00005,0,{T0 + i * 60_000 + 59_999},0,0,0,0,0"
                     for i in range(5))
    rel = B.rel_path("daily", "premiumIndexKlines", "1m", "BTCUSDT", "2026-11-01")
    _put(arch, rel, _zip("BTCUSDT-1m-2026-11-01.zip", rows))
    r = L.build_klines(arch, lake, "BTCUSDT", "1m", T0, T0 + 86_400_000, NOW, dtype="premiumIndexKlines")
    assert r["written"] == 1 and r["rows"] == 5
    con = L.connect(lake, 1, 2)
    k = L.klines(con, lake, "BTCUSDT", "1m", T0, T0 + 86_400_000, dtype="premiumIndexKlines")
    assert len(k) == 5 and k[0][2] == -0.0001
    with pytest.raises(A.ArchiveError):                     # ordinary klines still reject non-positive prices
        A.parse_csv(rows.encode(), T0, T0 + 86_400_000, 60_000)
