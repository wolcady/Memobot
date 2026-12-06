"""Telegram notifications: a FAKE Telegram API (no network), synthetic records.  The token below is a made-up
fixture string, not a real bot token."""
import asyncio
import json
import os

from notify import messages as MSG
from notify.secret import TokenStore
from notify.service import NotifyService
from notify.telegram import TelegramClient, scrub

TOKEN = "123456789:" + "A" * 35                        # TEST FIXTURE (not a real token)
T0 = 1_790_000_000_000


class XorBackend:
    """Test-only reversible 'encryption' standing in for DPAPI / AES-GCM."""
    name = "TEST_BACKEND"

    def encrypt(self, data, env):
        return bytes(b ^ 0x5A for b in data)

    def decrypt(self, data, env):
        return bytes(b ^ 0x5A for b in data)


class FakeTG:
    def __init__(self):
        self.calls, self.fail, self.webhook, self.updates = [], [], "", []

    def __call__(self, url, body, timeout):
        assert url.startswith("https://api.telegram.org/bot") and TOKEN in url
        method = url.rsplit("/", 1)[1]
        p = json.loads(body.decode())
        self.calls.append((method, p))
        if self.fail:
            f = self.fail.pop(0)
            if f == "net":
                raise OSError(f"connection reset while calling {url}")         # URL (with token) in the message
            return f[0], json.dumps(f[1])
        if method == "getMe":
            return 200, json.dumps({"ok": True, "result": {"id": 1, "username": "memo_test_bot", "first_name": "Memo"}})
        if method == "getWebhookInfo":
            return 200, json.dumps({"ok": True, "result": {"url": self.webhook}})
        if method == "getUpdates":
            return 200, json.dumps({"ok": True, "result": self.updates})
        if method == "sendMessage":
            return 200, json.dumps({"ok": True, "result": {"message_id": len(self.calls)}})
        return 404, json.dumps({"ok": False, "error_code": 404, "description": "Not Found"})


def svc(tmp_path, fake=None, clock=None):
    ts = TokenStore(str(tmp_path / "secrets"), backend=XorBackend(), reason=None, environ={})
    clk = clock or {"t": T0}
    s = NotifyService(str(tmp_path), token_store=ts, transport=fake or FakeTG(), clock=lambda: clk["t"],
                      sleep=lambda s: asyncio.sleep(0))
    return s, clk


def ready(s):
    assert s.save_token({"token": TOKEN})[0] == 200
    assert s.update_settings({"chat_id": 4242, "chat_label": "me", "enabled": True})[0] == 200


# ------------------------------------------------------------------ token safety
def test_token_encrypted_masked_never_returned_and_env_fallback(tmp_path):
    s, _ = svc(tmp_path)
    assert s.save_token({"token": "not-a-token"})[0] == 400
    code, r = s.save_token({"token": TOKEN})
    assert code == 200 and TOKEN not in json.dumps(r) and r["token"]["masked"].startswith("123")
    for root, _, files in os.walk(tmp_path):                 # nowhere on disk in plain text
        for f in files:
            with open(os.path.join(root, f), "rb") as fh:
                assert TOKEN.encode() not in fh.read(), f
    assert TOKEN not in json.dumps(s.view(), default=str)
    assert s.tokens.load() == TOKEN
    env = TokenStore(None, environ={"MEMOBOT_TELEGRAM_TOKEN": TOKEN})
    assert env.load() == TOKEN and env.info()["source"] == "ENV_VAR" and TOKEN not in json.dumps(env.info())
    assert s.delete_token()[1]["deleted"] and s.tokens.info()["stored"] is False and s.settings["enabled"] is False


def test_client_errors_never_contain_the_token():
    fake = FakeTG()
    fake.fail = ["net", (401, {"ok": False, "error_code": 401, "description": f"Unauthorized bot{TOKEN}"})]
    cl = TelegramClient(TOKEN, fake)
    for _ in range(2):
        try:
            cl.get_me()
            raise AssertionError("must fail")
        except Exception as e:                       # noqa: BLE001
            assert TOKEN not in str(e)
    assert scrub(f"https://api.telegram.org/bot{TOKEN}/sendMessage", None) == "https://api.telegram.org/bot***/sendMessage"


