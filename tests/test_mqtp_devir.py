"""MQTP devir dizini (tools/mqtp_devir.py): ertelenen / başka göreve atılan işler kaybolmasın."""
import json
from pathlib import Path

from tools.mqtp_devir import ROOT, collect, render


def test_devir_index_is_up_to_date():
    """MQTP_DEVIR.md elle değil araçla üretilir; kayıt/belge değişip dizin yenilenmezse kırmızı."""
    committed = (ROOT / "MQTP_DEVIR.md").read_text(encoding="utf-8").replace("\r\n", "\n")
    assert committed == render(), "python -m tools.mqtp_devir çalıştırıp MQTP_DEVIR.md'yi commit et"


def test_every_target_is_a_registered_task():
    _, unknown = collect()
    assert unknown == []


def test_explicit_deferrals_well_formed_and_listed():
    reg = json.loads((ROOT / "MQTP_TASK_REGISTER.json").read_text(encoding="utf-8"))
    codes = {t["code"] for t in reg["tasks"]}
    by, _ = collect()
    for t in reg["tasks"]:
        for d in t.get("deferred_to") or []:
            assert d["task"] in codes and d["task"] != t["code"] and d.get("item")
            assert any(i["source"] == t["code"] and i["kind"] == "kayıt (açık)" for i in by[d["task"]]["items"])


def test_table_and_arrow_parsing(tmp_path: Path):
    (tmp_path / "MQTP_TASK_REGISTER.json").write_text(json.dumps({"tasks": [
        {"code": "AUD-001", "title": "a", "status": "Tamamlandı", "result": "x. kalan iş RISK-005'e."},
        {"code": "RISK-005", "title": "r", "status": "Planlandı"},
        {"code": "DATA-006", "title": "d", "status": "Planlandı",
         "deferred_to": [{"task": "RISK-005", "item": "açık devir"}]}]}), encoding="utf-8")
    (tmp_path / "MQTP_X.md").write_text("| T1 | borç | AUD-001 | DATA-006 |\n| DATA-006 | kendi satırı | x |\n"
                                        "- yavaş → `RISK-005`\n- DATA-006 önce, ok yok\n", encoding="utf-8")
    by, unknown = collect(tmp_path)
    assert unknown == []
    assert [i["source"] for i in by["DATA-006"]["items"]] == ["MQTP_X.md:1"]
    assert {i["source"] for i in by["RISK-005"]["items"]} == {"AUD-001", "DATA-006", "MQTP_X.md:3"}
