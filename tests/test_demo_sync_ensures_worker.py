"""BINANCE_DEMO: self.exchange.marks (demo_mark() icin, unrealized PnL) sadece poll() calisinca tazeleniyor,
ve poll() da sadece _poll_loop() arka plan gorevi calisirken tetikleniyor. O gorevi baslatan ensure_worker() ise
eskiden yalnizca submit() (yeni giris / stop tasima job'u) icinden cagriliyordu - yani zaten acik olan, hicbir
yeni job tetiklemeyen bir pozisyon icin hic baslamiyordu ve isaretleme fiyati sonsuza dek bos kaliyordu (UI:
"bilinmiyor", 22.12 21:28 canli raporda gorulen QNTUSDT/XRPUSDT). demo_sync() artik her turda (job olsun olmasin)
ensure_worker()'i (idempotent) cagiriyor, boylece poller restart sonrasi ilk submit() beklemeden ayaga kalkiyor."""
from execution_agent.demo import DemoMixin


class _ExWithWorker:
    """ensure_worker() modelleyen sahte borsa: her cagriyi sayar, worker 'calisiyor' olarak isaretlenir."""
    def __init__(self):
        self.published, self.pub_seq = {}, 0
        self.ensure_calls = 0
        self.worker_alive = False

    def snapshot(self):
        return dict(self.published)

    def ensure_worker(self):
        self.ensure_calls += 1
        self.worker_alive = True
        return True


class _ExNoWorkerMethod:
    """Eski/sahte test exchange'leri (ensure_worker modellemeyen) - demo_sync hala patlamamali."""
    def __init__(self):
        self.published, self.pub_seq = {}, 0

    def snapshot(self):
        return dict(self.published)


class _A(DemoMixin):
    def __init__(self, exchange):
        self.exchange, self.orders, self.positions = exchange, {}, {}
        self.opened = []

    def _demo_open(self, o, tr, t):
        self.opened.append((o["order_id"], tr.get("entry_avg")))
        return []


def test_demo_sync_starts_worker_with_no_jobs_submitted():
    """Hic submit() cagrilmamis olsa bile (acik pozisyon restart'tan geri yuklendi, yeni job yok) demo_sync
    poller'i kendisi ayaga kaldirir."""
    ex = _ExWithWorker()
    a = _A(ex)
    assert ex.ensure_calls == 0 and not ex.worker_alive
    a.demo_sync(1000)
    assert ex.ensure_calls == 1 and ex.worker_alive


def test_demo_sync_calls_ensure_worker_every_tick_even_when_snapshot_unchanged():
    """pub_seq degismemis olsa da (erken-donus yolu) worker'in canliligi her turda yeniden guvenceye alinir."""
    ex = _ExWithWorker()
    a = _A(ex)
    a.demo_sync(1000)
    a.demo_sync(1100)          # ayni pub_seq, SYNC_IDLE_MS icinde -> erken don, ama ensure_worker yine de cagrilir
    assert ex.ensure_calls == 2


def test_demo_sync_tolerates_exchange_without_ensure_worker():
    """ensure_worker modellemeyen eski sahte borsalarla (diger testler) demo_sync hic patlamamali."""
    a = _A(_ExNoWorkerMethod())
    out = a.demo_sync(1000)
    assert out == []
