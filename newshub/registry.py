"""Asset registry:  exchange_symbol -> base_asset -> canonical_asset_id -> aliases -> network/contract -> official_sources.

The active coin list comes from the bot (core symbols, strategy-selected coins, scanned top-100, open positions);
the registry only says WHICH project a Binance contract is, and how that project is recognised in text.

Defaults below are a hand-maintained starting set (names / canonical ids as commonly used by aggregators); they
are NOT verified from this environment and can be corrected in data/asset_registry.json (user entries win).
No contract address is shipped (none could be verified here) - a missing contract is shown, never invented.
Official project sources are listed only where the URL was checked during development (BTC / ETH feeds already
used by the news agent); every other coin shows NO_OFFICIAL_SOURCE until the user adds one.
A base asset that is not in the registry is UNMAPPED: news is never attached to it by ticker guessing.
"""
from __future__ import annotations

import json
import os
import re

# ticker -> (canonical_asset_id, display name, [aliases], native network or None)
DEFAULTS = {
    "BTC": ("bitcoin", "Bitcoin", ["Bitcoin"], "bitcoin"),
    "ETH": ("ethereum", "Ethereum", ["Ethereum", "Ether"], "ethereum"),
    "BNB": ("binancecoin", "BNB", ["BNB Chain", "BNB Smart Chain"], "bsc"),
    "SOL": ("solana", "Solana", ["Solana"], "solana"),
    "XRP": ("ripple", "XRP", ["XRP Ledger", "Ripple"], "ripple"),
    "DOGE": ("dogecoin", "Dogecoin", ["Dogecoin"], "dogecoin"),
    "ADA": ("cardano", "Cardano", ["Cardano"], "cardano"),
    "TRX": ("tron", "TRON", ["TRON", "Tron network"], "tron"),
    "LINK": ("chainlink", "Chainlink", ["Chainlink"], None),
    "AVAX": ("avalanche-2", "Avalanche", ["Avalanche"], "avalanche"),
    "DOT": ("polkadot", "Polkadot", ["Polkadot"], "polkadot"),
    "LTC": ("litecoin", "Litecoin", ["Litecoin"], "litecoin"),
    "BCH": ("bitcoin-cash", "Bitcoin Cash", ["Bitcoin Cash"], "bitcoin-cash"),
    "SUI": ("sui", "Sui", ["Sui Network", "Sui blockchain"], "sui"),
    "TON": ("the-open-network", "Toncoin", ["Toncoin", "TON blockchain"], "ton"),
    "NEAR": ("near", "NEAR Protocol", ["NEAR Protocol"], "near"),
    "APT": ("aptos", "Aptos", ["Aptos"], "aptos"),
    "ARB": ("arbitrum", "Arbitrum", ["Arbitrum"], None),
    "OP": ("optimism", "Optimism", ["Optimism"], None),
    "FIL": ("filecoin", "Filecoin", ["Filecoin"], "filecoin"),
    "ATOM": ("cosmos", "Cosmos Hub", ["Cosmos Hub", "Cosmos"], "cosmos"),
    "ETC": ("ethereum-classic", "Ethereum Classic", ["Ethereum Classic"], "ethereum-classic"),
    "XLM": ("stellar", "Stellar", ["Stellar Lumens", "Stellar"], "stellar"),
    "HBAR": ("hedera-hashgraph", "Hedera", ["Hedera"], "hedera"),
    "UNI": ("uniswap", "Uniswap", ["Uniswap"], None),
    "AAVE": ("aave", "Aave", ["Aave"], None),
    "INJ": ("injective-protocol", "Injective", ["Injective"], None),
    "SEI": ("sei-network", "Sei", ["Sei Network"], None),
    "TIA": ("celestia", "Celestia", ["Celestia"], None),
    "WLD": ("worldcoin-wld", "Worldcoin", ["Worldcoin", "World Network"], None),
    "PEPE": ("pepe", "Pepe", ["Pepe memecoin", "PEPE token"], None),
    "SHIB": ("shiba-inu", "Shiba Inu", ["Shiba Inu"], None),
    "BONK": ("bonk", "Bonk", ["Bonk memecoin"], None),
    "FLOKI": ("floki", "Floki", ["Floki Inu"], None),
    "WIF": ("dogwifcoin", "dogwifhat", ["dogwifhat"], None),
    "ENA": ("ethena", "Ethena", ["Ethena"], None),
    "ONDO": ("ondo-finance", "Ondo", ["Ondo Finance"], None),
    "JUP": ("jupiter-exchange-solana", "Jupiter", ["Jupiter Exchange"], None),
    "TAO": ("bittensor", "Bittensor", ["Bittensor"], None),
    "RENDER": ("render-token", "Render", ["Render Network"], None),
    "FET": ("fetch-ai", "Fetch.ai / ASI", ["Fetch.ai", "Artificial Superintelligence Alliance"], None),
    "ICP": ("internet-computer", "Internet Computer", ["Internet Computer", "DFINITY"], None),
    "LDO": ("lido-dao", "Lido DAO", ["Lido"], None),
    "CRV": ("curve-dao-token", "Curve", ["Curve Finance"], None),
    "DYDX": ("dydx-chain", "dYdX", ["dYdX"], None),
    "GALA": ("gala", "Gala", ["Gala Games"], None),
    "SAND": ("the-sandbox", "The Sandbox", ["The Sandbox"], None),
    "MANA": ("decentraland", "Decentraland", ["Decentraland"], None),
    "AXS": ("axie-infinity", "Axie Infinity", ["Axie Infinity"], None),
    "APE": ("apecoin", "ApeCoin", ["ApeCoin"], None),
    "GMX": ("gmx", "GMX", ["GMX"], None),
    "ALGO": ("algorand", "Algorand", ["Algorand"], "algorand"),
    "VET": ("vechain", "VeChain", ["VeChain"], None),
    "EOS": ("eos", "EOS", ["EOS network"], None),
    "KAS": ("kaspa", "Kaspa", ["Kaspa"], None),
    "STX": ("blockstack", "Stacks", ["Stacks"], None),
    "IMX": ("immutable-x", "Immutable", ["Immutable X", "Immutable zkEVM"], None),
    "RUNE": ("thorchain", "THORChain", ["THORChain"], None),
    "PENDLE": ("pendle", "Pendle", ["Pendle"], None),
    "STRK": ("starknet", "Starknet", ["Starknet"], None),
    "ZK": ("zksync", "ZKsync", ["ZKsync"], None),
    "POL": ("polygon-ecosystem-token", "Polygon", ["Polygon"], None),
    "ORDI": ("ordinals", "ORDI", ["ORDI"], None),
    "NOT": ("notcoin", "Notcoin", ["Notcoin"], None),
    "TRUMP": ("official-trump", "Official Trump", ["Official Trump memecoin", "$TRUMP"], None),
    "ONE": ("harmony", "Harmony", ["Harmony ONE", "Harmony blockchain"], None),
    "MKR": ("maker", "Maker", ["MakerDAO"], None),
    "SKY": ("sky", "Sky", ["Sky Protocol"], None),
}
# tickers that are ordinary words / reused by unrelated projects: a bare ticker never maps; a name / alias,
# a $TICKER cashtag or a provider's own currency tag is required
AMBIGUOUS = {"ONE", "NEAR", "GAS", "OP", "ID", "MASK", "BLUR", "SUN", "JOE", "HIGH", "CAKE", "APE", "ACE", "AI", "ALT",
             "ARK", "BAND", "BAT", "BEL", "COMP", "DENT", "EDU", "FUN", "GAL", "HOOK", "KEY", "LIT", "MAGIC", "MAV",
             "NOT", "OM", "ONG", "PEOPLE", "POND", "REZ", "SAFE", "SAND", "SKY", "STORJ", "SUPER", "TRUMP", "TRU", "UMA",
             "USUAL", "WIF", "WOO", "XAI", "ZRO", "MOVE", "ME", "PUNDIX", "LINK", "TON", "SEI", "DOT", "FET", "POL",
             "ATOM", "ENA", "RUNE", "STX", "ONDO", "PENDLE", "ORDI", "TAO", "IMX", "KAS", "DYDX", "SUI", "ZK"}
