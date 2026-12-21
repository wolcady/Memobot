"""ReportService: zamanlayıcı (günlük rapor + kaçırılanları tamamlama), telemetri özetleri, e-posta gönderimi.

* Günlük rapor İstanbul günü bittikten sonra ayarlı saatte (varsayılan 00:05) oluşturulur.  Bot kapalıyken
  kaçırılan günler yeniden başlatmada tamamlanır (en fazla 7 gün geriye, modülün ilk çalıştığı günden önceye gitmez).
* Yeniden çalıştırma eski sürümü silmez, yeni sürüm ekler (aynı gün, v2, v3 ...).  Zamanlayıcı bir gün için
  rapor varsa yeniden üretmez.
* Ağır iş (rapor üretimi, SMTP) iş parçacığında çalışır; veri akışı, açık pozisyon yönetimi ve emirler beklemez.
* Gönderim tek seferliktir: gün için SENT kaydı varsa yeniden gönderilmez (kullanıcı açıkça "yeniden gönder"
  onayı vermedikçe).  Sunucunun mesajı alıp almadığı belirsiz kalan hata (UNCERTAIN) otomatik tekrarlanmaz.
  Giriş/bağlantı aşamasında kalan hata (hiçbir şey gönderilmedi) en fazla 3 kez otomatik denenir.
* Bu modül strateji, sinyal, emir, risk limiti veya açık pozisyonları DEĞİŞTİRMEZ; yalnızca okur.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import threading
import time
from datetime import date, datetime, timedelta

from . import daily as D
from . import diagnostic as G
from .mailer import MailError, mask_email, subject_for
from .redact import redact

_log = logging.getLogger("memobot.reports")
DEFAULTS = {"daily_time": "00:05", "email_enabled": False, "sender": "", "recipient": "", "attach_md": False,
            "attach_json": False, "telegram_notice": False, "auto_send": True}
TIME_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")
TELEMETRY_EVERY_MS = 600_000
ACCEPT_EVERY_MS = 300_000       # DATA-001 kabul ölçümleri diske (bot kapanırsa rapor aracı buradan okur)
ACCEPT_RETENTION_DAYS = 7
RETRY_BACKOFF_MS = (300_000, 900_000, 1_800_000)
CATCHUP_DAYS = 7
RETENTION_DAYS = 45            # minute counters / telemetry summaries / rate events (reports and incidents are kept)


def _now():
    return int(time.time() * 1000)


class ReportService:
    def __init__(self, ctx, store, mailer=None, perf_fn=None, notify=None, clock=_now):
        self.ctx, self.store, self.mailer, self.perf_fn, self.notify, self.clock = ctx, store, mailer, perf_fn, notify, clock
        self._gen_lock = threading.Lock()
        self._send_lock = threading.Lock()
        self._sending: set[str] = set()
        self.last_error = None
        self.last_telemetry_ms = None
        self.last_accept_ms = None
        self.running = None
        self._rej = (0, None)
        from data_agent.metrics import METRICS
        self.process_started_ms = int(METRICS.started * 1000)
        self.last_fast_ms = None
        self._stopping = False
        self._pruned = None
        if self.store.kv_get("first_seen_day") is None:
            self.store.kv_set("first_seen_day", D.local_day(self.clock()).isoformat())

    # ------------------------------------------------------------------ settings
    def settings(self) -> dict:
        s = {**DEFAULTS, **(self.store.kv_get("settings") or {})}
        return s

    def settings_view(self) -> dict:
        s = self.settings()
        last = self.store.sends(limit=1)
        return {"daily_time": s["daily_time"], "timezone": D.tz()[1], "email_enabled": s["email_enabled"],
                "sender_masked": mask_email(s["sender"]), "sender_set": bool(s["sender"]),
                "recipient_masked": mask_email(s["recipient"]), "recipient_set": bool(s["recipient"]),
                "subject_filter": "Memobot Günlük Strateji Raporu |",
                "subject_example": subject_for(D.local_day(self.clock() - 86_400_000).isoformat()),
                "attach_md": s["attach_md"], "attach_json": s["attach_json"], "telegram_notice": s["telegram_notice"],
                "auto_send": s["auto_send"], "app_password": self.mailer.info() if self.mailer else {"stored": False},
                "method": "Gmail SMTP + uygulama şifresi (ana parola kullanılmaz)",
                "last_send": last[0] if last else None, "last_test": self.store.kv_get("last_test")}

    def update_settings(self, body: dict) -> dict:
        s = self.settings()
        if "daily_time" in body:
            v = str(body["daily_time"]).strip()
            if not TIME_RE.match(v):
                raise ValueError("saat SS:DD biçiminde olmalı (ör. 00:05)")
            s["daily_time"] = v
        for k in ("email_enabled", "attach_md", "attach_json", "telegram_notice", "auto_send"):
            if k in body:
                s[k] = bool(body[k])
        for k in ("sender", "recipient"):
            if k in body and body[k] is not None:
                v = str(body[k]).strip()
                if v and not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", v):
                    raise ValueError(f"{k}: geçerli bir e-posta adresi değil")
                s[k] = v
        if body.get("app_password"):
            if self.mailer is None or self.mailer.keys is None:
                raise ValueError("şifreli depo yok")
            self.mailer.keys.save("MEMOBOT_GMAIL_APP_PASSWORD", str(body["app_password"]).replace(" ", ""))
        self.store.kv_set("settings", s)
        return self.settings_view()

    def forget_password(self) -> dict:
        if self.mailer is not None and self.mailer.keys is not None:
            self.mailer.keys.delete("MEMOBOT_GMAIL_APP_PASSWORD")
        return self.settings_view()

    # ------------------------------------------------------------------ generation
    def generate_daily(self, d: date, trigger="MANUAL") -> dict:
        with self._gen_lock:
            t = self.clock()
            body, md, snap, versions = D.build(self.ctx, d, t, self.perf_fn, eod=self.store.eod(d.isoformat()),
                                               eod_snap=self.store.eod_snapshot(d.isoformat()))
            body, snap = redact(body), redact(snap)
            md = D.render(body)                      # rendered from the redacted body
            from_ms, to_ms = D.day_bounds(d)
            rep = self.store.add("DAILY", d.isoformat(), from_ms=from_ms, to_ms=to_ms, title=subject_for(d.isoformat()),
                                 markdown=md, body=body, snapshot=snap, trigger=trigger, strategy_versions=versions)
            _log.info("REPORT_CREATED id=%s trigger=%s", rep["report_id"], trigger)
            return rep

    def generate_diagnostic(self, from_ms, to_ms, symbol=None, error_class=None) -> dict:
        t = self.clock()
        body, md = G.build(self.ctx, self.store, t, from_ms, to_ms, symbol, error_class)
        key = datetime.fromtimestamp(t / 1000, tz=D.tz()[0]).strftime("%Y-%m-%dT%H%M%S")
        return self.store.add("DIAGNOSTIC", key, from_ms=from_ms, to_ms=to_ms,
                              title="Claude için Tanılama Raporu", markdown=md, body=body,
                              filters={"symbol": symbol, "error_class": error_class}, trigger="MANUAL")

    def due_days(self, now_ms=None) -> list[date]:
        now_ms = self.clock() if now_ms is None else now_ms
        today = D.local_day(now_ms)
        hh, mm = map(int, self.settings()["daily_time"].split(":"))
        first = date.fromisoformat(self.store.kv_get("first_seen_day") or today.isoformat())
        out = []
        for k in range(CATCHUP_DAYS, 0, -1):
            d = today - timedelta(days=k)
            if d < first:
                continue
            due = D.day_bounds(d)[1] + (hh * 60 + mm) * 60_000
            if now_ms >= due and not self.store.has("DAILY", d.isoformat()):
                out.append(d)
        return out

    # ------------------------------------------------------------------ e-mail
    def send(self, report_id, trigger="MANUAL", confirm_resend=False) -> dict:
        rep = self.store.get(report_id)
        if rep is None:
            raise KeyError("rapor yok")
        if rep["kind"] != "DAILY":
            raise ValueError("yalnızca günlük rapor e-postayla gönderilir (tanılama raporu hiçbir yere gönderilmez)")
        s = self.settings()
        if self.mailer is None:
            raise ValueError("e-posta modülü yok")
        pk = rep["period_key"]
        with self._send_lock:
            prev = self.store.sent("DAILY", pk)
            if prev and not confirm_resend:
                return {"status": "ALREADY_SENT", "send": prev,
                        "message": "Bu günün raporu zaten gönderildi; yeniden göndermek için açık onay gerekir."}
            if any(x["status"] == "UNCERTAIN" for x in self.store.sends(pk)) and not confirm_resend:
                return {"status": "UNCERTAIN_PENDING",
                        "message": "Önceki gönderimin sunucuya ulaşıp ulaşmadığı belirsiz; Gmail 'Gönderilenler' klasörünü "
                                   "kontrol edip gerekirse açık onayla yeniden gönderin."}
            if pk in self._sending:
                return {"status": "IN_PROGRESS"}
            self._sending.add(pk)
        t = self.clock()
        n = len(self.store.sends(pk, limit=1000)) + 1
        rec = {"send_id": f"send-{pk}-{n}", "report_id": report_id, "kind": "DAILY", "period_key": pk,
               "recipient": mask_email(s["recipient"]), "subject": subject_for(pk), "status": "SENDING", "attempts": 1,
               "created_ms": t, "updated_ms": t, "sent_ms": None, "error": None, "trigger": trigger}
        self.store.put_send(rec)
        try:
            att = []
            if s["attach_md"]:
                att.append((f"memobot_gunluk_{pk}.md", rep["markdown"], "text/markdown"))
            if s["attach_json"]:
                att.append((f"memobot_gunluk_{pk}.json", json.dumps(rep["json"], ensure_ascii=False, indent=1), "application/json"))
            self.mailer.send(s["sender"], s["recipient"], subject_for(pk), rep["markdown"], att)
            rec.update(status="SENT", sent_ms=self.clock(), updated_ms=self.clock())
        except MailError as e:
            rec.update(status="UNCERTAIN" if e.stage == "SEND" else "FAILED", error=str(e), updated_ms=self.clock())
        except Exception as e:                                # noqa: BLE001
            rec.update(status="FAILED", error=f"{type(e).__name__}", updated_ms=self.clock())
        finally:
            self.store.put_send(rec)
            with self._send_lock:
                self._sending.discard(pk)
        _log.info("REPORT_EMAIL day=%s status=%s", pk, rec["status"])
        self._telegram(pk, rec)
        return {"status": rec["status"], "send": rec}

    def test_email(self) -> dict:
        s = self.settings()
        t = self.clock()
        try:
            self.mailer.test(s["sender"])
            r = {"ok": True, "at_ms": t, "message": "Gmail SMTP girişi başarılı (e-posta gönderilmedi)"}
        except MailError as e:
            r = {"ok": False, "at_ms": t, "message": str(e)}
        self.store.kv_set("last_test", r)
        return r

    def _telegram(self, pk, rec):
        if not self.settings()["telegram_notice"] or self.notify is None:
            return
        try:
            from notify import messages as MSG
            ok = rec["status"] == "SENT"
            self.notify._enqueue(MSG.N(f"report:{rec['send_id']}", "report", "BINANCE_DEMO",
                                       f"Günlük strateji raporu {pk}: " + ("e-posta gönderildi" if ok else "e-posta GÖNDERİLEMEDİ"),
                                       [] if ok else [str(rec.get("error") or "")[:200], "Raporlar sayfasından yeniden deneyin."],
                                       None, self.clock()))
        except Exception:                                      # noqa: BLE001 - notice is optional
            pass

    def _retry_failed(self):
        t = self.clock()
        s = self.settings()
        if not (s["email_enabled"] and s["auto_send"]):
            return
        for x in self.store.sends(limit=50):
            if x["status"] != "FAILED" or x["kind"] != "DAILY" or x["trigger"] == "MANUAL":
                continue
            if self.store.sent("DAILY", x["period_key"]):
                continue
            hist = [y for y in self.store.sends(x["period_key"], limit=100) if y["trigger"] != "MANUAL"]
            if len(hist) >= len(RETRY_BACKOFF_MS) or any(y["status"] in ("UNCERTAIN", "SENDING") for y in hist):
                continue
            if hist and t - max(y["updated_ms"] or 0 for y in hist) < RETRY_BACKOFF_MS[len(hist) - 1]:
                continue
            latest = self.store.latest("DAILY", x["period_key"])
            if latest:
                self.send(latest["report_id"], trigger="AUTO_RETRY")

    # ------------------------------------------------------------------ loop
    def tick_telemetry(self, t=None):
        t = self.clock() if t is None else t
        snap = G.telemetry_snapshot(self.ctx, t)
        if snap is not None:
            snap["process_started_ms"] = self.process_started_ms
            self.store.put_telemetry(t, snap)
            self.last_telemetry_ms = t
        return snap

    def tick_accept(self, t=None):
        """DATA-001 kabul ölçümleri (gecikme, mutabakat, bellek, işçiler, saat) 5 dk'da bir ve kapanışta diske."""
        t = self.clock() if t is None else t
        self.last_accept_ms = t
        try:
            snap = G.acceptance_snapshot(self.ctx, t)
        except Exception as e:                           # noqa: BLE001 - raporlar botu durdurmaz
            _log.warning("REPORT_ACCEPT_SNAPSHOT_ERROR %s: %s", type(e).__name__, str(e)[:200])
            return None
        self.store.put_accept(t, self.process_started_ms, snap)
        return snap

    def counters_now(self) -> dict:
        """Small, cheap: process counters + WebSocket totals (no per-symbol health)."""
        from data_agent.metrics import METRICS
        c = METRICS.view()["counters"]
        eng = getattr(self.ctx, "engine", None)
        cs = dict(getattr(eng, "conn_state", None) or {})
        return {"rest_requests": c.get("rest.requests", 0), "rest_retries": c.get("rest.retries", 0),
                "http_429": c.get("rest.http_429", 0), "http_418": c.get("rest.http_418", 0),
                "http_5xx": c.get("rest.http_5xx", 0), "network_errors": c.get("rest.network_errors", 0),
                "errors_by_class": {k[len("rest.errors."):]: v for k, v in c.items() if k.startswith("rest.errors.")},
                "ws_reconnects": sum((x or {}).get("reconnects") or 0 for x in cs.values()),
                "ws_connects": sum(v for k, v in c.items() if k.startswith("ws.conn.") and k.endswith(".connects")),
                "ws_disconnects": sum(v for k, v in c.items() if k.startswith("ws.conn.") and k.endswith(".disconnects")),
                "loop_stalls": c.get("ticker.stall_skips", 0), "loop_lag_over_500ms": c.get("loop.lag_over_500ms", 0),
                "msgs_by_conn": dict(getattr(getattr(self.ctx, "runner", None), "msg_count", None) or {}),
                "ingest_enqueued": getattr(getattr(getattr(self.ctx, "runner", None), "ingest", None), "put_count", None),
                "ingest_full_events": getattr(getattr(getattr(self.ctx, "runner", None), "ingest", None), "full_events", None)}

    def tick_fast(self, t=None, final=False):
        """Every minute (and once more at shutdown): counters, data incidents and rate-limit / 5xx events go to
        disk, so a restart loses at most one minute and nothing that was already recorded."""
        t = self.clock() if t is None else t
        self.store.put_counters(t, self.process_started_ms, self.counters_now(), final=final)
        eng = getattr(self.ctx, "engine", None)
        if eng is not None and hasattr(eng, "incidents_view"):
            self.store.upsert_incidents(eng.incidents_view(t, limit=eng.INCIDENTS_MAX if hasattr(eng, "INCIDENTS_MAX") else 300),
                                        self.process_started_ms, t)
        ev = []
        runner = getattr(self.ctx, "runner", None)
        for rc in (getattr(runner, "rest", None), getattr(getattr(self.ctx, "market", None), "rest", None)):
            if rc is not None and getattr(rc, "rate_events", None) is not None:
                ev += [x for x in list(rc.rate_events) if x.get("at_ms") is not None]
        if ev:
            self.store.put_rate_events(redact(ev))
        stl = list(getattr(runner, "stalls", None) or [])
        if stl:
            self.store.put_stalls(stl)
        self.last_fast_ms = t

    def tick_eod(self, t=None):
        """End-of-day open positions / unrealized PnL (Binance Demo positionRisk as last read by the ledger).
        Taken in the last 2 minutes of the Istanbul day; if the bot was running at 00:00-00:10 but missed it, the
        first reading after midnight is stored for the previous day and labelled as such.  Never reconstructed."""
        t = self.clock() if t is None else t
        link = getattr(self.ctx, "link", None)
        lg = getattr(link, "ledger", None) if link is not None else None
        if lg is None:
            return None
        z = D.tz()[0]
        now = datetime.fromtimestamp(t / 1000, tz=z)
        if now.hour == 23 and now.minute >= 58:
            day, label = now.date(), "gün sonu okuması (23:58–24:00)"
        elif now.hour == 0 and now.minute < 10:
            day, label = now.date() - timedelta(days=1), "gece yarısından sonraki ilk okuma (00:00–00:10)"
        else:
            return None
        if self.store.eod(day.isoformat()) is not None:
            return None
        pos = [dict(p) for p in list(getattr(lg, "positions", None) or [])]
        pms = getattr(lg, "positions_ms", None)
        vals = [p.get("unrealized_pnl") for p in pos]
        src = "Binance Demo positionRisk (işlem defterinin son okuması)"
        body = {"label": label, "positions": pos, "count": len(pos), "positions_error": getattr(lg, "positions_error", None),
                "unrealized_pnl_usdt": (sum(vals) if all(v is not None for v in vals) else None) if pms is not None else None,
                "source": src}
        self.store.put_eod(day.isoformat(), t, pms, body)
        try:                                        # T08: immutable, hashed end-of-day record (display only)
            from . import eod_snapshot as ES
            self.store.put_eod_snapshot(day.isoformat(), ES.build(
                day=day.isoformat(), label=label, taken_ms=t, positions=pos, positions_ms=pms,
                positions_error=getattr(lg, "positions_error", None), account=getattr(lg, "account", None),
                source=src + " + /fapi/v3/account"))
        except Exception as e:                      # noqa: BLE001 - a report record never takes the bot down
            _log.warning("EOD_SNAPSHOT_FAILED day=%s error=%s: %s", day.isoformat(), type(e).__name__, e)
        return body

    def _backfill_runs(self):
        st = getattr(getattr(self.ctx, "orchestrator", None), "store", None)
        if st is None or getattr(st, "db", None) is None or self.store.kv_get("runs_at_ms_backfilled"):
            return
        from strategy_agent.store import backfill_run_at_ms
        n = backfill_run_at_ms(st, stop=lambda: self._stopping)
        if not self._stopping:
            self.store.kv_set("runs_at_ms_backfilled", {"rows": n, "at_ms": self.clock()})

    async def run(self, stop: asyncio.Event | None = None):
        n = self.store.close_orphan_incidents(self.process_started_ms, self.clock())
        if n:
            _log.info("REPORT_INCIDENTS_CLOSED_FROM_PREVIOUS_PROCESS n=%s", n)
        bf = asyncio.create_task(asyncio.to_thread(self._backfill_runs))
        try:
            await self._wait(stop, 30)                   # let start-up / warm-up finish first
            while stop is None or not stop.is_set():
                try:
                    t = self.clock()
                    self.tick_fast(t)
                    self.tick_eod(t)
                    if self.last_telemetry_ms is None or t - self.last_telemetry_ms >= TELEMETRY_EVERY_MS:
                        self.tick_telemetry(t)          # on the loop (reads the same in-memory view the UI reads)
                    if self.last_accept_ms is None or t - self.last_accept_ms >= ACCEPT_EVERY_MS:
                        self.tick_accept(t)
                    if self._pruned != D.local_day(t):
                        self.store.prune(t - RETENTION_DAYS * 86_400_000, t - ACCEPT_RETENTION_DAYS * 86_400_000)
                        self._pruned = D.local_day(t)
                    for d in self.due_days(t):
                        self.running = d.isoformat()
                        rep = await asyncio.to_thread(self.generate_daily, d, "SCHEDULED" if d == D.local_day(t) - timedelta(days=1) else "CATCH_UP")
                        s = self.settings()
                        if s["email_enabled"] and s["auto_send"]:
                            await asyncio.to_thread(self.send, rep["report_id"], "SCHEDULED")
                        self.running = None
                    await asyncio.to_thread(self._retry_failed)
                    if self._rej[1] is None or t - self._rej[0] >= self.REJ_EVERY_MS:
                        await asyncio.to_thread(self.refresh_rejected)
                    self.last_error = None
                except Exception as e:                  # noqa: BLE001 - reports never take the bot down
                    self.running = None
                    self.last_error = f"{type(e).__name__}: {str(e)[:200]}"
                    _log.warning("REPORT_LOOP_ERROR %s", self.last_error)
                await self._wait(stop, 60)
        finally:
            self._stopping = True
            try:
                self.tick_fast(final=True)               # last counters / incidents before the process ends
                self.tick_accept()
            except Exception:                            # noqa: BLE001
                pass
            if not bf.done():
                bf.cancel()

    @staticmethod
    async def _wait(stop, s):
        if stop is None:
            await asyncio.sleep(s)
            return
        try:
            await asyncio.wait_for(stop.wait(), timeout=s)
        except asyncio.TimeoutError:
            pass

    # ------------------------------------------------------------------ views
    REJ_EVERY_MS = 1_800_000

    def refresh_rejected(self) -> dict | None:
        """Per strategy: runs where the orchestrator SELECTED it and risk / blockers rejected it (all time).  A full
        scan, so it runs only in a worker thread on a read-only connection (never on the event loop)."""
        st = getattr(getattr(self.ctx, "orchestrator", None), "store", None)
        if st is None or getattr(st, "db", None) is None:
            return None
        rows = st.read_query(
            "SELECT json_extract(body,'$.coordinator.strategy_id'), json_extract(body,'$.outcome'), COUNT(*) FROM records "
            "WHERE kind='run' AND json_extract(body,'$.counts.raw_candidates')>0 GROUP BY 1,2")
        out = {}
        for sid, oc, n in rows:
            if sid:
                out.setdefault(sid, {})[oc or "?"] = n
        self._rej = (self.clock(), out)
        return out

    def rejected_counts(self) -> dict | None:
        """Cached value only (None until the first background count finished) - cheap, safe on the event loop."""
        return self._rej[1]

    def eod_history(self, limit=14) -> dict:
        """T31: last N frozen end-of-day records, each through eod_snapshot.report_view (no position list).
        Read-only; an unreadable store gives UNRATED + EOD_HISTORY_NOT_READ, never an empty 'OK'."""
        from . import eod_snapshot as ES
        try:
            rows = self.store.eod_snapshots(limit)
        except Exception:
            return {"status": "UNRATED", "reasons": ["EOD_HISTORY_NOT_READ"], "rows": []}
        out = []
        for day, snap in rows:
            v = ES.report_view(snap)
            if v.get("day") is None:
                v["day"] = day
            out.append(v)
        return {"status": "OK" if out else "UNRATED",
                "reasons": [] if out else ["NO_EOD_SNAPSHOT_YET"], "rows": out}

    def view(self) -> dict:
        today = D.local_day(self.clock())
        return {"eod_history": self.eod_history(14),"now_ms": self.clock(), "timezone": D.tz()[1], "settings": self.settings_view(),
                "daily": self.store.list("DAILY", 40), "diagnostic": self.store.list("DIAGNOSTIC", 20),
                "sends": self.store.sends(limit=30), "due": [d.isoformat() for d in self.due_days()],
                "running": self.running, "last_error": self.last_error, "last_telemetry_ms": self.last_telemetry_ms,
                "last_counters_ms": self.last_fast_ms, "runs_index_backfill": self.store.kv_get("runs_at_ms_backfilled"),
                "yesterday": (today - timedelta(days=1)).isoformat(), "error_classes": list(G.ERROR_CLASSES),
                "schema_version": self.store.schema_version}
