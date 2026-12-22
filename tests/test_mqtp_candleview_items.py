"""DATA-011 işçi düzeni: reports/daily.py:candles_for st.candles.items() çağırıyor, ama ana süreçteki mum
anahtarı _CandleView bunu desteklemiyordu -> REPORT_LOOP_ERROR (günlük rapor üretimi/yakalama her döngüde patlıyordu,
22.12 gece botu başlatıldıktan hemen sonra görüldü). items() eklendi: yalnız bellekte tutulan son mumlar döner."""
from types import SimpleNamespace as NS

from data_agent.workerproc import _CandleView


def test_candleview_items_matches_recent_cache():
    cv = _CandleView()
    for bo in range(40):
        cv.add(bo, f"c{bo}")
    assert list(cv.items()) == sorted(cv.recent.items())
    assert list(cv.items()) == [(k, cv.recent[k]) for k in sorted(cv.recent)]


def test_candles_for_works_against_candleview(tmp_path):
    from reports.daily import candles_for
    cv = _CandleView()
    for i in range(5):
        bo = 1_700_000_000_000 + i * 900_000
        cv.add(bo, NS(h=f"{100 + i}", l=f"{90 + i}", c=f"{95 + i}"))
    st = NS(candles=cv)
    eng = NS(syms={"BTCUSDT": st})
    ctx = NS(engine=eng, storage=None)
    rows = candles_for(ctx, "BTCUSDT")
    assert len(rows) == 5
    assert rows[0][0] < rows[-1][0]
    assert rows[0][1] == 100.0 and rows[0][2] == 90.0
