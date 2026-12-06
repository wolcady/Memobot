"""Binance Bağlantısı: BINANCE DEMO (the only execution environment; PAPER order execution is off; LIVE locked),
credential management,
read-only connection checks, the read-only account sync (REST snapshot + User Data Stream) and the TESTNET/DEMO
execution adapter (binance_link/testnet_exec.py) - demo account only, off by default.

LIVE is locked in this build: main-network keys are not accepted (save / test / sync refused) and there is no
live order code; the demo client is host-locked to the verified demo hosts.  The environment is BINANCE DEMO
(TESTNET) and the "new entries" switch always starts OFF after a restart; protective management (stops, exits,
reconciliation) of open demo positions does not depend on that switch.
"""
from __future__ import annotations

import asyncio
import json
import math
import re
import secrets as _rnd
import time

from .secret_store import ENVS, SecretStore, SecretStoreError, mask_key
from .signed import LinkError, SignedClient

KEY_RE = re.compile(r"^[A-Za-z0-9]{16,128}$")
ORDER_STATES = ("NEW", "PARTIALLY_FILLED", "FILLED", "CANCELED", "REJECTED", "EXPIRED", "EXPIRED_IN_MATCH")
TRADING_SYMBOLS = ("BTCUSDT", "ETHUSDT")
HARD_HOSTS = {"TESTNET": {"demo-fapi.binance.com", "testnet.binancefuture.com", "demo-fstream.binance.com",
                         "fstream.binancefuture.com"},
              "LIVE": {"fapi.binance.com", "api.binance.com", "fstream.binance.com"}}
CHECKS = (("server", "Binance sunucusuna erişim"), ("auth", "API kimlik doğrulaması"),
          ("account", "Futures hesap erişimi"), ("trade_permission", "Futures işlem izni doğrulaması"))


def now_ms():
    return int(time.time() * 1000)


def order_state(s):
    return s if s in ORDER_STATES else "UNKNOWN"


def _f(x):
    try:
        v = float(x)
        return v if math.isfinite(v) else None
    except (TypeError, ValueError):
        return None


