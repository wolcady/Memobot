"""OPT-005 T01 - filtre veri eksikliği teşhisi: S02 htf_trend ve S06 vwap_residual_z.

Bulgu: yeniden başlatmada yüklenen geçmiş (runner.warm_bars = max(warmup_bars+100=600, warm_need)) yalnız
STRATEJİNİN ihtiyacına göre hesaplanıyordu; opsiyonel giriş filtrelerinin ısınma ihtiyacı yoktu.  Varsayılan
htf_trend (240 dk, EMA50) ~832 adet 15m mum ister -> 600 mumla her yeniden başlatmadan sonra ~2,4 gün
"DATA_MISSING".  Ayrıca ısınma ile gerçek veri eksikliği aynı etiketle (DATA_MISSING) raporlanıyordu."""
import math

from strategy_agent.suite import optfilters as OF
from strategy_agent.suite.tf import IV, XBar

T0 = 1_700_000_000_000 - 1_700_000_000_000 % (4 * 3600_000)


def bars(n, start=T0, vol=lambda i: 100.0 + i % 7):
    for i in range(n):
        c = 100 + 10 * math.sin(i / 40) + i * 0.01
        yield XBar(start + i * IV, IV, c, c + 0.5, c - 0.5, c, vol(i), None, None, 1)


def first_ok(cfg, fid, n=3000, **kw):
    f = OF.Filter(cfg, IV)
    for i, b in enumerate(bars(n, **kw), start=1):
        f.update(b)
        ok, _, _ = f._check(fid, f.cfg[fid], "LONG")
        if ok is not None:
            return i, f
    return None, f


HTF = {"htf_trend": {"enabled": True}}
VRZ = {"vwap_residual_z": {"enabled": True}}


def test_default_needs_and_old_600_bar_warmup_was_short_for_htf():
    i_htf, f = first_ok(HTF, "htf_trend")
    assert f.need("htf_trend") >= i_htf and f.need("htf_trend") - i_htf <= 16          # en fazla 1 HTF kova payı
    assert i_htf > 600                       # ESKİ: 600 mumluk yeniden başlatma geçmişi S02 HTF'yi ısıtamıyordu
    i_v, g = first_ok(VRZ, "vwap_residual_z")
    assert g.need("vwap_residual_z") >= i_v and i_v <= 600       # S06 VWAP-z: varsayılanla 600 mum yeterli


def test_warm_need_now_includes_filters():
    from strategy_agent.suite.settings import SettingsStore
    from strategy_agent.suite.agent import SuiteStrategyAgent
    from data_agent.config import load_config
    cfg = load_config(None)
    cfg.symbols = ["BTCUSDT"]
    st = SettingsStore(None, ["BTCUSDT"])
    st.update("S02_EMA_TREND", {"opt_filters": HTF})
    a = SuiteStrategyAgent(cfg, mode="REPLAY", settings=st)
    inst = a.ss["BTCUSDT"].inst["S02_EMA_TREND"]
    assert inst.filt is not None and a.warm_need() >= inst.filt.need_bars() >= first_ok(HTF, "htf_trend")[0]


def test_warmup_and_real_missing_data_are_labelled_separately():
    f = OF.Filter(VRZ, IV)
    seq = list(bars(400))
    for b in seq[:50]:
        f.update(b)

    class R:
        result, plan, reverse = "LONG", {"x": 1}, False

        def __init__(self):
            self.reason_codes, self.conditions = [], []
    r = f.apply(R(), False, seq[49])
    assert r.reason_codes == ["OPT_FILTER_BLOCKED:vwap_residual_z:WARMUP"] and "WARMUP (50/144 mum)" in r.conditions[0]["rule"]
    for b in seq[50:300]:
        f.update(b)
    r = f.apply(R(), False, seq[299])
    assert not any("WARMUP" in c or "DATA_MISSING" in c for c in r.reason_codes)        # ısındı: değer var
    gap = XBar(seq[299].open_ms + IV, IV, 100, 101, 99, 100, None, None, None, 1)       # hacimsiz mum
    f.update(gap)
    r = f.apply(R(), False, gap)
    assert r.reason_codes == ["OPT_FILTER_BLOCKED:vwap_residual_z:DATA_MISSING"]          # gerçek veri eksikliği
