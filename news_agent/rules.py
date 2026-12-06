"""Deterministic relevance and classification rules (analysis_version rules-1.0.0).

Each output field carries a short rationale and the source reference.  Positive or negative
wording of an article never sets the possible market direction by itself; direction comes
only from the explicit event rules below and is UNKNOWN otherwise.  No confidence numbers,
no price targets.
"""
from __future__ import annotations

import re

from .constants import ANALYSIS_UNAVAILABLE

W = re.IGNORECASE

BTC_RE = re.compile(r"\b(bitcoin|btc|xbt|btcusdt)\b", W)
BTC_NOT = re.compile(r"\b(bitcoin cash|bitcoin sv|bitcoin gold|wrapped bitcoin|wbtc|bch|bsv)\b", W)
ETH_RE = re.compile(r"\b(ethereum|eth|ethusdt|ether)\b", W)
ETH_NOT = re.compile(r"\b(ethereum classic|ethereum pow|ethw|etc)\b", W)
ETHER_ONLY = re.compile(r"\bether\b", W)
CRYPTO_CTX = re.compile(r"\b(crypto|token|blockchain|staking|validator|defi|stablecoin|etf|network|"
                        r"price|ethereum|eth|coin)\b", W)
USDT_RE = re.compile(r"\b(usdt|tether)\b", W)
USDT_OPS = re.compile(r"\b(reserve|attestation|redemption|redeem|mint|freeze|frozen|peg|depeg|de-peg|"
                      r"blacklist|chain support|discontinue|halt|audit)\b", W)
CRYPTO_REG = re.compile(r"\b(crypto(?:currency|-asset| asset)?s?|digital asset|spot bitcoin|spot ether|"
                        r"bitcoin|ether|ethereum)\b", W)

SPOT_RE = re.compile(r"\bspot\b", W)
PERP_RE = re.compile(r"\b(usd[sⓢ]?-?m|usdⓢ-m|perpetual|futures)\b", W)
DELIVERY_RE = re.compile(r"\b(quarterly|delivery|bi-quarterly|\d{4} futures)\b", W)
MAINT_RE = re.compile(r"\b(maintenance|upgrade|system upgrade|downtime|suspend|suspension|interruption|"
                      r"outage)\b", W)
DEPWD_RE = re.compile(r"\b(deposits?|withdrawals?)\b", W)
CONTRACT_RE = re.compile(r"\b(tick size|funding rate|funding interval|leverage (?:and )?margin|margin tier|"
                         r"price protection|contract specification|settlement|delist|launch usd)", W)

ETF_RE = re.compile(r"\b(etf|exchange-traded|spot bitcoin|spot ether)\b", W)
UPGRADE_RE = re.compile(r"\b(hard fork|upgrade|mainnet|testnet|eip-\d+|pectra|fusaka|glamsterdam|release|"
                        r"released|soft fork|activation)\b", W)
SECURITY_RE = re.compile(r"\b(vulnerabilit(y|ies)|exploit|attack|hack(ed)?|security advisory|cve-\d+|"
                         r"disclosure|bug)\b", W)
PAST_FIX_RE = re.compile(r"\b(disclosure|disclosed|fixed in|patched|was fixed|affecting .*?< ?v?\d|"
                         r"affecting versions|prior to)\b", W)
ACTIVE_RE = re.compile(r"\b(ongoing|currently|under attack|actively exploited|halted|chain split|"
                       r"network (?:halt|stall|outage)|finality (?:loss|incident))\b", W)
DISRUPT_RE = re.compile(r"\b(chain split|network (?:halt|stall|outage)|finality (?:loss|incident)|"
                        r"block production (?:stopped|halted))\b", W)
