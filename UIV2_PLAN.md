# UI-V2 — arayüz yenileme devir notu (yeni sohbette önce bu okunur)

Son güncelleme: 22.12.2026 · Dal: **`ui-v2`** (kaynak: `mqtp-data011`) · `main`/`mqtp`'ye hiç merge yok, yalnız kullanıcı
**"pushla"** dediğinde.

## Kurallar (değişmez)
- `wolcady/Memobot-Hisse` salt-okunur tasarım referansı — asla push/commit yok.
- `wolcady/Memobot`'ta `mqtp`/`main`'e asla doğrudan push yok; her şey `ui-v2`'ye.
- Eski arayüz (`ui/index.html`, `ui/klasik.html`) varsayılan kalır; `/v2` ayrı, onaysız varsayılan yapılmaz.
- LIVE kilitli kalır, gerçek işlem yok. Sahte/temsili veri gerçekmiş gibi gösterilmez — örnek veri açıkça
  **"ÖRNEK"** etiketlenir, veri yoksa **"—" / "VERİ YOK" / "UNKNOWN"** gösterilir (asla uydurma sıfır/değer).
- `tools/bekci.py` + `tools/supervisor.py` yalnız `origin/main`'i izler → `ui-v2`'ye push'un çalışan canlı bota
  **hiçbir etkisi yok**; test için kullanıcı elle `git checkout ui-v2 && git pull` + bot yeniden başlatma yapmalı.
- Prototip tek dosya: `/home/claude/uiv2/prototip/index.html` (çalışma kopyası) = `ui/v2.html` (gerçek repo).
  Her değişiklikte ikisi `cp` ile senkron tutulur, sonra commit.
- Desen: örnek-veri fonksiyonlarına **dokunulmaz** (ör. `TRADES`, `renderJournal()`, `botNote()`, `genCandles()`);
  gerçek veri için **paralel** fonksiyon yazılır (ör. `renderJournalReal()`), nav gerçek olanı çağırır.
  Paylaşılan/önbellekli fetch: `fetchJSON`, `getClosedTradesReal()`, `getRiskPanelReal()`, `istDate()`.
