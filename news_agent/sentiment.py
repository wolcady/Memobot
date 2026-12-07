"""Haber duygu analizi — GÖLGE MOD (SHADOW).  Hiçbir işlem kararına girmez.

Her yeni (geçmiş yükü / kopya olmayan) haber başlığı yerel FinBERT (ProsusAI/finbert) ile Bullish / Bearish /
Neutral etiketlenir, başlıkta geçen coin(ler) için o anki mark fiyatı kaydedilir ve 15 dk / 1 sa / 4 sa sonra
fiyat hareketi ölçülür.  Amaç: etiketin fiyat yönünü gerçekten tahmin edip etmediğini canlı veriyle görmek;
ancak isabet kanıtlanırsa sinyal puanına (haber payı %10) zayıf ağırlıkla eklenmesi düşünülür.

  * Model ve kütüphaneler isteğe bağlıdır (requirements-ml.txt: torch CPU + transformers, ~1 GB, BİR KEZ bu
    bilgisayara iner).  Yoksa bot arka planda kurmayı dener; olmazsa başlıklar etiketsiz kaydedilir, durum
    panelde/raporda MODEL_UNAVAILABLE + neden olarak görünür.  Bot akışı hiçbir koşulda etkilenmez.
  * CPU'yu yormamak için tek iş parçacığı, torch.set_num_threads(1).
  * Kayıt: data/news_sentiment/labels.jsonl (ekleme) + state.json.
"""
from __future__ import annotations

import hashlib
import json
import os
import queue
import re
import subprocess
import sys
import threading
import time

MODEL_ID = "ProsusAI/finbert"
HORIZONS = (("15m", 15 * 60_000), ("1h", 60 * 60_000), ("4h", 4 * 60 * 60_000))
REVIEW_DAYS = 10
MARKET_PROXY = "BTCUSDT"
ALIASES = {"bitcoin": "BTC", "btc": "BTC", "ether": "ETH", "ethereum": "ETH", "eth": "ETH", "solana": "SOL",
           "sol": "SOL", "xrp": "XRP", "ripple": "XRP", "dogecoin": "DOGE", "doge": "DOGE", "cardano": "ADA",
           "ada": "ADA", "bnb": "BNB", "binance coin": "BNB", "avalanche": "AVAX", "avax": "AVAX",
           "chainlink": "LINK", "link": "LINK", "polkadot": "DOT", "litecoin": "LTC", "ltc": "LTC",
           "tron": "TRX", "trx": "TRX", "toncoin": "TON", "shiba": "SHIB", "pepe": "PEPE", "sui": "SUI",
           "aptos": "APT", "arbitrum": "ARB", "optimism": "OP", "near": "NEAR", "hyperliquid": "HYPE",
           "hype": "HYPE", "uniswap": "UNI", "aave": "AAVE", "filecoin": "FIL", "stellar": "XLM", "xlm": "XLM",
           "hedera": "HBAR", "monero": "XMR", "bitcoin cash": "BCH", "polygon": "POL", "injective": "INJ",
           "render": "RENDER", "worldcoin": "WLD", "ethena": "ENA", "ondo": "ONDO", "bonk": "BONK"}
LABELS = ("BULLISH", "BEARISH", "NEUTRAL")
_FINBERT = {"positive": "BULLISH", "negative": "BEARISH", "neutral": "NEUTRAL"}


def _now_ms() -> int:
    return int(time.time() * 1000)


def coins_in(title: str, universe) -> list[str]:
    """Başlıkta geçen ve botun evreninde olan coinler (USDT kontratı).  Hiçbiri yoksa []."""
    t = " " + re.sub(r"[^a-z0-9 ]+", " ", (title or "").lower()) + " "
    uni = set(universe or ())
    out = []
    for name, base in sorted(ALIASES.items(), key=lambda x: -len(x[0])):
        if f" {name} " in t and f"{base}USDT" in uni and f"{base}USDT" not in out:
            out.append(f"{base}USDT")
    for w in set(re.findall(r"\b[A-Z]{2,10}\b", title or "")):           # büyük harf ticker: "SOL", "PEPE"
        s = f"{w}USDT"
        if s in uni and s not in out and w not in ("USD", "SEC", "ETF", "CEO", "FED", "THE", "AND", "NEW"):
            out.append(s)
    return out


