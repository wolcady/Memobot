"""MQTP RES-004: gölge mod - alternatif sinyal, boyut ve risk kararları (karar yoluna GİRMEZ).

Canlı döngüye kanca yok.  Girdi, Orkestratör'ün zaten yazdığı değiştirilemez karar kayıtlarıdır (`decision_snapshot`,
orchestrator.db; risk reddi dahil) ve işlem defterindeki gerçekleşen sonuçlar (trade_ledger.db cycles.r_multiple,
signal_id ile).  Okuma salt-okunur (tools/res_shadow.py); bu modül saf hesaptır.

Politika = (ad, sürüm, tür, fonksiyon).  Tür:
  signal  -> {"action": "TAKE" | "SKIP"}        alternatif giriş filtresi
  size    -> {"size_factor": f >= 0}            alternatif boyut (gerçek miktara oran)
  risk    -> {"action": "TAKE" | "SKIP"}        alternatif risk kuralı
Fonksiyon karar kaydının kopyasını ve bağlamı (ctx) alır; kaydı değiştiremez.  Veri yoksa {"status": "UNRATED"} -
tahmin yok.  İstatistik modeli gereken politika modeli yalnız `ctx.model(...)` ile çağırır: StatEngine.run üzerinden
(sözleşme + çalıştırma kaydı, source="shadow"; model kapalıysa MODEL_OFF -> politika UNRATED).

Değerlendirme (RES-003 ile): şampiyon = gerçek karar (alınan işlemin R'si), aday = politika
(signal/risk: TAKE ise aynı R, SKIP ise 0; size: R × size_factor).  Karşılaştırma yalnız gerçek sonucu olan
kararlarda yapılır; reddedilen / alınmayan sinyalin karşı-olgusal sonucu YOKTUR (sayılır, uydurulmaz) ->
mum yolundan simülasyon RES-005 / LIVE-002 işidir.
"""
from __future__ import annotations

import copy
import hashlib
import json

VERSION = "shadow-1.0.0"
KINDS = ("signal", "size", "risk")
TAKEN = ("SIMULATED_ORDER_SUBMITTED",)            # decision_snapshot.outcome: emir gönderildi


class Ctx:
    """Politikaya verilen bağlam.  engine: statlib.engine.StatEngine (yoksa model çağrısı UNRATED)."""

    def __init__(self, engine=None):
        self.engine = engine
        self.model_calls = []

    def model(self, mid, *args, cache_key=None):
        if self.engine is None:
            r = {"status": "MODEL_OFF", "model_id": mid, "reason": "NO_ENGINE"}
        else:
            r = self.engine.run(mid, *args, cache_key=cache_key, source="shadow")
        self.model_calls.append({k: r.get(k) for k in ("model_id", "model_version", "code_hash", "config_hash",
                                                       "status", "headline")})
        return r


class Policy:
    def __init__(self, name, kind, fn, version="1.0.0", params=None, note=""):
        if kind not in KINDS:
            raise ValueError(f"tür {KINDS} olmalı")
        self.name, self.kind, self.fn, self.version = name, kind, fn, version
        self.params, self.note = dict(params or {}), note

    @property
    def policy_id(self) -> str:
        return f"{self.name}@{self.version}:" + hashlib.sha256(
            json.dumps(self.params, sort_keys=True, default=str).encode()).hexdigest()[:8]


def _g(d, *path):
    for p in path:
        if not isinstance(d, dict):
            return None
        d = d.get(p)
    return d


def _num(x):
    if isinstance(x, bool) or x is None:
        return None
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if v == v and abs(v) != float("inf") else None


# ------------------------------------------------------------------ hazır politikalar (yalnız kayıttaki değerlerle)
def econ_filter(snap, ctx, **_):
    """OPT-004 H04 ekonomik uygunluk (zaten gölgede kaydediliyor): would_block ise SKIP."""
    eo = _g(snap, "scores", "signal_score_detail", "detail", "economic_observe") or \
        _g(snap, "scores", "signal_score_detail", "economic_observe")
    if not isinstance(eo, dict) or eo.get("status") != "SCORED":
        return {"status": "UNRATED", "reason": "ekonomik uygunluk puanlanmamış"}
    return {"status": "OK", "action": "SKIP" if eo.get("would_block") else "TAKE",
            "inputs": {k: eo.get(k) for k in ("movement_cost_ratio", "expected_net_return_r")}}


def min_signal_score(snap, ctx, threshold=60.0, **_):
    s = _num(_g(snap, "scores", "signal_score"))
    if s is None:
        return {"status": "UNRATED", "reason": "sinyal puanı yok"}
    return {"status": "OK", "action": "TAKE" if s >= threshold else "SKIP", "inputs": {"signal_score": s}}


def risk_pct_cap(snap, ctx, cap_pct=0.25, **_):
    """Boyut: işlem riski özsermayenin cap_pct yüzdesini geçmesin (oranla küçült; hiç büyütmez)."""
    p = _num(_g(snap, "risk", "planned_risk_pct_equity"))
    if p is None or p <= 0:
        return {"status": "UNRATED", "reason": "planlanan risk yüzdesi yok"}
    return {"status": "OK", "size_factor": min(1.0, cap_pct / p), "inputs": {"planned_risk_pct_equity": p}}


def total_risk_cap(snap, ctx, cap_pct=1.0, **_):
    """Risk: bu işlemle toplam ayrılmış risk özsermayenin cap_pct yüzdesini geçiyorsa SKIP."""
    after = _num(_g(snap, "risk", "reserved_after", "risk"))
    eq = _num(_g(snap, "risk", "equity"))
    if after is None or eq is None or eq <= 0:
        return {"status": "UNRATED", "reason": "ayrılmış risk / özsermaye yok"}
    pct = after / eq * 100
    return {"status": "OK", "action": "SKIP" if pct > cap_pct else "TAKE", "inputs": {"total_risk_pct_after": pct}}