- Her değişiklik: `node --check` (script syntax) + Playwright (1360px masaüstü + 390px mobil, sıfır `pageerror`,
  sıfır yatay taşma) + hem "backend çalışıyor" hem "backend'e ulaşılamıyor" (file://, offline) senaryosu test
  edilir, sonra `ui/v2.html`'e kopyalanır, commit, `git push origin ui-v2`.

## Gerçek veriye bağlanan API'ler (keşfedildi, tekrar aranmasın)
- `/api/trades?mode=BINANCE_DEMO&status=CLOSED|OPEN&page=N&page_size=N` — kapanan/açık işlemler
  (`entry_price,exit_price,stop,target,entry_qty,exit_qty,entry_fees_usdt,exit_fees_usdt,exit_reason,strategy_id,
  realized_usdt,unrealized_usdt`). Kazanma oranı/R/max-drawdown **sunucuda yok**, client'ta hesaplanıyor.
- `/api/risk/panel` — `equity,open_positions,daily_loss_pct,drawdown_pct,limit_settings.effective/config.
  risk_per_trade_pct,entry_block_reasons,kill_switch,locks{drawdown_lock,daily_lock_day},unprotected[],
  execution_mode`. R-türetme: `riskUsdtPerTrade = equity * risk_per_trade_pct/100` (yaklaşık, güncel özsermaye
  kullanır, geçmiş özsermaye değil — dürüstçe "yaklaşık" etiketli).
- `/api/metrics` → `websocket[].disconnects` toplamı = WS Kopma Sayısı.
- `/api/health` → `{state, checks[{name,state,detail,value}], note}`.
- `/api/trades/candles?symbol&interval&from_ms&to_ms` — gerçek OHLC (yerel depo veya Binance REST).
- `/api/trades/decision?trade_id=` — gerçek karar kaydı (`available`, `summary`, `probability`); özellik
  eklenmeden önceki işlemlerde `available:false` + açıklama metni döner, uydurulmaz.
- `/api/app` — mod/semboller/servis durumu.
- `/api/data/pipeline` → `subscriptions(){connections,total_streams,unique_streams,duplicate_streams[],
  unique_symbol_interval,symbol_interval_pairs,control_messages}` + `environment(){data_source_environment,
  order_environment,cross_environment,label,order_env_coverage}`.
- `/api/scan` → `{now_ms,enabled,max_symbols,core[],scanned[{symbol,rank,quality,...}],count,by_quality,
  excluded[{symbol,reason}],connections,last_apply_ms,last_error,backfill_queue,waiting_for_core,universe}`.
- `/api/news/summary` → `{sources_enabled,sources_checked,sources_healthy,sources_failing[],
  last_successful_check_ms,per_symbol{...}}`.
- `/api/stats/models` → statlib `view()`: `{library_version,global_enabled,categories,models[],summary{total,
  implemented,enabled,running,...},policy}` — tüm modeller OBSERVE/SHADOW, karara etki etmiyor.
- `/api/coordinator` → `{now_ms,mode,config_problems,policy,scores[{strategy_id,symbol,status,score,...}],pending}`.
- `/api/cloud/status` → `{repo,enabled,last_check_ms,last_error,token_masked,key_stored,busy,every_minutes}` —
  `token_masked` sunucuda zaten maskeli, ham anahtar hiç dönmüyor.
- `/api/tuning/status` → `{gates,gate_limits,pending[{strategy_id,version,...}],versions,decisions}` —
  "bilimsel doğrulama / 7 güven kapısı" bekleyen aday parametre değişiklikleri.
- `/api/logs?limit=N` → `{items[{agent,kind,symbol,at_ms,text}],counts,total}` — gerçek zamanlı olay akışı.
- **Yazma uçları (Kontrol — onay adımlı):** `/api/control/kill-switch` POST `{on,by,note}` → `_local_request`
  gerekmiyor, herkese açık (operatör adı+not zorunlu). `/api/positions/close` POST `{position_id,confirm:true}`
  → localhost veya izinli Tailscale girişinden, değilse 403. `/api/risk/reset-lock` POST `{confirm:true,note}`
  → `_local_request` (127.0.0.1) ile kilitli, sadece `BINANCE_DEMO`'da ve aktif `dd_lock` varken çalışır.
  `/api/control/shutdown` POST `{token}` → token `data/.durdur_token` dosyasından HMAC karşılaştırmalı,
  hiçbir GET ucundan okunamaz — operatör kendisi girer, UI asla otomatik doldurmaz/tahmin etmez.

## Bitti (test edildi, `ui-v2`'ye pushlandı)
1. `/v2` rotası (`data_agent/server.py`) — ayrı, varsayılan değil.
2. **Ana Sayfa**: Açık Pozisyonlar, Trading Health (Net P&L/Win Rate/Avg P&L/Max DD), System Health
   (4 sahte skor kartı yerine WS Kopma/Sistem Sağlığı/Tamamlanan İşlem/Giriş Engeli), Long/Short analizi.
3. **Takvim**: ay görünümü, ısı haritası, haftalık/aylık istatistik — tamamı gerçek.
4. **İşlemler**: gün gruplu liste + gerçek Yön/Sonuç/Sembol filtreleri (semboller otomatik, botun gerçekten
   işlem gördüğü sembollerden).
5. **İşlem detay modalı**: Giriş/Stop/Çıkış/R:R/Kapanış Nedeni/Ücret/Kümülatif Sonuç gerçek; grafik gerçek mum
   (`/api/trades/candles`); "Bot Kararı" artık `/api/trades/decision` — uydurma metin yok.
6. **Haberler**: Oturum Saati (zaten gerçekti) + Oturum Performansı (Asya/Avrupa/NY, Giriş/Çıkış modları) gerçek.
7. **Risk**: üst 4 özet kart (Giriş Durumu/Açık Pozisyon/Stop Riski/Kayıp-Maruziyet) gerçek risk panelinden.
8. **Gün Detayı (UIV2-1)**: Takvim'deki gün hücreleri tekrar tıklanabilir (`openDayReal`) — gerçek günlük
   özet, işlem günlüğü (gerçek işlem detayına gider), sembol bazlı gerçek mum grafikleri, gerçek günlük zarar
   bütçesi göstergesi (`daily_loss_limit_pct`'ten). Sahte haber olayları ve şablon "bot notu" tamamen kaldırıldı
   (dürüst "haber eşleştirmesi yok" notuyla).
9. **Ana Sayfa mini takvimi (düzeltme, 22.12.2026)**: önceki not yanlıştı — bu alan "kasıtlı örnek" değil,
   Takvim ekranındaki gibi gerçek olmalıydı. `renderHomeCalendarReal()` ile gerçek işlem verisine bağlandı,
   gün hücresi tıklaması gerçek Gün Detayı'nı açıyor (`openDayReal`). Artık Ana Sayfa'da hiçbir ÖRNEK veri
   gösteren takvim/özet yok.
10. **Performans > Genel Bakış (UIV2-2'nin ilk sayfası)**: Net Sonuç/Profit Factor/Kazanma Oranı/Payoff,
    equity eğrisi, "Para Nereden Geliyor" kazanan/kaybeden ortalamaları, Gün×Saat performans haritası ve
    alt bölüm önizleme sayıları gerçek kapanmış işlemlerden. Az örnekte "edge pozitif" gibi iddialı dil
    kaldırıldı, yerine dürüst "az örnekle anlamlılık yorumu yapılmaz" notu kondu.
11. **Performans > Core/Risk/Dynamics/Timing/AI Insights/Summaries (UIV2-2 tamamlandı, 22.12.2026)**: kalan 6
    alt sayfa da gerçek veriye bağlandı — varlık lider tablosu, PF gelişimi, aylık dağılım, bootstrap (az
    örnekte uyarılı), toparlanma faktörü, seri analizleri, saatlik/oturum performansı, AI Insights şablonları
    gerçek istatistiklerden, haftalık/dönemsel özetler (günlük zarar limiti aşımı artık gerçek kontrol).
    Timing sayfasındaki "Haber Penceresi İçi/Dışı" kasıtlı ÖRNEK bırakıldı (gerçek haber/olay etiketleme yok).
    **UIV2-2 (7/7 sayfa) tamamlandı.**
12. **Backtest Dashboard + Manuel Backtest + Rapor Merkezi (UIV2-4, 22.12.2026) — ✅ TAMAMLANDI**: bkz. yukarıdaki
    "F." bölümü — gerçek backtest motoruna tam okuma+yazma bağlandı (başlatma, canlı ilerleme, gerçek sonuç
    detayı); Rapor Merkezi (e-posta raporları) hem okuma hem gerçek gönderim bağlandı — "Gönder" (zaten-gönderilmiş/
    belirsiz-durum için onaylı yeniden gönderim akışıyla) ve "Test e-postası gönder" gerçek SMTP/Gmail'e gidiyor
    (kullanıcı onayıyla: "bağla her şey çalışsın"); Otomatik Backtest gerçek altyapısı olmadığı için dokunulmadı.
    **UIV2-4 tamamlandı.**
13. **Stratejiler — Temel/Teknik (UIV2-3a, 22.12.2026) — ✅ okuma BİTTİ**: bkz. yukarıdaki "E." bölümü — gerçek
    `/api/strategies` roster + `/api/strategies/<sid>` detay (ayarlar, güven skoru, T26 aşama hunisi, T27 ayar
    geçmişi) bağlandı; aktif/pasif ve ayar kaydetme canlı stratejiyi değiştirdiği için kasıtlı bağlanmadı.
14. **Kontrol / System Control Room (UIV2-6, 22.12.2026) — ✅ TAMAMLANDI** (kullanıcı onayıyla, 4 soruya cevap):
    eski 30 düğümlük sahte harita kaldırılıp yerine **22 gerçek düğüm** kondu — kalan 8'i (feature-store,
    haber-kaynak/haber-politika, strateji-ver, kontrollu-akt, manuel-teyit) gerçek API karşılığı bulunamadığı
    için ÖRNEK bırakılmadı, **tamamen çıkarıldı** ("gerçek sinyallere bağlananları bağla ... olmayanları çıkart").
    Her düğüm `/api/health`, `/api/data/pipeline`, `/api/scan`, `/api/news/summary`, `/api/stats/models`,
    `/api/strategies`, `/api/coordinator`, `/api/risk/panel`, `/api/trades` (open+closed), `/api/cloud/status`,
    `/api/tuning/status`, `/api/logs` gerçek uçlarından besleniyor; veri alınamazsa düğüm dürüstçe UNKNOWN
    gösteriyor (uydurma OK/değer yok). Gerçek zamanlı olay akışı ve "çalışan görevler" paneli artık `/api/logs`
    ve gerçek motor durumlarından. **ACİL KONTROLLER paneli — hepsi onay adımlı, gerçek bağlı**:
    Kill Switch (aç/kapat, operatör adı+not ister) → `/api/control/kill-switch`; açık pozisyon "Kapat" →
    `/api/positions/close`; Risk Kilidi Sıfırlama (düşüş kilidi varsa görünür, inceleme notu ister) →
    `/api/risk/reset-lock`; "■ Botu Durdur" → `/api/control/shutdown` (operatör `data/.durdur_token`
    dosyasındaki anahtarı kendisi girer — UI hiçbir zaman otomatik doldurmaz/tahmin etmez). Bazı yazma uçları
    (`risk/limits`, `risk/reset-lock`, Binance/Cloud admin) backend'de `_local_request` ile 127.0.0.1'e
    kilitli; uzaktan erişimde gerçek 403 dönebilir — UI bunu olduğu gibi (dürüstçe) gösterir, gizlemez.
    *(Bu geçişte ayrıca fark edilen ve düzeltilen önceki hata: Risk ekranındaki kill-switch/kilit okuması
    `kill_switch.active` ve `locks` dizisi varsayıyordu; gerçek backend şekli `kill_switch: null|{value,by,note,
    at_ms}` ve `locks: {drawdown_lock, daily_lock_day}` nesnesi — düzeltildi.)*

**Kasıtlı ÖRNEK bırakılanlar (karar + gerekçe yazılı kaldı):**
- Haberler'deki "Haber & Ekonomik Takvim" tablosu (Gerçekleşen/Beklenti/Önceki) — Memobot'un gerçek
  `/api/news/*` uçları kaynak/duyarlılık bazlı, makro takvim formatı değil; yapısal uyuşmazlık.
- Risk ekranındaki "Değiştirilebilir Risk Politikası" formu, "Zorunlu Risk Kapıları", "Politika Kayıt Geçmişi" —
  bunlar zaten baştan beri dürüst UNKNOWN/örnek placeholder, uydurma değildi; dokunulmadı.
- Performans > Timing'deki "Haber Penceresi İçi/Dışı" — gerçek haber/olay etiketleme yok (bkz. yukarıdaki madde),
  yapısal uyuşmazlık Haberler'deki tabloyla aynı.

## Fazlar (kalan işlerin sırası) — MQTP faz bağımlılıklarıyla

UI-V2, MQTP'nin (AUD→DATA→RES→VAL→VOL→REG→PROB→RISK→ALPHA→STAT→PORT→ML→NEWS→EXEC→ORCH→AUTO→INFRA→REP→LIVE)
**dışında, ayrı bir iş**; `MQTP_TASK_REGISTER.json`'a kaydedilmiyor (kullanıcı kararı, 22.12.2026). Ama bazı UIV2
ekranları MQTP'nin **henüz üretmediği** veriyi gösterecek şekilde tasarlandığı için, o ekranları şimdiden "gerçek"
yapmaya çalışmak ya imkansız (gösterilecek gerçek veri yok) ya da yanıltıcı (olmayan bir şeyi var gibi göstermek)
olur. Aşağıdaki sıra bunu engellemek için: **gerçek verisi zaten var olanlar önce, gerçek verisi bir MQTP fazının
bitmesine bağlı olanlar o faz bitince.**

Her faz bağımsız commit+push ile biter (test edilmeden sıradaki faza geçilmez). Onay gerektirenler işaretli;
onaysız olanlar `ui-v2`'de serbestçe ilerletilebilir (yine de **main'e sadece "pushla" ile**).

| Sıra | İş | MQTP bağımlılığı | Onay | Neden |
|---|---|---|---|---|
| 1 | ✅ **UIV2-1** Gün Detayı ekranı (A) — **BİTTİ** (22.12.2026) | **Yok** — zaten gerçek olan `/api/trades`, `/api/trades/decision`, `/api/trades/candles` kullanıyor | Hayır | Tamamlandı, `ui-v2`'ye pushlandı |
| 2 | ✅ **UIV2-2** Performans alt sayfaları — 7 (C) — **BİTTİ (22.12.2026)** | **Yok** — aynı gerçek `/api/trades`+`/api/risk/panel` | Hayır | Tamamlandı, `ui-v2`'ye pushlandı |
| 3 | **UIV2-4** Backtest & Raporlar — 4 sayfa (F) | Yok | Evet — backtest başlatma/e-posta gönderimi soruldu, onaylandı | ✅ **BİTTİ (22.12.2026)** — Backtest Dashboard+Manuel tam okuma+yazma; Rapor Merkezi okuma+gerçek gönderim; Otomatik sekmesi gerçek altyapısı olmadığı için dokunulmadı |
| 4 | **UIV2-6** Kontrol / System Control Room (B) | **Yok** — `/api/health`+`/api/metrics` zaten gerçek; sadece hangi düğümün bunlarla eşleneceği bir kapsam kararı | **Evet — soruldu, onaylandı** | ✅ **BİTTİ (22.12.2026)** — 22 düğüm (eski 30'dan 8'i gerçek karşılığı olmadığı için tamamen kaldırıldı) gerçek API'lere bağlandı; Kill Switch/Acil Durdurma/Pozisyon Kapatma/Risk Kilidi Sıfırlama onay adımlarıyla gerçek bağlandı |
| 5 | **UIV2-8** Ayarlar (H) | **Yok** — mevcut risk ayarları (`risk_per_trade_pct` vb.) zaten gerçek ve `main`'de yaşıyor | **Evet** — hangi alan salt-okunur/yazılabilir | Şimdi yapılabilir, MQTP'yi beklemiyor; hassas olduğu için en son yapılması öneriliyor ama bağımlılıktan değil, risk yüzünden |
| 6 | **UIV2-3a** Stratejiler (E, yarısı) | Yok | Hayır (yazma hariç) | ✅ **BİTTİ (22.12.2026)** — okuma tam gerçek; aktif/pasif + ayar kaydetme canlı stratejiyi değiştirdiği için bağlanmadı, ayrı onay gerekir |
| — | *(bekleme noktası)* | **RES fazı** (şu an tamamen "Planlandı": RES-001 model envanteri/arayüzü, RES-002 kayıtlar, RES-008 araştırma paneli) bitmeden `statlib`'teki 35 modelin (SM01–35) gösterilecek bir "durum paneli" API'si yok | — | — |
| 7 | **UIV2-3b** İstatistik Kütüphanesi (E, diğer yarısı) | **RES fazı** (özellikle RES-001/002/008) tamamlanınca | Hayır | RES bitmeden yapılırsa ya gösterilecek gerçek veri olmaz ya da ham/kararsız iç verilere doğrudan erişmek gerekir — istenmez |
| — | *(bekleme noktası)* | **REP fazı** (REP-001 model registry paneli, REP-002 champion-challenger) RES'in üstüne kurulu | — | — |
| 8 | **UIV2-7** Quant Lab (D) | **RES + REP-001/002** bitince | **Evet** (ayrıca) — statik kalsın mı, kısmen gerçek mi | Ekran şu an dürüstçe "MQTP belgelerinden, canlı değil" diyor çünkü arkasında henüz canlı bir model/registry API'si yok |
| 9 | **UIV2-5** Bildirimler (G) — temel sürüm | **Yok** — `/api/health` tabanlı basit uyarılar şimdi de yapılabilir | Hayır | Basit, sağlık/hata tabanlı bildirimler şimdi mümkün |
| 10 | **UIV2-5** Bildirimler — zengin sürüm (onay adayları, drift uyarıları) | **REP-005** (Telegram bildirimleri/onay adayları/veri ve drift uyarıları — şu an "Planlandı", REP fazının son görevi) bitince | Hayır | REP-005 bitmeden bu içerik için gerçek veri kaynağı yok |
| 11 | **UIV2-9** Dağıtım: artifact senkronu (I) + `main`'e geçiş | — | **Evet** — kullanıcı test edip onaylayınca | Her zaman en son |

**Özet cümleyle:** UIV2-1, 2, 4, 6, 8 ve Stratejiler (3a) için MQTP'den beklenecek hiçbir şey yok, hemen
ilerletilebilir. Yalnız **İstatistik Kütüphanesi (3b) → RES fazını**, **Quant Lab (7) → RES + REP-001/002'yi**,
**Bildirimler'in zengin kısmı (10) → REP-005'i** beklemeli; bunlar beklenmeden "gerçek" yapılırsa ya yapay veri
gösterilmiş olur ya da hiç veri gösterilemez.

### A. Gün Detayı ekranı (`scr-day`) — ✅ TAMAMLANDI (22.12.2026)
`openDayReal(ds)` yazıldı; Takvim **ve** Ana Sayfa'nın gün hücreleri artık tıklanabilir ve gerçek veriye gidiyor
(bkz. "Bitti" listesi madde 8-9). Aşağıdaki orijinal not tarihsel referans için bırakıldı, artık güncel değil.

### B. Kontrol (System Control Room) — ✅ TAMAMLANDI (22.12.2026)
Eski 30 düğümlük akış şeması + sahte kuyruk/log akışı (`window.KONTROL_SCENARIO`, `renderKontrol()` ve
yardımcıları) tamamen değiştirilmedi (kod hâlâ dosyada duruyor, kullanılmıyor) ama nav artık `renderKontrolReal()`'a
gidiyor. 22 düğüm (bkz. "Bitti" madde 14 ve yukarıdaki API kataloğu) gerçek; gerçek karşılığı bulunamayan 8 düğüm
kullanıcı talimatıyla ("olmayanları çıkart") tamamen kaldırıldı. ACİL KONTROLLER paneli (Kill Switch, Pozisyon
Kapatma, Risk Kilidi Sıfırlama, Botu Durdur) kullanıcının 2. sorusuna verdiği "Evet, hepsini gerçek bağla (onay
adımlarıyla)" cevabıyla tam gerçek ve her biri kendi onay adımıyla (operatör adı/not/`confirm()` diyaloğu)
bağlandı. Mock sunucu + Playwright ile hem başarı hem dürüst hata yolları (yanlış shutdown token → 403, kilit
yokken sıfırlama → 409, offline → tüm düğümler UNKNOWN) test edildi; `/tmp/test_full_sweep.py` ile regresyon yok.