RESOLVED_RE = re.compile(r"\b(resolved|restored|completed|has been fixed|back to normal|resumed)\b", W)
CANCEL_RE = re.compile(r"\b(cancel(?:led|ed)|postponed|called off)\b", W)
ONGOING_RE = re.compile(r"\b(investigating|ongoing|currently experiencing|under maintenance)\b", W)
RETRACT_RE = re.compile(r"(\bretracted\b|\bretraction\b|^\s*\[retracted\])", W)
CORRECT_RE = re.compile(r"(\bcorrection\b|\bcorrected\b|\bupdated:)", W)
DENY_RE = re.compile(r"\b(denies|denied|refutes|false report|not true|fake)\b", W)
APPROVE_RE = re.compile(r"\b(approv(e|es|ed|al)|grants?)\b", W)
REJECT_RE = re.compile(r"\b(reject(s|ed)?|disapprov(e|es|ed)|denies|denied)\b", W)
DEPEG_RE = re.compile(r"\b(depeg|de-peg|lost (?:its )?peg|halt(ed)? redemptions?|freezes all)\b", W)

OPINION_RE = re.compile(r"(\bopinion\b|/opinion/|\bop-ed\b|\bcolumn\b)", W)
SPONSORED_RE = re.compile(r"(\bsponsored\b|\bpress release\b|/press-releases?/|\bpartner content\b|"
                          r"\bpaid content\b)", W)
PREDICT_RE = re.compile(r"(\bprice (?:prediction|analysis|forecast|target)s?\b|\bcould (?:hit|reach)\b|"
                        r"\bwill (?:hit|reach)\b.*\$|/price-analysis/|\bprice predictions\b)", W)

CPI_RE = re.compile(r"CPI for all items (rises|increases|falls|decreases|declines|is unchanged|unchanged)"
                    r"(?:\s+(-?\d+(?:\.\d+)?)\s*(?:%|percent))?", W)
PPI_RE = re.compile(r"PPI for final demand (rises|increases|falls|decreases|declines|is unchanged|unchanged|advances)"
                    r"(?:\s+(-?\d+(?:\.\d+)?)\s*(?:%|percent))?", W)
NFP_RE = re.compile(r"payroll employment (rises|increases|declines|decreases|edges (?:up|down)|changes little|"
                    r"is little changed)(?: by)?\s*([\d,]+)?", W)
UNRATE_RE = re.compile(r"unemployment rate (?:rises to|falls to|declines to|at|remains at|is|edges up to|"
                       r"edges down to|changes little at)\s*(\d+(?:\.\d+)?)\s*(?:%|percent)", W)


def _r(field, value, why, ref):
    return {"field": field, "value": value, "rationale": why, "source_ref": ref}


