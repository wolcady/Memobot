"""News hub + common signal score.  Feeds / API answers / WebSocket messages are TEST FIXTURES (labelled);
nothing is fetched from the network."""
import json

import pytest

from newshub import classify as C
from newshub.keys import ProviderKeys
from newshub.registry import AssetRegistry, base_of
from newshub.service import MARKET, NewsHub
from orchestrator import signal_score as SS

T = 1_795_856_400_000                       # 28.11.2026 09:00 UTC (fixture feeds are dated 08:00 UTC)


def rss(items):
    x = "".join(f"<item><title>{t}</title><link>{u}</link><guid>{u}</guid>"
                f"<pubDate>Sat, 28 Nov 2026 08:00:00 GMT</pubDate><description>{d}</description></item>" for t, u, d in items)
    return f'<?xml version="1.0"?><rss version="2.0"><channel><title>fixture</title>{x}</channel></rss>'


def hub(tmp_path=None, active=None, environ=None):
    clk = {"t": T}
    h = NewsHub(str(tmp_path) if tmp_path else None, clock=lambda: clk["t"],
                keys=ProviderKeys(None, environ=environ or {}))
    h.set_active(active or {"BTCUSDT": "BTC", "ETHUSDT": "ETH", "SOLUSDT": "SOL", "1000PEPEUSDT": "1000PEPE",
                            "NEARUSDT": "NEAR", "FOOBARUSDT": "FOOBAR"})
    return h, clk


def test_registry_maps_multiplier_contracts_and_marks_unknown_assets_unmapped():
    assert base_of("1000PEPEUSDT", "1000PEPE") == ("PEPE", 1000) and base_of("SOLUSDT") == ("SOL", 1)
    r = AssetRegistry(None).resolve({"1000PEPEUSDT": "1000PEPE", "FOOBARUSDT": "FOOBAR", "BTCUSDT": None})
    assert r["1000PEPEUSDT"]["canonical_asset_id"] == "pepe" and r["1000PEPEUSDT"]["symbol_multiplier"] == 1000
    assert r["FOOBARUSDT"]["mapping_status"] == "UNMAPPED" and r["FOOBARUSDT"]["official_sources"] == []
    assert r["BTCUSDT"]["official_status"] == "OK" and r["SOLUSDT" if "SOLUSDT" in r else "BTCUSDT"]


def test_asset_matching_needs_names_for_ambiguous_tickers():
    h, _ = hub()
    e = h.entries
    assert "NEAR" not in C.match_assets("Markets near record highs", "", e)
    assert C.match_assets("NEAR Protocol ships sharding upgrade", "", e) == {"NEAR": "ad / takma ad eşleşmesi: NEAR Protocol"}
    assert "SOL" in C.match_assets("Solana validators approve fee change", "", e)
    assert C.match_assets("FOOBAR rallies 40%", "", e) == {}                         # unmapped: never attached
    assert "PEPE" in C.match_assets("Traders pile into $PEPE", "", e)


def test_coverage_follows_the_active_list_not_only_btc_eth():
    h, _ = hub()
    cov = {c["symbol"]: c for c in h.coverage()}
    assert set(cov) == {"BTCUSDT", "ETHUSDT", "SOLUSDT", "1000PEPEUSDT", "NEARUSDT", "FOOBARUSDT"}
    assert cov["SOLUSDT"]["official"] == "NO_OFFICIAL_SOURCE" and cov["BTCUSDT"]["official"] != "NO_OFFICIAL_SOURCE"
    assert cov["FOOBARUSDT"]["mapping_status"] == "UNMAPPED" and "UNMAPPED" in cov["FOOBARUSDT"]["note"]
    assert cov["SOLUSDT"]["cryptopanic"] == "API_KEY_REQUIRED"
    h.set_active({"BTCUSDT": "BTC", "DOGEUSDT": "DOGE"})
    assert {c["symbol"] for c in h.coverage()} == {"BTCUSDT", "DOGEUSDT"}


