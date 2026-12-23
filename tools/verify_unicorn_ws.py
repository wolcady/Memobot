"""DATA-013 doğrulama scripti v2 - BOTU HİÇ ETKİLEMEZ, ayrı/izole çalışır (sadece okur, emir yok).

v1'den fark: v1'de market/public için AYRI iki BinanceWebSocketApiManager açılmış, her birine elle
websocket_base_uri (/market, /public) zorlanmıştı - sonuç: public 590 mesaj aldı, market'ten SADECE abonelik
onayı geldi, 30 saniyede TEK BİR gerçek kline/aggTrade/markPrice mesajı gelmedi (BTCUSDT/ETHUSDT için istatistiksel
olarak imkansız - aggTrade normalde saniyede birkaç kez gelir).  Şüphe: iki manager + elle URL zorlaması bir
çakışmaya yol açtı.  Bu sürüm TEK manager kullanıyor, websocket_base_uri ZORLAMIYOR - kütüphane Binance'a özel
olduğu için market/public yol ayrımını kanal türüne göre kendi içinde zaten biliyor olabilir.

Çalıştırma (PowerShell, Memobot-Kripto klasöründe, kütüphane zaten kurulu):
  .venv\\Scripts\\python.exe tools\\verify_unicorn_ws.py

Çıktıyı (tamamını, SONUC bloğu dahil) buraya yapıştır.
"""
import sys
import time

try:
    from unicorn_binance_websocket_api.manager import BinanceWebSocketApiManager
except ImportError:
    print("HATA: unicorn-binance-websocket-api kurulu değil.")
    sys.exit(1)

SYMBOLS = ["btcusdt", "ethusdt"]
RUN_SECONDS = 30


def main():
    print(f"unicorn-binance-websocket-api test v2 basliyor (TEK manager, URL zorlamasiz, {RUN_SECONDS}s)")
    mgr = BinanceWebSocketApiManager(exchange="binance.com-futures", output_default="raw_data",
                                     enable_stream_signal_buffer=True)
    sid_market = mgr.create_stream(channels=["kline_1h", "aggTrade", "markPrice@1s"], markets=SYMBOLS,
                                   stream_label="verify-market", stream_buffer_name="market")
    sid_public = mgr.create_stream(channels=["bookTicker", "depth@100ms"], markets=SYMBOLS,
                                   stream_label="verify-public", stream_buffer_name="public")
    print(f"create_stream OK: market sid={sid_market} public sid={sid_public}")

    counts = {"market": 0, "public": 0}
    errors = []
    signals = []
    t0 = time.monotonic()
    first_msg_s = {"market": None, "public": None}
    try:
        while time.monotonic() - t0 < RUN_SECONDS:
            for label, buf in (("market", "market"), ("public", "public")):
                data = mgr.pop_stream_data_from_stream_buffer(stream_buffer_name=buf)
                if data:
                    counts[label] += 1
                    if first_msg_s[label] is None:
                        first_msg_s[label] = round(time.monotonic() - t0, 1)
                        print(f"  ilk {label} mesaji {first_msg_s[label]}s sonra: {data[:150]}")
                    if '{"error"' in data[:20]:
                        errors.append(data[:300])
            sig = mgr.pop_stream_signal_from_stream_signal_buffer()
            if sig:
                signals.append(sig)
                print(f"  SINYAL: {sig}")
            time.sleep(0.05)
    finally:
        mgr.stop_manager_with_all_streams()

    print()
    print("SONUC:")
    print(f"  market mesaj sayisi : {counts['market']}")
    print(f"  public mesaj sayisi : {counts['public']}")
    print(f"  hata sayisi         : {len(errors)}")
    print(f"  sinyal sayisi       : {len(signals)}")
    ok = counts["market"] > 0 and counts["public"] > 0 and not errors
    print("DURUM: BASARILI" if ok else "DURUM: SORUN VAR (yukariya bak)")


if __name__ == "__main__":
    main()
