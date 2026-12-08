"""MQTP AUD-003: strateji, parametre ve karar kuralları envanteri (-> MQTP_STRATEGY_INVENTORY.json).

Kaynaklar (kod çalıştırılmaz, yalnız tanımlar import edilir):
  strategy_agent/suite (S01–S21 tanımı, parametre sınırları, varsayılan açık/kapalı), optfilters (filtre kataloğu),
  orchestrator/signal_score (puan ağırlıkları, rejim aileleri), orchestrator/orchestrator.py (karar adımları),
  coordinator/policy.py (çakışma politikası), data_agent/config.py + config.yaml (repo ayarları).
Laptoptaki data/strategy_settings.json, data/coordinator_policy.json, data/risk_limits.json bu dosyada YOK.
Kullanım:  python tools/strategy_inventory.py [--config config.yaml] [--out MQTP_STRATEGY_INVENTORY.json]
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

VERSION = "1.0.0"
ROOT = Path(__file__).resolve().parents[1]
CONFIG_SECTIONS = ("strategy", "coordinator", "orchestrator", "risk", "trailing_stop", "execution", "multileg",
                   "scanner", "news")


def _jsonable(v):
    return json.loads(json.dumps(v, ensure_ascii=False, default=lambda o: repr(o)))


def build(config_path: str | None = None) -> dict:
    sys.path.insert(0, str(ROOT))
    from coordinator import policy as CP
    from data_agent.config import load_config
    from orchestrator import signal_score as SS
    from strategy_agent.suite import optfilters as OF
    from strategy_agent.suite import settings as ST
    from strategy_agent.suite.strategies import CLASSES, ORDER

    cfg = load_config(config_path).raw
    syms = list(cfg.get("symbols") or ST.TRADING_SYMBOLS)
    strategies = []
    for sid in ORDER:
        c = CLASSES[sid]
        d = ST.describe(sid)
        de = ST.default_entry(sid, syms)
        fam = "TREND" if sid in SS.TREND else "REVERSAL" if sid in SS.REVERSAL else "NEUTRAL"
        strategies.append({
            "strategy_id": sid, "number": d["number"], "name": d["name"], "version": d["version"],
            "group": "RESEARCH" if d["research"] else "CORE", "default_active": de["active"],
            "available": d["available"], "unavailable_reason": d["unavailable_reason"],
            "bar_driven": bool(getattr(c, "bar_driven", True)),
            "default_timeframe": d["default_timeframe"], "timeframes": [t["value"] for t in d["timeframes"]],
            "higher_timeframe_filter": d["higher_timeframe_filter"], "data_needs": d["data_needs"],
            "params": d["params"], "rules": d["rules"],
            "score_family": fam, "trigger_checks_not_rescored": sorted(SS.USES.get(sid, ())),
            "suggested_filters": d["opt_filters"]["suggested"],
        })
    # orkestratör karar adımları: kod sırasıyla, tekrarsız
    src = (ROOT / "orchestrator" / "orchestrator.py").read_text(encoding="utf-8")
    steps = []
    for s in re.findall(r'step\("([A-Z_]+)"', src):
        if s not in steps:
            steps.append(s)
    ofd = OF.describe()
    filt_on = [k for k, v in (OF.defaults() or {}).items() if isinstance(v, dict) and v.get("enabled")]
    return _jsonable({
        "generator": f"tools/strategy_inventory.py {VERSION}",
        "config_source": config_path or "yalnız kod varsayılanları (data_agent/config.py DEFAULTS)",
        "not_included": ["data/strategy_settings.json (kullanıcının açtığı stratejiler / parametreleri)",
                         "data/coordinator_policy.json", "data/risk_limits.json", "data/entry_guards.json"],
        "totals": {"strategies": len(strategies),
                   "core": sum(1 for s in strategies if s["group"] == "CORE"),
                   "research": sum(1 for s in strategies if s["group"] == "RESEARCH"),
                   "default_active": [s["strategy_id"] for s in strategies if s["default_active"]],
                   "not_bar_driven": [s["strategy_id"] for s in strategies if not s["bar_driven"]],
                   "params_total": sum(len(s["params"]) for s in strategies),
                   "score_family_neutral": [s["strategy_id"] for s in strategies if s["score_family"] == "NEUTRAL"]},
        "strategies": strategies,
        "signal_score": {"version": SS.VERSION, "weights": SS.WEIGHTS},
        "orchestrator_steps": steps,
        "coordinator_policy": {"fields": CP.FIELDS, "position_policies": list(CP.POSITION_POLICIES),
                               "config_default": (cfg.get("coordinator") or {}).get("policy")},
        "opt_filters": {"version": ofd["version"], "catalog": sorted(ofd["catalog"]) if isinstance(ofd["catalog"], dict)
                        else ofd["catalog"], "enabled_by_default": filt_on},
        "config": {k: cfg.get(k) for k in CONFIG_SECTIONS},
    })


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=str(ROOT / "config.yaml"))
    ap.add_argument("--out", default="MQTP_STRATEGY_INVENTORY.json")
    a = ap.parse_args(argv)
    d = build(a.config if a.config and Path(a.config).exists() else None)
    Path(a.out).write_text(json.dumps(d, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    t = d["totals"]
    print(f"{t['strategies']} strateji ({t['core']} çekirdek, {t['research']} araştırma), "
          f"{t['params_total']} parametre -> {a.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