def test_shared_feed_ingest_events_market_wide_and_per_coin_feeds():
    h, clk = hub()
    body = rss([("Solana mainnet outage halts block production", "https://ex.com/a", ""),
                ("Fed holds rates steady, signals patience", "https://ex.com/b", ""),
                ("Ethereum developers set date for upgrade", "https://ex.com/c", "")])
    h.on_shared_fetch("coindesk", {"http_status": 200, "body": body})
    assert h.provider_status("coindesk") == "OK"
    sol = h.feed(asset="SOL")
    assert {e["event_type"] for e in sol} == {"NETWORK_UPGRADE_OUTAGE", "MACRO_MARKET"}      # own + market-wide
    out = next(e for e in sol if e["event_type"] == "NETWORK_UPGRADE_OUTAGE")
    assert out["assets"] == {"SOL": "ad / takma ad eşleşmesi: Solana"} and out["direction"] == "NEGATIVE"
    assert out["impact"] == {"LONG": "OPPOSING", "SHORT": "SUPPORTIVE"} and out["verification"] == "UNVERIFIED"
    assert "Solana" in out["summary_tr"] and out["url"] == "https://ex.com/a" and out["received_ms"] == T
    assert not any("Solana" in e["title"] for e in h.feed(asset="ETH"))               # not shown on ETH
    assert any("Ethereum" in e["title"] for e in h.feed(asset="ETH"))
    macro = next(e for e in sol if e["event_type"] == "MACRO_MARKET")
    assert macro["market_wide"] and MARKET in macro["assets"]


def test_verification_official_corroborated_syndicated_and_conflicting():
    h, clk = hub()
    h.on_shared_fetch("cointelegraph", {"http_status": 200, "body": rss([("Hackers drain $40 million from Solana DeFi lender",
                                                                             "https://ct/a", "")])})
    ev = next(e for e in h.feed(asset="SOL") if e["event_type"] == "HACK_EXPLOIT_INSOLVENCY")
    assert ev["verification"] == "UNVERIFIED" and ev["independent_sources"] == 1
    # syndicated copy of the same headline by another outlet: not independent
    h.ingest("coindesk", [{"key": "cd1", "title": "Hackers drain $40 million from Solana DeFi lender", "url": "https://cd/a",
                           "publisher": "Syndicator"}])
    ev = next(e for e in h.feed(asset="SOL") if e["event_type"] == "HACK_EXPLOIT_INSOLVENCY")
    assert ev["independent_sources"] == 1 and ev["verification"] == "UNVERIFIED" and ev["reports"] == 2
    h.ingest("coindesk", [{"key": "cd2", "title": "Solana lender exploited, $40 million drained by attackers",
                           "url": "https://cd/b", "publisher": "CoinDesk"}])
    ev = next(e for e in h.feed(asset="SOL") if e["event_type"] == "HACK_EXPLOIT_INSOLVENCY")
    assert ev["verification"] == "CORROBORATED" and ev["independent_sources"] >= 2
    h.ingest("coindesk", [{"key": "cd3", "title": "Solana lender denies hackers drained $40 million", "url": "https://cd/c",
                           "publisher": "Another"}])
    ev = next(e for e in h.feed(asset="SOL") if e["event_type"] == "HACK_EXPLOIT_INSOLVENCY")
    assert ev["verification"] == "CONFLICTING_REPORTS" and ev["impact"]["LONG"] == "UNCERTAIN"
    h.on_shared_fetch("binance_announcements", {"http_status": 200, "body": (
        '<a href="/en/support/announcement/detail/0123456789abcdef0123456789abcdef">'
        'Binance Will Delist 1000PEPEUSDT Perpetual Contract — Pepe memecoin</a>')})
    ev = next(e for e in h.feed(asset="PEPE") if e["event_type"] == "EXCHANGE_LISTING")
    assert ev["verification"] == "VERIFIED_OFFICIAL" and ev["direction"] == "NEGATIVE"


