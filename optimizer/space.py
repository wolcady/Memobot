"""Bir stratejinin zaten var olan PARAMS tanımından (strategy_agent.suite.strategies.P: default/min/max/step/tip/
choices) Optuna arama uzayı kurar.  Yeni bir arama aralığı İCAT ETMEZ: stratejinin kendi UI'da gösterdiği aynı
min/max/step kullanılır - optimizasyon, kullanıcının zaten güvenli saydığı sınırların dışına asla çıkmaz.

optuna burada YOK: `suggest(trial, params)` optuna'nın `trial` nesnesini (suggest_int/suggest_float/
suggest_categorical metotlarıyla) kullanır ama bu modül optuna'yı import ETMEZ - çağıran (study.py) sağlar.
Böylece bu dosya optuna kurulu olmadan da test edilebilir (sahte/stub bir `trial` ile)."""
from __future__ import annotations


def tunable_params(cls) -> dict:
    """cls.PARAMS içinde GERÇEKTEN aranabilir olanlar: sayısal (int/float, min/max farklı) ve bool/choices.
    Sabit tek değerli (min==max veya min/max yok) parametreler hariç tutulur (aranacak bir şey yok)."""
    out = {}
    for k, d in cls.PARAMS.items():
        if d.get("choices"):
            out[k] = d
        elif d["type"] == "bool":
            out[k] = d
        elif d["type"] in ("int", "float") and d.get("min") is not None and d.get("max") is not None \
                and d["max"] > d["min"]:
            out[k] = d
    return out


def suggest(trial, cls, fixed: dict | None = None) -> dict:
    """trial: bir Optuna Trial (veya aynı suggest_int/suggest_float/suggest_categorical arayüzüne sahip bir
    sahte nesne).  fixed: belirli parametreleri aramadan sabit tutmak için (örn. tek bir parametrenin etkisini
    izole test etmek isterse kullanıcı).  Dönen dict, strateji PARAMS'ının `default` değerleriyle doldurulmuş tam
    bir parametre sözlüğüdür (yalnızca aranabilir olanlar trial'dan, gerisi sabit default)."""
    fixed = fixed or {}
    out = {k: d["default"] for k, d in cls.PARAMS.items()}
    for k, d in tunable_params(cls).items():
        if k in fixed:
            out[k] = fixed[k]
            continue
        if d.get("choices"):
            out[k] = trial.suggest_categorical(k, list(d["choices"]))
        elif d["type"] == "bool":
            out[k] = trial.suggest_categorical(k, [True, False])
        elif d["type"] == "int":
            step = int(d.get("step") or 1)
            out[k] = trial.suggest_int(k, int(d["min"]), int(d["max"]), step=max(1, step))
        else:
            step = d.get("step")
            out[k] = trial.suggest_float(k, float(d["min"]), float(d["max"]), step=float(step) if step else None)
    return out


def search_space_view(cls) -> dict:
    """UI / rapor için: strateji için nelerin aranacağı (etiket + aralık), optuna olmadan da üretilebilir."""
    tp = tunable_params(cls)
    return {k: {"label": d["label"], "type": "choices" if d.get("choices") else d["type"],
                "range": d.get("choices") or [d.get("min"), d.get("max")], "step": d.get("step")}
            for k, d in tp.items()}
