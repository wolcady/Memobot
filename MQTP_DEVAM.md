# MQTP-2026 — yeni sohbete devir notu (her faz kapanışında güncellenir)

Son güncelleme: 19.12.2026 · Faz: **DATA açık (hedef PC doğrulaması sürüyor)** + **RES geliştirildi (8/8, dal `mqtp-res`, CI yeşil; mqtp'ye alınmadı)**

## Kullanıcı ve çalışma biçimi
- Kullanıcı: wolcady. Yanıtlar **Türkçe**, kısa ve net (caveman modu). Kodlar/raporlar Türkçe.
- **Tüm test setini yerelde koşma.** Yerelde yalnız hedefli test; tüm testler GitHub Actions CI'da
  (`.github/workflows/ci.yml`, Python 3.12; Linux + Windows ikisi de zorunlu). CI sonucunu yalnız özetinden oku:
  `gh api repos/wolcady/Memobot/actions/jobs/<id>/logs | grep -E "^FAILED|passed|failed"`.
- Commit sonu: `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>` + `Claude-Session: <oturum linki>`.
- Her görevde önce mevcut kod incelenir, karar yazılır: TUT / GELİŞTİR / DEĞİŞTİR / SİL / YENİ / ERTELE.
  Karar + mevcut durum + sonuç + commit + testler `MQTP_TASK_REGISTER.json`'a işlenir.
- **Her görev başında** `MQTP_SYSTEM_MAP.md` ve `MQTP_*_INVENTORY.md` içinde görev kodunu ara (ör. `ORCH-002`):
  AUD bulguları ve kullanıcı istekleri orada hedef görev koduyla yazılı.
- Kullanıcının planı esastır (MemoBot_Quant_Transformation_Master_Plan_V1.pdf; görev kodları kayıtta).
  Repolar planda "hangisi iyi / alalım mı" sorusu için listelendi; öneriler `MQTP_REPO_REGISTER.json`'da.
- Faz kapanınca (taşınma sonrası): CI yeşil + kullanıcı onayı -> `mqtp` -> `main` birleştirme (bot `main`'i izler, 3 dk'da
  laptopa kurar) ve yeni sohbet. Acil düzeltme `main`'e, sonra `main` -> `mqtp` merge.

## Ortam
- Repo `wolcady/Memobot` (public). Çalışma dalı **`mqtp`**. Bot laptopta `main`'den otomatik güncellenir
  (bekçi/supervisor, `D:\memobot_tam_2026-11-28_portfoy\tradebot`, Windows, Python 3.12.10).
- **Donanım: `MQTP_DONANIM.md` (her görev başında oku).** Hedef makine evdeki masaüstü PC (i7-14700F, 32 GB DDR5,
  RTX 3060 Ti, 223 GB SSD Windows, botlar 464 GB SATA SSD'de), hisse botuyla paylaşılacak; kullanıcı parça alıp format atınca taşınacak.
  **`mqtp` bu makineye göre geliştirilir; bot taşınana kadar `mqtp` -> `main` birleştirmesi YOK** (acil düzeltme hariç).
- Laptop köprüsü çoğu zaman bağlı değil; gerçek kayıtlar gerekirse kullanıcıdan iste.
- Ayrıntılı proje notları: `CLAUDE_NOTLAR.md`.

## Bu noktaya kadar yapılanlar (main'de, canlı)
- Bulut optimizasyonu (GitHub Actions, günlük 01:17 UTC, şifreli sonuç, bot otomatik çeker); plan GitHub
  değişkeni `MEMOBOT_PLAN` (baseline + 30 gün görülmemiş dönem).
- Adım 2/3: kabul kapıları (`optimizer/gates.py`), `memobot/tuner.py` (Backtest ayarı -> canlı için kullanıcı
  onayı, Telegram), Sürüm geçmişi paneli + CSV, rapor bölüm 5 (durum + araştırma özeti hep yazılır).
- Haber duygu gölge modu (`news_agent/sentiment.py`, FinBERT, 15dk/1sa/4sa isabet), rapor bölüm 6,
  değerlendirme 17.12.2026 (raporda "DEĞERLENDİRME ZAMANI").
- Uzaktan (Tailscale izinli hesap) backtest ayarı + Binance salt-okuma bağlantı testi.
- OPT-005 T01: filtre ısınması yeniden başlatmada da sağlanır; WARMUP / DATA_MISSING ayrı etiket.

## MQTP'de yapılanlar (`mqtp` dalı)
- Kayıtlar: görev 119, deney 94, repo 53. Kurallar: `MQTP_MASTER_PLAN.md`.
- INFRA-004 (CI) kuruldu: Linux 1131 test yeşil. Açık: Windows'ta `test_startup_page` soket testi (xfail).
- AUD-001 tamam (YENİ): `tools/system_map.py` -> `MQTP_SYSTEM_MAP.json` + `MQTP_SYSTEM_MAP.md`. Teknik borç (AUD-005'e):
  `data_agent.minute -> strategy_agent.leadlag`, `memobot.tuner <-> optimizer` modül başı çevrimleri.
- AUD-002 tamam (TUT): `tools/model_inventory.py` -> `MQTP_MODEL_INVENTORY.json/.md`. S17/S19/optfilters modelleri
  motoru atlayıp doğrudan çağırıyor (kapılarla kapalı). AUD-005'e: `backtest/proof.py` SM25/SM31 mükerrer kopyası.
- AUD-003 tamam (TUT): `tools/strategy_inventory.py` -> `MQTP_STRATEGY_INVENTORY.json/.md`. 7 strateji puan rejim
  ailesinde yok (ORCH-002); LEGACY motor kalıntısı (AUD-005). Laptop ayar dosyaları AUD-005 için istenecek.
- AUD-004 tamam (GELİŞTİR): `MQTP_AUD004_OLCUM.md`. Darboğaz RAM (8 GB %90, GC 610 ms) -> ağır hesap bulutta.
  Laptop Python 3.12.10. Canlı: S01–S16, S18, S20, S21 açık; S17/S19 kapalı.
- AUD-005 tamam (GELİŞTİR): `MQTP_AUD005_REFERANS.md` (referans main@44acdc5, teknik borç T1–T15, RAM planı).
  Düzeltildi: OI geçmişi, Demo'da işlemsiz coin taranmaz, Python 3.12 her yerde + group_engine yarışı.
  Bekleyen: `tools/aud005_db_report.py` çıktısı (risk reddi sıklığı, news.db tabloları).

## Bilinenler (AUD için girdi)
- 35 istatistik modeli (`statlib/registry.py`, SM01–SM35) var; hepsi OBSERVE/SHADOW, canlıya geçiş kilitli.
  Rejim SM18, HMM SM28, GARCH SM27, kalibrasyon SM22/SM23, Ledoit-Wolf SM16, DSR SM31, PBO SM32, risk katkısı SM35,
  Monte Carlo SM25. Envanter: `MQTP_MODEL_INVENTORY.md`.
- Kararı kural tabanlı stratejiler (S01–S21) veriyor; S17 koentegrasyon çiftleri, S19 kesitsel momentum.
- Yok: sermaye dağıtımı, CVaR limiti, Expected Value, meta-labeling, faktör getiri tahmini,
  model terfi/geri alma akışı.

## Faz kapısı (kullanıcı kararı, 13.12.2026)
**DATA fazı yeni PC gelmeden kapanmaz ve başka faza geçilmez.** DATA görevleri (003-012) `mqtp`'de geliştirilmeye devam
eder; ama faz kapanışı için hedef PC'de gerçek Binance verisiyle tam doğrulama şart: DATA-001 kabulü (paket->karar
P95 < 1 sn, close->karar P95 < 3 sn), DATA-002 kesin sayıları (--raw), DATA-003..012 kabul ölçütleri. Veri doğru
değilse sonraki fazların anlamı yok.

## Faz kapısı güncellemesi (kullanıcı kararı, 19.12.2026)
DATA fazı hedef PC'de doğrulamalar bitmeden **KAPANMAZ** (değişmedi). Yeni: veri doğrulamasına bağlı olmayan fazlar
**paralel** geliştirilebilir. İlk paralel faz **RES** (RES-001..008).
- Dal: `mqtp-res` (`mqtp-data011` üzerinden açıldı; DATA-011/012 1. dilimleri içinde). Yalnız orada çalışılır.
- `mqtp`'ye kod gönderilmez (referans koşusu, bkz. aşağı). CI elle: `gh workflow run ci.yml --ref mqtp-res`.
- Birleştirme sırası (rapor sonrası, kullanıcı onayıyla): `mqtp-data011` -> `mqtp`, sonra `mqtp-res` -> `mqtp`.
- Her görev başında `MQTP_DEVIR.md`'de görev kodunun bölümü okunur (ertelenen/atanan işler).
- RES görevleri de görev akışına uyar; her görev sonunda kullanıcıya özet, "devam" gelmeden sonraki göreve geçilmez.

## RES fazı (19.12.2026, dal `mqtp-res`)
RES-001..008 geliştirildi; ayrıntı görev kaydında, ertelenenler `MQTP_DEVIR.md`'de. Özet:
- `statlib`: çıktı sözleşmesi (statlib-output-1, min örneklem motorda), code_hash + yalnız-ekle sürüm defteri
  (`statlib/model_versions.json`, CI kapısı), çalıştırma kaydı (KAPALI), ayar sürümleri + birebir geri alma + model emekliliği.
- `research/`: champion.py (eşli, SPA/StepM, arch), shadow.py (gölge politikalar, karar kayıtları üzerinde),
  ab.py (aynı veri/koşul A/B, A/A), families.py (15 aile, MCS), lifecycle.py (kanıtlı terfi, tek doğrulanmamış
  değişiklik, hash zinciri), report.py (panel + rapor bölümü). Araştırma paketi emir/canlı koda import edemez (test).
- Araçlar: `tools.res_shadow` (bot DB salt-okunur), `tools.res_families` (göl), `tools.model_versions`, `tools.mqtp_devir`.
- Yeni bağımlılık: `arch` (requirements.txt). config `research.*` hepsi KAPALI (panel, rapor bölümü, günlük gölge).
**RES kapanışı için:** (1) `mqtp-data011` -> `mqtp`, sonra `mqtp-res` -> `mqtp` (kullanıcı onayı; bot yeniden başlar);
(2) hedef PC'de `pip install -r requirements.txt`; (3) gerçek veri koşuları: `tools.res_shadow`, `tools.res_families`
(20.12 01:45 hatırlatması); (4) kullanıcı isterse `config.local.yaml` -> `research: {panel_enabled: true, report_section: true}`.

## Taşıma kararı (kullanıcı, 15.12.2026)
Hedef PC 2-3 gün içinde hazır. **Laptoptan HİÇBİR ŞEY taşınmaz; her şey sıfırdan** (piyasa verisi, ayar JSON'ları,
veritabanları, geçmiş). Laptoptaki kopukluklar yüzünden güven yok. Laptopta yeni iş yapılmaz; devam hedef PC'de.
Hedef PC'de ilk kurulum sırası:
1. Temiz Windows + Python 3.12, repo (mqtp), disk yolları (MQTP_DONANIM "Disk rolleri").
2. Geçmiş mum/funding/metrics: python -m data_agent.bulk, sonra --verify-only; göl Parquet'i kur.  Bot bundan ÖNCE açılmaz
   (strateji ısınması yerel mumdan beslenir).
3. Binance API anahtarlarını Binance Bağlantısı sayfasından gir (DPAPI kullanıcıya bağlı, zaten taşınamaz).
4. Ayarlar varsayılandan başlar.  Demo hesaptaki açık pozisyonlar: ilk açılışta mutabakatla görülür (ya da önceden kapat).
5. Sonra DATA-011/012 ve hedef PC doğrulamaları (aşağıdaki liste) bu temiz veriyle.

## Sıradaki (19.12.2026 01:40)
**Durum:** Hedef PC kuruldu ve bot `mqtp` dalından Binance Demo'da çalışıyor (19.12.2026 ~00:55'ten beri, çok coin, tüm
stratejiler açık). 24 saatlik referans koşusu sürüyor -> **20.12.2026 ~01:00'da** `python -m tools.data001_report`.
Bu sürede `mqtp`'ye kod gönderilmez (bekçi/güncelleyici o anki dalı izler; gönderim = yeniden başlatma = yeni girişler
kapanır = referans bozulur). Yeni iş `mqtp-data011` dalında.
Hedef PC'de tamamlananlar: kurulum (C:\Bots\Memobot-Kripto, .venv, config.local.yaml), saat senkronu (google/cloudflare,
900 sn; sapma ~27 ms), testler 1204 yeşil, DATA-004 (2650 dosya, 180 MB, hepsi OK), DATA-005 (15m 103.866/103.872
birebir; 6 bar Binance arşiv istisnası), DATA-009 (göl hatasız, funding/metrics sütunları doğru).
`mqtp-data011` dalında (CI yeşil, henüz mqtp'ye alınmadı): DATA-011 1. dilim (EventBus), DATA-012 1. dilim (/api/health).
**Rapor gelince sırayla:** (1) rapordan DATA-001 gecikme, DATA-007 MATCH, DATA-008 kopma, saat, DATA-010 trade_flow,
bellek/CPU -> MQTP_AUD004_OLCUM.md "Hedef PC referansı" + görev kaydı; (2) mqtp-data011 -> mqtp (kullanıcıya haber:
bot yeniden başlar, yeni girişleri tekrar açsın); (3) DATA-011 2. dilim gerekli mi (CPU/gecikme sayısına göre);
(4) DATA-012 kesinti/geçiş testleri (ağ kesintisi, USB yedek yok, yeniden başlatma, güncelleme); (5) DATA-006 ilk
taşıma/yedek turu 14 gün sonra (~02.01.2027); (6) bütün kabul ölçütleri yeşilse DATA fazını kapat.
