"""MQTP AUD-001: sistem haritası üreticisi (tools/system_map.py) hedefli testleri."""
from pathlib import Path

from tools.system_map import scan

ROOT = Path(__file__).resolve().parents[1]
AGENTS = {"data_agent", "news_agent", "strategy_agent", "coordinator", "orchestrator",
          "risk_agent", "execution_agent", "binance_link", "statlib"}


def test_scan_repo_covers_agents_without_errors():
    d = scan(ROOT)
    assert AGENTS <= set(d["packages"])
    assert not [m for m, i in d["modules"].items() if "error" in i]
    assert not any(m.startswith("tests") for m in d["modules"])


def test_composition_root_and_isolation():
    d = scan(ROOT)
    runner = d["modules"]["data_agent.runner"]
    # LiveRunner ajanları geç (fonksiyon içi) import ile kurar
    assert "orchestrator.orchestrator" in runner["imports_internal_lazy"]
    # statlib saf hesap katmanı: başka iç pakete bağlı değil
    assert d["packages"]["statlib"]["depends_on"] == []


def test_relative_import_resolution(tmp_path):
    pkg = tmp_path / "pa"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("from .b import x\n", encoding="utf-8")
    (pkg / "b.py").write_text("import json\nimport yaml\nx = 1\n", encoding="utf-8")
    (tmp_path / "pc.py").write_text("def f():\n    from pa import b\n", encoding="utf-8")
    d = scan(tmp_path)
    assert d["modules"]["pa"]["imports_internal"] == ["pa.b"]
    assert d["modules"]["pa.b"]["imports_external"] == ["yaml"]
    assert d["modules"]["pc"]["imports_internal_lazy"] == ["pa"]
    assert d["packages"]["pc"]["depends_on"] == ["pa"] and d["packages"]["pc"]["depends_on_eager"] == []
