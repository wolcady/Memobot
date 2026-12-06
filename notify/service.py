"""Telegram notification service (send-only).

Hooks (read-only taps, no behaviour change anywhere)
  * on_record(rec)  - every record the live pipeline already hands to the UI (pipeline.listener):
                      strategy, coordinator, orchestrator, risk and execution records (PAPER flow);
  * on_testnet(rec) - records of the TESTNET/DEMO executor (binance_link/testnet_exec.py);
  * on_records(recs)- records returned to an API call (kill-switch, manual close).
  These only classify and append to an in-memory queue: no I/O, no waiting, exceptions swallowed.

Sending (async task, own loop)
  * one message at a time, >= 1.1 s apart (Telegram per-chat limit), HTTP in a worker thread;
  * retry: network / 5xx -> 5, 15, 45, 120, 300 s (max 6 attempts); 429 -> Retry-After from Telegram;
    400 / 401 / 403 / 404 -> no retry (configuration problem, shown in the UI);
  * idempotent: an event id is queued once; ids already SENT are loaded from data/notify.db at start;
  * data-quality changes are merged: one message per 60 s window, a recovery message when they clear;
  * records older than 30 minutes are not sent (restart replay);
  * the bot never reads commands: getUpdates is used only on request, for chat discovery;
  * decision charts (settings "charts"): signal / risk reject / opened / verified stop change / closed messages
    are sent as a photo with the text as caption.  The image is drawn in the worker thread from RECORDED data
    only (chart_source -> decision snapshot, the position record of that moment, stored closed candles up to
    the event); a chart that cannot be drawn falls back to the text message and the error is counted - it
    never delays or changes a decision, an order, a stop or a close.
"""
from __future__ import annotations

import asyncio
import copy
import json
import os
import time
from collections import OrderedDict, deque

from . import messages as MSG
from .secret import TokenStore
from .telegram import TOKEN_RE, TelegramClient, TelegramError

RETRY_S = (5, 15, 45, 120, 300)
MAX_ATTEMPTS = 6
MIN_GAP_S = 1.1
STALE_MS = 30 * 60_000
DATA_COOLDOWN_MS = 30 * 60_000           # at most one data-problem message per symbol per 30 min
DATA_WINDOW_MS = 60_000
QUEUE_MAX = 500


def now_ms() -> int:
    return int(time.time() * 1000)


DEFAULT_SETTINGS = {
    "enabled": False, "chat_id": None, "chat_label": None, "detail": "FULL",
    "categories": {k: v[1] for k, v in MSG.CATEGORIES.items()},
    "modes": {"BINANCE_DEMO": True, "PAPER": True, "TESTNET": True, "LIVE": True},
    "daily_summary_time": "21:00",
    "charts": True,
}