def test_provider_failure_is_not_no_news_and_score_flags_unavailable():
    h, clk = hub()
    for pid in ("coindesk", "cointelegraph", "binance_announcements"):
        h.on_shared_fetch(pid, {"failure": {"stage": "proxy_connect", "detail": "403"}})
    assert h.provider_status("coindesk") == "ERROR" and "proxy_connect" in h.state["coindesk"]["last_error"]
    n = h.signal_news("SOLUSDT", T)
    assert n["available"] is False
    r = SS.compute(strategy_id="S02_EMA_TREND", direction="LONG", strategy_result={"result": "LONG", "conditions": []},
                   market_context=None, entry=100, stop=99, news=n)
    # unavailable is NOT "no news": the component is unknown (not 50) and the score is partial
    assert r["components"]["news_context"] is None and SS.NEWS_SOURCE_UNAVAILABLE in r["flags"]
    assert r["status"] == "PARTIAL" and r["signal_score"] is None and r["partial_max"] == 90.0
    assert r["missing_components"] == ["news_context"] and r["contributions"]["news_context"]["points"] is None


def test_signal_news_uses_only_events_known_by_the_cutoff():
    h, clk = hub()
    h.on_shared_fetch("coindesk", {"http_status": 200, "body": rss([("Binance Will List Solana staking product", "https://x/1", "")])})
    clk["t"] = T + 3_600_000
    h.ingest("coindesk", [{"key": "late", "title": "Solana outage halts network", "url": "https://x/2", "publisher": "CoinDesk"}])
    early = h.signal_news("SOLUSDT", T + 1000)
    assert [i["title"] for i in early["items"]] and all("outage" not in (i["title"] or "") for i in early["items"])


def test_keys_are_masked_never_returned_and_scrubbed(tmp_path):
    env = {"CRYPTOPANIC_API_KEY": "cp-secret-123456789"}
    h, _ = hub(environ=env)
    src = {s["provider"]: s for s in h.sources()}
    assert src["cryptopanic"]["status"] != "API_KEY_REQUIRED" and src["cryptopanic"]["key"]["masked"] != env["CRYPTOPANIC_API_KEY"]
    assert "cp-secret-123456789" not in json.dumps(h.sources())
    h2, _ = hub()
    assert h2.provider_status("cryptopanic") == "API_KEY_REQUIRED" and h2.provider_status("whale_alert") == "API_KEY_REQUIRED"
    from newshub.service import scrub
    assert "cp-secret" not in scrub("GET https://cryptopanic.com/api/x?auth_token=cp-secret-123456789&public=true failed")


def test_cryptopanic_adapter_uses_provider_tags_and_original_publisher():
    env = {"CRYPTOPANIC_API_KEY": "cp-secret-123456789"}
    got = {}

    def http(url, ua, timeout, etag=None, lm=None):
        got["url"] = url
        return {"http_status": 200, "headers": {}, "body": json.dumps({"results": [
            {"id": 7, "slug": "x", "title": "Network update lands", "published_at": "2026-11-28T08:00:00Z",
             "source": {"title": "The Block", "domain": "theblock.co"}, "currencies": [{"code": "SOL"}]}]})}
    h, _ = hub(environ=env)
    h.http = http
    h._fetch_cryptopanic()
    ev = h.feed(asset="SOL")[0]
    assert ev["assets"]["SOL"] == "sağlayıcının varlık etiketi" and ev["publishers"] == ["The Block"]
    assert "currencies=" in got["url"] and h.provider_status("cryptopanic") == "OK"


def test_whale_transfers_dedupe_labels_and_unsupported_assets():
    h, _ = hub()
    h.whale_status = {"at_ms": T, "chains": [{"name": "solana", "symbols": ["SOL", "USDC"]},
                                             {"name": "bitcoin", "symbols": ["BTC"]}]}
    sup, why = h.whale_symbols()
    assert set(sup) == {"SOL", "BTC"} and why["PEPE"] == "UNSUPPORTED_ASSET"
    cov = {c["symbol"]: c for c in h.coverage()}
    assert cov["SOLUSDT"]["onchain"] == "API_KEY_REQUIRED" and cov["1000PEPEUSDT"]["onchain"] == "UNSUPPORTED_ASSET"
    msg = {"channel_id": "x", "timestamp": 1795856000, "blockchain": "solana", "transaction_type": "transfer",
           "from": "unknown wallet", "to": "unknown wallet", "amounts": [{"symbol": "SOL", "amount": 50000, "value_usd": 9e6}],
           "text": "fixture", "transaction": {"height": 1, "hash": "abc"}}
    assert h.on_whale(msg) is True and h.on_whale(msg) is False                 # same hash + network: once
    [tr] = h.store.transfers(asset="SOL")
    assert tr["from"]["label"] is None and tr["from"]["verification"] == "UNLABELED" and tr["value_usd"] == 9e6
    assert "sinyali değildir" in tr["note"]
    msg2 = dict(msg, transaction={"height": 2, "hash": "def"}, **{"from": "Binance", "to": "Binance"})
    h.on_whale(msg2)
    assert h.store.transfers(asset="SOL")[0]["classification"] == "INTERNAL_TRANSFER_SAME_OWNER"