# official sources checked during development (shared with the news agent)
OFFICIAL = {
    "BTC": [{"id": "bitcoincore_announcements", "kind": "rss", "url": "https://bitcoincore.org/en/announcements.xml",
             "label": "Bitcoin Core – güvenlik ve sürüm duyuruları"}],
    "ETH": [{"id": "ef_blog", "kind": "rss", "url": "https://blog.ethereum.org/en/feed.xml",
             "label": "Ethereum Foundation Blog"}],
}
MULTIPLIER_PREFIX = re.compile(r"^(1000000|100000|10000|1000|1M)(?=[A-Z])")


def base_of(symbol: str, base_asset: str | None = None) -> tuple[str, int]:
    """'1000PEPEUSDT' -> ('PEPE', 1000).  base_asset from exchangeInfo wins when given."""
    b = (base_asset or symbol[:-4] if symbol.endswith("USDT") else base_asset or symbol) or ""
    m = MULTIPLIER_PREFIX.match(b)
    if m:
        k = m.group(1)
        return b[len(k):], 1_000_000 if k == "1M" else int(k)
    return b, 1


class AssetRegistry:
    def __init__(self, data_dir=None):
        self.path = os.path.join(data_dir, "asset_registry.json") if data_dir else None
        self.user: dict = {}
        self.load_error = None
        if self.path and os.path.exists(self.path):
            try:
                with open(self.path, encoding="utf-8") as fh:
                    d = json.load(fh)
                self.user = {k.upper(): v for k, v in (d.get("assets") or {}).items() if isinstance(v, dict)}
            except (OSError, ValueError) as e:
                self.load_error = f"asset_registry.json okunamadı: {e}"

    def entry(self, base: str) -> dict:
        base = (base or "").upper()
        d = DEFAULTS.get(base)
        u = self.user.get(base) or {}
        if d is None and not u:
            return {"base_asset": base, "canonical_asset_id": None, "name": None, "aliases": [], "network": None,
                    "contract": None, "official_sources": [], "mapping_status": "UNMAPPED",
                    "ambiguous_ticker": base in AMBIGUOUS, "source": None}
        cid, name, aliases, net = d if d else (None, None, [], None)
        e = {"base_asset": base, "canonical_asset_id": u.get("canonical_asset_id", cid), "name": u.get("name", name),
             "aliases": list(u.get("aliases", aliases)), "network": u.get("network", net),
             "contract": u.get("contract"), "official_sources": list(u.get("official_sources", OFFICIAL.get(base, []))),
             "ambiguous_ticker": bool(u.get("ambiguous_ticker", base in AMBIGUOUS)),
             "source": "kullanıcı kaydı (data/asset_registry.json)" if u else "Memobot varsayılan kaydı (elle bakım)"}
        e["mapping_status"] = "MAPPED" if e["canonical_asset_id"] else "UNMAPPED"
        e["official_status"] = "OK" if e["official_sources"] else "NO_OFFICIAL_SOURCE"
        return e

    def resolve(self, symbols: dict) -> dict:
        """{exchange_symbol: base_asset|None} -> {exchange_symbol: registry entry + multiplier}."""
        out = {}
        for s, ba in symbols.items():
            base, mult = base_of(s, ba)
            out[s] = {**self.entry(base), "exchange_symbol": s, "symbol_multiplier": mult}
        return out

    def save_user(self, base: str, fields: dict) -> list[str]:
        err = []
        allowed = {"canonical_asset_id", "name", "aliases", "network", "contract", "official_sources", "ambiguous_ticker"}
        bad = set(fields) - allowed
        if bad:
            err.append("bilinmeyen alan: " + ", ".join(sorted(bad)))
        for s in fields.get("official_sources") or []:
            if not isinstance(s, dict) or not str(s.get("url", "")).startswith("https://") or s.get("kind") not in ("rss", "page"):
                err.append("official_sources: her kayıt {kind: rss|page, url: https://...} olmalı")
                break
        if err or not self.path:
            return err or ["kalıcı dizin yok"]
        self.user[base.upper()] = {**self.user.get(base.upper(), {}), **fields}
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump({"assets": self.user}, fh, ensure_ascii=False, indent=1)
        os.replace(tmp, self.path)
        return []