### C. Performans alt sayfaları (7 adet) — ✅ TAMAMLANDI (22.12.2026)
Tüm 7 sayfa (`perf-overview`, `perf-core`, `perf-risk`, `perf-dynamics`, `perf-timing`, `perf-ai`, `perf-summaries`)
gerçek veriye bağlandı — bkz. "Bitti" listesi madde 10-11. Bootstrap ve AI Insights da dahil: uydurma örneklem
yerine gerçek kapanmış işlemler üzerinde çalışıyorlar, sadece az örnekte dürüst temkin notu ekleniyor (bu, verinin
sahte olması değil, istatistiksel yorumun temkinli olması gerektiği anlamına geliyor). Tek istisna: Timing'deki
"Haber Penceresi İçi/Dışı" — gerçek haber/olay etiketleme olmadığı için kasıtlı ÖRNEK bırakıldı.

### D. Quant Lab — kullanıcı onayı gerekiyor
Kendi ekranında zaten "canlı API'ye bağlı değil, MQTP belgelerinden" diye açıkça yazıyor (dürüst). Kısmen gerçek
veri eklensin mi (ör. gerçek model/registry durumu `/api/stats/models`, `/api/coordinator`) yoksa statik belge
kaynaklı kalsın mı — **karar kullanıcıya ait**, sorulmadan değiştirilmeyecek.