def test_critical_verified_event_alerts_once_and_notify_renders_it():
    from notify import messages as MSG
    h, _ = hub()
    got = []
    h.listener = got.append
    h.on_shared_fetch("binance_announcements", {"http_status": 200, "body": (
        '<a href="/en/support/announcement/detail/fedcba9876543210fedcba9876543210">'
        'Binance Will Delist Solana pairs after exploit review</a>')})
    h.recluster()
    assert len(got) == 1 and got[0]["assets"] == ["SOL"]
    n = MSG.classify(got[0], {"orders": {}, "fills": {}})[0]
    assert n["category"] == "news_critical" and "işlem sinyali değildir" in " ".join(n["lines"])


def test_signal_score_formula_weights_and_no_double_counting():
    mc = {"adx14": 30, "trend_15m": "UP", "trend_1h": "UP", "atr14": 2.0, "ema20": 100.0, "volume_ratio_vs_median20": 2.0,
          "taker_delta_ratio": 0.3}
    r = SS.compute(strategy_id="S04_DONCHIAN", direction="LONG", strategy_result={"result": "LONG", "conditions": []},
                   market_context=mc, entry=101.0, stop=98.0, news={"items": [], "available": True})
    c = r["components"]
    assert c == {"setup_quality": 60, "regime_fit": 100, "confirmation": 100, "entry_quality": 100, "news_context": 50}
    assert r["signal_score"] == pytest.approx(0.4 * 60 + 0.2 * 100 + 0.15 * 100 + 0.15 * 100 + 0.1 * 50)
    assert "ikincil" in r["detail"]["setup_quality"]["note"]
    # S02 already uses the EMA trend and S07 the volume: those checks are excluded, not scored twice
    r2 = SS.compute(strategy_id="S02_EMA_TREND", direction="LONG", strategy_result={"result": "LONG"}, market_context=mc,
                    entry=101.0, stop=98.0, news=None)
    assert r2["detail"]["regime_fit"]["excluded"] == ["ema_trend_15m"]
    r3 = SS.compute(strategy_id="S07_SQUEEZE", direction="LONG", strategy_result={"result": "LONG"}, market_context=mc,
                    entry=101.0, stop=98.0, news=None)
    assert "volume" not in [x["name"] for x in r3["detail"]["confirmation"]["checks"]]
    # mean reversion in a strong trend against it scores 0 on regime
    r4 = SS.compute(strategy_id="S09_PREV_DAY_FAIL", direction="SHORT", strategy_result={"result": "SHORT"},
                    market_context=mc, entry=101.0, stop=103.0, news=None)
    assert r4["components"]["regime_fit"] == 0
    assert SS.compute(strategy_id="S04_DONCHIAN", direction="LONG", strategy_result={"result": "HOLD"},
                      market_context=mc, entry=1, stop=0)["signal_score"] is None
    # spec scale: verified strong supportive 100, (unverified) supportive 75, verified critical opposing 0
    good = {"available": True, "items": [{"id": "e", "direction": "POSITIVE", "verified": True, "severity": "HIGH"}]}
    bad = {"available": True, "items": [{"id": "e", "direction": "POSITIVE", "verified": False, "severity": "HIGH"}]}
    k = dict(strategy_id="S04_DONCHIAN", direction="LONG", strategy_result={"result": "LONG"}, market_context=mc, entry=101.0,
             stop=98.0)
    assert SS.compute(news=good, **k)["components"]["news_context"] == 100
    assert SS.compute(news=bad, **k)["components"]["news_context"] == 75
    assert SS.compute(news=good, **{**k, "direction": "SHORT", "stop": 104.0})["components"]["news_context"] == 0