# ------------------------------------------------------------------ connection test / chat discovery
def test_connection_test_reports_only_what_happened(tmp_path):
    fake = FakeTG()
    s, _ = svc(tmp_path, fake)
    code, r = s.test_connection()
    assert r["ok"] is False and s.status["connection"] != "OK"                   # no token: not "successful"
    s.save_token({"token": TOKEN})
    code, r = s.test_connection()
    assert r["ok"] and r["message_sent"] is False and s.status["connection"] == "TOKEN_OK_NO_CHAT"
    s.update_settings({"chat_id": 4242})
    code, r = s.test_connection()
    assert r["ok"] and r["message_sent"] and s.status["connection"] == "OK"
    assert fake.calls[-1][0] == "sendMessage" and "Memobot Telegram bağlantısı başarılı" in fake.calls[-1][1]["text"]
    fake.fail = [(403, {"ok": False, "error_code": 403, "description": "Forbidden: bot was blocked by the user"})]
    s2, _ = svc(tmp_path, fake)
    code, r = s2.test_connection()
    assert r["ok"] is False and r["step"] in ("token", "send") and TOKEN not in json.dumps(r)


def test_find_chats_respects_webhook_and_lists_only_private_chats(tmp_path):
    fake = FakeTG()
    s, _ = svc(tmp_path, fake)
    s.save_token({"token": TOKEN})
    fake.webhook = "https://example.invalid/hook"
    code, r = s.find_chats()
    assert r["ok"] is False and r["webhook"] and "example.invalid" not in json.dumps(r)
    assert not any(c[0] == "getUpdates" for c in fake.calls) and not any(c[0] in ("deleteWebhook", "setWebhook") for c in fake.calls)
    fake.webhook = ""
    fake.updates = [{"update_id": 1, "message": {"date": 1, "text": "/start", "chat": {"id": 77, "type": "private", "first_name": "Ali"}}},
                    {"update_id": 2, "message": {"date": 2, "text": "hi", "chat": {"id": -100, "type": "group", "title": "g"}}}]
    code, r = s.find_chats()
    assert r["ok"] and [c["chat_id"] for c in r["chats"]] == [77] and r["ignored_group_or_channel_updates"] == 1
    assert s.settings["chat_id"] is None                                       # nothing chosen automatically
    calls = [c for c in fake.calls if c[0] == "getUpdates"]
    assert "offset" not in calls[-1][1]                                        # updates read, never confirmed / processed


# ------------------------------------------------------------------ messages
def test_signal_order_sent_and_fill_are_distinct_messages_and_score_is_the_coordinators():
    ctx = {"orders": {}, "fills": {}}
    ev = {"event_type": "strategy_evaluation", "evaluation_id": "e1", "symbol": "BTCUSDT", "at_ms": T0, "bar_close_ms": T0,
          "raw_technical_results": {"S02_EMA_TREND": {"status": "EVALUATED", "result": "LONG", "timeframe": "15m",
                                                      "plan": {"entry_ref": 100.0, "stop": 98.0, "target_r": 2.0}},
                                    "S04_DONCHIAN": {"status": "PAUSED", "result": "SHORT"}}}
    n = MSG.classify(ev, ctx)
    assert len(n) == 1 and "SİNYAL OLUŞTU" in n[0]["title"] and "emir değildir" in n[0]["title"]
    co = {"event_type": "coordinator_decision", "decision_id": "d1", "symbol": "BTCUSDT", "at_ms": T0, "decision_status": "SELECTED",
          "strategy_id": "S02_EMA_TREND", "strategy_quality_score": 63.25, "selected": {"direction": "LONG"},
          "explanation": "tek sinyal", "decision_timestamp": T0}
    txt = MSG.render(MSG.classify(co, ctx)[0])
    assert "63.2" in txt and "olasılığı değildir" in txt
    cr = {"event_type": "execution_order_event", "record_id": "o1", "order_id": "ord", "symbol": "BTCUSDT", "at_ms": T0,
          "to_state": "CREATED", "order": {"direction": "LONG", "kind": "ENTRY", "strategy_id": "S02_EMA_TREND"}}
    assert MSG.classify(cr, ctx) == []
    sent = MSG.classify({**cr, "record_id": "o2", "to_state": "SUBMITTED_SIMULATED", "order": None, "order_kind": "ENTRY"}, ctx)
    MSG.classify({"event_type": "execution_fill", "order_id": "ord", "qty": 0.5, "price": 100.2, "fee_usdt": 0.02}, ctx)
    fill = MSG.classify({**cr, "record_id": "o3", "to_state": "FILLED", "order": None, "order_kind": "ENTRY"}, ctx)
    assert "EMİR GÖNDERİLDİ" in sent[0]["title"] and "EMİR TAMAMEN GERÇEKLEŞTİ" in fill[0]["title"]
    assert "100.2" in MSG.render(fill[0])
    rj = MSG.classify({"event_type": "risk_decision", "record_id": "r1", "symbol": "BTCUSDT", "at_ms": T0, "decision": "REJECT",
                       "phase": "SIGNAL", "reason_codes": ["DAILY_LOSS_LIMIT"]}, ctx)
    assert "REDDETTİ" in rj[0]["title"] and "günlük zarar limiti" in MSG.render(rj[0])
    assert MSG.render(rj[0]).startswith("[PAPER]")