class LinkService:
    def __init__(self, cfg, data_dir=None, store=None, transport=None, clock=time.time, risk=None, execution=None):
        self.cfg = cfg
        self.bl = cfg.binance_link
        self.store = store if store is not None else SecretStore(
            None if data_dir is None else f"{data_dir}/{self.bl.secrets_dir}")
        self.transport, self.clock = transport, clock
        self.risk, self.execution = risk, execution
        # BINANCE DEMO is the only execution environment (PAPER order execution is off; LIVE stays locked)
        self.environment = "TESTNET"                      # never LIVE (not persisted at all)
        self.checks = {e: self._empty_checks() for e in ENVS}
        self.last_error = {e: None for e in ENVS}
        self.last_success_ms = {e: None for e in ENVS}
        self.order_test = {e: None for e in ENVS}
        self.sync = {e: {"state": "STOPPED", "snapshot": None, "events": [], "stream": None, "error": None,
                         "reconciliations": [], "since_ms": None,
                         "stats": {"connects": 0, "reconnects": 0, "keepalives": 0, "last_keepalive_ms": None,
                                   "listen_keys": 0, "last_event_ms": None, "path_used": None,
                                   "path_failures": []}} for e in ENVS}
        self.sync_tasks = {}
        self.live_arm = {"step": 0, "at_ms": None}
        self.live_keys = bool(getattr(self.bl, "live_keys_accepted", False))
        from .testnet_exec import TestnetExecutor
        tstore = None
        if data_dir is not None:
            from strategy_agent.store import StrategyStore
            tstore = StrategyStore(f"{data_dir}/{getattr(self.bl, 'testnet_exec_db', 'testnet_exec.db')}")
        self.testnet = TestnetExecutor(self, store=tstore, risk_cfg=getattr(cfg, "risk", None),
                                       trigger_source=getattr(getattr(cfg, "execution", None), "trigger_price_source",
                                                              "MARK_PRICE"),
                                       prefs_path=None if data_dir is None else f"{data_dir}/testnet_prefs.json")
        # persistent trade ledger (Binance fills / income -> trade cycles, scores); never cleared at start-up
        from .ledger import TradeLedger
        self.ledger = TradeLedger(":memory:" if data_dir is None else f"{data_dir}/trade_ledger.db")
        self.testnet.ledger = self.ledger

    def _live_locked(self, env):
        return env == "LIVE" and not self.live_keys

    # ----------------------------------------------------------- helpers
    def _env(self, e):
        return getattr(self.bl.environments, e)

    def _empty_checks(self):
        return {k: {"label": lbl, "state": "NOT_RUN", "detail": "henüz test edilmedi", "at_ms": None} for k, lbl in CHECKS}

    def _client(self, env, key=None, secret=None):
        e = self._env(env)
        kw = {"transport": self.transport} if self.transport else {}
        return SignedClient(e.rest_url, set(e.allowed_hosts) & HARD_HOSTS[env], key, secret, self.bl.recv_window_ms,
                            self.bl.timeout_s, clock=self.clock, **kw)

    def _creds(self, env, body):
        k, s = (body or {}).get("api_key"), (body or {}).get("api_secret")
        if k or s:
            if not (isinstance(k, str) and isinstance(s, str) and KEY_RE.match(k.strip()) and KEY_RE.match(s.strip())):
                raise LinkError("config", "API Key ve Secret 16-128 harf/rakam olmalı (boşluksuz)")
            return k.strip(), s.strip(), "form (kaydedilmedi)"
        try:
            c = self.store.load(env)
        except SecretStoreError as ex:
            raise LinkError("config", f"kayıtlı anahtar okunamadı: {ex}") from None
        if c is None:
            raise LinkError("config", "bu ortam için kayıtlı anahtar yok; formu doldurun")
        return c[0], c[1], "güvenli kayıt"

    # ------------------------------------------------------------- views
    def status(self):
        md = getattr(self.cfg, "rest", None)
        out = {"environment": self.environment, "now_ms": now_ms(),
               "mode_label": {"PAPER": "PAPER", "TESTNET": "BINANCE DEMO", "LIVE": "LIVE-KİLİTLİ"}[self.environment],
               "live_locked": not self.live_keys,
               "market_data_source": {"rest": getattr(md, "base_url", None),
                                      "ws": [getattr(getattr(self.cfg, "ws", None), "market_url", None),
                                             getattr(getattr(self.cfg, "ws", None), "public_url", None)],
                                      "note": "Strateji sinyalleri Binance USDⓈ-M ANA AĞ halka açık piyasa verisini "
                                              "kullanır (değişmedi). BINANCE DEMO emir ve hesap ortamıdır: dolum, "
                                              "stop ve takip stopu Binance Demo mark fiyatına göre yönetilir; demo "
                                              "fiyatları ana ağdan farklı olabilir."},
               "execution_environment": {"PAPER": "PAPER emir yürütmesi kapalı",
                                         "TESTNET": f"BINANCE DEMO hesabı ({self._env('TESTNET').rest_url})",
                                         "LIVE": "LIVE kilitli"}[self.environment],
               "testnet_exec": self.testnet.view(),
               "storage": {"persistent": self.store.persistent,
                           "backend": getattr(self.store.backend, "name", None),
                           "backend_label": getattr(self.store.backend, "label", None),
                           "reason": self.store.reason},
               "transport_note": "Kimlik bilgileri tarayıcıdan yalnızca bu bilgisayardaki Memobot arka ucuna "
                                 "(127.0.0.1, yerel geri döngü) gönderilir; ağdan ulaşılabilir adreste çalışırken "
                                 "kimlik bilgisi uç noktaları kapalıdır. Binance'e yalnızca HTTPS ile bağlanılır.",
               "envs": {}, "live_gates": self.live_gates(),
               "permission_advice": ["Binance'te bu API anahtarı için Futures iznini açın.",
                                     "Para çekme (withdrawal) ve transfer izinlerini KAPALI tutun.",
                                     "Mümkünse API anahtarına IP kısıtlaması koyun (yalnızca bu bilgisayarın IP'si).",
                                     "Memobot bu izinleri sizin adınıza değiştirmez; yalnızca okur."]}
        for env in ENVS:
            e = self._env(env)
            out["envs"][env] = {"rest_url": e.rest_url, "ws_private_url": e.ws_private_template.split("?")[0],
                                "ws_verified": e.ws_verified, "url_note": e.note,
                                "credentials": self.store.info(env), "checks": self.checks[env],
                                "last_success_ms": self.last_success_ms[env], "order_test": self.order_test[env],
                                "last_error": self.last_error[env],
                                "locked": self._live_locked(env),
                                "sync": self.sync_view(env)}
        out["envs"]["PAPER"] = {"note": "PAPER emir yürütmesi kapatıldı. Eski PAPER işlemleri yalnızca geçmiş kayıt "
                                        "olarak gösterilir; simülasyon yalnızca Backtest ekranında çalışır.",
                                "disabled": True}
        return out

    def set_environment(self, env):
        if env == "PAPER":
            return 409, {"error": "PAPER emir yürütmesi kapatıldı: tek yürütme ortamı BINANCE DEMO. Simülasyon için "
                                  "Backtest ekranını kullanın.", "code": "PAPER_EXECUTION_REMOVED"}
        if env not in ("TESTNET", "LIVE"):
            return 400, {"error": "ortam TESTNET (BINANCE DEMO) olmalı; LIVE kilitli"}
        if env == "LIVE":
            return 409, {"error": "LIVE kilitli: bu aşamada ana ağ anahtarları kabul edilmez ve canlı emir yoktur."}
        if env != "TESTNET":
            self.testnet.auto = False                    # leaving TESTNET always switches demo auto-trading off
        self.environment = env
        return 200, {"ok": True, "environment": env,
                     "note": "BINANCE DEMO: yeni girişler yalnızca 'Binance Demo yeni girişler' anahtarı açıkken ve tüm "
                             "kontroller geçerse gönderilir; açık pozisyonların stop yönetimi her zaman sürer."}

    def set_auto(self, body):
        on = (body or {}).get("on")
        if not isinstance(on, bool):
            return 400, {"error": "on: true/false gerekli"}
        if on:
            if self.environment != "TESTNET":
                return 409, {"error": "çalışma ortamı BINANCE DEMO değil"}
            if body.get("confirm") is not True:
                return 400, {"error": "confirm: true gerekli (otomatik demo emirleri açık onayla açılır)"}
        self.testnet.auto = on
        if on and self.testnet.ensure_worker() and self.testnet.wake is not None:
            self.testnet.wake.set()                      # stale connection check → refreshed right away (read-only)
        return 200, {"ok": True, "auto": on, "blockers": self.testnet.base_blockers(),
                     "note": "Açık olsa bile yukarıdaki engeller varsa demo emri gönderilmez."}

    # ---------------------------------------------------- credentials
    def save(self, body):
        env = (body or {}).get("env")
        if env not in ENVS:
            return 400, {"error": "ortam TESTNET veya LIVE olmalı"}
        if self._live_locked(env):
            return 403, {"error": "LIVE kilitli: bu aşamada ana ağ API anahtarı kabul edilmez. Yalnızca Binance Futures "
                                  "Demo/Testnet için oluşturulmuş ayrı anahtarı TESTNET'e girin."}
        if not self.store.persistent:
            return 409, {"error": "Güvenli kalıcı saklama kurulu değil; anahtar diske yazılmadı.",
                         "reason": self.store.reason, "hint": self.storage_hint()}
        info = self.store.info(env)
        if info["stored"] and body.get("replace") is not True:
            return 409, {"error": "Bu ortam için kayıtlı anahtar var; değiştirmek için 'Anahtarı Değiştir' kullanın."}
        try:
            if not body.get("api_key") or not body.get("api_secret"):
                raise LinkError("config", "API Key ve Secret gerekli")
            k, s, _ = self._creds(env, body)
            new = self.store.save(env, k, s)
        except (LinkError, SecretStoreError) as ex:
            return 400, {"error": str(ex)}
        self.checks[env] = self._empty_checks()
        self.last_success_ms[env] = None
        return 200, {"ok": True, "credentials": new, "note": "Kaydedildi. Secret bir daha gösterilmez."}

    def delete(self, body):
        env = (body or {}).get("env")
        if env not in ENVS or body.get("confirm") is not True:
            return 400, {"error": "env (TESTNET/LIVE) ve confirm: true gerekli"}
        self.stop_sync(env)
        done = self.store.delete(env)
        self.checks[env] = self._empty_checks()
        self.last_success_ms[env] = None
        return 200, {"ok": True, "deleted": done}

    def storage_hint(self):
        return ("Windows'ta Memobot'u kendi kullanıcı hesabınızla çalıştırın (DPAPI otomatik kullanılır). Diğer "
                "sistemlerde: `pip install cryptography` ve 32 baytlık bir ana anahtarı ortam değişkenine koyun: "
                "python -c \"import os,base64;print(base64.b64encode(os.urandom(32)).decode())\" çıktısını "
                "MEMOBOT_SECRET_KEY olarak tanımlayın (dosyaya veya Git'e yazmayın).")

    # ---------------------------------------------------------- tests
    def run_test(self, body):
        """Read-only: ping/time, signed account config + account, LIVE key permissions."""
        env = (body or {}).get("env")
        if env not in ENVS:
            return 400, {"error": "ortam TESTNET veya LIVE olmalı (PAPER anahtar kullanmaz)"}
        if self._live_locked(env):
            return 403, {"error": "LIVE kilitli: ana ağ anahtarı bu aşamada kullanılmaz; bağlantı testi yapılmadı."}
        ch = self._empty_checks()
        t = now_ms()

        def put(k, state, detail):
            ch[k].update(state=state, detail=detail, at_ms=t)
        try:
            k, s, src = self._creds(env, body)
        except LinkError as ex:
            k = s = None
            src = None
            cred_err = str(ex)
        else:
            cred_err = None
        try:
            cl = self._client(env, k, s)
        except LinkError as ex:
            put("server", "FAILED", str(ex))
            self.checks[env] = ch
            return 200, self._test_out(env, src)
        # 1) server
        try:
            cl.get("/fapi/v1/ping")
            st, rtt = cl.sync_time()
            put("server", "OK", f"erişildi · gidiş-dönüş {rtt} ms · saat farkı {cl.offset_ms} ms")
        except LinkError as ex:
            put("server", "FAILED", str(ex))
            for x in ("auth", "account", "trade_permission"):
                put(x, "NOT_VERIFIED", "sunucuya erişilemediği için doğrulanamadı")
            self.checks[env] = ch
            return 200, self._test_out(env, src)
        if cred_err:
            for x in ("auth", "account", "trade_permission"):
                put(x, "NOT_VERIFIED", cred_err)
            self.checks[env] = ch
            return 200, self._test_out(env, src)
        # 2) auth + 3) account
        conf = None
        try:
            conf = cl.get("/fapi/v1/accountConfig", signed=True)
            put("auth", "OK", "imzalı istek kabul edildi")
        except LinkError as ex:
            put("auth", "FAILED", str(ex))
            put("account", "NOT_VERIFIED", "kimlik doğrulanamadığı için okunamadı")
            put("trade_permission", "NOT_VERIFIED", "kimlik doğrulanamadığı için doğrulanamadı")
            self.checks[env] = ch
            return 200, self._test_out(env, src)
        acct_summary = None
        try:
            acc = cl.get("/fapi/v3/account", signed=True)
            assets = [a for a in (acc.get("assets") or []) if _f(a.get("walletBalance"))]
            pos = [p for p in (acc.get("positions") or []) if _f(p.get("positionAmt"))]
            acct_summary = {"assets_with_balance": len(assets), "open_positions": len(pos),
                            "position_mode": "HEDGE" if conf.get("dualSidePosition") else "ONE_WAY",
                            "multi_assets_margin": conf.get("multiAssetsMargin"), "can_trade": conf.get("canTrade")}
            put("account", "OK", f"hesap okundu · {len(assets)} bakiyeli varlık · {len(pos)} açık pozisyon · "
                                 f"pozisyon modu {acct_summary['position_mode']}")
        except LinkError as ex:
            put("account", "FAILED", str(ex))
        # 4) trade permission
        can_trade = conf.get("canTrade") if isinstance(conf, dict) else None
        perms = None
        if env == "LIVE":
            try:
                r = cl.get_other(self._env(env).sapi_url, "/sapi/v1/account/apiRestrictions", signed=True)
                perms = {k2: r.get(k2) for k2 in ("enableFutures", "enableWithdrawals", "enableInternalTransfer",
                                                  "permitsUniversalTransfer", "ipRestrict", "enableReading")}
            except LinkError as ex:
                perms = {"error": str(ex)}
        if env == "LIVE" and perms and perms.get("enableFutures") is True and can_trade is True:
            put("trade_permission", "OK", "API anahtarı izinlerinde enableFutures=true ve hesapta canTrade=true "
                                          "(salt okunur kontrol)")
        elif env == "LIVE" and perms and perms.get("enableFutures") is False:
            put("trade_permission", "FAILED", "API anahtarında Futures izni kapalı (enableFutures=false)")
        elif env == "TESTNET" and can_trade is True and self.testnet.order_accepted_ms:
            put("trade_permission", "OK", "demo hesabı bu anahtarla gönderilen emri kabul etti (son kabul: "
                f"{time.strftime('%d.%m.%Y %H:%M', time.localtime(self.testnet.order_accepted_ms / 1000))}) · "
                "hesap canTrade=True")
        else:
            why = ("TESTNET'te anahtar izinleri salt okunur uç noktayla okunamıyor" if env == "TESTNET"
                   else "anahtar izinleri okunamadı: " + str((perms or {}).get("error", "yanıt yok")))
            put("trade_permission", "NOT_VERIFIED",
                f"trade izni doğrulanamadı · {why} · hesap canTrade={can_trade}" +
                (" · aşağıdaki 'Kontrollü deneme' ile bir test emri gönderin" if env == "TESTNET" else ""))
        if all(ch[x]["state"] == "OK" for x in ("server", "auth", "account")):
            self.last_success_ms[env] = t
            self.last_error[env] = None
        else:
            self.last_error[env] = next((f"{ch[x]['label']}: {ch[x]['detail']}" for x in ("server", "auth", "account")
                                         if ch[x]["state"] != "OK"), None)
        self.checks[env] = ch
        out = self._test_out(env, src)
        out["account"] = acct_summary
        if perms is not None:
            warn = []
            if perms.get("enableWithdrawals"):
                warn.append("Para çekme izni AÇIK — kapatmanız önerilir.")
            if perms.get("enableInternalTransfer") or perms.get("permitsUniversalTransfer"):
                warn.append("Transfer izni açık — kapatmanız önerilir.")
            if perms.get("ipRestrict") is False:
                warn.append("IP kısıtlaması yok — eklemeniz önerilir.")
            out["key_permissions"] = perms
            out["warnings"] = warn
        self._perms = getattr(self, "_perms", {})
        self._perms[env] = {"perms": perms, "conf": conf if isinstance(conf, dict) else None, "at_ms": t}
        return 200, out

    def _test_out(self, env, src):
        warn = []
        if src == "form (kaydedilmedi)" and not self.store.info(env).get("stored"):
            warn.append("Anahtar formdan kontrol edildi ama KAYDEDİLMEDİ. Test emri, kullanıcı veri akışı ve otomatik "
                        "işlem yalnızca 'Güvenli Kaydet' ile kaydedilmiş anahtarı kullanır.")
        return {"env": env, "credential_source": src, "checks": self.checks[env],
                "last_success_ms": self.last_success_ms[env], "warnings": warn,
                "note": "Bu test emir göndermez, emir iptal etmez, pozisyon açmaz."}

    def testnet_order_test(self, body):
        """POST /fapi/v1/order/test on TESTNET only: validated by Binance, never sent to the matching
        engine.  A separate, explicitly confirmed step."""
        if (body or {}).get("env") != "TESTNET" or body.get("confirm") is not True:
            return 400, {"error": "yalnızca TESTNET ve confirm: true ile çalışır"}
        t = now_ms()
        try:
            k, s, src = self._creds("TESTNET", body)
            cl = self._client("TESTNET", k, s)
            cl.sync_time()
            info = cl.get("/fapi/v1/exchangeInfo")
            sym = next((x for x in info.get("symbols", []) if x.get("symbol") == "BTCUSDT"), None)
            if sym is None:
                raise LinkError("malformed", "BTCUSDT testnet exchangeInfo içinde yok")
            flt = {f.get("filterType"): f for f in sym.get("filters", [])}
            step = _f((flt.get("MARKET_LOT_SIZE") or flt.get("LOT_SIZE") or {}).get("stepSize"))
            minq = _f((flt.get("MARKET_LOT_SIZE") or flt.get("LOT_SIZE") or {}).get("minQty"))
            mn = _f((flt.get("MIN_NOTIONAL") or {}).get("notional"))
            mark = _f(cl.get("/fapi/v1/premiumIndex", {"symbol": "BTCUSDT"}).get("markPrice"))
            if not (step and minq and mark):
                raise LinkError("malformed", "testnet filtre / mark fiyatı okunamadı")
            need = max(minq, ((mn or 0) * 1.2) / mark)
            qty = math.ceil(need / step) * step
            dec = max(0, -int(math.floor(math.log10(step)))) if step < 1 else 0
            params = {"symbol": "BTCUSDT", "side": "BUY", "type": "MARKET", "quantity": f"{qty:.{dec}f}",
                      "newClientOrderId": "memobot-test-" + _rnd.token_hex(6)}
            r = cl.post("/fapi/v1/order/test", params)
            self.order_test["TESTNET"] = {"state": "ACCEPTED", "at_ms": t, "symbol": "BTCUSDT",
                                          "quantity": params["quantity"], "client_order_id": params["newClientOrderId"],
                                          "detail": "Binance TESTNET emir isteğini doğruladı; eşleştirme motoruna "
                                                    "gönderilmedi (POST /fapi/v1/order/test).",
                                          "response_keys": sorted(r)[:12] if isinstance(r, dict) else None}
        except LinkError as ex:
            self.order_test["TESTNET"] = {"state": "REJECTED" if ex.stage == "binance" else "FAILED", "at_ms": t,
                                          "detail": str(ex)}
        return 200, {"env": "TESTNET", "label": "TESTNET emir kabul testi", "result": self.order_test["TESTNET"]}

    # ------------------------------------------------------------ sync
    def sync_view(self, env):
        s = self.sync[env]
        return {k: s[k] for k in ("state", "snapshot", "stream", "error", "since_ms", "stats")} | \
               {"events": s["events"][-30:], "reconciliations": s["reconciliations"][-10:]}

    def snapshot(self, env, cl):
        """REST: account config, balances, positions, open orders (read-only)."""
        conf = cl.get("/fapi/v1/accountConfig", signed=True)
        acc = cl.get("/fapi/v3/account", signed=True)
        pos = cl.get("/fapi/v3/positionRisk", signed=True)
        oo = cl.get("/fapi/v1/openOrders", signed=True)
        bal = [{"asset": a.get("asset"), "wallet": _f(a.get("walletBalance")), "available": _f(a.get("availableBalance"))}
               for a in (acc.get("assets") or []) if _f(a.get("walletBalance"))]
        positions = [{"symbol": p.get("symbol"), "side": p.get("positionSide"), "amount": _f(p.get("positionAmt")),
                      "entry": _f(p.get("entryPrice")), "mark": _f(p.get("markPrice")),
                      "unrealized": _f(p.get("unRealizedProfit")), "leverage": p.get("leverage"),
                      "margin_type": p.get("marginType")}
                     for p in (pos or []) if _f(p.get("positionAmt"))]
        orders = [{"symbol": o.get("symbol"), "client_order_id": o.get("clientOrderId"), "order_id": o.get("orderId"),
                   "side": o.get("side"), "type": o.get("type"), "status": order_state(o.get("status")),
                   "raw_status": o.get("status"), "qty": _f(o.get("origQty")), "filled": _f(o.get("executedQty")),
                   "price": _f(o.get("price")), "reduce_only": o.get("reduceOnly"), "update_ms": o.get("updateTime")}
                  for o in (oo or [])]
        return {"at_ms": now_ms(), "position_mode": "HEDGE" if conf.get("dualSidePosition") else "ONE_WAY",
                "multi_assets_margin": conf.get("multiAssetsMargin"), "can_trade": conf.get("canTrade"),
                "balances": bal, "positions": positions, "open_orders": orders,
                "foreign_symbols": sorted({x["symbol"] for x in positions + orders} - set(TRADING_SYMBOLS))}

    def apply_event(self, env, ev):
        """User Data Stream event -> local state (orders / positions / balances)."""
        s = self.sync[env]
        snap = s["snapshot"]
        if snap is None or not isinstance(ev, dict):
            return
        et = ev.get("e")
        if ev.get("E") is not None:
            s["stats"]["last_event_ms"] = ev.get("E")
        if env == "TESTNET" and getattr(self, "ledger", None) is not None and et in ("ORDER_TRADE_UPDATE", "ACCOUNT_UPDATE"):
            self.ledger.on_stream(ev)                    # real-time fill / close (deduplicated with REST by trade id)
        if env == "TESTNET" and et in ("ORDER_TRADE_UPDATE", "ACCOUNT_UPDATE", "ALGO_UPDATE") \
                and getattr(self, "testnet", None) is not None and self.testnet.wake is not None:
            self.testnet.wake.set()                      # demo exits are re-checked right away
        if et == "ALGO_UPDATE":
            o = ev.get("o") or {}
            s["events"].append({"at_ms": ev.get("E"), "kind": "ALGO", "symbol": o.get("s"), "status": o.get("X"),
                                "client_order_id": o.get("caid")})
        if et == "ORDER_TRADE_UPDATE":
            o = ev.get("o") or {}
            cid = o.get("c")
            row = {"symbol": o.get("s"), "client_order_id": cid, "order_id": o.get("i"), "side": o.get("S"),
                   "type": o.get("o"), "status": order_state(o.get("X")), "raw_status": o.get("X"),
                   "qty": _f(o.get("q")), "filled": _f(o.get("z")), "price": _f(o.get("p")),
                   "reduce_only": o.get("R"), "update_ms": ev.get("T") or ev.get("E")}
            rest = [x for x in snap["open_orders"] if x["client_order_id"] != cid]
            snap["open_orders"] = rest + ([row] if row["status"] in ("NEW", "PARTIALLY_FILLED", "UNKNOWN") else [])
            s["events"].append({"at_ms": ev.get("E"), "kind": "ORDER", "symbol": o.get("s"), "status": row["status"],
                                "client_order_id": cid, "execution": o.get("x")})
        elif et == "ACCOUNT_UPDATE":
            a = ev.get("a") or {}
            for b in a.get("B") or []:
                found = next((x for x in snap["balances"] if x["asset"] == b.get("a")), None)
                if found is None:
                    found = {"asset": b.get("a"), "wallet": None, "available": None}
                    snap["balances"].append(found)
                found["wallet"] = _f(b.get("wb"))
            for p in a.get("P") or []:
                snap["positions"] = [x for x in snap["positions"]
                                     if not (x["symbol"] == p.get("s") and x["side"] == p.get("ps"))]
                if _f(p.get("pa")):
                    snap["positions"].append({"symbol": p.get("s"), "side": p.get("ps"), "amount": _f(p.get("pa")),
                                              "entry": _f(p.get("ep")), "mark": None, "unrealized": _f(p.get("up")),
                                              "leverage": None, "margin_type": p.get("mt")})
            s["events"].append({"at_ms": ev.get("E"), "kind": "ACCOUNT", "reason": a.get("m")})
        elif et == "listenKeyExpired":
            s["events"].append({"at_ms": ev.get("E"), "kind": "LISTEN_KEY_EXPIRED"})
            raise ConnectionError("listenKey süresi doldu")
        del s["events"][:-200]

    @staticmethod
    def reconcile(old, new):
        """Differences between the stream-maintained state and a fresh REST snapshot."""
        if old is None:
            return []
        diff = []
        ko = {x["client_order_id"]: x for x in old["open_orders"]}
        kn = {x["client_order_id"]: x for x in new["open_orders"]}
        for c in sorted(set(ko) | set(kn), key=str):
            a, b = ko.get(c), kn.get(c)
            if a is None or b is None or (a["status"], a["filled"]) != (b["status"], b["filled"]):
                diff.append({"kind": "ORDER", "client_order_id": c, "local": a and a["status"], "exchange": b and b["status"]})
        po = {(x["symbol"], x["side"]): x["amount"] for x in old["positions"]}
        pn = {(x["symbol"], x["side"]): x["amount"] for x in new["positions"]}
        for k in sorted(set(po) | set(pn), key=str):
            if po.get(k) != pn.get(k):
                diff.append({"kind": "POSITION", "symbol": k[0], "side": k[1], "local": po.get(k), "exchange": pn.get(k)})
        return diff

    async def _run_sync(self, env, k, s):
        from data_agent.ws import WSClient, WSError
        st = self.sync[env]
        e = self._env(env)
        backoff = 2.0
        while st["state"] != "STOPPED":
            try:
                cl = self._client(env, k, s)
                await asyncio.to_thread(cl.sync_time)
                new = await asyncio.to_thread(self.snapshot, env, cl)
                diff = self.reconcile(st["snapshot"], new)
                if st["snapshot"] is not None:
                    st["reconciliations"].append({"at_ms": new["at_ms"], "differences": diff})
                st["snapshot"], st["error"] = new, None
                if env == "TESTNET" and getattr(self, "ledger", None) is not None:
                    self.ledger.on_reconnect()          # missed fills / closes are recovered from REST
                lk = (await asyncio.to_thread(cl.post, "/fapi/v1/listenKey", None, False)).get("listenKey")
                if not lk:
                    raise LinkError("malformed", "listenKey alınamadı")
                stats = st["stats"]
                stats["listen_keys"] += 1
                from urllib.parse import urlsplit
                tmpls = list(getattr(e, "ws_private_templates", None) or [e.ws_private_template])
                ws, used = None, None
                for tpl in tmpls:                         # same verified host only; never another environment
                    url = tpl.format(listenKey=lk)
                    if urlsplit(url).hostname not in set(e.allowed_ws_hosts) & HARD_HOSTS[env]:
                        raise LinkError("config", "izin verilmeyen WebSocket adresi")
                    try:
                        ws = WSClient(url)
                        await ws.connect()
                        used = tpl.split("?")[0] + ("?listenKey=…" + ("&events=…" if "events=" in tpl else "") if "?" in tpl else "")
                        break
                    except (WSError, OSError) as ex2:
                        stats["path_failures"] = (stats["path_failures"] + [{"path": tpl.split("{")[0], "error": str(ex2)[:120],
                                                                             "at_ms": now_ms()}])[-10:]
                        ws = None
                if ws is None:
                    raise LinkError("network", "kullanıcı veri akışına bağlanılamadı (denenen tüm demo yolları başarısız)")
                stats["connects"] += 1
                stats["reconnects"] = stats["connects"] - 1
                stats["path_used"] = used
                st.update(state="LIVE_SYNC", stream={"connected_ms": now_ms(), "url": used})
                last_keep = time.monotonic()
                while st["state"] != "STOPPED":
                    if time.monotonic() - last_keep > 30 * 60:
                        await asyncio.to_thread(cl.put, "/fapi/v1/listenKey", None, False)
                        last_keep = time.monotonic()
                        stats["keepalives"] += 1
                        stats["last_keepalive_ms"] = now_ms()
                    try:
                        txt = await asyncio.wait_for(ws.recv(), 60)
                    except asyncio.TimeoutError:
                        await ws.send_ping()
                        continue
                    try:
                        ev = json.loads(txt)
                    except ValueError:
                        continue
                    self.apply_event(env, ev.get("data", ev) if isinstance(ev, dict) else ev)
                await ws.close()
            except (LinkError, WSError, ConnectionError, OSError) as ex:
                st.update(state="DEGRADED", error=str(ex)[:300], stream=None)    # entries would stop here
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 120)
            except asyncio.CancelledError:
                break

    def start_sync(self, body):
        env = (body or {}).get("env")
        if env not in ENVS:
            return 400, {"error": "ortam TESTNET veya LIVE olmalı"}
        if self._live_locked(env):
            return 403, {"error": "LIVE kilitli: ana ağ hesabı senkronize edilmez."}
        try:
            k, s, _ = self._creds(env, {})
        except LinkError as ex:
            return 400, {"error": str(ex)}
        if self.sync[env]["state"] not in ("STOPPED",):
            return 200, {"ok": True, "sync": self.sync_view(env)}
        self.sync[env].update(state="CONNECTING", since_ms=now_ms(), error=None)
        self.sync_tasks[env] = asyncio.ensure_future(self._run_sync(env, k, s))
        return 202, {"ok": True, "sync": self.sync_view(env),
                     "note": "Salt okunur: REST anlık görüntüsü + User Data Stream. Emir gönderilmez."}

    def stop_sync(self, env):
        if env in self.sync:
            self.sync[env].update(state="STOPPED", stream=None)
            t = self.sync_tasks.pop(env, None)
            if t:
                t.cancel()
        return 200, {"ok": True}

    # ------------------------------------------------------- live gates
    def live_gates(self):
        g = []

        def add(i, label, state, detail):
            g.append({"id": i, "label": label, "state": state, "detail": detail})
        add("adapter", "Live Execution Adapter (gerçek emir gönderme)", "MISSING",
            "Bu sürümde yok: Memobot gerçek emir göndermez. Bağdaştırıcı yazılıp TESTNET'te uçtan uca test edilmeden "
            "LIVE etkinleştirilemez.")
        add("idempotent", "Zaman aşımında client order ID ile sorgu + uzlaştırma", "MISSING",
            "Bağdaştırıcının parçası; yok.")
        ch = self.checks["LIVE"]
        for k in ("server", "auth", "account", "trade_permission"):
            add("check_" + k, ch[k]["label"], ch[k]["state"], ch[k]["detail"])
        p = (getattr(self, "_perms", {}) or {}).get("LIVE") or {}
        perms, conf = p.get("perms") or {}, p.get("conf") or {}
        add("withdrawals_off", "Para çekme izni kapalı",
            "OK" if perms.get("enableWithdrawals") is False else "FAILED" if perms.get("enableWithdrawals") else "NOT_VERIFIED",
            "API anahtarı izinlerinden okunur (Memobot değiştirmez)")
        add("position_mode", "Pozisyon modu tek yön (one-way)",
            "OK" if conf.get("dualSidePosition") is False else "FAILED" if conf.get("dualSidePosition") else "NOT_VERIFIED",
            "Memobot yürütme modeli tek yönlü pozisyon varsayar")
        add("margin", "Marjin ayarı (çoklu varlık modu kapalı, kaldıraç Risk sınırı içinde)",
            "NOT_VERIFIED" if not conf else ("OK" if conf.get("multiAssetsMargin") is False else "FAILED"),
            "Sembol bazında kaldıraç / marjin tipi okuması bağdaştırıcıyla birlikte eklenecek")
        add("symbols", "Live sembolleri yalnızca BTCUSDT / ETHUSDT",
            "OK" if set(self.cfg.symbols) <= set(TRADING_SYMBOLS) else "FAILED",
            "Grafiklerdeki Top-100 listesi işlem evrenini genişletmez")
        rk = self.risk
        rb = rk.entry_block_reasons(now_ms()) if rk is not None else ["NOT_CONNECTED"]
        add("risk", "Risk Ajanı bağlı ve yeni girişe izin veriyor", "OK" if rk is not None and not rb else "FAILED",
            ", ".join(rb) or "her emir için ayrıca Risk onayı gerekir")
        ks = self.execution.kill_switch() if self.execution is not None else None
        add("kill_switch", "Kill-Switch kapalı", "FAILED" if ks else "OK" if self.execution is not None else "NOT_VERIFIED",
            "Kill-switch yeni girişleri durdurur, kapanışları engellemez")
        sy = self.sync["LIVE"]
        add("sync", "User Data Stream + REST pozisyon senkronizasyonu", "OK" if sy["state"] == "LIVE_SYNC" else "FAILED",
            f"durum: {sy['state']}" + (f" · {sy['error']}" if sy["error"] else ""))
        add("two_step", "Açık onay + ikinci etkinleştirme adımı", "REQUIRED", "LIVE etkinleştirmede istenir")
        return {"can_enable": False, "gates": g,
                "summary": "LIVE devre dışı: Live Execution Adapter yok. Aşağıdaki eksikler giderilmeden ve TESTNET'te "
                           "test edilmeden etkinleştirilemez.",
                "startup_mode": "Uygulama her açılışta BINANCE DEMO ile, yeni girişler KAPALI başlar; LIVE kendiliğinden etkinleşmez."}

    def live_enable(self, body):
        """Two explicit steps; always refused while any gate is missing (it is: no adapter)."""
        step = (body or {}).get("step")
        gates = self.live_gates()
        if step == 1:
            if body.get("confirm_text") != "LIVE RİSKİNİ ANLIYORUM":
                return 400, {"error": "onay metni eşleşmiyor"}
            self.live_arm = {"step": 1, "at_ms": now_ms()}
        elif step == 2:
            if self.live_arm.get("step") != 1 or now_ms() - (self.live_arm.get("at_ms") or 0) > 120_000:
                return 400, {"error": "önce 1. adım (açık onay) gerekli; onay 2 dakika geçerlidir"}
        else:
            return 400, {"error": "step 1 veya 2"}
        if not gates["can_enable"]:
            self.live_arm = {"step": 0, "at_ms": None}
            return 409, {"error": "LIVE etkinleştirilemedi", "missing": [x for x in gates["gates"]
                                                                        if x["state"] not in ("OK", "REQUIRED")],
                         "summary": gates["summary"]}
        return 409, {"error": "beklenmeyen durum: LIVE desteklenmiyor"}     # unreachable by construction
