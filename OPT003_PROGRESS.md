# OPT-003.1 ilerleme kaydı

Son güncelleme: 05.12.2026 · Sürüm: memobot 2026-12-05 (OPT-003.1)

## Durum

Kod aşaması bitti ve kullanıcının bildirdiği dört eksik de kapatıldı (aşağıda). Bot 05.12 11:33'te yeni kodla yeniden başlatıldı. Tam test koşusu (eksikler paketi öncesi): 746 test, 745 geçti, 1 atlandı, 0 başarısız; eksikler paketiyle 17 test eklendi. Görev durumları için [OPT003_TASKS.md](OPT003_TASKS.md), kanıtlar için [OPT003_ACCEPTANCE_MATRIX.md](OPT003_ACCEPTANCE_MATRIX.md) dosyasına bakın.

## Tamamlanan görevler

- **A/B:** A1, B2 ve B4 gerçek kayıtlardan salt okunur olarak denetlendi. A2/A3 giriş güvenliği, B1 HTF cutoff, B2 snapshot alanları, B3 yaşam döngüsü.
- **C:** Grup motoru; eksikler paketinde gerçek Binance Demo adaptörüne bağlandı.
- **D, E, F:** S17, S18 ve S19 algoritmaları.
- **G, H:** Registry ve 8 yeni model.
- **I:** Durum etiketleri.
- **J:** 4 filtre.
- **K:** Trailing hesapları; eksikler paketinde ortak kurala ve emir yoluna bağlandı.
- **L1:** Guard denetimi; eksikler paketinde ayar kaydedildi ve korumalar uygulanmaya başladı.
- **M/N:** Gölge skor ve portföy riski.

## Değiştirilen ve eklenen dosyalar

**Yeni dosyalar**
- `statlib/core2.py`: MacKinnon eklendi.
- `strategy_agent/suite/pairs_s17.py`
- `strategy_agent/suite/xs_s19.py`
- `execution_agent/group_engine.py`
- `risk_agent/trail_methods.py`
- `orchestrator/stat_shadow.py`
- `tools/accounting_audit.py`
- `tests/test_opt0031_*.py`: 14 dosya, 97 test.

**Değiştirilen dosyalar**
- `statlib/registry.py`
- `statlib/engine.py`
- `strategy_agent/suite/s17_19.py`
- `strategy_agent/suite/optfilters.py`
- `strategy_agent/suite/chart_spec.py`
- `orchestrator/decision_snapshot.py`
- `binance_link/lifecycle.py`
- `risk_agent/guards.py`
- `ui/index.html`
- `memobot/version.py`
- `tests/test_opt003_statlib.py`
- `tests/test_opt003_s17_19.py`
- `tests/test_opt003_optfilters.py`

## Eksikler paketi (05.12.2026 akşam) — kullanıcının bildirdiği dört eksik

| Eksik | Durum |
|---|---|
| S17/S19 gerçek borsaya bağlı değil | **Tamam.** `binance_link/group_adapter.py` (yeni) + `testnet_exec.py` grup işleri + `data_agent/main.py` başlangıç bağlantısı + `/api/multileg`. Kapı `multileg.enabled` KAPALI. Demo emir testi henüz yapılmadı. |
| Yeni trailing yöntemleri ve kısmi TP emir yolunda değil | **Tamam.** `risk_agent/trailing.py` ortak kuralına bağlandı, `orchestrator/_partial_tp` + `testnet_exec._do_partial` emir yolu, arayüz paneli ve `/api/trailing` alanları. Hepsi varsayılan kapalı. |
| S17/S19 için backtest yok | **Tamam.** `backtest/multileg_bt.py` (yeni) koştu. Sonuç olumsuz: S17 PF 0,228 / S19 PF 0,80 → ikisi de kapalı kalmalı. |
| Giriş korumaları runtime'da kapalı | **Tamam.** `data/entry_guards.json` yazıldı, bot yeniden başlatıldı, runtime `enforced: true`. 05.12'de günlük engel devreye girdi (11 stop / sınır 8). |

Ek düzeltme: grup kurtarması, günlükte bitmemiş grup yokken borsayı artık hiç okumuyor (başlangıçta gereksiz giriş
kilidi oluşuyordu). `RiskBook.guard_check` sözleşmesi `(strategy_id, symbols)` oldu ve gerçek korumalara bağlandı.

**Eksikler paketinde eklenen/değiştirilen dosyalar:** `binance_link/group_adapter.py` (yeni),
`backtest/multileg_bt.py` (yeni), `data/entry_guards.json` (yeni), `binance_link/testnet_exec.py`,
`execution_agent/group_engine.py`, `execution_agent/demo.py`, `orchestrator/orchestrator.py`,
`risk_agent/trailing.py`, `strategy_agent/suite/agent.py`, `data_agent/main.py`, `data_agent/config.py`,
`memobot/api.py`, `memobot/trailing_api.py`, `memobot/version.py`, `ui/index.html`,
`tests/test_opt0031_group_adapter.py` · `_partial_tp_wiring.py` · `_guards_enforced.py` ·
`_multileg_backtest.py` (yeni, 17 test), `tests/test_opt003_trailing.py`, `tests/test_opt0031_group_engine.py`.

## Bekleyen görevler

**Kullanıcı kararı gerekenler**
- Demo'da grup emir testi: 05.12'de günlük koruma engeli aktif olduğu için yapılamadı. Gün sıfırlandıktan sonra ya da
  kullanıcı günlük sınırı yükseltirse yapılabilir. Korumayı kendi başımıza gevşetmiyoruz.
- Çok bacaklı yürütmeyi açmak (`multileg.enabled`) ve S17/S19'u açmak: backtest olumsuz olduğu için önerilmiyor.
- Yeni trailing yöntemlerini ve kısmi TP'yi açmak: Risk sayfasından.

**Geliştirme**
- J4 S11 model filtreleri, J6 setup etiketleme, likidite filtresi.
- Model instance yönetimi ve karşılaştırma ekranı.
- Çok bacaklı backteste funding ve tarihsel universe arşivi.
- Q rapor bölümleri.
- Tek bacaklı restart kurtarma testi.

## Testler

Tam takımı bundan sonra **kullanıcı kendi makinesinde** koşuyor: `python -m pytest -q tests`. Bu makinede git,
GitHub CLI ve GitHub bağlayıcısı olmadığı için CI kurulamadı.

## Checkpoint

Bu klasör git deposu değil. Geri dönüş klasörleri:
`D:\memobot_tam_2026-11-28_portfoy\CHECKPOINT_2026-12-05_OPT0031_sonrasi_eksikler_oncesi` (eksikler paketi öncesi) ve
`D:\memobot_tam_2026-11-28_portfoy\CHECKPOINT_2026-12-02_OPT003_sonrasi_OPT0031_oncesi`.
