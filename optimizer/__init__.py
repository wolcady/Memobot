"""Otomatik Backtest / Parametre Optimizasyonu (MEMOBOT-OPT-OTO).

Kendi backtest motorumuz (backtest.engine.run_one) DEĞİŞMEDEN kalır; bu paket onun etrafına dışarıdan
bağlanır:
  - space.py     bir stratejinin PARAMS tanımından (zaten var olan min/max/step/tip) Optuna arama uzayı kurar
  - perf.py      run_one'ın döndürdüğü equity curve'den QuantStats tarzı oranlar (Sharpe/Sortino/Calmar/VaR/CVaR)
  - validate.py  statlib'in ZATEN VAR olan SM31 (Deflated Sharpe) ve SM32 (PBO/CSCV) çekirdeklerini sarar;
                 + "dilim sağlamlığı" (fold robustness) kontrolü: aynı en iyi parametre seti her kronolojik
                 dilimde ayrı test edilir (backtest.engine.by_period ile aynı 4 dilim mantığı) - BU GERÇEK,
                 yeniden optimize edilen bir nested walk-forward DEĞİLDİR; dürüstçe "dilim tutarlılığı" olarak
                 adlandırılır (by_period'un kendi notuyla aynı: "parametre seçimi yapılmaz").
  - study.py     Optuna orkestrasyonu (TPE arama + fANOVA önem analizi); run_one'ı tetikleyen fonksiyon
                 dışarıdan verilir (bu modül BacktestService'i bilmez, test edilebilir kalır)
  - runner.py    yukarıdakileri BacktestService.load_range (yeni, ek metot) + run_one ile birleştirir

optuna YALNIZCA study.py / runner.py içinde, fonksiyon içinde geç (lazy) import edilir: paket kurulu değilse
(bu kum havuzunda değil - ağ erişimi kapalı) geri kalan her şey (ve mevcut test paketi) ETKİLENMEZ. Kullanıcının
kendi makinesinde `pip install optuna` çalıştırması yeterli (requirements.txt'e eklendi).

Hiçbir şey canlı/demo alım-satım akışını değiştirmez: bu paket yalnızca Backtest Laboratuvarı'nın üstüne,
tamamen ek (additive) olarak eklenir.
"""
