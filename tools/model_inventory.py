"""MQTP AUD-002: 35 istatistik modelinin envanteri (statlib/registry.py -> MQTP_MODEL_INVENTORY.json).

Kayıttan formül/girdi/çıktı/parametre/durum alanlarını alır; kaynak koddan (tests/ hariç) modelin fonksiyonunu
doğrudan çağıran modülleri ve tests/ içinde fonksiyonu veya model kodunu anan test dosyalarını metinle bulur.
Kod çalıştırmaz (yalnız registry import edilir).  Kullanım:  python tools/model_inventory.py [--out ...]
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

VERSION = "1.2.0"                                  # 1.2.0: RES-002 sürüm + kod izi; 1.1.0: RES-001 sözleşme
ROOT = Path(__file__).resolve().parents[1]
SKIP = {"tests", "statlib", ".git", ".github", "__pycache__", "data", "ui", "tools"}
# doğrudan çağıranın türü (paket -> etiket)
KIND = {"strategy_agent": "STRATEJI", "coordinator": "KOORDINATOR", "orchestrator": "ORKESTRATOR",
        "backtest": "ARASTIRMA", "optimizer": "ARASTIRMA", "memobot": "API_SERVIS", "data_agent": "BASLATMA",
        "reports": "RAPOR", "risk_agent": "RISK", "execution_agent": "YURUTME"}

# MQTP planında modelin değerlendirileceği görev (AUD-002 eşlemesi; karar o görevde verilir)
PLAN_TASK = {"SM01": "ALPHA-004", "SM02": "STAT-001", "SM03": "ALPHA-004", "SM04": "ALPHA-004", "SM05": "STAT-003",
             "SM06": "REG-002", "SM07": "RISK-002", "SM08": "ALPHA-005", "SM09": "STAT-002", "SM10": "STAT-001",
             "SM11": "STAT-002", "SM12": "STAT-002", "SM13": "VOL-002", "SM14": "VOL-002", "SM15": "RISK-001",
             "SM16": "RISK-001", "SM17": "RISK-006", "SM18": "REG-001", "SM19": "PROB-001", "SM20": "PROB-005",
             "SM21": "PROB-005", "SM22": "PROB-002", "SM23": "PROB-002", "SM24": "ALPHA-007", "SM25": "RISK-004",
             "SM26": "VAL-005", "SM27": "VOL-002", "SM28": "REG-001", "SM29": "STAT-002", "SM30": "STAT-002",
             "SM31": "VAL-004", "SM32": "VAL-004", "SM33": "RISK-007", "SM34": "DATA-007", "SM35": "RISK-002"}


def _sources(root: Path, tests: bool):
    for p in sorted(root.rglob("*.py")):
        rel = p.relative_to(root)
        top = rel.parts[0]
        if tests != (top == "tests"):
            continue
        if not tests and (top in SKIP or any(x in SKIP for x in rel.parts[:-1])):
            continue
        yield rel.as_posix(), p.read_text(encoding="utf-8", errors="replace")


_FROM = re.compile(r"from[ \t]+statlib\.(?:core2?|engine|registry)[ \t]+import[ \t]+(?:\(([^)]*)\)|([\w \t,]+))")
_ALIAS = re.compile(r"from\s+statlib\s+import\s+(core2?)(?:\s+as\s+(\w+))?|import\s+statlib\.(core2?)\s+as\s+(\w+)")


def _uses(src: str, fname: str | None) -> bool:
    """fname statlib'den import edilmiş ya da `alias.fname` olarak çağrılıyor mu (adı geçmesi yetmez)."""
    if not fname:
        return False
    for m in _FROM.finditer(src):
        names = (m.group(1) or m.group(2) or "").replace("\n", ",")
        if fname in {x.strip().split(" as ")[0].strip() for x in names.split(",")}:
            return True
    for m in _ALIAS.finditer(src):
        alias = m.group(2) or m.group(1) or m.group(4)
        if alias and re.search(rf"\b{alias}\.{re.escape(fname)}\b", src):
            return True
    return False