### E. Stratejiler (Temel/Teknik) — ✅ okuma BİTTİ (22.12.2026); İstatistik Kütüphanesi (ayrı yarı) — hâlâ incelenmedi
**Stratejiler**: `/api/strategies` (roster: aktif/pasif, gerçek canlı ayarlar, güven skoru, uyarlanabilir rejim) ve
`/api/strategies/<sid>` (detay: açıklama/kurallar, güven skoru + net P&L/ort.R, açık pozisyonlar, T26 aşama hunisi,
son değerlendirme/sinyal/işlem, T27 ayar geçmişi) tam okuma olarak bağlandı. Yazma tarafı (aktif/pasif, toplu aç/kapa,
ayar kaydetme/versiyon) **kasıtlı bağlanmadı** — gerçek canlı stratejiyi değiştiriyor, Kontrol/Ayarlar gibi ayrı onay
gerektirir. Eski "İstatistik Kütüphanesi" (`/api/stats/models`) hâlâ tamamen örnek/kurgusal, henüz incelenmedi.

### F. Backtest & Raporlar (4 alt sayfa) — ✅ BİTTİ (22.12.2026), beklenenden büyük çıktı
İlk tahminin aksine burada 3 ayrı şey vardı:
- **Backtest Dashboard + Manuel Backtest**: gerçek, çalışan bir backtest motoru (`memobot/backtest_service.py`,
  1200+ satır) — `/api/backtest/config|list|status|result|run`, gerçek Binance geçmiş verisiyle, bütünlük
  (integrity) kontrolleriyle. Tam okuma+yazma bağlandı: Manuel Backtest formu tamamen yeniden yazıldı (sembol/
  strateji/tarih/sermaye/komisyon/kayma + isteğe bağlı trailing-stop karşılaştırması ve Kanıt Masası) →
  gerçek `/api/backtest/run` → canlı `/api/backtest/status` ilerleme → gerçek `/api/backtest/result` detayı
  (portföy + strateji bazlı metrikler, bütünlük uyarıları, varsayımlar). Eski Monte Carlo/robustluk-kapısı/
  worker gibi alanlar motorun gerçek girdi şemasında yok, eklenmedi.
