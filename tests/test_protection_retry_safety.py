"""22.12-23 canli olayi: INITUSDT SHORT, ilk stop -2021 (Order would immediately trigger) ile reddedildi, acil
kapatma (_close) de "zaten duz" okudugu icin hic emir yollamadan _finish()'e dustu, _finish()'in kendi taze
kontrolu gercek (sifir olmayan) pozisyonu gorup NOT_FLAT_AFTER_CLOSE'u isaretledi ama hicbir sey yeniden
denenmedi - pozisyon 2 saat 16 dakika hic stopsuz ve acikta kaldi, her ~65 saniyede bir _check_protection AYNI
(zaten reddedilmis) stop fiyatini tekrar tekrar gonderip ayni -2021 ile basarisiz oldu, ta ki kullanici fark edip
elle kapatana kadar (binance_link/testnet_exec.py _close / _check_protection, API /api/binance/status.testnet_exec
.trades ile dogrulandi).

Runs against the stateful FAKE Binance demo exchange of test_testnet_exec (TEST FIXTURE): no real host."""
import binance_link.testnet_exec as TE
from .test_testnet_exec import CAND, DEC, FakeDemo, _svc


def test_close_retries_when_the_first_flat_read_was_stale():
    """_close()'un ILK symbol_state() okumasi, az once gerceklesen dolumu henuz yansitmayan (Binance demo'nun
    positionRisk'inin birkac saniye geride kalmasi) "duz" bir okuma olabilir; bu durumda eskiden hic emir
    gonderilmeden _finish()'e dusuluyor, o da taze okumasinda gercek pozisyonu gorup NOT_FLAT_AFTER_CLOSE
    isaretleyip VAZGEÇIYORDU. Artik kisa bir gecikmeyle tekrar deniyor ve ikinci (gercek) okuma pozisyonu
    gorup kapatiyor."""
    fake = FakeDemo()
    sv = _svc(fake)
    ex = sv.testnet
    orig_delay = TE.CLOSE_RETRY_DELAY_S
    TE.CLOSE_RETRY_DELAY_S = 0            # testte gercekten uyumaya gerek yok
    try:
        fake.fail_next[("POST", "/fapi/v1/algoOrder")] = "reject"   # ilk stop reddedilir -> acil kapatma yolu
        real_state = ex.symbol_state
        once = {"used": False}

        def staled(cl, sym):
            st = real_state(cl, sym)
            # giristen ONCEKI kontroller (entry_blockers vb.) gercekten sifir gorur, hicbir sey degismez; ilk kez
            # gercek (sifir olmayan - yani dolum sonrasi) bir miktar donecegi an - _close()'un ilk kontrolu - duz
            # gorunsun (henuz yansitmayan gecikmis okuma); ondan sonrasi (_finish() dahil) hep gercegi gorsun
            if not once["used"] and st["amount"]:
                once["used"] = True
                return {**st, "amount": 0.0}
            return st

        ex.symbol_state = staled
        ex._do_entry(cand=CAND, dec=DEC, symbol="BTCUSDT")
    finally:
        TE.CLOSE_RETRY_DELAY_S = orig_delay
    tr = next(iter(ex.trades.values()))
    assert any(a["what"] == "NOT_FLAT_AFTER_CLOSE" for a in tr["alarms"])   # gecikmis okuma yasandi ve yakalandi
    assert tr["state"] == "CLOSED" and tr["exit_reason"] == "PROTECTION_FAILED"   # ama tekrar deneme kapatti
    assert fake.pos["BTCUSDT"] == 0


def test_close_gives_up_and_flags_after_exhausting_retries():
    """_retry_close_if_not_flat() tek basina: _close() her denemede "hala duz degil" buluyorsa (gercek bir
    tutarsizlik, bir seferlik degil) sonsuz dongu yerine sinirli sayida denemeden sonra durup
    CLOSE_RETRY_EXHAUSTED ile isaretler - sessizce vazgecmez. (_close()'un kendisi burada stub'lanip sadece
    cagri sayisi sayiliyor; FakeDemo uzerinden gercekci bir "hep tutarsiz" senaryosu kurmak, tekrar
    denemelerin kendisinin pozisyonu gercekten kapatmasi gibi yan etkilerle karisirdi - asil test edilen
    sey bu yardimci fonksiyonun tekrar sinirini taniyip tanimadigi.)"""
    fake = FakeDemo()
    sv = _svc(fake)
    ex = sv.testnet
    orig_delay = TE.CLOSE_RETRY_DELAY_S
    TE.CLOSE_RETRY_DELAY_S = 0
    calls = {"n": 0}

    def stub_close(cl, tr_, reason, _retry=0):
        calls["n"] += 1
        ex._retry_close_if_not_flat(cl, tr_, reason, _retry)

    ex._close = stub_close
    tr = {"state": "OPEN", "alarms": []}
    try:
        ex._retry_close_if_not_flat(ex.client(), tr, "TEST", 0)
    finally:
        TE.CLOSE_RETRY_DELAY_S = orig_delay
    assert calls["n"] == TE.CLOSE_RETRY_MAX                       # sinirli: sonsuza dek degil
    assert any(a["what"] == "CLOSE_RETRY_EXHAUSTED" for a in tr["alarms"])
    assert tr["state"] != "CLOSED"                                # gercekten kapanmadi, gizlenmedi