def build(root: Path = ROOT) -> dict:
    sys.path.insert(0, str(root))
    from statlib import engine as E
    from statlib import registry as R
    defaults = E.default_config()
    code = [(r, s) for r, s in _sources(root, False) if "statlib" in s]
    tests = list(_sources(root, True))
    models = []
    for m in R.MODELS:
        fn = m.get("fn")
        fname = getattr(fn, "__name__", None)
        pub = R.public(m)
        callers = []
        for rel, src in code:
            if _uses(src, fname):
                callers.append({"module": rel, "kind": KIND.get(rel.split("/")[0], "DIGER")})
        tfiles = [rel for rel, src in tests if _uses(src, fname) or re.search(rf"\b{m['model_id']}\b", src)]
        dc = defaults["models"][m["model_id"]]
        models.append({
            "model_id": m["model_id"], "name": m["model_name"], "category": m["category"],
            "function": f"{fn.__module__}.{fname}" if fn else None,
            "formula": m["mathematical_formula"], "interpretation": m["interpretation"],
            "inputs": m["required_input_fields"], "params": pub["params"], "min_sample": m["minimum_sample_size"],
            "dependencies": m["dependencies"], "dependents": pub["dependents"],
            "compatible_strategies": m["compatible_strategies"], "cost": m["resource_cost_class"],
            "schedule": m["run_schedule"], "capabilities": m["capabilities"],
            "implementation_status": m["implementation_status"], "economic_validation": m["economic_validation"],
            "headline": {"field": m["headline_field"], "kind": m["headline_kind"]}, "sample_basis": m["sample_basis"],
            "version": m["version"], "code_hash": pub["code_hash"],
            "academic_basis": m["academic_basis"],
            "engine_default": {"enabled": dc["enabled"], "mode": dc["mode"]},
            "direct_callers": callers, "tests": tfiles, "plan_task": PLAN_TASK.get(m["model_id"]),
        })
    kinds = {}
    for x in models:
        for c in x["direct_callers"]:
            kinds.setdefault(c["kind"], set()).add(x["model_id"])
    return {
        "generator": f"tools/model_inventory.py {VERSION}", "registry_version": R.VERSION,
        "engine": {"modes": list(E.MODES), "link_modes": list(E.LINK_MODES),
                   "decision_modes": list(E.DECISION_MODES), "wired_decision_modes": list(E.WIRED_DECISION_MODES),
                   "global_enabled_default": defaults.get("global_enabled")},
        "output_contract": {"version": E.OUTPUT_CONTRACT, "statuses": list(E.STATUSES),
                            "identity_fields": list(E.IDENTITY_FIELDS),
                            "rules": ["minimum_sample_size motor tarafından zorlanır (min_samples ayarı varsa o)",
                                      "status OK değilse tahmin sayısı yok: yalnız status/reason/error/note + kimlik",
                                      "her modelin tek başlık çıktısı: headline_field -> headline"]},
        "totals": {
            "models": len(models),
            "implementation_status": _count(x["implementation_status"] for x in models),
            "economic_validation": _count(x["economic_validation"] for x in models),
            "schedule": _count(x["schedule"] for x in models),
            "no_direct_caller": [x["model_id"] for x in models if not x["direct_callers"]],
            "no_test": [x["model_id"] for x in models if not x["tests"]],
            "direct_use_by_kind": {k: sorted(v) for k, v in sorted(kinds.items())},
        },
        "models": models,
    }


def _count(it) -> dict:
    out: dict = {}
    for v in it:
        out[v] = out.get(v, 0) + 1
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="MQTP_MODEL_INVENTORY.json")
    a = ap.parse_args(argv)
    d = build()
    Path(a.out).write_text(json.dumps(d, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    t = d["totals"]
    print(f"{t['models']} model; doğrudan kullanılan: {t['models'] - len(t['no_direct_caller'])}; "
          f"testsiz: {len(t['no_test'])} -> {a.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