def analyse(source, item: dict) -> dict:
    """item: {title, summary, categories, link, published_ms}.  Returns the analysis body."""
    title, summary = item.get("title") or "", item.get("summary") or ""
    text = f"{title}\n{summary}"
    cats = " ".join(item.get("categories") or [])
    link = item.get("link") or ""
    ref = {"source_id": source.id, "url": link or None, "guid": item.get("guid")}
    rat, unc = [], []
    labels = []
    if source.tier == "secondary":
        if SPONSORED_RE.search(f"{title} {cats} {link}"):
            labels.append("SPONSORED")
        if OPINION_RE.search(f"{title} {cats} {link}"):
            labels.append("OPINION")
        if PREDICT_RE.search(f"{title} {cats} {link}"):
            labels.append("PRICE_PREDICTION")

    # ------------------------------------------------------------ relevance
    sym: dict[str, str] = {}
    btc = bool(re.search(r"(?<!wrapped )\bbitcoin\b(?!\s+(?:cash|sv|gold))", text, W)
               or re.search(r"\b(btc|xbt|btcusdt)\b", text, W))
    eth = bool(re.search(r"\bethereum\b(?!\s+(?:classic|pow))", text, W)
               or re.search(r"\b(eth|ethusdt)\b", text, W))
    if not eth and ETHER_ONLY.search(text):
        if CRYPTO_CTX.search(re.sub(r"\bether\b", "", text, flags=W)):
            eth = True
        else:
            unc.append("'ether' found without crypto context; treated as not Ethereum")
    if "BTC" in source.assets:
        btc = True
    if "ETH" in source.assets:
        eth = True
    if btc:
        sym["BTCUSDT"] = "mentions Bitcoin/BTC" if "BTC" not in source.assets else "Bitcoin Core primary source"
    if eth:
        sym["ETHUSDT"] = "mentions Ethereum/ETH" if "ETH" not in source.assets else "Ethereum Foundation primary source"

    etype, lifecycle, impact, direction = "OTHER", "REPORTED", "UNKNOWN", "UNKNOWN"
    macro = None

    if "MACRO" in source.assets:
        for s in ("BTCUSDT", "ETHUSDT"):
            sym[s] = "US macro release / monetary policy: affects USD liquidity for both contracts"
        if source.topic in ("monetary_policy", "fed_all", "fomc"):
            etype = "MONETARY_POLICY"
            impact = "HIGH" if re.search(r"\b(fomc|federal funds|monetary policy|statement)\b", text, W) else "MEDIUM"
            if source.topic == "fed_all" and not re.search(r"\b(monetary|fomc|rate|policy|discount)\b", text, W):
                sym.clear()
                rat.append(_r("relevance", None, "Fed press release not about monetary policy", ref))
        else:
            etype = "MACRO_RELEASE"
            macro = macro_values(source.topic, title + " " + summary)
            impact = "HIGH" if source.topic in ("cpi", "empsit") else "MEDIUM"
        rat.append(_r("event_type", etype, f"{source.publisher} official {source.topic} publication", ref))
        rat.append(_r("impact", impact, "CPI / payrolls / FOMC are major scheduled US macro events"
                      if impact == "HIGH" else "secondary US macro publication", ref))
        unc.append("direction depends on the outcome versus expectations, which these sources do not publish")

    elif source.id.startswith("binance"):
        perp = bool(PERP_RE.search(text))
        spot = bool(SPOT_RE.search(text))
        delivery = bool(DELIVERY_RE.search(text))
        names_pair = bool(re.search(r"\b(btcusdt|ethusdt|all (?:usd[sⓢ]?-?m )?(?:perpetual )?contracts|all symbols)\b",
                                    text, W))
        if MAINT_RE.search(text) and not DEPWD_RE.search(text):
            etype = "EXCHANGE_MAINTENANCE"
            if perp and not spot:
                for s in ("BTCUSDT", "ETHUSDT"):
                    sym[s] = "Binance futures system maintenance: platform-wide for USDⓈ-M"
                impact = "HIGH"
                rat.append(_r("impact", impact, "announcement names futures/perpetual trading", ref))
            elif spot and not perp:
                for s in ("BTCUSDT", "ETHUSDT"):
                    sym[s] = "Binance (venue) maintenance; spot only — not a perpetual trading halt"
                impact = "LOW"
                rat.append(_r("impact", impact, "spot maintenance; USDⓈ-M perpetual trading is not stated as affected",
                              ref))
                unc.append("spot maintenance is not interpreted as a perpetual futures interruption")
            else:
                for s in ("BTCUSDT", "ETHUSDT"):
                    sym[s] = "Binance venue maintenance (scope not stated per product)"
                impact = "MEDIUM"
                unc.append("announcement does not say which products are affected")
            lifecycle = "SCHEDULED"
        elif DEPWD_RE.search(text) and MAINT_RE.search(text):
            etype = "EXCHANGE_MAINTENANCE"
            impact = "LOW"
            lifecycle = "SCHEDULED"
            if btc or eth:
                rat.append(_r("impact", impact, "deposit/withdrawal maintenance for a token network on Binance; "
                              "this is not a halt of the blockchain itself", ref))
                unc.append("wallet maintenance is not interpreted as the network stopping")
            else:
                sym.clear()
                rat.append(_r("relevance", None, "deposit/withdrawal maintenance for other tokens", ref))
        elif CONTRACT_RE.search(text) or (perp and re.search(r"\b(launch|list|delist)\b", text, W)):
            etype = "CONTRACT_CHANGE"
            if delivery and not re.search(r"\bperpetual\b", text, W):
                impact = "LOW"
                unc.append("delivery (quarterly) futures, not the perpetual contract")
                if not (btc or eth):
                    sym.clear()
            elif names_pair or ((btc or eth) and perp):
                impact = "MEDIUM"
                for s in ("BTCUSDT", "ETHUSDT"):
                    if names_pair and (s.lower() in text.lower() or re.search(r"\ball\b", text, W)):
                        sym[s] = f"contract change naming {s} or all perpetual contracts"
            else:
                sym.clear()
                rat.append(_r("relevance", None, "contract change for other symbols", ref))
            lifecycle = "SCHEDULED"
        else:
            if not (btc or eth):
                sym.clear()
        if sym:
            rat.append(_r("event_type", etype, "Binance official announcement", ref))

    elif source.id == "tether_news" or (USDT_RE.search(text) and USDT_OPS.search(text)):
        if USDT_RE.search(text) and USDT_OPS.search(text):
            etype = "STABLECOIN_EVENT"
            for s in ("BTCUSDT", "ETHUSDT"):
                sym[s] = "USDT is the margin and settlement asset of both contracts"
            if DEPEG_RE.search(text):
                impact, direction = "CRITICAL", "POSSIBLY_NEGATIVE"
                rat.append(_r("direction", direction, "loss of peg / halted redemptions of the margin asset", ref))
            else:
                impact = "LOW"
            rat.append(_r("event_type", etype, "USDT operations/reserves topic", ref))
        elif source.id == "tether_news" and not (btc or eth):
            sym.clear()
            rat.append(_r("relevance", None, "Tether corporate news not about USDT operations", ref))

    elif source.id == "sec_press":
        if not CRYPTO_REG.search(text):
            sym.clear()
        else:
            etype = "ETF_EVENT" if ETF_RE.search(text) else "REGULATORY_DECISION"
            if not (btc or eth):
                for s in ("BTCUSDT", "ETHUSDT"):
                    sym[s] = "sector-wide crypto-asset regulation"
                impact = "MEDIUM"
            else:
                impact = "HIGH" if etype == "ETF_EVENT" else "MEDIUM"
            if etype == "ETF_EVENT" and APPROVE_RE.search(title) and not REJECT_RE.search(title):
                direction = "POSSIBLY_POSITIVE"
                rat.append(_r("direction", direction, "regulator approval of an ETF for the asset", ref))
            elif etype == "ETF_EVENT" and REJECT_RE.search(title):
                direction = "POSSIBLY_NEGATIVE"
                rat.append(_r("direction", direction, "regulator rejection of an ETF for the asset", ref))
            rat.append(_r("event_type", etype, "SEC press release about crypto assets", ref))

    else:                                                       # protocol + secondary news
        if SECURITY_RE.search(text):
            etype = "SECURITY_INCIDENT"
            if PAST_FIX_RE.search(text) and not ACTIVE_RE.search(text):
                lifecycle, impact = "RESOLVED", "LOW"
                rat.append(_r("lifecycle", lifecycle, "disclosure of an already fixed vulnerability; "
                              "not an active attack on the network", ref))
            elif DISRUPT_RE.search(text):
                etype, lifecycle, impact, direction = "NETWORK_DISRUPTION", "ONGOING", "CRITICAL", "POSSIBLY_NEGATIVE"
                rat.append(_r("event_type", etype, "network-level disruption wording", ref))
            elif ACTIVE_RE.search(text):
                lifecycle, impact, direction = "ONGOING", "HIGH", "POSSIBLY_NEGATIVE"
                rat.append(_r("direction", direction, "active security incident", ref))
            else:
                impact = "MEDIUM"
                unc.append("security topic without stated status")
        elif ETF_RE.search(text):
            etype = "ETF_EVENT"
            impact = "MEDIUM"
        elif UPGRADE_RE.search(text) and source.tier == "primary":
            etype = "PROTOCOL_UPGRADE"
            impact = "MEDIUM" if re.search(r"\b(hard fork|mainnet|activation|scheduled)\b", text, W) else "LOW"
        elif source.tier == "secondary":
            etype = "MARKET_COMMENTARY" if labels or re.search(r"\b(price|rally|slump|surge|analyst)\b", text, W) \
                else "OTHER"
            impact = "LOW" if etype == "MARKET_COMMENTARY" else "UNKNOWN"
        if source.tier == "secondary" and DISRUPT_RE.search(text) and etype != "NETWORK_DISRUPTION":
            etype, lifecycle, impact = "NETWORK_DISRUPTION", "ONGOING", "HIGH"
        if sym:
            rat.append(_r("event_type", etype, "keyword rule on title/summary", ref))

    if ONGOING_RE.search(title) and not RESOLVED_RE.search(title) and lifecycle == "SCHEDULED" \
            and etype == "EXCHANGE_MAINTENANCE":
        lifecycle = "ONGOING"                       # e.g. "... is currently experiencing an interruption"
    if RESOLVED_RE.search(title) and lifecycle in ("REPORTED", "ONGOING", "SCHEDULED"):
        lifecycle = "RESOLVED"
    elif CANCEL_RE.search(title):
        lifecycle = "CANCELLED"
    elif ONGOING_RE.search(title) and lifecycle == "REPORTED":
        lifecycle = "ONGOING"

    stance = "asserts"
    if RETRACT_RE.search(title):
        stance = "retracts"
    elif DENY_RE.search(title):
        stance = "denies"
    elif CORRECT_RE.search(title):
        stance = "corrects"

    fields_unknown = [k for k, v in (("impact", impact), ("direction", direction)) if v == "UNKNOWN"]
    return {
        "symbols": sym,
        "event_type": etype, "lifecycle": lifecycle, "impact": impact, "direction": direction,
        "content_labels": labels, "stance": stance, "macro": macro,
        "rationale": rat, "uncertainties": unc,
        "unknown_fields": {k: ANALYSIS_UNAVAILABLE for k in fields_unknown},
        "method": "rules",
    }