# ------------------------------------------------------------------ queue / sending
def test_disabled_filters_dedupe_and_stale(tmp_path):
    s, clk = svc(tmp_path)
    rec = {"event_type": "risk_decision", "record_id": "r1", "symbol": "BTCUSDT", "at_ms": T0, "decision": "REJECT", "phase": "SIGNAL"}
    s.on_record(rec)
    assert not s.queue                                                          # notifications off by default
    ready(s)
    s.on_record(rec)
    s.on_record(rec)                                                            # same event: one message
    assert len(s.queue) == 1
    s.update_settings({"categories": {"risk": False}})
    s.on_record({**rec, "record_id": "r2"})
    assert len(s.queue) == 1
    s.update_settings({"categories": {"risk": True}, "modes": {"PAPER": False}})
    s.on_record({**rec, "record_id": "r3"})
    assert len(s.queue) == 1
    s.update_settings({"modes": {"PAPER": True}})
    s.on_record({**rec, "record_id": "r4", "at_ms": T0 - 31 * 60_000})         # older than 30 min: not sent
    assert len(s.queue) == 1 and s.status["skipped_stale"] == 1
    s.on_record({"event_type": "risk_decision", "garbage": object()})          # never raises into the caller
    s.on_record(None)


def test_retry_backoff_retry_after_and_permanent_failure(tmp_path):
    fake = FakeTG()
    s, clk = svc(tmp_path, fake)
    ready(s)
    base = {"event_type": "risk_decision", "symbol": "BTCUSDT", "at_ms": T0, "decision": "REJECT", "phase": "SIGNAL"}
    s.on_record({**base, "record_id": "a"})
    s.on_record({**base, "record_id": "b"})
    stop = asyncio.Event()
    fake.fail = [(429, {"ok": False, "error_code": 429, "description": "Too Many Requests", "parameters": {"retry_after": 7}})]
    asyncio.run(s._send_due(stop))
    assert s.queue[0]["status"] == "RETRY" and all(x["next_ms"] >= T0 + 7000 for x in s.queue)
    clk["t"] = T0 + 7100
    fake.fail = ["net"]
    asyncio.run(s._send_due(stop))
    assert s.counters["retried"] == 2 and TOKEN not in (s.status["last_error"] or "")
    clk["t"] = T0 + 60_000
    asyncio.run(s._send_due(stop))
    assert s.counters["sent"] == 2 and not s.queue and s.status["connection"] == "OK"
    s.on_record({**base, "record_id": "c"})
    fake.fail = [(401, {"ok": False, "error_code": 401, "description": "Unauthorized"})]
    asyncio.run(s._send_due(stop))
    assert s.counters["failed"] == 1 and not s.queue and s.status["connection"] == "ERROR"   # no retry on 401
    st = [h["status"] for h in s.view()["history"]]
    assert "FAILED" in st and "SENT" in st


