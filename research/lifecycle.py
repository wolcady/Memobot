"""MQTP RES-007: araştırma kalemlerinin yaşam döngüsü - aktivasyon, devre dışı bırakma, sürüm, geri alma.

Kalem = araştırmanın canlıya aday gösterebileceği bir şey: model (SM..), gölge politika (RES-004), A/B varyantı
(RES-005) ya da strateji parametre sürümü (tuner).  Her kalem bir sürümle kaydedilir; yeni sürüm = yeni kalem.

Durumlar ve geçişler (başka geçiş yok):
  PROPOSED --start_shadow--> SHADOW --record_evidence(CHALLENGER_BETTER)--> CHALLENGER
  CHALLENGER --request_promotion--> PROMOTION_PENDING --approve(confirm, kullanıcı)--> APPROVED
  PROMOTION_PENDING --decline--> CHALLENGER
  APPROVED --validate_live(kanıt, confirm)--> LIVE_VALIDATED
  APPROVED | LIVE_VALIDATED --rollback(confirm, gerekçe)--> ROLLED_BACK
  her durum (APPROVED / LIVE_VALIDATED hariç) --retire(gerekçe)--> RETIRED ;  RETIRED | ROLLED_BACK --reopen--> PROPOSED

Kurallar (MQTP değişmez kuralları):
  * Kanıtsız terfi yok: CHALLENGER için RES-003/005/006 karşılaştırmasında bu kalemin hükmü CHALLENGER_BETTER olmalı
    (status OK, comparison_id / experiment_id ve veri kimliği kaydedilir).
  * Onay yalnız kullanıcıdan: approve / validate_live / rollback `confirm=True` ve `by` ister.
  * Aynı anda tek doğrulanmamış değişiklik: PROMOTION_PENDING ∪ APPROVED en çok bir kalem.
  * Bu modül canlıya HİÇBİR ŞEY uygulamaz: approve yalnız kaydeder ve uygulanacak yeri söyler (strateji
    parametresi: tuner onayı; model: StatEngine - karar modları zaten kilitli).  applied_by_research = false.
  * Her geçiş hash zincirli, yalnız-eklenen geçmişe yazılır (verify() bozulmayı yakalar).
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import threading
import time

VERSION = "lifecycle-1.0.0"
KINDS = ("model", "shadow_policy", "ab_variant", "strategy_params")
STATES = ("PROPOSED", "SHADOW", "CHALLENGER", "PROMOTION_PENDING", "APPROVED", "LIVE_VALIDATED", "ROLLED_BACK",
          "RETIRED")
UNVALIDATED_LIVE = ("PROMOTION_PENDING", "APPROVED")
TRANSITIONS = {
    "start_shadow": (("PROPOSED",), "SHADOW"),
    "record_evidence": (("SHADOW", "CHALLENGER"), "CHALLENGER"),
    "request_promotion": (("CHALLENGER",), "PROMOTION_PENDING"),
    "decline": (("PROMOTION_PENDING",), "CHALLENGER"),
    "approve": (("PROMOTION_PENDING",), "APPROVED"),
    "validate_live": (("APPROVED",), "LIVE_VALIDATED"),
    "rollback": (("APPROVED", "LIVE_VALIDATED"), "ROLLED_BACK"),
    "retire": (("PROPOSED", "SHADOW", "CHALLENGER", "PROMOTION_PENDING", "ROLLED_BACK"), "RETIRED"),
    "reopen": (("RETIRED", "ROLLED_BACK"), "PROPOSED"),
}
NEEDS_CONFIRM = ("approve", "validate_live", "rollback", "retire")
APPLY_WHERE = {"strategy_params": "Pano → Araştırma → Otomatik Backtest → Onay bekleyenler (tuner.approve)",
               "model": "İstatistik modelleri (StatEngine); karar modları kilitli - önce karar yoluna bağlama + "
                        "ekonomik doğrulama (ORCH-006)",
               "shadow_policy": "karar yoluna bağlama yok: ilgili ORCH/RISK görevinde uygulanır",
               "ab_variant": "kazanan kolun ayarı strateji parametre sürümü olarak tuner akışından"}


def _hash(o) -> str:
    return hashlib.sha256(json.dumps(o, sort_keys=True, ensure_ascii=False, default=str,
                                     separators=(",", ":")).encode()).hexdigest()


def evidence_from(comparison: dict, item_name: str) -> dict:
    """RES-003 compare() / RES-005 run_ab() / RES-006 forecast_verdict['vs_champion'] çıktısından bu kalemin hükmü."""
    c = comparison.get("comparison") if "comparison" in comparison else comparison
    ch = (c.get("challengers") or {}).get(item_name) or {}
    return {"status": c.get("status"), "verdict": ch.get("verdict"), "comparison_id": c.get("comparison_id"),
            "experiment_id": comparison.get("experiment_id"), "data_ref": c.get("data_ref"),
            "mean_diff": ch.get("mean_diff"), "ci": ch.get("ci"), "n": (c.get("alignment") or {}).get("n_aligned"),
            "kind": c.get("kind"), "version": c.get("version")}


class Registry:
    def __init__(self, directory: str | None, clock=lambda: int(time.time() * 1000)):
        self.dir = directory
        self.clock = clock
        self.lock = threading.RLock()
        self.items: dict = {}
        self.history: list = []
        if directory and os.path.exists(self._hist_path()):
            with open(self._hist_path(), encoding="utf-8") as fh:
                self.history = [json.loads(x) for x in fh if x.strip()]
            self._replay()

    def _hist_path(self):
        return os.path.join(self.dir, "lifecycle_history.jsonl")

    # ------------------------------------------------------------------ kayıt
    def _append(self, rec: dict):
        prev = self.history[-1]["record_hash"] if self.history else None
        rec = {**rec, "schema": "lifecycle-1", "prev_hash": prev}
        rec["record_hash"] = _hash({k: v for k, v in rec.items() if k != "record_hash"})
        if self.dir:
            os.makedirs(self.dir, exist_ok=True)
            with open(self._hist_path(), "a", encoding="utf-8") as fh:
                fh.write(json.dumps(rec, ensure_ascii=False, default=str) + "\n")
        self.history.append(rec)
        self._apply(rec)

    def _apply(self, rec):
        if rec["action"] == "register":
            self.items[rec["item_id"]] = {**rec["item"], "state": "PROPOSED", "evidence": [], "updated_ms": rec["at_ms"]}
        else:
            it = self.items[rec["item_id"]]
            it["state"] = rec["to"]
            it["updated_ms"] = rec["at_ms"]
            if rec.get("evidence"):
                it["evidence"].append(rec["evidence"])

    def _replay(self):
        self.items = {}
        for rec in self.history:
            self._apply(rec)

    def verify(self) -> dict:
        prev = None
        for i, rec in enumerate(self.history):
            body = {k: v for k, v in rec.items() if k != "record_hash"}
            if rec.get("prev_hash") != prev or _hash(body) != rec.get("record_hash"):
                return {"ok": False, "broken_at": i}
            prev = rec["record_hash"]
        return {"ok": True, "records": len(self.history)}

    # ------------------------------------------------------------------ işlemler
    def register(self, kind, ref, version, by=None, note="", spec=None) -> tuple[int, dict]:
        if kind not in KINDS:
            return 400, {"error": f"tür {KINDS} olmalı"}
        if not ref or not version:
            return 400, {"error": "ref ve version gerekli"}
        item_id = f"{kind}:{ref}@{version}"
        with self.lock:
            if item_id in self.items:
                return 409, {"error": "bu kalem/sürüm zaten kayıtlı", "item": self.items[item_id]}
            self._append({"action": "register", "item_id": item_id, "at_ms": self.clock(), "by": by,
                          "item": {"item_id": item_id, "kind": kind, "ref": ref, "version": str(version),
                                   "note": note, "spec": copy.deepcopy(spec), "registered_ms": self.clock()}})
            return 200, {"ok": True, "item": self.items[item_id]}

    def transition(self, item_id, action, by=None, confirm=False, reason="", evidence=None) -> tuple[int, dict]:
        if action not in TRANSITIONS:
            return 400, {"error": f"işlem {tuple(TRANSITIONS)} olmalı"}
        with self.lock:
            it = self.items.get(item_id)
            if it is None:
                return 404, {"error": "kalem yok"}
            frm, to = TRANSITIONS[action]
            if it["state"] not in frm:
                return 409, {"error": f"{it['state']} durumundan '{action}' yapılamaz (izinli: {frm})"}
            if action in NEEDS_CONFIRM and (confirm is not True or not by):
                return 400, {"error": f"'{action}' kullanıcı onayı ister: confirm=true ve by"}
            if action in ("rollback", "retire", "decline") and not str(reason).strip():
                return 400, {"error": f"'{action}' gerekçe ister"}
            if action == "record_evidence":
                ev = evidence or {}
                if ev.get("status") != "OK" or ev.get("verdict") != "CHALLENGER_BETTER" or not (
                        ev.get("comparison_id") or ev.get("experiment_id")):
                    return 409, {"error": "kanıt yetersiz: status OK + bu kalemin hükmü CHALLENGER_BETTER + "
                                          "comparison_id/experiment_id gerekli", "evidence": ev}
            if action == "validate_live" and not (evidence or {}).get("ref"):
                return 400, {"error": "canlı doğrulama kanıtı gerekli (ör. canary raporu kimliği: evidence.ref)"}
            if to in UNVALIDATED_LIVE:
                busy = [i for i, x in self.items.items() if x["state"] in UNVALIDATED_LIVE and i != item_id]
                if busy:
                    return 409, {"error": f"aynı anda tek doğrulanmamış değişiklik: {busy[0]} sırada", "busy": busy}
            self._append({"action": action, "item_id": item_id, "at_ms": self.clock(), "by": by,
                          "from": it["state"], "to": to, "reason": str(reason)[:500],
                          "evidence": copy.deepcopy(evidence) if evidence else None})
            out = {"ok": True, "item": copy.deepcopy(self.items[item_id]), "applied_by_research": False}
            if action == "approve":
                out["apply_where"] = APPLY_WHERE[it["kind"]]
                out["note"] = "araştırma canlıya uygulamaz; uygulama yukarıdaki yerden, sizin işleminizle"
            return 200, out

    def view(self, kind=None) -> dict:
        items = [copy.deepcopy(x) for x in self.items.values() if kind is None or x["kind"] == kind]
        items.sort(key=lambda x: -x["updated_ms"])
        by_state = {s: 0 for s in STATES}
        for x in items:
            by_state[x["state"]] += 1
        return {"version": VERSION, "items": items, "by_state": by_state,
                "unvalidated_live": [x["item_id"] for x in items if x["state"] in UNVALIDATED_LIVE],
                "integrity": self.verify()}


def retire_model(engine, registry: "Registry", mid: str, reason: str, by: str, confirm=False, evidence=None,
                 cascade=False) -> tuple[int, dict]:
    """Model emekliliği iki yerde birden: yaşam döngüsü kaydı (karar izi) + StatEngine (açılmasını engeller).
    Motor reddederse (ör. REQUIRED bağlantı) kayıt da yazılmaz."""
    if confirm is not True or not by or not str(reason).strip():
        return 400, {"error": "emeklilik kullanıcı onayı (confirm, by) ve gerekçe ister"}
    from statlib import registry as R
    if mid not in R.BY_ID:
        return 404, {"error": "bilinmeyen model"}
    item_id = f"model:{mid}@{R.BY_ID[mid]['version']}"
    if item_id in registry.items and registry.items[item_id]["state"] not in TRANSITIONS["retire"][0]:
        return 409, {"error": f"{registry.items[item_id]['state']} durumundaki model emekli edilemez"}
    code, out = engine.apply({"confirm": True, "retire": {mid: {"reason": reason, "evidence": evidence}},
                              "cascade": cascade}, by=by)
    if code != 200:
        return code, out
    if item_id not in registry.items:
        registry.register("model", mid, R.BY_ID[mid]["version"], by=by, note="emeklilik için kaydedildi")
    return registry.transition(item_id, "retire", by=by, confirm=True, reason=reason, evidence=evidence)
