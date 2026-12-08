"""MQTP AUD-004: ölçüm script'i (tools/aud004_probe.py) hedefli testleri — salt okunur, sırsız çıktı."""
import json

from tools.aud004_probe import bot, disk, machine, main, redact


def test_redact_removes_secret_fields():
    d = redact({"api_key": "x", "a": [{"Token": 1, "ok": 2}], "logins": ["u@x"], "n": {"secret_name": "s"}})
    assert d == {"api_key": "<silindi>", "a": [{"Token": "<silindi>", "ok": 2}], "logins": "<silindi>",
                 "n": {"secret_name": "<silindi>"}}


def test_disk_and_machine(tmp_path):
    (tmp_path / "raw").mkdir()
    (tmp_path / "raw" / "a.jsonl.gz").write_bytes(b"x" * 2000)
    (tmp_path / "agent.db").write_bytes(b"x" * 1000)
    d = disk(str(tmp_path))
    assert d["files"] == 2 and d["by_folder"][0]["name"] == "raw"
    assert d["databases"][0]["file"] == "agent.db"
    assert machine(str(tmp_path))["cpu_logical"] >= 1
    assert "error" in disk(str(tmp_path / "yok"))


def test_bot_down_is_recorded_not_raised(tmp_path):
    r = bot("http://127.0.0.1:9")
    assert all("error" in v for v in r.values())
    out = tmp_path / "o.json"
    assert main(["--data", str(tmp_path), "--url", "http://127.0.0.1:9", "--out", str(out)]) == 0
    assert set(json.loads(out.read_text(encoding="utf-8"))) >= {"machine", "processes", "disk", "bot"}