class NotifyService:
    def __init__(self, data_dir=None, token_store=None, store=None, transport=None, clock=now_ms, sleep=None):
        self.dir = data_dir
        self.clock = clock
        self.transport = transport
        self.tokens = token_store or TokenStore(os.path.join(data_dir, "secrets") if data_dir else None)
        self.path = os.path.join(data_dir, "notify_settings.json") if data_dir else None
        self.store = store
        if self.store is None and data_dir:
            from strategy_agent.store import StrategyStore
            self.store = StrategyStore(os.path.join(data_dir, "notify.db"))
        self.settings = copy.deepcopy(DEFAULT_SETTINGS)
        self.load_error = None
        self._load()
        self.queue: deque = deque()
        self.seen: OrderedDict = OrderedDict()
        self.history: deque = deque(maxlen=60)
        self.ctx = {"orders": {}, "fills": {}}
        self.dq = {"bad": {}, "pending_bad": {}, "pending_ok": {}, "window_start": None, "last_bad_sent": {},
                   "notified": set(), "suppressed": 0}
        self.status = {"connection": "NOT_CONFIGURED", "bot": None, "last_ok_ms": None, "last_sent_ms": None,
                       "last_error": None, "last_error_ms": None, "last_test_ms": None, "dropped": 0, "skipped_stale": 0}
        self.counters = {"queued": 0, "sent": 0, "failed": 0, "retried": 0, "charts_sent": 0, "chart_errors": 0}
        self.chart_source = None                     # set by the app: spec -> render context (recorded data only)
        self.chart_status = {"last_error": None, "last_error_ms": None, "last_ok_ms": None}
        self.daily = {"day": None, "sent_for": None, "counts": {}}
        self.wake = None
        self.last_send = 0.0
        self.sleep = sleep or asyncio.sleep
        self._restore()

    # ------------------------------------------------------------------ settings
    def _load(self):
        if not self.path or not os.path.exists(self.path):
            return
        try:
            with open(self.path, encoding="utf-8") as fh:
                d = json.load(fh)
            s = copy.deepcopy(DEFAULT_SETTINGS)
            s.update({k: d[k] for k in ("enabled", "chat_id", "chat_label", "detail", "daily_summary_time") if k in d})
            if isinstance(d.get("charts"), bool):
                s["charts"] = d["charts"]
            s["categories"].update({k: bool(v) for k, v in (d.get("categories") or {}).items() if k in MSG.CATEGORIES})
            s["modes"].update({k: bool(v) for k, v in (d.get("modes") or {}).items() if k in MSG.MODES})
            self.settings = s
        except (OSError, ValueError) as e:
            self.load_error = f"bildirim ayarları okunamadı: {type(e).__name__}"

    def _save(self):
        if not self.path:
            return
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(self.settings, fh, ensure_ascii=False, indent=1)        # never contains the token
        os.replace(tmp, self.path)

    def update_settings(self, body) -> tuple[int, dict]:
        if not isinstance(body, dict):
            return 400, {"error": "JSON nesnesi bekleniyor"}
        s = copy.deepcopy(self.settings)
        err = []
        if "enabled" in body:
            if not isinstance(body["enabled"], bool):
                err.append("enabled true/false olmalı")
            else:
                s["enabled"] = body["enabled"]
        if "chat_id" in body:
            c = body["chat_id"]
            if c in (None, ""):
                s["chat_id"], s["chat_label"] = None, None
            elif isinstance(c, (int, str)) and str(c).lstrip("-").isdigit() and len(str(c)) <= 20:
                s["chat_id"], s["chat_label"] = int(c), str(body.get("chat_label") or "elle girildi")[:80]
            else:
                err.append("chat_id bir sayı olmalı (ör. 123456789)")
        if "charts" in body:
            if not isinstance(body["charts"], bool):
                err.append("charts true/false olmalı")
            else:
                s["charts"] = body["charts"]
        if "detail" in body:
            if body["detail"] not in ("FULL", "SHORT"):
                err.append("detail FULL veya SHORT olmalı")
            else:
                s["detail"] = body["detail"]
        for key, allowed in (("categories", MSG.CATEGORIES), ("modes", MSG.MODES)):
            if key in body:
                v = body[key]
                if not isinstance(v, dict) or any(k not in allowed or not isinstance(x, bool) for k, x in v.items()):
                    err.append(f"{key}: bilinmeyen anahtar veya true/false olmayan değer")
                else:
                    s[key].update(v)
        if "daily_summary_time" in body:
            t = str(body["daily_summary_time"])
            if len(t) != 5 or t[2] != ":" or not (t[:2].isdigit() and t[3:].isdigit()) or int(t[:2]) > 23 or int(t[3:]) > 59:
                err.append("günlük özet saati SS:DD olmalı")
            else:
                s["daily_summary_time"] = t
        if s["enabled"] and (not self.tokens.info()["stored"] or s["chat_id"] is None):
            err.append("bildirimleri açmak için önce token ve sohbet (chat ID) gerekli")
        if err:
            return 400, {"error": "; ".join(err)}
        self.settings = s
        self._save()
        return 200, {"ok": True, "settings": copy.deepcopy(s)}

    # ------------------------------------------------------------------ token
    def save_token(self, body) -> tuple[int, dict]:
        tok = str((body or {}).get("token") or "").strip()
        if not TOKEN_RE.match(tok):
            return 400, {"error": "token biçimi geçersiz (BotFather'ın verdiği 123456789:ABC… biçiminde olmalı)"}
        try:
            info = self.tokens.save(tok)
        except Exception as e:                         # noqa: BLE001 - message never contains the token
            return 409, {"error": f"token kaydedilemedi: {str(e).replace(tok, '***')[:300]}"}
        self.status.update(connection="UNVERIFIED", bot=None, last_error=None)
        return 200, {"ok": True, "token": info, "note": "Token şifreli kaydedildi. 'Bağlantıyı Test Et' ile doğrulayın."}

    def delete_token(self) -> tuple[int, dict]:
        done = self.tokens.delete()
        self.settings["enabled"] = False
        self._save()
        self.status.update(connection="NOT_CONFIGURED", bot=None)
        return 200, {"ok": True, "deleted": done}

    def _client(self):
        try:
            tok = self.tokens.load()
        except Exception as e:                         # noqa: BLE001
            raise TelegramError("BAD_RESPONSE", f"token çözülemedi: {type(e).__name__}") from None
        if not tok:
            raise TelegramError("NOT_CONFIGURED", "token kayıtlı değil")
        return TelegramClient(tok, self.transport)

    # ------------------------------------------------------------------ blocking calls (run in a worker thread)
    def test_connection(self) -> tuple[int, dict]:
        """getMe; then, if a chat is chosen, a test message.  Never reports success that did not happen."""
        t = self.clock()
        self.status["last_test_ms"] = t
        try:
            cl = self._client()
            me = cl.get_me()
            self.status.update(bot={"username": me.get("username"), "id": me.get("id"), "name": me.get("first_name")})
        except TelegramError as e:
            self._fail(e, t)
            return 200, {"ok": False, "step": "token", "error": str(e), "kind": e.kind}
        out = {"ok": True, "token_valid": True, "bot": self.status["bot"], "message_sent": False}
        if self.settings["chat_id"] is None:
            self.status.update(connection="TOKEN_OK_NO_CHAT", last_error=None)
            out["note"] = "Token geçerli. Test mesajı için önce sohbeti bulun veya chat ID girin."
            return 200, out
        try:
            cl.send(self.settings["chat_id"], "✅ Memobot Telegram bağlantısı başarılı.\nBu bot yalnızca bildirim gönderir; "
                                              "Telegram'dan komut almaz.")
        except TelegramError as e:
            self._fail(e, t)
            return 200, {**out, "ok": False, "step": "send", "error": str(e), "kind": e.kind}
        self.status.update(connection="OK", last_ok_ms=t, last_sent_ms=t, last_error=None)
        out["message_sent"] = True
        return 200, out

    def find_chats(self) -> tuple[int, dict]:
        """Webhook first: when one is set, getUpdates would conflict -> nothing is changed, manual entry offered.
        Otherwise only PRIVATE chats that wrote to the bot are listed; the user picks one explicitly."""
        try:
            cl = self._client()
            wh = cl.webhook_info() or {}
        except TelegramError as e:
            return 200, {"ok": False, "error": str(e), "kind": e.kind}
        if wh.get("url"):
            return 200, {"ok": False, "webhook": True,
                         "error": "Bu botta bir webhook tanımlı (adres gösterilmez). getUpdates ile çakışacağı için sohbet "
                                  "otomatik aranmadı; webhook silinmedi veya değiştirilmedi. Chat ID'yi elle girin."}
        try:
            ups = cl.get_updates() or []
        except TelegramError as e:
            return 200, {"ok": False, "error": str(e), "kind": e.kind}
        chats, others = {}, 0
        for u in ups:
            msg = u.get("message") or {}
            ch = msg.get("chat") or {}
            if ch.get("type") != "private":
                if ch:
                    others += 1
                continue
            chats[ch["id"]] = {"chat_id": ch["id"], "name": " ".join(x for x in (ch.get("first_name"), ch.get("last_name")) if x),
                               "username": ch.get("username"), "last_text": str(msg.get("text") or "")[:40],
                               "date_ms": (msg.get("date") or 0) * 1000}
        return 200, {"ok": True, "webhook": False, "chats": list(chats.values()), "ignored_group_or_channel_updates": others,
                     "note": "Telegram'da botunuza /start gönderdikten sonra listede görünür. Kendi özel sohbetinizi seçin; "
                             "gruplar / kanallar listelenmez."}

    # ------------------------------------------------------------------ taps (fast, never raise)
    def on_record(self, rec):
        try:
            if isinstance(rec, dict) and rec.get("event_type") == "orchestrator_event" and rec.get("event") == "DATA_QUALITY_CHANGED":
                self._data_quality(rec)
                return
            self._count(rec)
            if self.settings["enabled"]:
                for n in MSG.classify(rec, self.ctx):
                    self._enqueue(n)
        except Exception:                                # noqa: BLE001 - a notification never breaks the flow
            pass

    def on_testnet(self, rec):
        try:
            if self.settings["enabled"]:
                for n in MSG.classify_testnet(rec):
                    self._enqueue(n)
        except Exception:                                # noqa: BLE001
            pass

    def on_records(self, recs):
        for r in recs or []:
            self.on_record(r)

    def _count(self, rec):
        et = (rec or {}).get("event_type")
        key = {"execution_position_event": (rec or {}).get("event"), "risk_decision": "risk:" + str((rec or {}).get("decision")),
               "execution_manual_close": "manual_close"}.get(et)
        if et == "strategy_evaluation":
            n = sum(1 for r in (rec.get("raw_technical_results") or {}).values()
                    if (r or {}).get("status") == "EVALUATED" and r.get("result") in ("LONG", "SHORT"))
            if n:
                self.daily["counts"]["signals"] = self.daily["counts"].get("signals", 0) + n
            return
        if key:
            self.daily["counts"][key] = self.daily["counts"].get(key, 0) + 1
        if et == "execution_position_event" and rec.get("event") == "CLOSED":
            p = rec.get("position") or {}
            g = p.get("gross_realized")
            if g is not None:
                net = g - (p.get("entry_fees") or 0) - (p.get("exit_fees") or 0)
                self.daily["counts"]["net_after_fees"] = self.daily["counts"].get("net_after_fees", 0.0) + net

    def _data_quality(self, rec):
        sym, to = rec.get("symbol"), rec.get("to")
        ok = to in ("READY", "DEGRADED")
        t = rec.get("at_ms") or self.clock()
        d = self.dq
        if not ok:
            d["pending_bad"][sym] = to
            d["pending_ok"].pop(sym, None)
        elif sym in d["bad"] or sym in d["pending_bad"]:
            d["pending_bad"].pop(sym, None)
            if sym in d["bad"]:
                d["pending_ok"][sym] = to
        if d["window_start"] is None:
            d["window_start"] = t

    def _flush_data(self, t):
        d = self.dq
        if d["window_start"] is None or t - d["window_start"] < DATA_WINDOW_MS:
            return
        d["window_start"] = None
        bad = {s: v for s, v in d["pending_bad"].items() if d["bad"].get(s) != v}
        okk = dict(d["pending_ok"])
        d["bad"].update(d["pending_bad"])
        for s in okk:
            d["bad"].pop(s, None)
        d["pending_bad"], d["pending_ok"] = {}, {}
        if not self.settings["enabled"]:
            return
        # no flooding: one "data problem" message per symbol per DATA_COOLDOWN_MS; a recovery message only for a
        # symbol whose problem was actually notified (flapping is visible in the UI incident log instead)
        keep = {}
        for s_, v in bad.items():
            if t - d["last_bad_sent"].get(s_, -10**15) < DATA_COOLDOWN_MS:
                d["suppressed"] += 1
                continue
            keep[s_] = v
            d["last_bad_sent"][s_] = t
            d["notified"].add(s_)
        bad = keep
        okk = {s_: v for s_, v in okk.items() if s_ in d["notified"]}
        for s_ in okk:
            d["notified"].discard(s_)
        if bad:
            self._enqueue(MSG.N(f"dq:bad:{t}", "data", "BINANCE_DEMO", f"VERİ SORUNU — {len(bad)} sembol",
                                [", ".join(f"{s} ({v})" for s, v in sorted(bad.items()))[:1500],
                                 "Bu sembollerde yeni giriş yapılmaz; açık pozisyonların stopları sürer.",
                                 "Tekrarlar 60 sn'lik pencerede birleştirilir; düzelince ayrıca bildirilir."], None, t))
        if okk:
            self._enqueue(MSG.N(f"dq:ok:{t}", "data", "BINANCE_DEMO", f"VERİ GERİ GELDİ — {len(okk)} sembol",
                                [", ".join(sorted(okk))[:1500]], None, t))

    guard_source = None                                # OPT-003: callable -> entry-guard block-start events

    def _guard_blocks(self, t):
        """One Telegram notice per entry-guard block START (risk category; deduplicated by the event id)."""
        if self.guard_source is None:
            return
        for e in list(self.guard_source() or []):
            if (e.get("until_ms") or 0) <= t:
                continue
            who = e.get("symbol") or e.get("scope") or "GLOBAL"
            who = "/".join(str(x) for x in who) if isinstance(who, (list, tuple)) else str(who)
            self._enqueue(MSG.N(f"guard:{e.get('rule')}:{who}:{e.get('at_ms')}", "risk", "BINANCE_DEMO",
                                f"GİRİŞ KORUMASI DEVREDE — {e.get('rule')} ({who})",
                                [f"Yeni girişler {MSG.ts(e.get('until_ms'))} saatine kadar engellendi.",
                                 "Açık pozisyonlar, stoplar ve çıkışlar etkilenmez."], None, e.get("at_ms")))

    def _enqueue(self, n):
        s = self.settings
        if not s["categories"].get(n["category"]) or not s["modes"].get(n["mode"]):
            return
        eid = n["event_id"]
        if eid in self.seen:
            return
        t = self.clock()
        if n.get("at_ms") is not None and t - n["at_ms"] > STALE_MS:
            self.status["skipped_stale"] += 1
            self._mark(eid)
            return
        self._mark(eid)
        if len(self.queue) >= QUEUE_MAX:
            self.queue.popleft()
            self.status["dropped"] += 1
        item = {"event_id": eid, "category": n["category"], "mode": n["mode"], "symbol": n.get("symbol"),
                "text": MSG.render(n, s["detail"]), "title": n["title"], "created_ms": t, "attempts": 0, "next_ms": t,
                "status": "QUEUED", "error": None}
        if n.get("chart") is not None:
            item["chart"] = n["chart"]
        self.queue.append(item)
        self.counters["queued"] += 1
        self._persist(item)
        self.history.appendleft(item)
        if self.wake is not None:
            self.wake.set()

    def _mark(self, eid):
        self.seen[eid] = True
        while len(self.seen) > 20000:
            self.seen.popitem(last=False)

    # ------------------------------------------------------------------ persistence (data/notify.db)
    def _persist(self, item):
        if self.store is None:
            return
        try:
            self.store.put("notification", {"record_id": f"{item['event_id']}:{item['status']}:{item['attempts']}",
                                            "ref_id": item["event_id"], "at_ms": self.clock(),
                                            **{k: item.get(k) for k in ("event_id", "category", "mode", "symbol", "title",
                                                                        "status", "attempts", "error", "text",
                                                                        "created_ms")}}, run_id="notify")
        except Exception:                                # noqa: BLE001 - visible via status, never blocks
            self.status["last_error"] = "bildirim kaydı veritabanına yazılamadı"

    def _restore(self):
        if self.store is None:
            return
        try:
            last = {}
            rank = {"QUEUED": 0, "RETRY": 1, "FAILED": 2, "SENT": 3}
            for r in sorted(self.store.get("notify", "notification", limit=5000),
                            key=lambda x: (x.get("at_ms") or 0, rank.get(x.get("status"), 0), x.get("attempts") or 0)):
                last[r.get("event_id")] = r
            t = self.clock()
            for eid, r in sorted(last.items(), key=lambda kv: -(kv[1].get("at_ms") or 0)):
                self._mark(eid)
                if r.get("status") in ("QUEUED", "RETRY") and r.get("text") and t - (r.get("created_ms") or 0) < STALE_MS:
                    self.queue.appendleft({k: r.get(k) for k in ("event_id", "category", "mode", "symbol", "title", "text",
                                                                 "created_ms", "attempts")} | {"next_ms": t, "status": "QUEUED",
                                                                                               "error": None})
                elif len(self.history) < 30 and r.get("status") in ("SENT", "FAILED"):
                    self.history.append({k: r.get(k) for k in ("event_id", "category", "mode", "symbol", "title", "status",
                                                               "attempts", "error", "created_ms")} | {"restored": True})
        except Exception:                                # noqa: BLE001
            pass

    def _fail(self, e, t):
        self.status.update(last_error=str(e), last_error_ms=t,
                           connection="ERROR" if e.kind in ("UNAUTHORIZED", "NOT_FOUND", "FORBIDDEN", "BAD_REQUEST",
                                                            "NOT_CONFIGURED") else self.status["connection"])

    # ------------------------------------------------------------------ sender
    async def run(self, stop):
        self.wake = asyncio.Event()
        while not stop.is_set():
            t = self.clock()
            try:
                self._flush_data(t)
                self._guard_blocks(t)
                self._daily(t)
                await self._send_due(stop)
            except Exception as e:                       # noqa: BLE001 - the loop never dies
                self.status["last_error"] = f"bildirim döngüsü: {type(e).__name__}"
            self.wake.clear()
            nxt = min([i["next_ms"] for i in self.queue] or [t + 5000])
            try:
                await asyncio.wait_for(self.wake.wait(), max(0.2, min(5.0, (nxt - self.clock()) / 1000)))
            except asyncio.TimeoutError:
                pass

    async def _send_due(self, stop):
        while self.queue and not stop.is_set():
            item = self.queue[0]
            t = self.clock()
            if item["next_ms"] > t:
                return
            if not self.settings["enabled"] or self.settings["chat_id"] is None:
                return
            gap = MIN_GAP_S - (time.monotonic() - self.last_send)
            if gap > 0:
                await self.sleep(gap)
            self.last_send = time.monotonic()
            item["attempts"] += 1
            try:
                cl = self._client()
                png = await asyncio.to_thread(self._chart_png, item) if self._charts_on(item) else None
                if png is not None:
                    await asyncio.to_thread(cl.send_photo, self.settings["chat_id"], png, item["text"])
                    self.counters["charts_sent"] += 1
                    item["chart_sent"] = True
                else:
                    await asyncio.to_thread(cl.send, self.settings["chat_id"], item["text"])
            except TelegramError as e:
                t = self.clock()
                self.status.update(last_error=str(e), last_error_ms=t)
                retry = e.kind in ("NETWORK", "SERVER", "RATE_LIMIT", "BAD_RESPONSE") and item["attempts"] < MAX_ATTEMPTS
                if retry:
                    wait = (e.retry_after if e.kind == "RATE_LIMIT" and e.retry_after else
                            RETRY_S[min(item["attempts"] - 1, len(RETRY_S) - 1)])
                    item.update(next_ms=t + int(wait * 1000) + 50, status="RETRY", error=str(e))
                    self.counters["retried"] += 1
                    self._persist(item)
                    if e.kind == "RATE_LIMIT":                  # whole queue waits as Telegram asked
                        for x in self.queue:
                            x["next_ms"] = max(x["next_ms"], item["next_ms"])
                    else:
                        self.queue.rotate(-1)                   # others are not held up by this one
                    return
                self.queue.popleft()
                item.pop("_png", None)
                item.pop("chart", None)
                item.update(status="FAILED", error=str(e))
                self.counters["failed"] += 1
                self._fail(e, t)
                self._persist(item)
                continue
            self.queue.popleft()
            item.pop("_png", None)                       # history keeps the text only
            item.pop("chart", None)
            t = self.clock()
            item.update(status="SENT", error=None, sent_ms=t)
            self.counters["sent"] += 1
            self.status.update(connection="OK", last_ok_ms=t, last_sent_ms=t)
            self._persist(item)

    # ------------------------------------------------------------------ decision charts
    def _charts_on(self, item):
        return bool(item.get("chart")) and self.settings.get("charts", True) and item.get("chart_failed") is None

    def _chart_png(self, item):
        """Worker thread.  Returns PNG bytes, or None -> text message (the reason is recorded, never hidden)."""
        if item.get("_png") is not None:                 # retry after a Telegram error: the SAME image
            return item["_png"]
        from . import chart as CH
        t = self.clock()
        try:
            if self.chart_source is None:
                raise CH.ChartUnavailable("grafik kaynağı bağlı değil")
            ctx = self.chart_source(item["chart"])
            png = CH.render(ctx)
        except Exception as e:                           # noqa: BLE001 - fallback to text, counted and shown
            msg = str(e) if isinstance(e, CH.ChartUnavailable) else f"grafik çizilemedi: {type(e).__name__}"
            item["chart_failed"] = msg[:200]
            self.counters["chart_errors"] += 1
            self.chart_status.update(last_error=f"{item.get('title')}: {msg}"[:300], last_error_ms=t)
            item["text"] = item["text"] + f"\n(Grafik yok: {msg[:120]})"
            return None
        item["_png"] = png
        self.chart_status["last_ok_ms"] = t
        return png

    def _daily(self, t):
        from datetime import datetime, timezone
        tz = MSG.TZ
        d = datetime.fromtimestamp(t / 1000, tz=timezone.utc)
        d = d.astimezone(tz) if tz else d
        day = d.strftime("%Y-%m-%d")
        if self.daily["day"] is None:                         # first check after start: no late summary today
            self.daily["day"] = day
            if d.strftime("%H:%M") >= self.settings["daily_summary_time"]:
                self.daily["sent_for"] = day
            return
        if self.daily["day"] != day:                          # new local day: counts start again
            self.daily["counts"] = {}
            self.daily["day"] = day
        if self.daily["sent_for"] == day or d.strftime("%H:%M") < self.settings["daily_summary_time"]:
            return
        self.daily["sent_for"] = day
        c = self.daily["counts"]
        net = c.get("net_after_fees")
        self._enqueue(MSG.N(f"daily:{day}", "daily_summary", "BINANCE_DEMO", f"GÜNLÜK ÖZET — {day}",
                            [f"Strateji sinyali: {c.get('signals', 0)} · Risk onayı: {c.get('risk:APPROVE', 0) + c.get('risk:APPROVE_REDUCED', 0)}"
                             f" · Risk reddi: {c.get('risk:REJECT', 0)}",
                             f"Pozisyon açıldı: {c.get('OPENED', 0)} · kapandı: {c.get('CLOSED', 0)} · manuel kapatma: {c.get('manual_close', 0)}",
                             f"Kapanan işlemler (ücret sonrası, funding hariç): {MSG.px(net) if net is not None else '—'} USDT",
                             "Sayımlar uygulama açıkken görülen kayıtlardan; uygulama kapalıyken olanlar dahil değildir."], None, t))

    # ------------------------------------------------------------------ view (never contains the token)
    def view(self):
        q = list(self.queue)
        return {"settings": copy.deepcopy(self.settings), "token": self.tokens.info(), "status": dict(self.status),
                "counters": dict(self.counters), "charts": dict(self.chart_status,
                                                                enabled=self.settings.get("charts", True),
                                                                source_connected=self.chart_source is not None),
                "queue": {"length": len(q), "retrying": sum(1 for x in q if x["status"] == "RETRY")},
                "history": [{k: x.get(k) for k in ("event_id", "category", "mode", "symbol", "title", "status", "attempts",
                                                    "error", "created_ms", "sent_ms", "chart_sent", "chart_failed")}
                            for x in list(self.history)[:40]],
                "categories": {k: v[0] for k, v in MSG.CATEGORIES.items()},
                "defaults": {"categories": {k: v[1] for k, v in MSG.CATEGORIES.items()}},
                "load_error": self.load_error,
                "rules": ["Yalnızca bildirim gönderir; Telegram'dan gelen mesajlar komut olarak işlenmez.",
                          "Telegram hatası strateji, risk, emir, stop veya kapatma akışını etkilemez (ayrı kuyruk).",
                          "LIVE modu kilitli: LIVE olayı oluşmaz."]}
