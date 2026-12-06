"""Deterministic rules: asset matching, event type, severity, direction (LONG / SHORT effect), syndication key,
Turkish summary.  Rules only - no model, no guessing beyond the keyword table below (shown in the UI)."""
from __future__ import annotations

import re
import unicodedata

TYPES = {
    "REGULATION_LEGAL": "Regülasyon / hukuk",
    "ETF_INSTITUTIONAL": "ETF / kurumsal akış",
    "EXCHANGE_LISTING": "Borsa listeleme / delist / işlem veya ağ bakım duyurusu",
    "NETWORK_UPGRADE_OUTAGE": "Ağ yükseltmesi, kesinti veya güvenlik açığı",
    "HACK_EXPLOIT_INSOLVENCY": "Hack / exploit / iflas / stablecoin depeg",
    "TOKEN_UNLOCK_GOVERNANCE": "Token unlock / vesting / governance",
    "MACRO_MARKET": "Makro ve genel piyasa olayı",
    "ONCHAIN_TRANSFER": "Büyük zincir üstü transfer",
    "OTHER": "Diğer",
}
# How long an event of a category may inform a decision (hours, from its publication / first report).  Engineering
# defaults, not optimised; editable on the Haberler page (settings.validity_hours) and documented in the README.
# An expired event is still listed in the feed but never used for a decision.
VALIDITY_HOURS = {
    "REGULATION_LEGAL": 72, "ETF_INSTITUTIONAL": 48, "EXCHANGE_LISTING": 72, "NETWORK_UPGRADE_OUTAGE": 24,
    "HACK_EXPLOIT_INSOLVENCY": 72, "TOKEN_UNLOCK_GOVERNANCE": 72, "MACRO_MARKET": 12, "ONCHAIN_TRANSFER": 2,
    "OTHER": 6,
}
# market-wide types: linked to every active coin when the text names no specific coin
MARKET_WIDE = {"REGULATION_LEGAL", "ETF_INSTITUTIONAL", "MACRO_MARKET", "HACK_EXPLOIT_INSOLVENCY", "EXCHANGE_LISTING"}

R = lambda *w: re.compile(r"\b(" + "|".join(w) + r")\b", re.I)   # noqa: E731
RULES = [   # (type, pattern, severity, direction)   first match wins
    ("HACK_EXPLOIT_INSOLVENCY", R("hack(?:ed|er|ers)?", "exploit(?:ed)?", "drain(?:ed)?", "stolen", "breach",
                                  "insolven\\w*", "bankrupt\\w*", "chapter 11", "de-?peg(?:ged|s)?", "rug ?pull"), "HIGH", "NEGATIVE"),
    ("EXCHANGE_LISTING", R("delist\\w*", "will delist", "removal of", "cease trading"), "HIGH", "NEGATIVE"),
    ("EXCHANGE_LISTING", R("will list", "listing", "launch(?:es)? .{0,30}perpetual", "futures will launch",
                           "adds? support"), "MEDIUM", "POSITIVE"),
    ("EXCHANGE_LISTING", R("maintenance", "suspend(?:s|ed)? (?:deposits|withdrawals)", "network upgrade support",
                           "wallet maintenance", "system upgrade"), "MEDIUM", "NEUTRAL"),
    ("NETWORK_UPGRADE_OUTAGE", R("outage", "halt(?:ed|s)?", "downtime", "vulnerabilit\\w*", "critical bug", "chain split",
                                 "reorg"), "HIGH", "NEGATIVE"),
    ("NETWORK_UPGRADE_OUTAGE", R("hard ?fork", "upgrade", "mainnet launch", "testnet", "release", "v\\d+\\.\\d+"),
     "MEDIUM", "UNKNOWN"),
    ("ETF_INSTITUTIONAL", R("etf approv\\w*", "approves? .{0,30}etf"), "HIGH", "POSITIVE"),
    ("ETF_INSTITUTIONAL", R("etf (?:reject\\w*|deni\\w*|delay\\w*)", "rejects? .{0,30}etf"), "HIGH", "NEGATIVE"),
    ("ETF_INSTITUTIONAL", R("etf", "inflows?", "outflows?", "treasury", "institutional", "blackrock", "fidelity"),
     "MEDIUM", "UNKNOWN"),
    ("REGULATION_LEGAL", R("sues", "lawsuit", "charged", "indict\\w*", "settle\\w*", "ban(?:s|ned)?",
                           "court", "sec", "cftc", "regulat\\w*", "mica", "license", "sanction\\w*", "fined"), "HIGH", "UNKNOWN"),
    ("TOKEN_UNLOCK_GOVERNANCE", R("unlock\\w*", "vesting", "governance", "proposal", "dao vote", "burn(?:s|ed)?",
                                  "airdrop", "tokenomics"), "MEDIUM", "UNKNOWN"),
    ("MACRO_MARKET", R("fed", "fomc", "rate cut", "rate hike", "inflation", "cpi", "ppi", "jobs report", "payrolls",
                       "recession", "tariff\\w*", "treasury yields?", "liquidations?"), "MEDIUM", "UNKNOWN"),
]
DENIAL = R("denie[sd]", "deny", "false report", "fake", "not true", "debunk\\w*", "refute[sd]?", "no evidence")
SEVERITY_ORDER = ["LOW", "MEDIUM", "HIGH", "CRITICAL"]
EFFECT_TR = {"SUPPORTIVE": "destekleyici", "OPPOSING": "karşıt", "NEUTRAL": "nötr", "UNCERTAIN": "belirsiz"}
VERIF_TR = {"VERIFIED_OFFICIAL": "resmî kaynakla doğrulandı", "CORROBORATED": "en az iki bağımsız kaynak",
            "UNVERIFIED": "tek kaynak (doğrulanmadı)", "CONFLICTING_REPORTS": "kaynaklar çelişiyor"}


