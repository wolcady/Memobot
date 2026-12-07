"""Bulut senkronu (memobot/cloud_sync.py) + şifreli bulut sonuçları (tools/cloud_crypto.py).  GitHub API sahte; ağ yok."""
from __future__ import annotations

import io
import json
import os
import zipfile

import pytest

from binance_link.secret_store import _AesGcm
from memobot.cloud_sync import CloudSync
from memobot.optimizer_service import OptimizerService
from tools import cloud_crypto as K


def _svc(tmp_path, http=None, clock=lambda: 1_000_000):
    opt = OptimizerService(None, str(tmp_path / "data"))
    cs = CloudSync(str(tmp_path / "data"), opt.dir, repo_root=str(tmp_path / "repo"), http=http,
                   backend=_AesGcm(os.urandom(32)), reason=None, clock=clock)
    return cs, opt


def test_crypto_roundtrip_and_tamper_detection():
    k = K.new_key()
    blob = K.encrypt(k, b'{"a":1}')
    assert blob[:4] == b"MBC1" and b'"a"' not in blob
    assert K.decrypt(k, blob) == b'{"a":1}'
    with pytest.raises(K.CloudCryptoError):
        K.decrypt(K.new_key(), blob)
    with pytest.raises(K.CloudCryptoError):
        K.decrypt(k, blob[:-1] + bytes([blob[-1] ^ 1]))


def test_cloud_cli_never_writes_plaintext_when_a_key_is_set(tmp_path, monkeypatch):
    import tools.cloud_optimize as CO
    k = K.new_key()
    doc = {"strategy_id": "S01_ALPHATREND", "best": [{"rank": 1}], "n_trials_total": 1, "n_trials_completed": 1}
    p = CO._write(str(tmp_path / "parts"), "S01_ALPHATREND.json", doc, k)
    assert p.endswith(".enc") and not os.path.exists(str(tmp_path / "parts" / "S01_ALPHATREND.json"))
    out = CO.merge(str(tmp_path / "parts"), str(tmp_path / "sonuc"), {"symbols": ["BTCUSDT"]}, k)
    files = os.listdir(tmp_path / "sonuc")
    assert files == [out["id"] + ".json.enc"]
    back = json.loads(K.decrypt(k, (tmp_path / "sonuc" / files[0]).read_bytes()))
    assert back["results"]["S01_ALPHATREND"]["best"] == [{"rank": 1}]
    monkeypatch.delenv(K.ENV, raising=False)
    with pytest.raises(K.CloudCryptoError):
        K.env_key(True)


def test_plan_from_file_is_a_rolling_window_ending_yesterday(tmp_path):
    import tools.cloud_optimize as CO
    from datetime import datetime, timezone
    f = tmp_path / "auto_plan.json"
    f.write_text(json.dumps({"strategies": ["S04_DONCHIAN"], "symbols": ["BTCUSDT"], "window_days": 30,
                             "n_trials": 50, "folds": 3}))
    now = int(datetime(2026, 12, 7, 1, 17, tzinfo=timezone.utc).timestamp() * 1000)
    p = CO.plan_from_file(str(f), now)
    assert p == {"strategies": ["S04_DONCHIAN"], "symbols": ["BTCUSDT"], "start": "2026-11-07", "end": "2026-12-06",
                 "trials": 50, "folds": 3}


def test_token_key_and_plan_are_validated_and_stored_encrypted(tmp_path):
    cs, _ = _svc(tmp_path)
    assert cs.save_token("nope")[0] == 400
    assert cs.save_token("github_pat_" + "A" * 30)[0] == 200
    raw = (tmp_path / "data" / "secrets" / "cloud.cred").read_bytes()
    assert b"github_pat_" not in raw
    code, r = cs.generate_key()
    assert code == 200 and r["secret_name"] == "MEMOBOT_RESULT_KEY"
    assert cs.generate_key()[0] == 409                       # never silently replaced
    assert cs.reveal_key()[1]["key"] == r["key"] and r["key"].encode() not in raw
    v = cs.status_view()
    assert v["token_stored"] and v["key_stored"] and "github_pat_AAAA" not in json.dumps(v)
    assert cs.save_plan({"strategies": ["S99"], "symbols": [], "window_days": 1, "n_trials": 5, "folds": 1})[0] == 400
    sent = []

    def send(method, url, headers=None, body=None, timeout=30.0):
        sent.append((method, url, body))
        return (404, {}, b"") if method == "PATCH" else (201, {}, b"")
    cs.send = send
    code, r = cs.save_plan({"strategies": ["S04_DONCHIAN"], "symbols": ["BTCUSDT"], "window_days": 180,
                            "n_trials": 100, "folds": 4})
    assert code == 200 and r["ok"] and cs.read_plan()["window_days"] == 180
    # plan git'e değil (izlenen dosya bekçiyi durdururdu) GitHub Actions değişkenine gider
    assert not os.path.exists(tmp_path / "repo" / "cloud" / "auto_plan.json")
    assert [m for m, _, _ in sent] == ["PATCH", "POST"] and sent[1][2]["name"] == "MEMOBOT_PLAN"
    assert json.loads(sent[1][2]["value"])["strategies"] == ["S04_DONCHIAN"]
    cs.send = lambda *a, **k: (403, {}, b"")
    code, r = cs.save_plan({"strategies": ["S04_DONCHIAN"], "symbols": ["BTCUSDT"], "window_days": 90,
                            "n_trials": 100, "folds": 4})
    assert code == 502 and "Variables: Read and write" in r["error"] and cs.read_plan()["window_days"] == 90
    assert cs.status_view()["plan_pushed"]["ok"] is False


