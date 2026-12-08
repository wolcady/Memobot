"""Binance Bağlantısı tests.  Every Binance answer here is a TEST FIXTURE (fake transport); no
network, no real key.  The fake keys below are random test strings, not credentials."""
import asyncio
import base64
import json
import os
from urllib.parse import parse_qs, urlsplit

import pytest

from binance_link.secret_store import SecretStore, SecretStoreError, pick_backend, _AesGcm
from binance_link.service import LinkService, order_state
from binance_link.signed import LinkError, SignedClient, sign
from data_agent.config import load_config

KEY = "TESTFIXTUREKEY" + "a1b2c3d4e5f6" * 4
SECRET = "TESTFIXTURESECRET" + "z9y8x7w6v5u4" * 4
MASTER = base64.b64encode(b"\x01" * 32).decode()


def run(c):
    return asyncio.new_event_loop().run_until_complete(c)


def test_signature_matches_binance_documentation_example():
    # example from the Binance API documentation (SIGNED endpoint examples)
    s = "NhqPtmdSJYdKjVHjA7PZj4Mge3R5YNiP1e3UZjInClVN65XAbvqqM6A7H5fATj0j"
    q = "symbol=LTCBTC&side=BUY&type=LIMIT&timeInForce=GTC&quantity=1&price=0.1&recvWindow=5000&timestamp=1499827319559"
    assert sign(s, q) == "c8db56825ae71d6d79447849e617115f4a920fa2acdcab2b053c4b2838bd6b71"


