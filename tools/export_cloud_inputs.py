"""Bulut (GitHub Actions) backtesti için gereken iki girdi dosyasını kendi bilgisayarında hazırlar.

    python -m tools.export_cloud_inputs

1) cloud/exchange_info.json     : Binance USD-M exchangeInfo (yalnızca kademe/adım filtreleri için gereken alanlar).
                                  Bulut sunucuları ABD'de; fapi.binance.com oradan 451 döndürdüğü için bu dosya
                                  senin bilgisayarından (Türkiye IP'si) alınır.
2) cloud/strategy_settings.json : data/strategy_settings.json'ın kopyası (stratejilerin kayıtlı zaman dilimi /
                                  parametreleri).  Hiçbir anahtar / bakiye / işlem içermez; yoksa atlanır.

Sonra:  git add cloud && git commit -m "bulut girdileri" && git push
Sadece salt-okunur, herkese açık bir Binance uç noktası okunur; API anahtarı kullanılmaz, emir gönderilmez."""
from __future__ import annotations

import json
import os
import shutil
import time
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "cloud")
KEEP = ("symbol", "status", "contractType", "quoteAsset", "marginAsset", "filters")


def main():
    os.makedirs(OUT, exist_ok=True)
    with urllib.request.urlopen("https://fapi.binance.com/fapi/v1/exchangeInfo", timeout=30) as r:
        info = json.load(r)
    slim = {"_exported_ms": int(time.time() * 1000), "_source": "GET https://fapi.binance.com/fapi/v1/exchangeInfo",
            "rateLimits": info.get("rateLimits", []),
            "symbols": [{k: s.get(k) for k in KEEP} for s in info.get("symbols", [])]}
    with open(os.path.join(OUT, "exchange_info.json"), "w", encoding="utf-8") as fh:
        json.dump(slim, fh, ensure_ascii=False)
    print(f"cloud/exchange_info.json yazıldı ({len(slim['symbols'])} sembol)")
    src = os.path.join(ROOT, "data", "strategy_settings.json")
    if os.path.exists(src):
        shutil.copyfile(src, os.path.join(OUT, "strategy_settings.json"))
        print("cloud/strategy_settings.json kopyalandı (kayıtlı strateji ayarların)")
    else:
        print("data/strategy_settings.json yok: bulutta varsayılan strateji ayarları kullanılacak")
    print("Şimdi:  git add cloud ; git commit -m \"bulut girdileri\" ; git push")


if __name__ == "__main__":
    main()
