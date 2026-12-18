"""MQTP RES-002: model sürüm defteri (statlib/model_versions.json).

Defter yalnız eklenir: {model_id: {version: code_hash}}.  Kural: bir sürüm tam olarak bir kod parmak izine
karşılık gelir (statlib.registry.code_hash).  Modelin matematiği değişirse registry'de `version` yükseltilir ve
`python -m tools.model_versions --add` ile yeni satır eklenir; eski satır asla değişmez/silinmez.

  python -m tools.model_versions           # denetle (çıkış kodu 1 = uyumsuz)
  python -m tools.model_versions --add     # yeni (sürüm, parmak izi) çiftlerini ekle; mevcut sürümün izi
                                           # değişmişse EKLEMEZ, hata verir (önce sürümü yükselt)
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LEDGER = ROOT / "statlib" / "model_versions.json"


def load(path: Path = LEDGER) -> dict:
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def check(ledger: dict) -> tuple[list, list]:
    """(hatalar, eklenecekler).  Hata: kayıtlı sürümün kod izi değişmiş (sürüm yükseltilmeden kod değişmiş)."""
    sys.path.insert(0, str(ROOT))
    from statlib import registry as R
    errors, missing = [], []
    for m in R.MODELS:
        mid, ver, h = m["model_id"], m["version"], R.code_hash(m["model_id"])
        if ver is None:
            continue
        known = (ledger.get(mid) or {}).get(ver)
        if known is None:
            missing.append((mid, ver, h))
        elif known != h:
            errors.append(f"{mid} {ver}: kod değişti ({known} -> {h}) ama sürüm aynı - registry'de version yükselt")
    return errors, missing


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--add", action="store_true")
    a = ap.parse_args(argv)
    ledger = load()
    errors, missing = check(ledger)
    for e in errors:
        print("HATA", e)
    if errors:
        return 1
    if a.add and missing:
        for mid, ver, h in missing:
            ledger.setdefault(mid, {})[ver] = h
        LEDGER.write_text(json.dumps(ledger, indent=1, sort_keys=True) + "\n", encoding="utf-8")
        print(f"{len(missing)} yeni sürüm eklendi -> {LEDGER.relative_to(ROOT)}")
        return 0
    for mid, ver, h in missing:
        print("EKSİK", mid, ver, h, "(python -m tools.model_versions --add)")
    print("tamam" if not missing else f"{len(missing)} eksik")
    return 1 if missing else 0


if __name__ == "__main__":
    raise SystemExit(main())