# ----------------------------------------------------------------- secret store
class _FixtureBackend:
    """TEST ONLY: reversible, environment-bound transform so the service tests do not depend on
    the optional `cryptography` package.  Never used by the application."""
    name, label = "TEST_FIXTURE", "test"

    def encrypt(self, data, env):
        k = (b"memobot-test:" + env.encode()) * (len(data) // 10 + 2)
        return b"TF1" + bytes(a ^ b for a, b in zip(data, k))

    def decrypt(self, data, env):
        if data[:3] != b"TF1":
            raise SecretStoreError("bilinmeyen biçim")
        k = (b"memobot-test:" + env.encode()) * (len(data) // 10 + 2)
        out = bytes(a ^ b for a, b in zip(data[3:], k))
        if b'"env": "' + env.encode() + b'"' not in out:
            raise SecretStoreError("başka ortam")
        return out


def _aes_store(tmp_path, master=MASTER):
    pytest.importorskip("cryptography", reason="isteğe bağlı AES-GCM arka ucu: pip install cryptography")
    b, r = pick_backend({"MEMOBOT_SECRET_KEY": master}, platform="linux")
    assert b is not None, r
    return SecretStore(str(tmp_path / "secrets"), b, r)


def _store(tmp_path):
    return SecretStore(str(tmp_path / "secrets"), _FixtureBackend(), None)


@pytest.mark.skipif(__import__("sys").platform != "win32", reason="DPAPI yalnızca Windows'ta")
def test_windows_dpapi_roundtrip_and_env_binding(tmp_path):
    b, r = pick_backend({})
    assert b is not None and b.name == "DPAPI", r
    st = SecretStore(str(tmp_path / "secrets"), b, r)
    st.save("TESTNET", KEY, SECRET)
    raw = (tmp_path / "secrets" / "testnet.cred").read_bytes()
    assert SECRET.encode() not in raw and KEY.encode() not in raw
    assert st.load("TESTNET") == (KEY, SECRET)
    (tmp_path / "secrets" / "live.cred").write_bytes(raw)
    (tmp_path / "secrets" / "live.meta.json").write_text("{}", encoding="utf-8")
    with pytest.raises(SecretStoreError):
        st.load("LIVE")                                   # entropy is per environment


def test_no_secure_backend_means_nothing_is_written(tmp_path):
    b, reason = pick_backend({}, platform="linux")
    assert b is None and "MEMOBOT_SECRET_KEY" in reason
    st = SecretStore(str(tmp_path / "s"), b, reason)
    with pytest.raises(SecretStoreError):
        st.save("LIVE", KEY, SECRET)
    assert not (tmp_path / "s").exists() or not os.listdir(tmp_path / "s")
    assert pick_backend({"MEMOBOT_SECRET_KEY": "kısa"}, platform="linux")[0] is None


def test_encrypted_store_roundtrip_env_binding_and_no_plaintext(tmp_path):
    st = _aes_store(tmp_path)
    info = st.save("LIVE", KEY, SECRET)
    assert info["stored"] and info["backend"] == "AESGCM" and SECRET not in json.dumps(info)
    assert info["masked_key"] == KEY[:4] + "…" + KEY[-4:]
    for f in os.listdir(tmp_path / "secrets"):
        raw = (tmp_path / "secrets" / f).read_bytes()
        assert SECRET.encode() not in raw and KEY.encode() not in raw       # neither key nor secret in clear
    assert st.load("LIVE") == (KEY, SECRET)
    assert st.load("TESTNET") is None
    # a LIVE blob copied over the TESTNET slot cannot be decrypted as TESTNET
    (tmp_path / "secrets" / "testnet.cred").write_bytes((tmp_path / "secrets" / "live.cred").read_bytes())
    with pytest.raises(SecretStoreError):
        st.load("TESTNET")
    other = _aes_store(tmp_path, base64.b64encode(b"\x02" * 32).decode())
    with pytest.raises(SecretStoreError):
        other.load("LIVE")                                                # wrong master key
    assert st.delete("LIVE") and st.load("LIVE") is None and not st.info("LIVE")["stored"]


# ---------------------------------------------------------------- fake Binance
class FakeBinance:
    """TEST FIXTURE transport: answers like Binance USDⓈ-M REST for the read-only calls."""

    def __init__(self, auth_ok=True, reachable=True, enable_futures=True, withdrawals=False, dual=False):
        self.calls, self.auth_ok, self.reachable = [], auth_ok, reachable
        self.enable_futures, self.withdrawals, self.dual = enable_futures, withdrawals, dual

    def __call__(self, method, url, headers, timeout):
        u = urlsplit(url)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        self.calls.append((method, u.hostname, u.path, q, dict(headers)))
        if not self.reachable:
            raise LinkError("network", "sunucuya ulaşılamadı: fixture")
        if "signature" in q:
            body = u.query.rsplit("&signature=", 1)[0]
            if not self.auth_ok or headers.get("X-MBX-APIKEY") != KEY or q["signature"] != sign(SECRET, body):
                return 401, json.dumps({"code": -2015, "msg": "Invalid API-key, IP, or permissions for action."})
        p = u.path
        r = {"/fapi/v1/ping": {}, "/fapi/v1/time": {"serverTime": 1_795_000_000_000},
             "/fapi/v1/accountConfig": {"canTrade": True, "dualSidePosition": self.dual, "multiAssetsMargin": False},
             "/fapi/v3/account": {"assets": [{"asset": "USDT", "walletBalance": "100.0", "availableBalance": "90"}],
                                  "positions": []},
             "/sapi/v1/account/apiRestrictions": {"enableFutures": self.enable_futures, "enableWithdrawals": self.withdrawals,
                                                  "enableInternalTransfer": False, "permitsUniversalTransfer": False,
                                                  "ipRestrict": True, "enableReading": True},
             "/fapi/v1/exchangeInfo": {"symbols": [{"symbol": "BTCUSDT", "filters": [
                 {"filterType": "MARKET_LOT_SIZE", "stepSize": "0.001", "minQty": "0.001"},
                 {"filterType": "MIN_NOTIONAL", "notional": "100"}]}]},
             "/fapi/v1/premiumIndex": {"markPrice": "60000.0"},
             "/fapi/v1/order/test": {"clientOrderId": q.get("newClientOrderId"), "status": "NEW"},
             "/fapi/v3/positionRisk": [{"symbol": "BTCUSDT", "positionSide": "BOTH", "positionAmt": "0.01",
                                        "entryPrice": "60000", "markPrice": "60100", "unRealizedProfit": "1"}],
             "/fapi/v1/openOrders": [{"symbol": "BTCUSDT", "clientOrderId": "c1", "orderId": 1, "side": "SELL",
                                      "type": "STOP_MARKET", "status": "NEW", "origQty": "0.01", "executedQty": "0"}],
             }.get(p)
        if r is None:
            raise AssertionError(f"unexpected call {method} {p}")
        return 200, json.dumps(r)


def _svc(tmp_path=None, fake=None, persistent=True, live_keys=True):
    cfg = load_config(None)
    # the read-only LIVE code path is kept for a later stage; it is LOCKED by default (live_keys_accepted: False)
    cfg.binance_link.live_keys_accepted = live_keys
    st = _store(tmp_path) if persistent else SecretStore(None, None, "test: yok")
    return LinkService(cfg, store=st, transport=fake or FakeBinance()), fake


def _no_secret(obj):
    s = json.dumps(obj, default=str)
    return SECRET not in s and KEY not in s


def test_live_read_only_test_all_checks_and_no_order_calls(tmp_path):
    fake = FakeBinance()
    sv, _ = _svc(tmp_path, fake)
    assert sv.environment == "TESTNET"                # BINANCE DEMO (PAPER execution removed)
    code, out = sv.run_test({"env": "LIVE", "api_key": KEY, "api_secret": SECRET})
    assert code == 200 and _no_secret(out) and _no_secret(sv.status())
    assert {k: v["state"] for k, v in out["checks"].items()} == \
        {"server": "OK", "auth": "OK", "account": "OK", "trade_permission": "OK"}
    assert out["last_success_ms"] and out["warnings"] == []
    hosts = {c[1] for c in fake.calls}
    assert hosts <= {"fapi.binance.com", "api.binance.com"}                    # LIVE hosts only
    assert all(c[0] == "GET" for c in fake.calls)                              # read-only
    assert not any("order" in c[2] for c in fake.calls)
    assert not sv.store.info("LIVE")["stored"]                                 # testing never stores


def test_testnet_trade_permission_is_not_claimed(tmp_path):
    fake = FakeBinance()
    sv, _ = _svc(tmp_path, fake)
    code, out = sv.run_test({"env": "TESTNET", "api_key": KEY, "api_secret": SECRET})
    assert out["checks"]["trade_permission"]["state"] == "NOT_VERIFIED"
    assert "doğrulanamadı" in out["checks"]["trade_permission"]["detail"]
    assert {c[1] for c in fake.calls} == {"demo-fapi.binance.com"}


def test_auth_failure_and_unreachable_server_are_explicit(tmp_path):
    sv, _ = _svc(tmp_path, FakeBinance(auth_ok=False))
    out = sv.run_test({"env": "LIVE", "api_key": KEY, "api_secret": SECRET})[1]
    assert out["checks"]["server"]["state"] == "OK" and out["checks"]["auth"]["state"] == "FAILED"
    assert "-2015" in out["checks"]["auth"]["detail"]
    assert out["checks"]["account"]["state"] == out["checks"]["trade_permission"]["state"] == "NOT_VERIFIED"
    assert out["last_success_ms"] is None
    sv2, _ = _svc(tmp_path, FakeBinance(reachable=False))
    out = sv2.run_test({"env": "LIVE", "api_key": KEY, "api_secret": SECRET})[1]
    assert [v["state"] for v in out["checks"].values()] == ["FAILED", "NOT_VERIFIED", "NOT_VERIFIED", "NOT_VERIFIED"]
    out = sv2.run_test({"env": "PAPER"})
    assert out[0] == 400


def test_futures_permission_off_and_withdrawals_on_are_reported(tmp_path):
    sv, _ = _svc(tmp_path, FakeBinance(enable_futures=False, withdrawals=True))
    out = sv.run_test({"env": "LIVE", "api_key": KEY, "api_secret": SECRET})[1]
    assert out["checks"]["trade_permission"]["state"] == "FAILED"
    assert any("Para çekme" in w for w in out["warnings"])
    gates = {g["id"]: g["state"] for g in sv.live_gates()["gates"]}
    assert gates["withdrawals_off"] == "FAILED"


def test_environments_never_mix_hosts():
    cfg = load_config(None)
    cfg.binance_link.environments.TESTNET.rest_url = "https://fapi.binance.com"        # misconfiguration
    cfg.binance_link.environments.TESTNET.allowed_hosts = ["fapi.binance.com", "demo-fapi.binance.com"]
    sv = LinkService(cfg, store=SecretStore(None, None, "x"), transport=FakeBinance())
    out = sv.run_test({"env": "TESTNET", "api_key": KEY, "api_secret": SECRET})[1]
    assert out["checks"]["server"]["state"] == "FAILED" and "izin verilmeyen" in out["checks"]["server"]["detail"]
    with pytest.raises(LinkError):
        SignedClient("http://fapi.binance.com", {"fapi.binance.com"})                     # no plain HTTP


def test_save_replace_delete_and_secret_never_returned(tmp_path):
    sv, _ = _svc(tmp_path)
    code, r = sv.save({"env": "LIVE", "api_key": KEY, "api_secret": SECRET})
    assert code == 200 and _no_secret(r) and r["credentials"]["masked_key"].startswith(KEY[:4])
    assert sv.save({"env": "LIVE", "api_key": KEY, "api_secret": SECRET})[0] == 409            # replace needs intent
    assert sv.save({"env": "LIVE", "api_key": KEY, "api_secret": SECRET, "replace": True})[0] == 200
    assert sv.save({"env": "LIVE", "api_key": "kısa", "api_secret": SECRET, "replace": True})[0] == 400
    code, out = sv.run_test({"env": "LIVE"})                                                   # uses the stored key
    assert out["credential_source"] == "güvenli kayıt" and out["checks"]["auth"]["state"] == "OK"
    assert _no_secret(sv.status())
    assert sv.delete({"env": "LIVE"})[0] == 400                                               # confirm required
    assert sv.delete({"env": "LIVE", "confirm": True})[1]["deleted"]
    assert not sv.store.info("LIVE")["stored"]


def test_save_without_secure_storage_is_refused(tmp_path):
    sv, _ = _svc(persistent=False)
    code, r = sv.save({"env": "LIVE", "api_key": KEY, "api_secret": SECRET})
    assert code == 409 and "kalıcı" in r["error"] and "MEMOBOT_SECRET_KEY" in r["hint"]
    assert sv.run_test({"env": "LIVE", "api_key": KEY, "api_secret": SECRET})[1]["checks"]["auth"]["state"] == "OK"


def test_testnet_order_acceptance_test_is_separate_and_testnet_only(tmp_path):
    fake = FakeBinance()
    sv, _ = _svc(tmp_path, fake)
    assert sv.testnet_order_test({"env": "LIVE", "confirm": True, "api_key": KEY, "api_secret": SECRET})[0] == 400
    assert sv.testnet_order_test({"env": "TESTNET", "api_key": KEY, "api_secret": SECRET})[0] == 400   # confirm
    code, r = sv.testnet_order_test({"env": "TESTNET", "confirm": True, "api_key": KEY, "api_secret": SECRET})
    assert r["result"]["state"] == "ACCEPTED"
    posts = [c for c in fake.calls if c[0] == "POST"]
    assert [c[2] for c in posts] == ["/fapi/v1/order/test"] and posts[0][1] == "demo-fapi.binance.com"
    q = posts[0][3]
    assert float(q["quantity"]) * 60000 >= 100 and q["newClientOrderId"].startswith("memobot-test-")
    assert not any(c[2] == "/fapi/v1/order" for c in fake.calls)


def test_live_cannot_be_enabled_and_starts_as_paper(tmp_path):
    sv, _ = _svc(tmp_path)
    g = sv.live_gates()
    assert g["can_enable"] is False and g["gates"][0]["state"] == "MISSING"
    assert sv.live_enable({"step": 1, "confirm_text": "yanlış"})[0] == 400
    code, r = sv.live_enable({"step": 1, "confirm_text": "LIVE RİSKİNİ ANLIYORUM"})
    assert code == 409 and any(x["id"] == "adapter" for x in r["missing"])
    assert sv.live_enable({"step": 2})[0] == 400                    # step 1 never armed
    sv.set_environment("LIVE")
    assert LinkService(load_config(None), store=sv.store, transport=FakeBinance()).environment == "TESTNET"


def test_sync_snapshot_events_reconcile_and_order_states(tmp_path):
    fake = FakeBinance()
    sv, _ = _svc(tmp_path, fake)
    cl = sv._client("LIVE", KEY, SECRET)
    snap = sv.snapshot("LIVE", cl)
    assert snap["positions"][0]["amount"] == 0.01 and snap["open_orders"][0]["status"] == "NEW"
    sv.sync["LIVE"]["snapshot"] = json.loads(json.dumps(snap))
    sv.apply_event("LIVE", {"e": "ORDER_TRADE_UPDATE", "E": 1, "o": {"s": "BTCUSDT", "c": "c1", "i": 1, "S": "SELL",
                                                                   "o": "STOP_MARKET", "X": "FILLED", "q": "0.01", "z": "0.01"}})
    sv.apply_event("LIVE", {"e": "ACCOUNT_UPDATE", "E": 2, "a": {"m": "ORDER", "B": [{"a": "USDT", "wb": "101"}],
                                                               "P": [{"s": "BTCUSDT", "ps": "BOTH", "pa": "0"}]}})
    local = sv.sync["LIVE"]["snapshot"]
    assert local["open_orders"] == [] and local["positions"] == []
    diff = LinkService.reconcile(local, snap)                       # exchange still shows the order/position
    assert {d["kind"] for d in diff} == {"ORDER", "POSITION"}
    assert order_state("NEW") == "NEW" and order_state("SOMETHING_ELSE") == "UNKNOWN"
    assert all(c[0] == "GET" for c in fake.calls)


def test_api_credential_endpoints_are_local_only_and_never_echo_the_secret(tmp_path):
    from memobot import api as A
    sv, _ = _svc(tmp_path)

    class Srv:
        cfg = load_config(None)
        link = sv

    def call(peer, host, body, path="/api/binance/test"):
        ctx = A.Ctx(Srv())
        ctx.req = {"peer": peer, "headers": {"host": host}}
        return run(A.handle(ctx, "POST", path, {}, body, 1))
    body = {"env": "LIVE", "api_key": KEY, "api_secret": SECRET}
    assert call("192.168.1.5", "127.0.0.1:8787", dict(body))[0] == 403
    assert call("127.0.0.1", "evil.example:8787", dict(body))[0] == 403          # DNS rebinding
    code, out = call("127.0.0.1", "127.0.0.1:8787", dict(body))
    assert code == 200 and _no_secret(out)
    sv.run_test = lambda b: (_ for _ in ()).throw(RuntimeError(SECRET))          # an internal error
    code, out = call("127.0.0.1", "localhost:8787", dict(body))
    assert code == 500 and _no_secret(out)
    code, st = run(A.handle(A.Ctx(Srv()), "GET", "/api/binance/status", {}, None, 1))
    assert code == 200 and _no_secret(st) and st["environment"] == "TESTNET"


def test_remote_tailscale_user_can_only_run_readonly_test_with_stored_key(tmp_path):
    from types import SimpleNamespace
    from memobot import api as A
    sv, _ = _svc(tmp_path)
    seen = []
    sv.run_test = lambda b: (seen.append(dict(b)), (200, {"ok": True}))[1]
    cfg = load_config(None)
    cfg = SimpleNamespace(**{**vars(cfg), "remote_control": SimpleNamespace(tailscale_logins=["memo@gmail.com"])}) \
        if not hasattr(cfg, "remote_control") else cfg
    if hasattr(cfg.remote_control, "tailscale_logins"):
        try:
            cfg.remote_control.tailscale_logins = ["memo@gmail.com"]
        except Exception:                                    # noqa: BLE001 - dondurulmuş dataclass
            cfg = SimpleNamespace(**{k: getattr(cfg, k) for k in dir(cfg) if not k.startswith("_")},
                                  remote_control=SimpleNamespace(tailscale_logins=["memo@gmail.com"]))

    class Srv:
        link = sv
    Srv.cfg = cfg
    ts = {"host": "lap.tail1.ts.net", "origin": "https://lap.tail1.ts.net", "tailscale-user-login": "memo@gmail.com"}

    def call(path, body, login="memo@gmail.com"):
        ctx = A.Ctx(Srv())
        ctx.req = {"peer": "127.0.0.1", "headers": {**ts, "tailscale-user-login": login}}
        return run(A.handle(ctx, "POST", path, {}, body, 1))
    code, _ = call("/api/binance/test", {"env": "TESTNET", "api_key": KEY, "api_secret": SECRET})
    assert code == 200 and seen == [{"env": "TESTNET"}]                       # gövdedeki anahtar atıldı
    assert call("/api/binance/save", {"env": "TESTNET", "api_key": KEY, "api_secret": SECRET})[0] == 403
    assert call("/api/binance/environment", {"env": "LIVE"})[0] == 403
    assert call("/api/binance/test", {"env": "TESTNET"}, login="baska@gmail.com")[0] == 403
