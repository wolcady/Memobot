"""DATA-013 doğrulama scripti - BOTU HİÇ ETKİLEMEZ, ayrı/izole çalışır (sadece okur, emir yok).

unicorn-binance-websocket-api kütüphanesinin bu bot mimarisiyle gerçekten çalıştığını kanıtlamak için:
  - üretimdeki market_data.source_environment=MAINNET_PUBLIC ile aynı gerçek mainnet akışına bağlanır
    (wss://fstream.binance.com/market ve /public - config.yaml'daki gerçek URL'ler),
  - data_agent/runner.py'nin streams() ile aynı kanal desenini kullanır (kline_1h, aggTrade, markPrice@1s
    / bookTicker, depth@100ms),
  - ~30 saniye boyunca mesaj sayar, hata/sinyal olursa yazdırır, sonra TEMİZ kapanır.

Çalıştırma (PowerShell, Memobot-Kripto klasöründe):
  .venv\\Scripts\\python.exe -m pip install unicorn-binance-websocket-api
  .venv\\Scripts\\python.exe tools\\verify_unicorn_ws.py

Çıktıyı (tamamını) buraya yapıştır.
"""
import asyncio
import sys
import time

try:
    from unicorn_binance_websocket_api.manager import BinanceWebSocketApiManager
except ImportError:
    print("HATA: unicorn-binance-websocket-api kurulu değil. Önce:")
    print("  .venv\\Scripts\\python.exe -m pip install unicorn-binance-websocket-api")
    sys.exit(1)

SYMBOLS = ["btcusdt", "ethusdt"]
RUN_SECONDS = 30


def main():
    print(f"unicorn-binance-websocket-api test basliyor ({RUN_SECONDS}s, semboller: {SYMBOLS})")
    mgr = BinanceWebSocketApiManager(exchange="binance.com-futures", output_default="raw_data",
                                     websocket_base_uri="wss://fstream.binance.com/market",
                                     enable_stream_signal_buffer=True)
    mgr_pub = BinanceWebSocketApiManager(exchange="binance.com-futures", output_default="raw_data",
                                        websocket_base_uri="wss://fstream.binance.com/public",
                                        enable_stream_signal_buffer=True)
    sid_market = mgr.create_stream(channels=["kline_1h", "aggTrade", "markPrice@1s"], markets=SYMBOLS,
                                   stream_label="verify-market", stream_buffer_name="market")
    sid_public = mgr_pub.create_stream(channels=["bookTicker", "depth@100ms"], markets=SYMBOLS,
                                       stream_label="verify-public", stream_buffer_name="public")
    print(f"create_stream OK: market sid={sid_market} public sid={sid_public}")

    counts = {"market": 0, "public": 0}
    errors = []
    signals = []
    t0 = time.monotonic()
    first_msg_s = {"market": None, "public": None}
    try:
        while time.monotonic() - t0 < RUN_SECONDS:
            for label, mgrx, buf in (("market", mgr, "market"), ("public", mgr_pub, "public")):
                data = mgrx.pop_stream_data_from_stream_buffer(stream_buffer_name=buf)
                if data:
                    counts[label] += 1
                    if first_msg_s[label] is None:
                        first_msg_s[label] = round(time.monotonic() - t0, 1)
                        print(f"  ilk {label} mesaji {first_msg_s[label]}s sonra: {data[:150]}")
                    if '{"error"' in data[:20]:
                        errors.append(data[:300])
            for mgrx in (mgr, mgr_pub):
                sig = mgrx.pop_stream_signal_from_stream_signal_buffer()
                if sig:
                    signals.append(sig)
                    print(f"  SINYAL: {sig}")
            time.sleep(0.05)
    finally:
        mgr.stop_stream(sid_market)
        mgr_pub.stop_stream(sid_public)
        mgr.stop_manager_with_all_streams()
        mgr_pub.stop_manager_with_all_streams()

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