def test_news_scale_conflict_and_partial_score():
    k = dict(strategy_id="S04_DONCHIAN", direction="LONG", strategy_result={"result": "LONG"}, market_context=None,
             entry=101.0, stop=98.0)
    it = lambda **x: {"available": True, "items": [{"id": "e", **x}]}               # noqa: E731
    assert SS.compute(news=it(direction="POSITIVE", verified=True, severity="CRITICAL"), **k)["components"]["news_context"] == 100
    assert SS.compute(news=it(direction="POSITIVE", verified=False, severity="LOW"), **k)["components"]["news_context"] == 75
    assert SS.compute(news={"available": True, "items": []}, **k)["components"]["news_context"] == 50
    assert SS.compute(news=it(direction="NEGATIVE", verified=False, severity="HIGH"), **k)["components"]["news_context"] == 25
    r0 = SS.compute(news=it(direction="NEGATIVE", verified=True, severity="HIGH"), **k)
    assert r0["components"]["news_context"] == 0 and r0["contributions"]["news_context"] == {"points": 0.0, "max": 10.0}
    # SHORT: a verified negative event supports it
    assert SS.compute(news=it(direction="NEGATIVE", verified=True, severity="HIGH"),
                      **{**k, "direction": "SHORT", "stop": 104.0})["components"]["news_context"] == 100
    # most adverse decides
    mixed = {"available": True, "items": [{"id": "a", "direction": "POSITIVE", "verified": True, "severity": "HIGH"},
                                          {"id": "b", "direction": "NEGATIVE", "verified": False, "severity": "LOW"}]}
    assert SS.compute(news=mixed, **k)["components"]["news_context"] == 25
    c = SS.compute(news=it(direction="POSITIVE", verified=False, conflicting=True, severity="HIGH"), **k)
    assert c["status"] == "PARTIAL" and "CONFLICTING_REPORTS" in c["flags"] and c["components"]["news_context"] is None
    full = SS.compute(news=it(direction="POSITIVE", verified=False, severity="LOW"), **k)
    assert full["contributions"]["news_context"] == {"points": 7.5, "max": 10.0}           # 75 -> 7,5 / 10
    assert c["signal_score_partial"] == pytest.approx(full["signal_score"] - 7.5) and c["rank_score"] == c["signal_score_partial"]


def test_expired_news_is_not_used_for_a_decision_and_validity_is_configurable():
    h, clk = hub()
    h.on_shared_fetch("coindesk", {"http_status": 200, "body": rss([("Fed signals rate cut as inflation cools", "https://x/m", "")])})
    ev = [e for e in h.feed() if e["event_type"] == "MACRO_MARKET"][0]
    assert ev["validity_hours"] == 12 and ev["valid_until_ms"] == ev["published_ms"] + 12 * 3_600_000
    in_window = h.signal_news("BTCUSDT", ev["published_ms"] + 11 * 3_600_000)
    late = h.signal_news("BTCUSDT", ev["published_ms"] + 13 * 3_600_000)
    assert any(i["id"] == ev["event_id"] for i in in_window["items"])
    assert all(i["id"] != ev["event_id"] for i in late["items"]) and late["available"] is True   # scan OK, nothing valid
    assert in_window["items"][0]["url"] == "https://x/m" and in_window["items"][0]["published_ms"] == ev["published_ms"]
    code, _ = h.update_settings({"validity_hours": {"MACRO_MARKET": 24}})
    assert code == 200 and any(i["id"] == ev["event_id"] for i in h.signal_news("BTCUSDT", ev["published_ms"] + 13 * 3_600_000)["items"])
    code, body = h.update_settings({"validity_hours": {"NOPE": 1}})
    assert code == 400
