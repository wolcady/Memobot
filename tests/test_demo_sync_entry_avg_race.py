"""BINANCE_DEMO: Binance'in doldurma miktarını (entry_qty) ortalama fiyattan (entry_avg) önce bildirdiği an
demo_sync() float(None) ile patlıyordu (orkestratör execution.after hatası, 22.12 gece canlıda görüldü - 31099
çağrıda 2436 hata). Miktar geldi ama fiyat henüz gelmediyse bu turu atlayıp bir sonraki pub_seq'te tekrar dene."""
from execution_agent.demo import DemoMixin


class _Ex:
    def __init__(self):
        self.published, self.pub_seq = {}, 0

    def snapshot(self):
        return dict(self.published)


class _A(DemoMixin):
    def __init__(self):
        self.exchange, self.orders, self.positions = _Ex(), {}, {}
        self.opened = []

    def _demo_open(self, o, tr, t):
        self.opened.append((o["order_id"], tr.get("entry_avg")))
        return []


def _order(oid="o1"):
    return {"order_id": oid, "candidate_id": "c1", "kind": "ENTRY", "state": "SUBMITTED_EXCHANGE", "submit_ms": 900}


def test_entry_qty_without_avg_is_skipped_not_crashed():
    a = _A()
    a.orders["o1"] = _order()
    a.exchange.published = {"t1": {"order_id": "o1", "state": "OPEN", "entry_qty": 5.0, "entry_avg": None,
                                   "trade_id": "t1"}}
    out = a.demo_sync(1000)                              # eskiden burada TypeError fırlıyordu
    assert out == [] and a.opened == []


def test_opens_once_avg_price_arrives_on_next_sync():
    a = _A()
    a.orders["o1"] = _order()
    a.exchange.published = {"t1": {"order_id": "o1", "state": "OPEN", "entry_qty": 5.0, "entry_avg": None,
                                   "trade_id": "t1"}}
    a.demo_sync(1000)
    assert a.opened == []
    a.exchange.pub_seq += 1
    a.exchange.published["t1"]["entry_avg"] = 101.5
    a.demo_sync(1001)
    assert a.opened == [("o1", 101.5)]