class FinBert:
    """transformers pipeline sarmalayıcı; tembel yükleme."""
    def __init__(self, model_id=MODEL_ID):
        self.model_id, self.pipe, self.error = model_id, None, None

    def load(self):
        import torch                                     # noqa: F401 - yoksa ImportError
        torch.set_num_threads(1)
        from transformers import pipeline
        self.pipe = pipeline("text-classification", model=self.model_id, top_k=None, truncation=True)

    def __call__(self, text):
        res = self.pipe(text[:512])
        res = res[0] if res and isinstance(res[0], list) else res
        best = max(res, key=lambda r: r["score"])
        return _FINBERT.get(best["label"].lower(), "NEUTRAL"), float(best["score"]), \
            {_FINBERT.get(r["label"].lower(), r["label"]): round(float(r["score"]), 4) for r in res}


class SentimentShadow:
    INSTALL_RETRY_MS = 6 * 3600_000

    def __init__(self, data_dir, price_fn, universe_fn, model=None, clock=_now_ms, auto_install=True,
                 root=None):
        self.dir = os.path.join(data_dir, "news_sentiment")
        self.price_fn, self.universe_fn, self.clock = price_fn, universe_fn, clock
        self.model = model if model is not None else FinBert()
        self.auto_install, self.root = auto_install, root
        self.q: queue.Queue = queue.Queue(maxsize=2000)
        self._lock = threading.RLock()
        self.status = {"model": "NOT_LOADED", "reason": None, "model_id": getattr(self.model, "model_id", None)}
        self.records: list[dict] = self._load_records()
        self.state = self._load_json("state.json", {}) or {}
        if not self.state.get("started_ms"):
            self.state["started_ms"] = self.clock()
            self._save_json("state.json", self.state)
        self._thread = None
        self._stop = threading.Event()

    # ------------------------------------------------------------------ dosyalar
    def _p(self, n):
        return os.path.join(self.dir, n)

    def _load_json(self, n, d):
        try:
            with open(self._p(n), encoding="utf-8") as fh:
                return json.load(fh)
        except (OSError, ValueError):
            return d

    def _save_json(self, n, obj):
        os.makedirs(self.dir, exist_ok=True)
        with open(self._p(n) + ".tmp", "w", encoding="utf-8") as fh:
            json.dump(obj, fh, ensure_ascii=False)
        os.replace(self._p(n) + ".tmp", self._p(n))

    def _load_records(self):
        out = {}
        try:
            with open(self._p("labels.jsonl"), encoding="utf-8") as fh:
                for line in fh:
                    try:
                        r = json.loads(line)
                        out[r["id"]] = r                      # sonraki satır (sonuç güncellemesi) öncekini ezer
                    except (ValueError, KeyError):
                        continue
        except OSError:
            pass
        return sorted(out.values(), key=lambda r: r["at_ms"])

    def _append(self, r):
        os.makedirs(self.dir, exist_ok=True)
        with open(self._p("labels.jsonl"), "a", encoding="utf-8") as fh:
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")

    # ------------------------------------------------------------------ giriş (haber motorundan)
    def observe(self, item: dict, version: dict, source_id: str):
        """Haber motoru çağırır: hızlı, engellemez (kuyruk dolarsa başlık atlanır ve sayılır)."""
        if item.get("history_load") or item.get("copy_of"):
            return
        try:
            self.q.put_nowait({"item_id": item["item_id"], "source": source_id, "title": version.get("title") or "",
                               "at_ms": version.get("available_ms") or self.clock(),
                               "symbols": sorted((version.get("analysis") or {}).get("symbols") or {})})
        except queue.Full:
            self.state["dropped"] = self.state.get("dropped", 0) + 1

    # ------------------------------------------------------------------ model
    def _ensure_model(self):
        if self.status["model"] == "READY":
            return True
        try:
            self.model.load()
            self.status = {**self.status, "model": "READY", "reason": None}
            return True
        except ImportError as e:
            self.status = {**self.status, "model": "MODEL_UNAVAILABLE",
                           "reason": f"kütüphane yok ({e.name or e}); requirements-ml.txt kurulmalı"}
            self._maybe_install()
        except Exception as e:                            # noqa: BLE001 - model indirilemedi vb.
            self.status = {**self.status, "model": "MODEL_UNAVAILABLE", "reason": f"{type(e).__name__}: {str(e)[:200]}"}
        return False

    def _maybe_install(self):
        if not self.auto_install or not self.root:
            return
        last = self.state.get("install_attempt_ms") or 0
        if self.clock() - last < self.INSTALL_RETRY_MS:
            return
        self.state["install_attempt_ms"] = self.clock()
        self._save_json("state.json", self.state)
        req = os.path.join(self.root, "requirements-ml.txt")
        self.status = {**self.status, "model": "INSTALLING", "reason": "torch (CPU) + transformers kuruluyor (~1 GB, bir kez)"}
        p = subprocess.run([sys.executable, "-m", "pip", "install", "--disable-pip-version-check", "-q", "-r", req],
                           capture_output=True, text=True, encoding="utf-8", errors="replace")
        self.state["install_result"] = "OK" if p.returncode == 0 else (p.stdout + p.stderr)[-600:]
        self._save_json("state.json", self.state)
        if p.returncode == 0:
            self.status = {**self.status, "model": "NOT_LOADED", "reason": "kuruldu; model yükleniyor"}
        else:
            self.status = {**self.status, "model": "MODEL_UNAVAILABLE",
                           "reason": "pip kurulumu başarısız (6 saat sonra tekrar denenir): " +
                                     self.state["install_result"][-200:]}

    # ------------------------------------------------------------------ işleme
    def _price(self, sym):
        try:
            p = self.price_fn(sym)
            return float(p) if p else None
        except Exception:                                 # noqa: BLE001
            return None

    def label_one(self, job) -> dict:
        coins = coins_in(job["title"], self.universe_fn() if self.universe_fn else ())
        for s in job.get("symbols") or []:                # haber kurallarının bulduğu BTC/ETH
            if s not in coins:
                coins.append(s)
        scope = "COIN" if coins else "MARKET"
        targets = coins or [MARKET_PROXY]
        lab, score, dist = None, None, None
        if self._ensure_model():
            try:
                lab, score, dist = self.model(job["title"])
            except Exception as e:                        # noqa: BLE001
                self.status = {**self.status, "reason": f"etiketleme hatası: {type(e).__name__}: {str(e)[:120]}"}
        rid = hashlib.sha256(f"{job['item_id']}".encode()).hexdigest()[:20]
        r = {"id": rid, "item_id": job["item_id"], "at_ms": job["at_ms"], "labeled_ms": self.clock(),
             "source": job["source"], "title": job["title"][:300], "scope": scope, "label": lab, "score": score,
             "dist": dist, "model": self.status.get("model_id") if lab else None,
             "ref": {s: self._price(s) for s in targets}, "out": {}}
        with self._lock:
            if any(x["id"] == rid for x in self.records[-500:]):
                return r
            self.records.append(r)
            self._append(r)
        return r

    def evaluate_due(self) -> int:
        """Vadesi gelen ufuklar için fiyat hareketini yaz (o anki mark; gecikme kayda geçer)."""
        now, n = self.clock(), 0
        with self._lock:
            for r in self.records:
                if not r.get("label") or len(r["out"]) == len(HORIZONS):
                    continue
                changed = False
                for name, ms in HORIZONS:
                    if name in r["out"] or now < r["at_ms"] + ms:
                        continue
                    late = now - (r["at_ms"] + ms)
                    if late > ms * 0.5:                   # bot kapalıydı: ölçüm yapılamaz, uydurulmaz
                        r["out"][name] = {"status": "MISSED", "late_ms": late}
                    else:
                        rets = {}
                        for s, p0 in (r.get("ref") or {}).items():
                            p1 = self._price(s)
                            if p0 and p1:
                                rets[s] = round((p1 / p0 - 1) * 100, 4)
                        r["out"][name] = {"status": "OK" if rets else "NO_PRICE", "ret_pct": rets,
                                          "late_ms": late}
                    changed = True
                if changed:
                    self._append(r)
                    n += 1
        return n

    # ------------------------------------------------------------------ istatistik / görünüm
    def stats(self, from_ms=None, to_ms=None) -> dict:
        rs = [r for r in self.records if r.get("label") and (from_ms is None or r["at_ms"] >= from_ms)
              and (to_ms is None or r["at_ms"] < to_ms)]
        out = {}
        for h, _ in HORIZONS:
            row = {}
            for lab in LABELS:
                rets = [v for r in rs if r["label"] == lab and (r["out"].get(h) or {}).get("status") == "OK"
                        for v in r["out"][h]["ret_pct"].values()]
                if lab == "NEUTRAL":
                    hit = None
                else:
                    good = [x for x in rets if (x > 0 if lab == "BULLISH" else x < 0)]
                    hit = round(len(good) / len(rets), 4) if rets else None
                row[lab] = {"n": len(rets), "hit_rate": hit,
                            "avg_ret_pct": round(sum(rets) / len(rets), 4) if rets else None}
            out[h] = row
        return {"labeled": len(rs), "by_label": {lab: sum(1 for r in rs if r["label"] == lab) for lab in LABELS},
                "coin_scoped": sum(1 for r in rs if r["scope"] == "COIN"), "horizons": out}

    def review(self) -> dict:
        start = self.state.get("started_ms") or self.clock()
        due = start + REVIEW_DAYS * 86_400_000
        return {"started_ms": start, "review_due_ms": due, "due": self.clock() >= due,
                "days_left": max(0, -(-(due - self.clock()) // 86_400_000))}

    def view(self, limit=60) -> dict:
        return {"status": self.status, "queue": self.q.qsize(), "dropped": self.state.get("dropped", 0),
                "install": self.state.get("install_result"), "review": self.review(), "stats": self.stats(),
                "recent": list(reversed(self.records[-limit:])), "horizons": [h for h, _ in HORIZONS],
                "note": "GÖLGE MOD: etiketler hiçbir işlem kararını etkilemez; yalnızca isabet ölçülür."}

    def report_view(self, from_ms, to_ms) -> dict:
        day = [r for r in self.records if from_ms <= r["at_ms"] < to_ms]
        return {"status": self.status, "review": self.review(), "all": self.stats(), "day": self.stats(from_ms, to_ms),
                "day_headlines": len(day), "day_top": [{"title": r["title"], "label": r["label"], "score": r["score"],
                                                        "scope": r["scope"], "coins": list(r["ref"])}
                                                       for r in day if r.get("label") in ("BULLISH", "BEARISH")
                                                       and (r.get("score") or 0) >= 0.8][-8:]}

    # ------------------------------------------------------------------ iş parçacığı
    def start(self):
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, name="news-sentiment", daemon=True)
            self._thread.start()

    def stop(self):
        self._stop.set()

    def _run(self):
        last_eval = 0
        while not self._stop.is_set():
            try:
                job = self.q.get(timeout=5)
                self.label_one(job)
            except queue.Empty:
                pass
            except Exception as e:                        # noqa: BLE001 - gölge mod: asla botu düşürmez
                self.status = {**self.status, "reason": f"{type(e).__name__}: {str(e)[:160]}"}
            if self.clock() - last_eval >= 30_000:
                last_eval = self.clock()
                try:
                    self.evaluate_due()
                except Exception:                         # noqa: BLE001
                    pass