def default_policies() -> list:
    return [Policy("econ_filter", "signal", econ_filter, note="H04 would_block -> SKIP"),
            Policy("min_signal_score_60", "signal", min_signal_score, params={"threshold": 60.0}),
            Policy("min_signal_score_70", "signal", min_signal_score, params={"threshold": 70.0}),
            Policy("risk_pct_cap_0.15", "size", risk_pct_cap, params={"cap_pct": 0.15}),
            Policy("total_risk_cap_0.75", "risk", total_risk_cap, params={"cap_pct": 0.75})]


# ------------------------------------------------------------------ değerlendirme
def evaluate(snapshots, policies=None, engine=None) -> list:
    """Her (karar, politika) için bir gölge kaydı.  Politika hatası kaydı bozmaz: status ERROR."""
    policies = policies if policies is not None else default_policies()
    out = []
    for snap in snapshots:
        sid = _g(snap, "ids", "signal_id") or snap.get("ref_id")
        if not sid:
            continue
        actual = {"outcome": snap.get("outcome"), "taken": snap.get("outcome") in TAKEN,
                  "quantity": _num(_g(snap, "risk", "quantity")), "risk_decision": snap.get("risk_decision"),
                  "strategy_id": _g(snap, "decision", "strategy_id"), "symbol": snap.get("symbol"),
                  "at_ms": snap.get("at_ms")}
        for p in policies:
            ctx = Ctx(engine)
            try:
                r = p.fn(copy.deepcopy(snap), ctx, **p.params) or {}
            except Exception as e:                                # noqa: BLE001 - gölge politika hatası izole
                r = {"status": "ERROR", "reason": f"{type(e).__name__}: {e}"[:200]}
            if r.get("status") == "OK":
                if p.kind == "size":
                    f = _num(r.get("size_factor"))
                    if f is None or f < 0:
                        r = {"status": "ERROR", "reason": "size_factor geçersiz"}
                elif r.get("action") not in ("TAKE", "SKIP"):
                    r = {"status": "ERROR", "reason": "action TAKE/SKIP olmalı"}
            rec = {"schema": "shadow_decision-1", "version": VERSION, "signal_id": sid,
                   "snapshot_id": snap.get("record_id"), "snapshot_hash": snap.get("content_hash"),
                   "policy": p.name, "policy_id": p.policy_id, "policy_version": p.version, "kind": p.kind,
                   "params": p.params, "actual": actual, "shadow": r, "model_calls": ctx.model_calls,
                   "applied_to_decision": False}
            rec["record_id"] = hashlib.sha256(f"{sid}|{p.policy_id}".encode()).hexdigest()[:20]
            out.append(rec)
    return out


def paired_series(shadow_records, outcomes: dict) -> dict:
    """outcomes {signal_id: gerçekleşen R}.  Döner {policy: {"champion": {sid: R}, "challenger": {sid: R'},
    "counts": {...}}}.  Yalnız alınmış + sonucu olan + politikası OK olan kararlar eşlenir."""
    by: dict = {}
    for r in shadow_records:
        b = by.setdefault(r["policy"], {"champion": {}, "challenger": {}, "kind": r["kind"],
                                        "counts": {"decisions": 0, "not_taken_no_counterfactual": 0,
                                                   "no_outcome_yet": 0, "unrated": 0, "error": 0, "paired": 0,
                                                   "would_skip": 0, "size_changed": 0}})
        c = b["counts"]
        c["decisions"] += 1
        sh = r["shadow"]
        if sh.get("status") == "ERROR":
            c["error"] += 1
            continue
        if not r["actual"]["taken"]:
            c["not_taken_no_counterfactual"] += 1
            continue
        R = _num(outcomes.get(r["signal_id"]))
        if R is None:
            c["no_outcome_yet"] += 1
            continue
        if sh.get("status") != "OK":
            c["unrated"] += 1
            continue
        if r["kind"] == "size":
            f = float(sh["size_factor"])
            alt = R * f
            c["size_changed"] += int(f != 1.0)
        else:
            alt = R if sh["action"] == "TAKE" else 0.0
            c["would_skip"] += int(sh["action"] == "SKIP")
        b["champion"][r["signal_id"]] = R
        b["challenger"][r["signal_id"]] = alt
        c["paired"] += 1
    return by


def compare_policies(shadow_records, outcomes: dict, **compare_opts) -> dict:
    """Her politika gerçek karara karşı RES-003 compare() ile (aynı kararlar, eşli).  Politikalar birlikte
    değerlendirilir (çoklu karşılaştırma düzeltmesi) - yalnız hepsinde ortak eşli kararlar üzerinden;
    ayrıca politika başına tekli sonuç."""
    from . import champion as C
    ps = paired_series(shadow_records, outcomes)
    single = {}
    for name, b in ps.items():
        single[name] = {"counts": b["counts"], "kind": b["kind"],
                        "comparison": C.compare(b["champion"], {name: b["challenger"]},
                                                champion_name="gerçek karar", **compare_opts)}
    champ = {}
    for b in ps.values():
        champ.update(b["champion"])
    joint = C.compare(champ, {n: b["challenger"] for n, b in ps.items()}, champion_name="gerçek karar",
                      **{"min_coverage": 0.0, **compare_opts}) if ps else None
    return {"version": VERSION, "policies": single, "joint": joint,
            "note": "gölge: hiçbir politika karara uygulanmadı; terfi RES-007 + kullanıcı onayı"}