def norm(s: str) -> str:
    s = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9 ]+", " ", s)


def _stem(w: str) -> str:
    for suf in ("ers", "ing", "ed", "er", "es", "s"):
        if len(w) > len(suf) + 3 and w.endswith(suf):
            return w[: -len(suf)]
    return w


def title_key(title: str) -> str:
    """Headline fingerprint (light stemming): syndicated copies are near-identical, paraphrases overlap."""
    w = [_stem(x) for x in norm(title).split() if len(x) > 2 and x not in {"the", "and", "for", "with", "from", "says",
                                                                           "after", "into", "over", "amid"}]
    return " ".join(sorted(set(w))[:14])


def jaccard(a: str, b: str) -> float:
    x, y = set(a.split()), set(b.split())
    return len(x & y) / len(x | y) if x and y else 0.0


def classify(title: str, body: str = "") -> dict:
    text = f"{title} {body[:600]}"
    for typ, pat, sev, d in RULES:
        m = pat.search(text)
        if m:
            if typ == "HACK_EXPLOIT_INSOLVENCY" and re.search(r"\b(\d{3,}|\d+(?:\.\d+)?\s*(?:million|billion|m|bn))\b", text, re.I):
                sev = "CRITICAL" if re.search(r"billion|\bbn\b", text, re.I) else "HIGH"
            return {"type": typ, "severity": sev, "direction": d, "rule": f"{typ}:{m.group(0)!r}"}
    return {"type": "OTHER", "severity": "LOW", "direction": "UNKNOWN", "rule": "eşleşen kural yok"}


def effect(direction: str, side: str) -> str:
    if direction == "POSITIVE":
        return "SUPPORTIVE" if side == "LONG" else "OPPOSING"
    if direction == "NEGATIVE":
        return "OPPOSING" if side == "LONG" else "SUPPORTIVE"
    if direction == "NEUTRAL":
        return "NEUTRAL"
    return "UNCERTAIN"


def match_assets(title: str, body: str, entries: dict, tagged: tuple = ()) -> dict:
    """{base_asset: reason}.  Names / aliases (case-insensitive, whole words); $CASHTAG; bare uppercase ticker only
    for non-ambiguous tickers of 3+ letters; provider currency tags (e.g. CryptoPanic) when the asset is mapped."""
    out = {}
    text = f"{title}\n{body[:1500]}"
    low = norm(text)
    for base, e in entries.items():
        if e.get("mapping_status") != "MAPPED":
            continue
        if base in tagged:
            out[base] = "sağlayıcının varlık etiketi"
            continue
        for a in [e.get("name")] + list(e.get("aliases") or []):
            if a and len(a) >= 3 and re.search(r"\b" + re.escape(norm(a).strip()) + r"\b", low):
                out[base] = f"ad / takma ad eşleşmesi: {a}"
                break
        else:
            if re.search(r"\$" + re.escape(base) + r"\b", text):
                out[base] = f"${base} etiketi"
            elif not e.get("ambiguous_ticker") and len(base) >= 3 and re.search(r"(?<![A-Za-z$])" + re.escape(base) + r"(?![A-Za-z])", text):
                out[base] = f"büyük harf ticker eşleşmesi: {base}"
    return out


def summary_tr(publisher, typ, assets, title, verification, market_wide=False) -> str:
    who = ", ".join(sorted(assets)[:6]) if assets else ("tüm piyasa" if market_wide else "belirli varlık yok")
    return (f"{publisher}: {who} ile ilgili {TYPES.get(typ, typ).lower()} haberi — “{title.strip()[:180]}”. "
            f"Doğrulama: {VERIF_TR.get(verification, verification)}.")
