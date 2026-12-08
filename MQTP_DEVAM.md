# MQTP-2026 — yeni sohbete devir notu (her faz kapanışında güncellenir)

Son güncelleme: 08.12.2026 · Faz: **AUD bitti (5/5), `main`'e alındı (ea7c51d, 08.12 20:46)** · Şu an: **DATA-001 (laptop raporu bekleniyor)**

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

## Sıradaki
DATA-001 (GELİŞTİR, devam). İlk laptop raporu (08.12 21:09): BTC/ETH olayları ortak nedenli (yerel işlem gecikmesi ~%70,
RAM/GC), REST temiz, public WS 18 sa'te 10 kopma, 18 UTC tepe. Eklendi: uçtan uca mum->karar, `actions.overdue_wait`,
`missing_price_age_ms`, WS kopma geçmişi (/api/metrics `ws_disconnects`), `tools/data001_report.py` 1.1.
`main`'e alındı (9b74a50, 08.12 21:43). Bekleyen: ~09.12 akşamı raporu tekrar almak -> kopma nedeni,
18 UTC tepe (tanı). Kabul ölçümü (e2e P95 < 1 sn) hedef PC'ye taşınınca. DATA-001 o zamana kadar 'tanı bitti, kabul
taşınmada' notuyla kapatılabilir; sonraki görevler (DATA-002..) beklemez. DATA fazı tasarım kararları: `MQTP_DONANIM.md`.