- **Rapor Merkezi**: aslında backtest sonucu değil, haftalık/aylık/günlük **e-posta raporları** (`/api/reports/*`,
  ayrı bir sistem — `reports/service.py`). Hem okuma (rapor listesi, gönderim geçmişi, e-posta ayarları) hem
  gerçek gönderim ("Gönder" → `/api/reports/send`, zaten-gönderilmiş/belirsiz-durum için onaylı yeniden gönderim
  akışıyla; "Test e-postası gönder" → `/api/reports/email/test`) bağlandı — kullanıcı onayıyla ("bağla her şey
  çalışsın"), gerçek SMTP/Gmail üzerinden gerçek e-posta gönderiyor.
- **Otomatik Backtest**: incelemede bunun arkasında **hiç gerçek altyapı olmadığı** görüldü (quant görev
  kuyruğu, yerel/cloud worker'lar, zamanlama — tamamen kurgusal, zaten her yerde dürüstçe "DEMO" etiketli).
  Dokunulmadı.

### G. Bildirimler — hiç incelenmedi

### H. Ayarlar — **dikkat: yazma işlemleri içeriyor, acele edilmemeli**
Protection/Connections/Backup/Appearance/Sistem tercihleri/Kill Switch tamamı şu an "DEMO · gerçek sunucu bağlı
değil" diye dürüstçe etiketli, local-state. Gerçeğe bağlamak sadece okuma değil **canlı risk ayarını değiştirme**
(`POST /api/risk/limits/preview|save`, kill-switch reset `POST /api/risk/reset-lock`) demek — bunlar hem
`_local_request` (yalnız 127.0.0.1) kısıtlı hem de onay/audit gerektiren hassas uçlar. Bu ekrana dokunmadan önce
ayrıca konuşulmalı: hangi alanlar salt-okunur gösterilecek (düşük risk), hangileri gerçekten değiştirilebilir
olacak (yüksek risk, ekstra onay akışı gerekir).

### I. Dağıtım/senkron
- claude.ai artifact kopyası (`2c6046d6-a5de-4b16-a066-350ea8602562`) bu oturumun gerçek-veri değişikliklerini
  yansıtmıyor — yalnız git'e (`ui/v2.html`) pushlandı. İstenirse artifact de güncellenebilir.