def test_data_quality_changes_are_merged_and_recovery_is_reported(tmp_path):
    s, clk = svc(tmp_path)
    ready(s)
    for k, sym in enumerate(["BTCUSDT", "ETHUSDT", "SOLUSDT"]):
        for _ in range(3):                                                     # flapping: no message per change
            s.on_record({"event_type": "orchestrator_event", "event": "DATA_QUALITY_CHANGED", "symbol": sym, "to": "STALE",
                         "at_ms": T0 + k})
    assert not s.queue
    clk["t"] = T0 + 61_000
    s._flush_data(clk["t"])
    assert len(s.queue) == 1 and "VERİ SORUNU — 3 sembol" in s.queue[0]["title"]
    for sym in ["BTCUSDT", "ETHUSDT", "SOLUSDT"]:
        s.on_record({"event_type": "orchestrator_event", "event": "DATA_QUALITY_CHANGED", "symbol": sym, "to": "READY",
                     "at_ms": clk["t"]})
    clk["t"] += 61_000
    s._flush_data(clk["t"])
    assert len(s.queue) == 2 and "VERİ GERİ GELDİ — 3 sembol" in s.queue[1]["title"]


def test_restart_does_not_resend_and_requeues_unsent(tmp_path):
    fake = FakeTG()
    s, clk = svc(tmp_path, fake)
    ready(s)
    base = {"event_type": "risk_decision", "symbol": "BTCUSDT", "at_ms": T0, "decision": "REJECT", "phase": "SIGNAL"}
    s.on_record({**base, "record_id": "x1"})
    asyncio.run(s._send_due(asyncio.Event()))
    s.on_record({**base, "record_id": "x2"})                                  # queued, app stops before sending
    s2, _ = svc(tmp_path, fake, clock=clk)
    assert [q["event_id"] for q in s2.queue] == ["risk:x2"]
    s2.on_record({**base, "record_id": "x1"})                                 # replayed record: already sent
    assert len(s2.queue) == 1


def test_notifications_never_change_the_trading_flow(tmp_path):
    """Same orchestrator bar with a notifier whose Telegram is down: identical outcome and records."""
    from .test_orchestrator import bar, runs, stack
    fake = FakeTG()
    fake.fail = ["net"] * 50
    s, clk = svc(tmp_path, fake)
    ready(s)
    A = stack()
    bar(A)
    B = stack()
    bar(B)
    for r in B.o.records + B.ex.records + B.rm.records:
        clk["t"] = r.get("at_ms") or T0
        s.on_record(r)
    asyncio.run(s._send_due(asyncio.Event()))
    assert runs(A)[0]["outcome"] == runs(B)[0]["outcome"] == "SIMULATED_ORDER_SUBMITTED"
    assert len(A.ex.orders) == len(B.ex.orders)
    kinds = {q["category"] for q in s.queue}
    assert {"risk", "order"} <= kinds                                           # queued for later, nothing blocked


def test_api_is_local_only_and_never_returns_the_token(tmp_path):
    from memobot import api as A
    s, _ = svc(tmp_path)

    from types import SimpleNamespace

    class Srv:
        notify = s
        cfg = SimpleNamespace(server=SimpleNamespace(host="127.0.0.1"))
    ctx = A.Ctx(Srv())
    ctx.req = {"headers": {"host": "127.0.0.1:8787"}, "peer": "127.0.0.1"}
    run = lambda *a: asyncio.run(A.handle(ctx, *a))                          # noqa: E731
    assert run("POST", "/api/notify/token", {}, {"token": TOKEN}, T0)[0] == 200
    code, v = run("GET", "/api/notify", {}, None, T0)
    assert code == 200 and TOKEN not in json.dumps(v, default=str)
    assert run("POST", "/api/notify/settings", {}, {"enabled": True}, T0)[0] == 400       # no chat yet
    ctx.req = {"headers": {"host": "127.0.0.1:8787"}, "peer": "192.168.1.20"}
    assert run("POST", "/api/notify/token", {}, {"token": TOKEN}, T0)[0] == 403


def test_testnet_records_are_labelled_testnet(tmp_path):
    s, clk = svc(tmp_path)
    ready(s)
    s.on_testnet({"record_kind": "tn_order", "record_id": "t1", "step": "RESPONSE", "symbol": "BTCUSDT", "at_ms": T0,
                  "response": {"status": "FILLED", "type": "MARKET", "side": "BUY", "executedQty": "0.002", "avgPrice": "60000"}})
    s.on_testnet({"record_kind": "tn_trade", "trade_id": "tr1", "state": "OPEN", "symbol": "BTCUSDT", "direction": "LONG",
                   "at_ms": T0, "strategy_id": "S02_EMA_TREND", "entry_avg": 60000})
    assert [q["mode"] for q in s.queue] == ["TESTNET", "TESTNET"] and s.queue[0]["text"].startswith("[TESTNET]")
