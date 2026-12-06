# MEMOBOT-OPT-004 — görev takibi

Geri dönüş noktası: `CHECKPOINT_2026-12-05_OPT004_oncesi_kod` (kod + `data\*.json` ayarları; 32 GB'lık
`data\raw` ve veritabanları kopyalanmadı — bu paket hiçbir veritabanını değiştirmiyor).

Durum kodları: COMPLETED · ALREADY_COMPLETED_IN_OPT003_1 · PARTIAL · NOT_IMPLEMENTED · BLOCKED

| ID | Konu | Durum |
|---|---|---|
| T01 | Order lifecycle AttributeError | COMPLETED |
| T02 | CUTOFF_IN_FUTURE | PARTIAL (testlerle çivilendi; saha örneklemi 67 koşu) |
| T03 | BINANCE_DEMO_NOT_READY | COMPLETED (testlerle; canlı doğrulama bot yeniden başlayınca) |
| T04 | Entry guards efektif konfigürasyon | COMPLETED (B4 bilinçli açık; B7 kısmen) |
| T05 | Stop sayaçları | COMPLETED (B7 tamam; UI görsel kontrol bekliyor) |
| T06 | Initial risk | |
| T07 | Immutable snapshot | COMPLETED |
| T08 | Gün sonu snapshot | COMPLETED |
| T09 | Protection latency | COMPLETED (testlerle; canlı doğrulama bot yeniden başlayınca; eski kayıtlar offset'siz → UNRATED) |
| T10 | Protection safety | COMPLETED (testlerle; canlı doğrulama bot yeniden başlayınca) |
| T11 | MFE/MAE | COMPLETED (testlerle, 06.12; sınır mumu BOUNDED; grup rapora bağlı değil, group_id yok; gerçek depoyla denenmedi) |
| T12 | Cost-adjusted breakeven | COMPLETED (testlerle, 06.12; canlı doğrulama bot yeniden başlayınca; açık: forward funding tamponu yok, rapor gerçek depoyla denenmedi) |
| T13 | Profit protection metrics | COMPLETED (testlerle, 06.12; gerçek depoyla denenmedi; MFE 15m mum → çoğu eski işlem UNRATED) |
| T14 | Economic trade eligibility filter | |
| T15 | Adaptive market regime | COMPLETED (testlerle, 06.12; H01_MODE=OBSERVE, girişi/puanı değiştirmez; canlı doğrulama bot yeniden başlayınca) |
| T16 | Signal score calibration | |
| T17 | Score monotonicity | |
| T18 | S01 | COMPLETED (testlerle, 06.12; hepsi OFF; confirm/adx tf/regression slope/htf method/stop_mult; canlı + UI doğrulanmadı) |
| T19 | S02 | |
| T20 | S05 | |
| T21 | S06 | |
| T22 | S07 | |
| T23 | S10 | |
| T24 | S04 | |
| T25 | S11 | COMPLETED (kullanıcı bildirdi; kayıt sonradan işaretlendi, bu oturumda yeniden doğrulanmadı) |
| T26 | Inactive signal diagnostics | COMPLETED (testlerle, 06.12; UI tarayıcıda görülmedi; gerçek depoyla günlük rapor koşulmadı) |
| T27 | Strategy cohorts | COMPLETED (testlerle, 06.12; UI/`/cohorts` rotası/gerçek depo denenmedi; trailing + model sürümü NOT_RECORDED) |
| T28 | Execution funnel | PARTIAL (ADIM4 `daily.cycle_funnel` + test_adim4; UI'da T31 ile; spesifikasyon karşılaştırması kullanıcıda) |
| T29 | Cost reporting | NOT_IMPLEMENTED (kullanıcı tamam dedi ama kodda live-eşdeğer maliyet yok; 06.12 denetimi; T31'de `UNRATED: LIVE_EQUIVALENT_NOT_IMPLEMENTED`) |
| T30 | Error classification | |
| T31 | UI | COMPLETED (testlerle, 06.12; UI tarayıcıda görülmedi; maliyet live-eşdeğer UNRATED) |
| T32 | Backtest integration | PARTIAL (testlerle, 06.12; backtest koşulmadı; kısmi TP aday mum motorunda YOK; UI tarayıcıda görülmedi) |
| T33 | Final tests | |
| T34 | Final report | |

## Yapılanların notu (05.12, 1. oturum)

**T01 — COMPLETED.** Kök neden: Binance Demo adaptörü işlemlerini `{trade_id: kayıt}` **sözlüğünde** tutuyor
(`reports/daily.py:94 demo_trades`), `binance_link/lifecycle.py` ise listeyi varsayıp `for tr in trades` ile
sözlüğün **anahtarlarını** (string) dolaşıyordu → `tr.get(...)` → `AttributeError: 'str' object has no attribute
'get'`. Günlük raporun "Emir yaşam döngüsü" bölümü bu yüzden "Hesaplanamadı" basıyordu.
Düzeltme: `lifecycle.records()` normalleştiricisi (sözlük / iterable / None kabul ediyor, mapping olmayan legacy
satırları atıyor), `_blockers()` (blockers'ın string ve dict biçimleri), `classify` / `spec_state` /
`duplicate_signals` / `lifecycle` bu normalleştiriciyi kullanıyor. Şema ve legacy kayıt uyumu korundu; hiçbir kayıt
yeniden yazılmıyor. `protection_metrics.latency_report` zaten sözlüğü doğru ele alıyordu (satır 61) — o yüzden
koruma bölümü çalışıp yaşam döngüsü bölümü patlıyordu.
Dosyalar: `binance_link/lifecycle.py`, test `tests/test_opt004_lifecycle_mapping.py` (3 test).

**T02 — denetim sonucu (salt okunur, `data/orchestrator.db`).** 1856 koşuda CUTOFF_IN_FUTURE var ama **hepsi
28.11–04.12 arası**, yani OPT-003 düzeltmesinin yüklü olmadığı dönem. Botun yeni kodla yeniden başlatıldığı
05.12 11:33'ten sonraki 67 koşuda **tek bir validation reason bile yok** (0 CUTOFF_IN_FUTURE).
Kod tarafı: motor saati `advance_time`'da monoton (geri gitmiyor), paket yalnızca `cutoff_ms <= engine.now_ms`
olduğunda donuyor ve `pipeline.handle` ajanlara `max(rec.recv_ms, engine.now_ms)` veriyor — bu üçü birlikte bar
yolunda cutoff'un karar saatini geçmesini yapısal olarak engelliyor. Kapanmamış mum kullanımı yok.
Kalan iş: `tick()` yolu ve S11 1m yolu için aynı garantinin testle çivilenmesi; örneklem hâlâ küçük (67 koşu).

## Yapılanların notu (05.12, 2. oturum — T07 / T08)

Geri dönüş noktası: `CHECKPOINT_2026-12-05_T07_T08_oncesi` (yalnızca değişen dosyalar; veritabanı kopyalanmadı,
bu paket hiçbir veritabanı satırını değiştirmiyor — yalnızca yeni tablo ekliyor).

**T07 — COMPLETED (immutable snapshot).** Karar kaydı zaten bir kez yazılıyordu ve `content_hash` + `verify()`
vardı; eksik olan, kayıtların *gerçekten* değişmediğinin denetlenmesi ve üzerine yazma denemesinin görünür
olmasıydı (`INSERT OR IGNORE` farkı sessizce yutuyordu).
- `orchestrator/decision_snapshot.py`: `integrity(snaps)` — salt okunur denetim. Sayar: toplam, kanonik
  doğrulanan, eski anahtar biçimiyle doğrulanan, hash'i olmayan, uyuşmayan, mapping olmayan legacy satır; ayrıca
  aynı `ref_id` için farklı içerikli kayıtları (`DIFFERENT_SNAPSHOTS_FOR_ONE_SIGNAL`) listeler. Kayıt yok /
  okunamadı → UNRATED + gerekçe (`SNAPSHOT_RECORDS_NOT_READ`, `NO_SNAPSHOT_IN_PERIOD`). Hiçbir kayıt yeniden
  hash'lenmiyor, düzeltilmiyor, yazılmıyor.
- `strategy_agent/store.py`: `put` INSERT atlandığında depolanan gövdeyi yenisiyle karşılaştırır (`body_fingerprint`:
  süreç alanları `run_id` / `mode` / `record_kind` hariç, JSON gidiş-dönüşüyle kanonik — sayısal anahtar sorunu yok).
  İçerik farklıysa yazma reddedilmeye devam eder ve deneme `immutable_conflicts` listesine düşer (en çok 50, süreçle
  sıfırlanır). Normal yazma yolu değişmedi; karşılaştırma yalnızca çakışma anında çalışır.
- `reports/daily.py`: `summary.snapshot_integrity` + "Karar kaydı değişmezliği" markdown bölümü (uyuşmayan /
  hash'i olmayan kayıt kimlikleri, aynı sinyal için ikinci kayıt, reddedilen yazma denemeleri).
- Dosyalar: `orchestrator/decision_snapshot.py`, `strategy_agent/store.py`, `reports/daily.py`.

**T08 — COMPLETED (gün sonu snapshot).** Gün sonu pozisyon okuması (`eod_positions`) vardı ama hash'li,
değiştirilemez bir gün sonu kaydı yoktu.
- Yeni `reports/eod_snapshot.py`: `SCHEMA = "eod_snapshot-1"`, `build` / `content_hash` / `verify` / `report_view`.
  İçerik: gün, etiket, alınma zamanı, pozisyon okuması zamanı, pozisyonlar, açık pozisyon sayısı, gerçekleşmemiş
  PnL toplamı, hesap okuması (cüzdan / unrealized / margin / available veya hata), cüzdan ve özsermaye, `missing`
  gerekçe kodları. Okunamayan değer `null` + gerekçe (`POSITIONS_NOT_READ`, `UNREALIZED_VALUE_MISSING`,
  `ACCOUNT_NOT_READ`, `ACCOUNT_READ_ERROR`, `EQUITY_NOT_COMPUTABLE`) — sıfır sayılmaz. Borsaya yeni istek yok:
  yalnızca işlem defterinin elindeki son okumalar donduruluyor.
- `reports/store.py`: migration 4 → `eod_snapshots(day PRIMARY KEY, created_ms, content_hash, body)`,
  `put_eod_snapshot` (INSERT OR IGNORE, bir kez yazılır) / `eod_snapshot(day)`. `eod_positions` tablosuna
  dokunulmadı.
- `reports/service.py`: `tick_eod` mevcut günde-bir penceresinde snapshot'ı da yazar (hata yalnızca loglanır,
  rapor servisi botu etkilemez). `generate_daily` kaydı günlük rapora geçirir.
- `reports/daily.py`: `build(..., eod_snap=None)`, `summary.eod_snapshot` (status OK / UNRATED / MISMATCH /
  NOT_RECORDED, hash okuma anında yeniden doğrulanır) + "Gün sonu değiştirilemez kayıt" markdown bölümü.

**Testler.** Yeni `tests/test_opt004_t07_t08.py` (11 test). `tests/test_reports.py` içindeki
`test_migration_is_idempotent_on_existing_db` beklenen şema sürümü 3 → 4 olarak güncellendi (yeni migration).
Koşulan paketler: test_opt004_t07_t08, test_reports, test_adim4, test_opt0031_snapshot_fields,
test_opt003_snapshot_backfill, test_decision_explain, test_orchestrator, test_opt004_lifecycle_mapping (88 geçti),
ayrıca StrategyStore kullanan test_binance_demo, test_risk, test_execution, test_strategy (81 geçti).

**Kapsam dışı kalan (bilerek).** Arayüz gösterimi ve API uç noktası T31'e bırakıldı: iki bölüm şimdilik yalnızca
günlük raporda (JSON + Markdown) görünüyor. Gün sonu snapshot'ı yalnızca bot 23:58–00:10 arasında çalışıyorsa
yazılır (mevcut `tick_eod` davranışı); geçmiş günler için geriye dönük snapshot üretilmez.

## Yapılanların notu (05.12, 3. oturum — T02 / T03 / T04)

Yedek alınmadı (istek gereği). Kod değişikliği yalnızca T03 ve T04'te; T02 yalnızca test.

**T02 — PARTIAL.** Kod değişmedi: garanti `engine.advance_time` (saat monoton), `Pipeline.tick` (`t_pk = max(now, engine.now_ms)`), `validate_packet` (`max(now, orkestratör saati)`) ve `_s11_clock` içinde zaten var. Yeni `tests/test_opt004_t02_cutoff.py` (15 test) gerçek motorla tick yolunu, `after` kancasını, sırasız tick'i, S11 BINANCE_DEMO yolunu, ±1000 ms offset sınırını (1001'de yerel saat) ve ertelenen koşuyu çiviler. PARTIAL nedeni: canlı örneklem küçük (05.12 11:33 sonrası 67 koşu, 0 CUTOFF_IN_FUTURE); bot daha çok koştuktan sonra `data/orchestrator.db` yeniden denetlenmeli.

**T03 — COMPLETED (test düzeyinde).** `binance_link/testnet_exec.py`: (1) `reconcile` `t0`'ı başta alır, `reconciled_ms = t0` (reconcile sırasında yeniden bağlanma bekleyen durumu silmez); (2) `_poll_loop` gövdesi `_poll_once` içinde try ile, `trades.values()` dolaşımları `list(...)`; `ensure_worker` bitmiş poller'ı yeniden başlatır; (3) `STALE_SENDING_S = 120`: eski SENDING `STALE_SENDING_ENTRY:{sym}` engeli üretir ve `mine` kümesine sayılmaz, kayıt değişmez (zaman damgası olmayan kayıt bayat sayılmaz). Yalnızca daha kapalı yöne gider. Test: `tests/test_opt004_t03.py` (6 test). `constants.py` değişmedi.

**T04 — COMPLETED.** `risk_agent/guards.py`: `apply()` kapsam / `daily_stop_limit` değişince günlük engelleri sayaçtan yeniden hesaplar (sınır gevşemez), kapsam değişince sayaçlar `closes` geçmişinden (coin başına ~50 kapanış) yeniden kurulur, `view().counter_note`; B5 çalışmayan tz override silindi. `risk_agent/manager.py` `guards_post`: FILE_CHANGED_EXTERNALLY / FILE_UNREADABLE → 409, `base_revision` dosya `updated_at_ms` ile de karşılaştırılır. `reports/daily.py`: "olsaydı" ve `enabled_now` çalışan ayar → kayıtlı dosya+config → config sırasıyla, `settings_source`. `ui/index.html`: kapsam engelleri, `stops_remaining`, `enforcement_note`, `reset_timezone`/`reset_hour`, kaydedilmiş ayardan sayaç sınırı. `backtest/proof.py`: `settings_source: DEFAULTS` etiketi. `data/entry_guards.json` değişmedi. Test: `tests/test_opt004_t04.py` (5 test).

**Açık konular.**
- B4: `base_revision` zorunlu değil (eski istemciler 409'u atlar) — bilinçli bırakıldı, karar kullanıcının.
- B7: T05'te kapatıldı (aşağıya bak).
- `ui/index.html` JS sözdizimi çalıştırılarak doğrulanamadı (node yok); yalnızca gözle + anahtar testi. Bot yeniden başlayınca arayüzde elle bakılmalı.
- `test_saved_settings_file_is_valid_and_enabled` hâlâ kayıt farkı yüzünden kalıyor (`enabled:false`) — kullanıcı kararı.
- Windows'ta pytest temp temizliği `PermissionError` verebilir (`pytest-current`); test sonucunu etkilemez, `--basetemp` ile geçilir.

## Yapılanların notu (05.12, 4. oturum — T05)

Yedek alınmadı, bot yeniden başlatılmadı, Demo'ya emir yok. Plan `architect`, kod/test `coder` subagent'ı ile yapıldı.

**Doğrulama.** `guards.on_close`: günlük sayaç (`day_stops`) yalnızca sayılan stopta artar, hiçbir yolda azalmaz/sıfırlanmaz. Ardışık zincir (`chain`) kârlı işlemde (`reset_on_profitable_trade` açıksa) sıfırlanır ve `day_stops`'a dokunmaz. Kenar durum: `count_positive_trailing_stop` açıksa kârlı trailing stop iki sayacı da artırır (ayar sonucu, hata değil; testle belgelendi).

**B7 — tamamlandı.** Kök neden: `guards.view()` SYMBOL/STRATEGY kapsamında tüm kapsamların toplamını `stops_today` diye veriyordu, `stops_remaining` GLOBAL dışında None'dı; UI toplamı "X / limit" gösteriyordu, oysa engel kapsam başına. `view()` yeni alanlar: `daily_scope`, `stops_today_scope_key`, `stops_today_scope`, `stops_remaining_by_scope`; `stops_today` toplam olarak kaldı; `stops_remaining` her kapsamda (limit − en yüksek kapsam sayacı), limit 0 → None. Limit, blok mantığı, `apply()`, `on_close()`, `entry_guards.json` değişmedi. UI (`index.html`): GLOBAL aynı; diğer kapsamlarda en yüksek kapsam + kalan + kapsam listesi (en çok 8) + soluk toplam.

**Dosyalar:** `risk_agent/guards.py`, `ui/index.html`, `tests/test_opt004_t05.py` (9 test).
**Testler:** t05 9, t04 5, test_opt003_guards 7 geçti; test_opt0031_guards_enforced 2 geçti 1 kaldı (bilinen kayıt farkı `enabled:false`). `node --check` (v26.14) index.html script bloğu: temiz. Bu yalnızca sözdizimi; arayüz tarayıcıda görsel doğrulanmadı.

**Açık.** (`consecutive_scope` / chain maddesi 5. oturumda kapandı.) `stops_remaining` GLOBAL dışında artık sayı döner; OPT-003 belgeleri eski anlamı (None) anlatıyor. `r.entry_guards` içinde yeni alanların manager üzerinden UI'ya geçişi ayrıca doğrulanmadı (`guards_view` `**view()` yayıyor).


## Yapılanların notu (05.12, 5. oturum — T09 / T05 kalan / grup testi)

Yedek alınmadı, bot yeniden başlatılmadı, Demo'ya emir yok. Plan `architect`, kod/test `coder` subagent'ı ile yapıldı.

**T09 — COMPLETED (test düzeyinde).** `testnet_exec.py`: timeline'a `protection_exchange_ack_at` (Binance saati), `clock_basis`; stop sonradan doğrulanınca (poller `_check_protection`, yeniden yerleştirme) `protection_active_at` yazılır (`setdefault`, yalnız yeni kayıtlar). `protection_metrics.latency_report`: eski anahtarlar aynı; yeni `by_method` (TIMELINE / VERIFIED_FIRST / ACCEPTED_LEGACY ayrı), `segments` (dolum→istek, istek→kabul, kabul→aktif, dolum→aktif; yalnız TIMELINE), `unrated_reasons` (NO_FILL_TIME, NO_ACTIVE_TIME, CLOCK_OFFSET_MISSING), kırpılan negatif sayısı. Yeni tablolar `clock_offset_ms` ile düzeltilir; eski anahtarlar eski (offset'siz) formülle kaldı. `reports/daily.py`: gün + son 30 gün yöntem tablosu, segment tablosu, UNRATED satırı.
**T05 kalan — kapandı.** `guards.apply()` `consecutive_scope` değişince `_replay_chain`: `closes` global zaman sıralı oynatılır; sınıra ulaşan zincir için cooldown kadar engel kurulur; eski kapsamın aktif engeli `inherited_blocks` ile bitişine kadar sürer (limit gevşemez). `risk_usdt` saklanmadığından R eşiği birebir uygulanamaz (yalnız mutlak eşik; zincir biraz fazla sayabilir).
**Grup testi.** `group_engine.RiskAgentBook`: `loop`, `loop_thread_id`, `timeout_s=10`, `attach_loop`; thread'den reserve/release ana döngüde (`run_coroutine_threadsafe`), döngü thread'inde doğrudan; zaman aşımı → `RISK_AGENT_TIMEOUT` + arkadan `release_group`; döngü kapalı → `RISK_AGENT_LOOP_CLOSED`. `data_agent/main.py` `_attach_group_engine` döngüyü verir. Canlı strateji yoluna dokunulmadı.
**Dosyalar:** `binance_link/testnet_exec.py`, `binance_link/protection_metrics.py`, `reports/daily.py`, `risk_agent/guards.py`, `execution_agent/group_engine.py`, `data_agent/main.py`; testler `test_opt004_t09.py` (7), `test_opt004_t05.py` (+8), `test_opt004_group_loop.py` (5).
**Testler:** t09+test_opt003_protection+test_reports 41 geçti; t05+t04+test_opt003_guards+test_opt0031_guards_enforced 31 geçti 1 kaldı (bilinen `enabled:false` kayıt farkı); group_loop+group_engine+s17 44 geçti.
**Açık.** `attach_loop` gerçek botta denenmedi; yeniden başlayınca grup testi düğmesi elle denenmeli. Eski kayıtlar offset'siz → yeni tablolarda UNRATED. T09'da "legacy" = ACCEPTED_LEGACY, VERIFIED_FIRST ayrı gösterilir (önerim uygulandı).

## Yapılanların notu (06.12, 6. oturum — T10)

Yedek alınmadı, bot yeniden başlatılmadı, Demo'ya emir yok (yalnız FakeDemo). Plan `architect`, kod/test `coder` subagent'ı ile yapıldı. Kararlar (onaylı): okunamayan stop durumu → UNVERIFIED, ikinci stop yok; yarım kalan kapanış → OPEN + alarm, otomatik yeniden gönderim yok; artık emir temizliği kullanıcı onaylı.

**(a) Kısmi dolum.** `poll` stop miktarı ≠ borsa pozisyon miktarı ise yeniden boyutlar; `qty_str` yeni stop doğrulanınca yazılır, borsa miktarı `exchange_qty_str`'de. Hata → `QTY_RESYNC_FAILED`, sonraki poll tekrar dener. `_prot_state`: doğrulanmış ama küçük stop → UNPROTECTED `STOP_UNDERSIZED` (girişi engeller); büyük reduce-only stop serbest.
**(b) Stop değişimi.** `_retire_stop` (iptal, doğrula, `OLD_STOP_NOT_CANCELLED` alarmı, `stop_history`) `_do_stop`, poller yeniden boyutlama ve `_check_protection`'da ortak. `_check_protection` yalnız `RESTORE_STOP_STATES`'te eski fiyatla yeniden koyar; okunamayan / ara durum → UNVERIFIED + `STOP_UNVERIFIED`, yeni emir yok. Yeni stop doğrulanmadan eskisi iptal edilmez (değişmedi).
**(c) Artık emirler.** `entry_blockers`: CLOSED işlemde `cleanup.still_open` doluysa veya restartta ORPHAN bulunduysa `PROTECTIVE_CLEANUP_PENDING:{sym}`. `orphan_cancel` yalnız taze okumada yok olduğu doğrulanan kimlikleri temizler.
**(d) Restart.** `reconcile` (yeniden bağlanma değil): CLOSING+flat → `_settle_flat(keep_reason=True)`; CLOSING+açık → OPEN + `CLOSE_INTERRUPTED`; bir salt okunur `openAlgoOrders` taraması, hiçbir şey iptal edilmez. CLOSING durumu önceden kaydedilmiyordu; `_close` artık emirden önce `_save_trade` yapar.

**Dosyalar:** `binance_link/testnet_exec.py`, `execution_agent/demo.py` (1 satır), `tests/test_opt004_t10.py` (15 test). Mevcut hiçbir test değişmedi.
**Testler:** t10 + test_testnet_exec + test_binance_demo + test_demo_orders_hygiene + test_opt003_protection + test_adim4 + test_opt004_t03 + test_opt004_t09: 110 geçti (`--basetemp`, ~795 sn). Tam paket koşulmadı.
**Açık.** `reconcile_orphans` bellekte, yeniden bağlanmada taranmaz (after_reconnect sırasında worker'ın stopları ORPHAN sayılabilir). Engel küresel. `STOP_UNVERIFIED` / `CLOSE_INTERRUPTED` için `notify/messages.py` Türkçe metni ve UI görünümü kontrol edilmedi. Hedef (TP) emri miktar değişince yeniden boyutlanmıyor (stop güvenliği dışı, bilinçli). Gerçek Demo'da denenmedi.

## Yapılanların notu (06.12, 7. oturum — T13 / T15)

Yedek alınmadı, bot yeniden başlatılmadı, Demo'ya emir yok. Plan `architect`, kod/test `coder` subagent'ı ile yapıldı.

**Önemli düzeltme.** `CLAUDE_NOTLAR.md` ADIM3'te `AdaptiveRegime` / `H01_MODE` ve `trail_methods.excursions` var diyordu; kodda yoktu (grep 0). `AdaptiveRegime` bu oturumda sıfırdan yazıldı; T11 `excursions` hâlâ yok (T13 mevcut `daily.mfe_mae`'yi kullanır).

**T13.** `protection_metrics.stop_fill_report` (mevcut `exit_slippage_bps`, yeniden hesaplanmaz; UNRATED: NO_STOP_EXITS, STOP_PRICE_MISSING, EXIT_FILL_MISSING, SLIPPAGE_NOT_COMPUTED). `daily.profit_protection`: yüksek MFE (≥1.0R, yalnız etiket) sonrası net negatif trailing çıkışlar (EXIT_REASON ve LAST_STOP_KIND yolları ayrı sayılır; son-stop yolu yalnız çıkış stopsa), yakalama/geri verme (medyan, p25/p75, n), UNRATED nedenleri sayılır, sıfır sayılmaz. `trade_row`'a `position_id`, `bot_trade_id`, `risk_entry` eklendi.
**T15.** `statlib/core.py`: `H01_MODE="OBSERVE"` (kullanıcı kararı), `AdaptiveRegime` (577 bar, mevcut `market_regime()`; OFF'ta hesap yok). `Regime.view["adaptive_regime"]` yeni anahtar; `signal_score.regime_observe` (puana girmez); snapshot `adaptive_regime` (eski kayıtlar doğrulanır); `daily.regime_summary` (rejim başına karar/işlem n).
**Dosyalar:** `binance_link/protection_metrics.py`, `reports/daily.py`, `statlib/core.py`, `strategy_agent/suite/regime.py`, `orchestrator/signal_score.py`, `orchestrator/decision_snapshot.py`; testler `test_opt004_t13.py` (12), `test_opt004_t15.py` (13).
**Testler:** t13, t15, test_reports 22, t12 28, t09 7, test_opt003_protection 12, t07_t08 11, test_adim4 18, test_opt003_statlib 11, test_opt0031_models 9, test_strategy 26, test_news_hub 14, snapshot_fields 2, decision_explain 11, test_orchestrator 14: hepsi geçti. Tam paket koşulmadı.
**Açık.** Giriş adayının H01 açık/kapalı birebir aynılığı `Regime.view` ve `signal_score` düzeyinde test edildi, tam `SuiteStrategyAgent` karşılaştırması yok. `cand["market_context"]` hiç set edilmiyor; snapshot `statistics.market_regime` hep null (eskiden de). OBSERVE yeniden başlayınca CPU ekler. Yeni rapor bölümleri gerçek depoyla denenmedi.

## Yapılanların notu (06.12, 8. oturum — T11 / T18)

Yedek alınmadı, bot yeniden başlatılmadı, Demo'ya emir yok. Plan `architect`, kod/test `coder` subagent'ı ile yapıldı. Kararlar (onaylı): confirm stop = sinyal mumu stopu; `stop_mult` k ∈ [1,3]; 1m REST yok; T11 nokta değeri = alt sınır + lo/hi aralık.

**T11.** Veri kaynakları: yalnız 15m kline + ledger legs/income; aggTrade/markPrice geçmişi yok, MinuteStore yalnız kapanış ve bellekte. `trail_methods.excursions`: pozisyon penceresi (ilk ENTRY → son EXIT), qty(t) basamak fonksiyonu; sınır/maruziyet değişen mumlar BOUNDED (alt sınır dolum/kapanış, üst sınır mum h/l); `precision` BAR_EXACT/BOUNDED/FILLS_ONLY; her sonuç INTRABAR_ORDER_UNKNOWN + `CONTRACT_LAST_15m`; MARK tetikte PRICE_BASIS_MISMATCH. Net yalnız funding + tüm komisyon bilinirse (aksi NET_INCOMPLETE). `group_excursions`: ortak zaman damgasında toplam, sonra uç. `daily.py`: `excursion_in_trade`, `summary.excursions`, `profit_protection.in_trade`, "İşlem içi MFE/MAE"; `candles_for` 4'lü (close eklendi); eski `mfe_mae` aynı.
**T18.** `optfilters.py` 1.2.0 (S01 kaynağı hash'i değişmedi): `confirm`, `adx_min.tf_minutes`, `regression.min_norm_slope`, `htf_trend.method/persist_bars` (ortak `HtfBuckets`), `stop_mult`; `choice` türü; `agent.py` `apply(..., tb)`; `index.html` `<select>`; `backtest_service.py` filtre açıksa `opt_filters` snapshot'a.
**Dosyalar:** `strategy_agent/suite/optfilters.py`, `strategy_agent/suite/agent.py`, `ui/index.html`, `memobot/backtest_service.py`, `risk_agent/trail_methods.py`, `reports/daily.py`; testler `test_opt004_t11.py` (19), `test_opt004_t18.py` (17).
**Testler (değişen dosyalar):** t11 19, t18 17, test_reports 22, t13 12, t12 28, optfilters 7, opt0031_filters 4, test_strategy 26, test_adim4 18, test_backtest_ledger 6: geçti. Tam paket koşulmadı.
**Açık.** `group_id` ledger'da yok → grup rapora bağlı değil (yalnız gross); `stop_mult` `target_r`'yi ayarlamaz; `trigger_basis` alan adı doğrulanmadı; bekleyen `confirm` yeniden başlayınca kaybolur; gerçek depo / canlı / UI doğrulanmadı; gerçekleşen R legs'ten ortalama maliyetle (Binance realized_pnl'den küçük sapabilir).

## Yapılanların notu (06.12, 9. oturum — T26)

Yedek alınmadı, bot yeniden başlatılmadı, Demo'ya emir yok, backtest yok. Plan `architect`, kod/test `coder` subagent'ı ile yapıldı. Strateji / filtre / orkestratör / risk koduna dokunulmadı; S01–S10 sınıf hash'i ve `chart_spec.py` hash'i testle sabitlendi.

**T26.** Yeni `reports/signal_diag.py`: `diagnostics(store, from_ms, to_ms, sid, funnel)` şema `T26.v1`; kayıtlı `run` kayıtlarından (`json_each`) 8 aşama: etkin, veri, ısınma, ham sinyal, opsiyonel filtre, orkestratör, risk, yürütme (yürütme mevcut `cycle_funnel`). Koşul geçme oranları sinyal olmayan barlardan da hesaplanır (`strategy_day` aynı). Eksik / sıfır payda → `rate=null`, UNRATED + neden; bilinmeyen kod → UNCLASSIFIED. `daily.py`: `summary`'ye `signal_diagnostics`, "Sinyal teşhisi". `api.py`: `strategy_detail.diagnostics` (24 saat, 60 sn önbellek; HTTP yolunda olay döngüsünü bloklamamak için arka plan thread, ilk açılışta `DIAGNOSTICS_COMPUTING`). `index.html`: `dDiag` / `renderDDiag`. Gerçek DB (salt okunur): 24 saat ≈1460 koşu, 0,55 sn.
**Dosyalar:** `reports/signal_diag.py`, `reports/daily.py`, `memobot/api.py`, `ui/index.html`; test `tests/test_opt004_t26.py` (15).
**Testler:** t26 + test_reports, t13, t11, t12, t07_t08, t15, test_adim4, test_memobot, test_scan, test_strategy, test_orchestrator: 216 geçti. `node --check` temiz (yalnız sözdizimi). Tam paket koşulmadı.
**Açık.** UI görsel doğrulanmadı; günlük bölüm gerçek depoyla koşulmadı; koordinatör kaybeden başına neden kaydetmiyor; S11 `NOT_BAR_DRIVEN`, S17/S19 grup aşaması UNRATED; API'de yürütme aşaması UNRATED.
**T33 doğrulama kaydı (T26):** `tests/test_opt004_t26.py` geçmeli; S01–S10 sınıf hash'i ve `chart_spec.py` hash'i aynı kalmalı; `daily` `signal_diagnostics` + "Sinyal teşhisi" ve `/api/strategies/<sid>` `diagnostics` gerçek depoyla / bot yeniden başlayınca elle bakılmalı; tam paket geçmeli.

## Yapılanların notu (06.12, 10. oturum — T27)

Yedek alınmadı, bot yeniden başlatılmadı, Demo'ya emir yok, backtest yok. Plan `architect`, kod/test `coder` subagent'ı ile yapıldı. Kararlar (onaylı): K1 `model_versions` doldurulmadı; K2 trailing cohort anahtarına girmez (öznitelik + MIXED_TRAILING/MIXED_MODELS); K3 geçmiş JSONL (migration yok); K4 API'de MFE/MAE UNRATED.

**T27.** Cohort anahtarı (strateji, kod sürümü, config_hash, market). `memobot/cohorts.py`: provenance FROZEN / RECOVERED / LEGACY / UNKNOWN; hash kontrolü VERIFIED / UNVERIFIABLE / MISMATCH (kayıt düzeltilmez); metrikler n, net, win rate, PF, expectancy USDT/R, drawdown, komisyon, funding, MFE/MAE (yoksa UNRATED), ort. süre; eksik maliyet sıfır sayılmaz; n<20 INSUFFICIENT_SAMPLE. `settings.py`: hash zincirli append-only `strategy_settings_history.jsonl` (eski/yeni değer, hash, BASELINE; yazma hatası ayarı bozmaz). Orkestratör snapshot'ına yalnız `opt_filters_enabled` + `snapshot_schema: cfg-2`. `strategy_perf` `active_config` yalnız güvenilir provenance ile; `api` `config_history` + `/api/strategies/<sid>/cohorts`; UI `dCohorts`; `daily` `active_config`, `config_changes_today`, `cohorts` (30 gün + tüm zaman), "Config cohort'ları"; karışık "tüm sürümler" tablosu korundu, aktif config performansı diye sunulmaz.
**Dosyalar:** `memobot/cohorts.py` (yeni), `strategy_agent/suite/settings.py`, `orchestrator/orchestrator.py`, `memobot/strategy_perf.py`, `memobot/api.py`, `ui/index.html`, `reports/daily.py`; test `tests/test_opt004_t27.py` (19).
**Testler:** t27, strategy_perf, memobot, reports, coordinator, optfilters, snapshot_fields, orchestrator, t26: 124 geçti. Tam paket koşulmadı.
**Açık.** Trailing / model sürümü kayıtta yok (NOT_RECORDED); eski kayıtlar çoğunlukla LEGACY/RECOVERED; filtre açıkken hash UNVERIFIABLE; `/cohorts` HTTP rotası, UI, gerçek depo denenmedi; çok alanlı patch `kind=MULTI`; S17/S19 grup cohort'u yok (group_id yok); backtest cohort'u T32.
**T33 doğrulama kaydı (T27):** `test_opt004_t27.py` geçmeli; S01–S10 sınıf hash'i + `chart_spec.py` hash'i sabit; bot yeniden başlayınca BASELINE bir kez yazılmalı, `verify_history()` ok; UI'da parametre değişince geçmiş satırı + yeni cohort görülmeli; `/api/strategies/<sid>` `config_history` ve `/cohorts` dolu; yeni girişlerde `snapshot_schema: cfg-2`; günlük "Config cohort'ları" gerçek depoyla; `node --check`; tam paket.

## Yapılanların notu (06.12, 11. oturum — T31)

Yedek alınmadı, bot yeniden başlatılmadı, Demo'ya emir yok, backtest çalıştırılmadı. Plan `architect`, kod/test `coder` subagent'ı ile yapıldı. Kararlar (onaylı): override koşuda kullanılır; kapsam yalnız params + opt_filters; yalnız fark saklanır; ayrı dosya; yeni POST'lar yalnız yerel; T29 live-eşdeğer UNRATED; strateji `/settings`'e `base_revision` eklenmedi; Pano'ya dokunulmadı.

**T29 denetimi.** Kullanıcı T29'u tamam dedi ama kodda live-eşdeğer maliyet dökümü yok (arama sonuçsuz, test yok) → NOT_IMPLEMENTED. Yapı taşları: `summary.realized`, `FeeBook`, `stop_fill_report`, fill `maker` bayrağı. T28 → PARTIAL (`cycle_funnel`).
**T31.** (A) Raporlar "Rapor özeti": T07 `snapshot_integrity` + `snapshot_store` (süreç ömürlü ≤50 çakışma), T08 `eod_history` (14 gün, `reports/store.eod_snapshots`), Demo gerçekleşen maliyet + live-eşdeğer `UNRATED`, T13, T15 (canlı `adaptive_regime`, `used_in_score:false`), huni; Stratejiler "H01 rejim: OBSERVE" rozeti. (B) Tüm stratejiler için `stratFormHtml(schema, values, mode)` (describe() şemasından; `ui_presets`, `modifiers`; dokunulmayan form dirty=false). (C) Backtest ayarı sekmesi: `data/backtest_strategy_settings.json`, `merge_override`/`diff_override`, `validate_params(overrides)` → `BACKTEST_OVERRIDE_INVALID`, `build_run_snapshot` `settings_source`; yerel POST `/api/backtest/strategy-settings[/reset]` (`base_revision` zorunlu); `has_override`, `backtest_override`.
**Dosyalar:** `reports/store.py`, `reports/service.py`, `memobot/api.py`, `memobot/backtest_service.py`, `strategy_agent/suite/settings.py` (yalnız `_optf`), `ui/index.html`; test `tests/test_opt004_t31.py` (26). Veri Ajanı paneli / "Veri / Ajan Durumu" byte-aynı, `setInterval` artmadı.
**Testler:** t31 + t07_t08, reports, memobot, t18, t26, t27, t04, t05, quality_contract, opt003_optfilters, opt0031_filters, strategy, backtest_ledger, proof_desk, opt0031_multileg_backtest: 231 geçti. `node --check` temiz. Tam paket koşulmadı.
**Açık.** UI tarayıcıda görülmedi; HTTP rotaları gerçek sunucuyla denenmedi; S11–S16 hash'i "bugünkü hali" olarak sabitlendi (eski sabit yoktu); geçersizleşen override yalnız sekmede uyarı + koşuda 400; T32: karşılaştırma, `matches_current_settings`, override→canlı kopya, "sonuç eski" uyarısı.
**T33 doğrulama kaydı (T31):** t31 geçmeli; her stratejinin iki sekmesi tarayıcıda açılıp dokunmadan dirty çıkmamalı; BT override kaydında canlı `strategy_settings.json` ve geçmiş JSONL değişmemeli; `has_override` / `backtest_override` doğru; Rapor özeti gerçek depoyla (12-05 snapshot'ı); override'lı koşuda `settings_source=BACKTEST_OVERRIDE`; `node --check`; tam paket.

## Yapılanların notu (06.12, 12. oturum — T32)

Yedek alınmadı, bot yeniden başlatılmadı, Demo'ya emir yok, backtest / grid / walk-forward koşulmadı. S01–S16 kaynakları, `chart_spec.py`, canlı ayarlar, `config.yaml`, `data\` değişmedi. İkinci motor yok: mevcut `engine.run_one` / `RunLedger` / `proof` / `multileg_bt` genişletildi.

**Yeni `backtest/opt004.py` (saf yardımcılar; çalışma zamanı kodunu çağırır, kopyalamaz).** Maliyet: `eff_slip_bps` = kayma + YARI spread (motorun mevcut kayma alanına bir kez; çift sayım yok), `cost_assumptions`. Sürümler: `strategy_versions` (kod + `config_version`), `run_config_hash` (dönem hariç), `run_meta` (H01/H04 modu, optfilters sürümü, veri dönemi, maliyet, `not_simulated`). `model_compat`: SM01–SM35 backtest modları yalnız DISABLED/OBSERVE_ONLY/SHADOW_SCORE (giriş etkilenmez; ablasyon `ENTRY_NOT_AFFECTED`). `universe_coverage` / `members_fn`: `memobot.market.universe_on` arşivi; yetmeyen gün `UNRATED` + neden. İşlem başına: `trail_methods.excursions` (MFE/MAE) + `cost_breakeven`; özetler: `profit_protection` (`daily.HIGH_MFE_R`), `cohorts` (`cohorts.MIN_SAMPLE`), `econ_whatif` (H04 `economic_observe`, SHADOW, engellemez), `ambiguity` (STOP_FIRST), `s18_split` (`s18_submode_report`).
**Bağlantılar.** `engine.py`: `bt_config` / `run_one` `eff_slip_bps`; `opt004_report` açıksa sonuca `opt004`. `ledger.py`: S18 alt-modu strateji planından (`plan.frozen.sub_mode`) okunur, işleme `sub_mode` yazılır (yoksa UNRATED). `proof.py`: açık filtre varsa `FABL` ablasyon + tümü kapalı baseline (filtre yoksa iş listesi aynı). `multileg_bt.py` 1.2.0: tarihsel üyelik (S19 üyelik yoksa rebalance reddi, S17 keşif atlanır; arşiv hiç yetmezse bugünkü liste + `TODAY_LIST_SURVIVORSHIP`, `strict_universe` ile ret), `group_id`, bacak maliyet/brüt dökümü, `recovery` (bacak stop → grup kapatma), `group_report` (maliyet kimliği). `backtest_service.py`: isteğe bağlı `spread_bps` / `include_spread` / `entry_fill` / `opt004_report`; run snapshot `opt004`; sonuç `opt004` (meta, evren, rapor, model uyumu, araçlar). `ui/index.html`: Spread, Giriş gecikmesi, OPT-004 raporu alanları, sonuçta "OPT-004 (T32)" paneli.
**Testler:** `tests/test_opt004_t32.py` (20): OFF paritesi, spread çift sayım, UNRATED (evren / MFE / başabaş / S18), S17/S19 grup, FABL, UI anahtarları, S01–S10 + chart_spec hash. Yeni + test_opt0031_multileg_backtest, backtest_ledger, proof_desk, opt003_proof_ext, t31, test_memobot, s19, opt003_multileg: 123 geçti. `node --check` temiz. Tam paket koşulmadı.
**Açık.** Kısmi TP (fill-aware dahil) aday mum motorunda YOK (`orchestrator._partial_tp` `demo_partial` ister) → `not_simulated`'de işaretli, açıksa sonuç kısmi TP içermez. S17/S19 ana motorda değil, `multileg_bt` ayrı 1h simülasyonu; recovery yalnız bacak-stop kapanışı (Demo `group_engine` kurtarma akışı simüle edilmiyor). Entry Guards backtestte canlı uygulanmıyor, yalnız Kanıt Masası "olsaydı" (DEFAULTS). Cohort: backtestte strateji başına tek anahtar. `s18` alt-modu eşleşmesi sinyal mumu ±3 bar (plan alan adı gerçek koşuyla doğrulanmadı). Model ablasyonu etkisiz (SM yalnız OBSERVE). Walk-forward/OOS = mevcut `by_period` + Kanıt Masası. override'lı koşu karşılaştırması, `matches_current_settings`, override→canlı kopyası yapılmadı. Tarihsel üyelik arşivi bugünden eskiye uzanmıyor → eski dönem UNRATED.
**T33 doğrulama kaydı (T32):** `test_opt004_t32.py` geçmeli; S01–S10 + chart_spec hash sabit; KÜÇÜK duman testi (kullanıcı): 2 sembol, 3 gün, S01, `opt004_report` açık → sonuçta `opt004.meta.config_hash`, `opt004.report` (breakeven rated/closed, excursions, cohorts), `universe.status`; spread 0 iken net/işlem sayısı bir önceki koşuyla aynı; spread>0 net düşer; `entry_fill=NEXT_BAR_CLOSE` giriş fiyatı değişir; S18 seçiliyse `s18.by_sub_mode`; S17/S19 `/api/backtest/multileg` sonucunda `universe.mode`, `groups`; Kanıt Masası açık filtreyle `FABL` kartı; canlı `strategy_settings.json` / `config.yaml` değişmedi; tam paket.