def test_protection_restore_closes_after_several_consecutive_price_invalid_failures():
    """_check_protection() bir stopu yeniden kurmaya calisirken -2021 (fiyat piyasanin yanlis tarafinda) alirsa,
    TEK basina bu bir ani fiyat igneleme (wick) olabilir - bir sonraki yeniden-dogrulamada (bir dakika sonra)
    fiyat geri donup AYNI seviye kabul edilebilir (bkz.
    test_missing_protective_stop_blocks_entries_and_is_restored_with_the_same_path), o yuzden tek seferde
    kapatmiyor. Ama ayni nedenle ard arda PROTECT_RESTORE_FAIL_STREAK_MAX kez basarisiz olursa (fiyat gercekten
    geri gelmiyor), risk kurallari stopu plandan daha gevsege almayi yasakladigindan (_protect: "never more risk
    than planned"), artik PROTECTION_NOT_RESTORED ile sonsuza dek beklemek yerine, ilk yerlestirme
    basarisizliginin (_after_entry_order) yaptigi gibi pozisyonu hemen kapatiyor."""
    fake = FakeDemo()
    sv = _svc(fake)
    ex = sv.testnet
    ex._do_entry(cand=CAND, dec=DEC, symbol="BTCUSDT")
    tr = next(iter(ex.trades.values()))
    fake.algos[tr["stop"]["client_id"]]["algoStatus"] = "REJECTED"     # demo artik stopu "yok" bildiriyor
    for i in range(TE.PROTECT_RESTORE_FAIL_STREAK_MAX - 1):
        fake.fail_next[("POST", "/fapi/v1/algoOrder")] = "reject"      # yeniden kurma denemesi -2021 alir
        ex._check_protection(ex.client(), tr, None)
        assert tr["state"] == "OPEN"                                   # henuz kapanmadi - tek basina yeterli degil
        assert not any(a["what"] == "PROTECTION_FAILED_CLOSING" for a in tr["alarms"])
    fake.fail_next[("POST", "/fapi/v1/algoOrder")] = "reject"
    ex._check_protection(ex.client(), tr, None)
    assert any(a["what"] == "PROTECTION_FAILED_CLOSING" for a in tr["alarms"])
    assert tr["state"] == "CLOSED"
    assert fake.pos["BTCUSDT"] == 0


def test_protection_restore_streak_resets_once_the_stop_is_restored():
    """Ardisik basarisizliklardan biri basariya ulasirsa (fiyat geri geldi, stop kuruldu), sayac sifirlanir -
    tam PROTECT_RESTORE_FAIL_STREAK_MAX'a ulasmamis onceki basarisizliklar sonraki bir seride tekrar
    sayilmaz."""
    fake = FakeDemo()
    sv = _svc(fake)
    ex = sv.testnet
    ex._do_entry(cand=CAND, dec=DEC, symbol="BTCUSDT")
    tr = next(iter(ex.trades.values()))
    fake.algos[tr["stop"]["client_id"]]["algoStatus"] = "REJECTED"
    fake.fail_next[("POST", "/fapi/v1/algoOrder")] = "reject"          # 1. basarisizlik
    ex._check_protection(ex.client(), tr, None)
    assert tr["protect_restore_fail_streak"] == 1
    ex._check_protection(ex.client(), tr, None)                        # 2. deneme: bu sefer basarili
    assert tr["state"] == "OPEN" and tr["protection"]["state"] == "PROTECTED"
    assert "protect_restore_fail_streak" not in tr


def test_protection_restore_keeps_retrying_on_a_transient_rejection():
    """-2021 disinda bir ret (orn. gecici bir hata) icin eski davranis korunur: pozisyon kapatilmaz, sadece
    PROTECTION_NOT_RESTORED ile isaretlenip bir sonraki turda tekrar denenir."""
    fake = FakeDemo()
    sv = _svc(fake)
    ex = sv.testnet
    ex._do_entry(cand=CAND, dec=DEC, symbol="BTCUSDT")
    tr = next(iter(ex.trades.values()))
    fake.algos[tr["stop"]["client_id"]]["algoStatus"] = "REJECTED"
    fake.fail_next[("POST", "/fapi/v1/algoOrder")] = "reject_other"    # -2021 disi (gecici sayilabilecek) bir ret
    ex._check_protection(ex.client(), tr, None)
    assert any(a["what"] == "PROTECTION_NOT_RESTORED" for a in tr["alarms"])
    assert not any(a["what"] == "PROTECTION_FAILED_CLOSING" for a in tr["alarms"])
    assert tr["state"] == "OPEN"