class FakeGitHub:
    def __init__(self, key, runs):
        self.key, self.runs, self.calls = key, runs, []

    def zip_for(self, rid):
        doc = {"id": f"2026120{rid}-cloud", "cfg": {"symbols": ["BTCUSDT"], "mode": "cloud"}, "finished_ms": 1,
               "results": {"S04_DONCHIAN": {"strategy_id": "S04_DONCHIAN", "best": [{"rank": 1}]}}}
        b = io.BytesIO()
        with zipfile.ZipFile(b, "w") as z:
            z.writestr(doc["id"] + ".json.enc", K.encrypt(self.key, json.dumps(doc).encode()))
        return b.getvalue()

    def __call__(self, url, headers=None, timeout=30.0, follow_without_auth=False):
        self.calls.append((url, dict(headers or {}), follow_without_auth))
        if "/runs?status=success" in url:
            return 200, {}, json.dumps({"workflow_runs": [{"id": r, "html_url": f"u{r}", "event": "schedule"}
                                                          for r in self.runs]}).encode()
        if url.endswith("/artifacts"):
            rid = int(url.split("/runs/")[1].split("/")[0])
            arts = [] if rid == 3 else [{"name": "otomatik-backtest-sonuc", "expired": False,
                                         "archive_download_url": f"https://api.github.com/dl/{rid}"}]
            return 200, {}, json.dumps({"artifacts": arts}).encode()
        if "/dl/" in url:
            return 200, {}, self.zip_for(int(url.rsplit("/", 1)[1]))
        return 404, {}, b'{"message":"Not Found"}'


def test_sync_imports_new_runs_once_and_ui_can_read_them(tmp_path):
    cs, opt = _svc(tmp_path)
    cs.save_token("github_pat_" + "B" * 30)
    key = cs.generate_key()[1]["key"]
    gh = FakeGitHub(key, [1, 2, 3])
    cs.http = gh
    r = cs.sync_once()
    assert "error" not in r, r
    assert [x["run_id"] for x in r["imported"]] == [1, 2] and r["skipped"][0]["run_id"] == 3
    ids = {x["id"] for x in opt.list_results()}
    assert ids == {"20261201-cloud", "20261202-cloud"}
    assert opt.result("20261201-cloud")["cloud_run"]["run_id"] == 1
    dl = [c for c in gh.calls if "/dl/" in c[0]]
    assert dl and all(c[2] is True for c in dl)                  # redirect followed WITHOUT the GitHub token
    n = len(gh.calls)
    r2 = cs.sync_once()
    assert r2["imported"] == [] and len(gh.calls) == n + 1       # only the run list is read again


def test_sync_errors_are_visible_and_wrong_key_imports_nothing(tmp_path):
    cs, opt = _svc(tmp_path)
    assert "token" in cs.sync_once()["error"]
    cs.save_token("github_pat_" + "C" * 30)
    cs.generate_key()
    cs.http = FakeGitHub(K.new_key(), [7])                        # results encrypted with ANOTHER key
    r = cs.sync_once()
    assert "çözülemedi" in r["error"] and opt.list_results() == []
    assert cs.status_view()["last_error"] == r["error"]
    assert 7 not in cs.state["imported"]                          # retried next time, not marked done


def test_due_only_when_enabled():
    import tempfile
    with tempfile.TemporaryDirectory() as d:
        t = {"now": 0}
        cs = CloudSync(d, os.path.join(d, "opt"), repo_root=d, backend=None, reason="yok", clock=lambda: t["now"])
        assert not cs.due()
        cs.save_settings({"enabled": True})
        assert cs.due()
        cs.state["last_check_ms"] = 0
        t["now"] = 29 * 60_000
        assert not cs.due()
        t["now"] = 30 * 60_000
        assert cs.due()
        assert cs.save_settings({"repo": "bad repo"})[0] == 400