def macro_values(topic: str, text: str) -> dict:
    """Published value parsed from the official headline.  Previous, revised previous and
    expectation are not in these feeds: they stay null and no surprise is computed."""
    out = {"indicator": topic, "actual": None, "actual_unit": None, "actual_text": None,
           "previous": None, "previous_revised": None, "expectation": None, "expectation_source": None,
           "surprise": None, "surprise_note": "no expectation source configured; surprise not computed"}
    m = None
    if topic == "cpi":
        m = CPI_RE.search(text)
        if m:
            out.update(actual=0.0 if "unchanged" in m.group(1).lower() else _signed(m.group(1), m.group(2)),
                       actual_unit="percent m/m (CPI-U all items, SA)", actual_text=m.group(0))
    elif topic == "ppi":
        m = PPI_RE.search(text)
        if m:
            out.update(actual=0.0 if "unchanged" in m.group(1).lower() else _signed(m.group(1), m.group(2)),
                       actual_unit="percent m/m (PPI final demand)", actual_text=m.group(0))
    elif topic == "empsit":
        m = NFP_RE.search(text)
        if m and m.group(2):
            out.update(actual=_signed(m.group(1), m.group(2).replace(",", "")), actual_unit="persons, m/m change",
                       actual_text=m.group(0))
        u = UNRATE_RE.search(text)
        if u:
            out["unemployment_rate"] = float(u.group(1))
    return out


def _signed(verb: str, num: str | None):
    if num is None:
        return None
    v = float(num)
    return -abs(v) if re.search(r"fall|decreas|declin|down", verb, W) else v


def surprise(actual, expectation):
    """Only when both exist; never with a missing expectation."""
    if actual is None or expectation is None:
        return None
    return actual - expectation
