"""Uzaktan güncelleme: bekçi (tools/supervisor.py) + bot tarafı (memobot/updater.py).  git ve bot süreci sahte."""
from __future__ import annotations

import json
import os

import pytest

import tools.supervisor as S
from memobot.updater import EXIT_UPDATE, STABLE_MS, UpdateService


@pytest.fixture
def sup(tmp_path, monkeypatch):
    d = tmp_path / "data"
    for k, v in (("DATA", d), ("STATE", d / "updater_state.json"), ("LOG", d / "bekci.log"),
                 ("CONSOLE", d / "bot_konsol.log"), ("STOP_FLAG", d / "durdur.flag")):
        monkeypatch.setattr(S, k, str(v))
    monkeypatch.setattr(S, "ensure_requirements", lambda py: (True, "güncel"))
    monkeypatch.setattr(S, "HEALTH_S", 1)
    return d


class FakeGit:
    def __init__(self, head="a" * 40, origin="b" * 40, dirty="", merge_rc=0):
        self.head, self.origin, self.dirty, self.merge_rc, self.calls = head, origin, dirty, merge_rc, []

    def __call__(self, *args, timeout=120):
        self.calls.append(args)
        if args[:2] == ("rev-parse", "HEAD"):
            return 0, self.head
        if args[:2] == ("rev-parse", "origin/main"):
            return 0, self.origin
        if args[0] == "status":
            return 0, self.dirty
        if args[0] == "merge":
            if self.merge_rc == 0:
                self.head = self.origin
            return self.merge_rc, "merge out"
        if args[0] == "reset":
            self.head = args[2]
            return 0, ""
        if args[0] == "log":
            return 0, "S04 düzeltmesi"
        return 0, ""


def factory(codes):
    """Her döngüde sıradaki çıkış kodu; None = sağlık kontrolü süresince açık kalır, sonra 0 ile kapanır."""
    seq = list(codes)

    class FakeBot:
        def __init__(self, py, cmd):
            self.code = seq.pop(0)
            self.tail = ["son satır\n"]
            self.p = None

        def start(self):
            pass

        def wait(self, timeout=None):
            if self.code is None:                  # açık kalır: birkaç zamanlı beklemeden sonra 0 ile kapanır
                self.waits = getattr(self, "waits", 0) + 1
                return None if self.waits <= 6 else 0
            return self.code

        def kill(self):
            self.code = -9
    return FakeBot


def test_update_then_healthy_start_records_updated(sup, monkeypatch):
    g = FakeGit()
    monkeypatch.setattr(S, "git", g)
    rc = S.run(py="py", health=lambda: True, sleep=lambda s: None, bot_factory=factory([EXIT_UPDATE, None]))
    st = S.load_state()
    assert rc == 0 and st["last_event"]["kind"] == "UPDATED" and st["last_event"]["new"] == "b" * 40
    assert ("merge", "--ff-only", "origin/main") in g.calls and "pending_verify" not in st


def test_unhealthy_new_version_is_rolled_back_and_marked_bad(sup, monkeypatch):
    g = FakeGit()
    monkeypatch.setattr(S, "git", g)
    S.run(py="py", health=lambda: False, sleep=lambda s: None, bot_factory=factory([EXIT_UPDATE, 1, 0]))
    st = S.load_state()
    kinds = [e["kind"] for e in st["events"]]
    assert "ROLLED_BACK" in kinds and st["bad_commit"] == "b" * 40
    assert ("reset", "--hard", "a" * 40) in g.calls and g.head == "a" * 40
    # the same bad commit is not tried again
    S.do_update(st, "py")
    assert st["last_event"]["kind"] == "UPDATE_SKIPPED"


def test_dirty_tree_blocks_update_and_crash_restarts_with_backoff(sup, monkeypatch):
    g = FakeGit(dirty=" M strategy_agent/suite/agent.py")
    monkeypatch.setattr(S, "git", g)
    waits = []
    S.run(py="py", health=lambda: True, sleep=waits.append, bot_factory=factory([EXIT_UPDATE, 3, 0]))
    st = S.load_state()
    kinds = [e["kind"] for e in st["events"]]
    assert kinds == ["UPDATE_BLOCKED", "CRASHED"] and waits == [5]
    assert not any(c[0] == "merge" for c in g.calls)


def test_stop_flag_ends_the_supervisor(sup, monkeypatch):
    monkeypatch.setattr(S, "git", FakeGit())

    class StopBot(factory([3])):
        def wait(self, timeout=None):
            os.makedirs(S.DATA, exist_ok=True)
            open(S.STOP_FLAG, "w").close()
            return 3
    assert S.run(py="py", health=lambda: True, sleep=lambda s: None, bot_factory=StopBot, max_cycles=5) == 0
    assert not os.path.exists(S.STOP_FLAG)


# ------------------------------------------------------------------ bot tarafı
class BotGit:
    def __init__(self, behind=2, rc=0):
        self.behind, self.rc = behind, rc

    def __call__(self, *args, timeout=90):
        if args[0] == "fetch":
            return self.rc, "", "fatal: unable to access" if self.rc else ""
        if args[:2] == ("rev-parse", "HEAD"):
            return 0, "a" * 40, ""
        if args[:2] == ("rev-parse", "origin/main"):
            return 0, "b" * 40, ""
        if args[0] == "rev-list":
            return 0, str(self.behind), ""
        if args[0] == "log" and "-1" in args:
            return 0, "mevcut", ""
        if args[0] == "log":
            return 0, "\n".join(f"c{i}\t1796600000\tcommit {i}" for i in range(self.behind)), ""
        return 0, "", ""


def _upd(tmp_path, supervised=True, busy=(), t=None, **kw):
    t = t or {"now": 1_000_000}
    exits = []
    u = UpdateService(str(tmp_path), git=BotGit(**kw), clock=lambda: t["now"],
                      environ={"MEMOBOT_SUPERVISED": "1"} if supervised else {}, request_exit=exits.append,
                      busy_fn=lambda: list(busy))
    return u, exits, t


def test_check_lists_new_commits_and_apply_exits_with_75(tmp_path):
    u, exits, _ = _upd(tmp_path)
    i = u.check()
    assert i["behind"] == 2 and [c["subject"] for c in i["commits"]] == ["commit 0", "commit 1"]
    assert u.apply(False)[0] == 400
    code, r = u.apply(True)
    assert code == 202 and exits == [EXIT_UPDATE]
    assert u.apply(True)[0] == 409                                   # only once


def test_apply_refused_when_unsafe_or_unsupervised_or_up_to_date(tmp_path):
    u, exits, _ = _upd(tmp_path, busy=["BTCUSDT: emir gönderiliyor"])
    u.check()
    code, r = u.apply(True)
    assert code == 409 and "BTCUSDT: emir gönderiliyor" in r["errors"] and exits == []
    u2, exits2, _ = _upd(tmp_path / "x", supervised=False)
    u2.check()
    assert u2.apply(True)[0] == 409 and exits2 == []
    u3, exits3, _ = _upd(tmp_path / "y", behind=0)
    u3.check()
    assert u3.apply(True)[0] == 409
    u4, _, _ = _upd(tmp_path / "z", rc=1)
    assert u4.check()["fetch_error"]


def test_auto_waits_until_origin_is_stable_and_skips_bad_commit(tmp_path):
    u, exits, t = _upd(tmp_path)
    assert u.save_settings({"auto": True})[0] == 200
    u.check()
    assert not u.auto_due()                                          # just seen: wait STABLE_MS
    t["now"] += STABLE_MS
    assert u.auto_due()
    with open(u.state_path, "w", encoding="utf-8") as fh:
        json.dump({"bad_commit": "b" * 40}, fh)
    assert not u.auto_due() and u.status_view()["origin_is_bad"]


def test_supervisor_events_are_notified_once(tmp_path):
    sent = []
    u, _, _ = _upd(tmp_path)
    u.notify = lambda title, lines, eid: sent.append((title, eid))
    with open(u.state_path, "w", encoding="utf-8") as fh:
        json.dump({"events": [{"id": "UPDATED-1", "kind": "UPDATED", "prev": "a" * 40, "new": "b" * 40,
                               "subject": "S04", "at_ms": 1},
                              {"id": "ROLLED_BACK-2", "kind": "ROLLED_BACK", "reason": "sağlıksız", "at_ms": 2},
                              {"id": "UPDATE_SKIPPED-3", "kind": "UPDATE_SKIPPED", "at_ms": 3}]}, fh)
    assert u.notify_events() == 2 and [x[0] for x in sent] == ["Bot güncellendi ve yeniden başladı",
                                                               "GÜNCELLEME GERİ ALINDI"]
    assert u.notify_events() == 0


def test_slow_startup_is_not_rolled_back_while_the_process_is_alive(sup, monkeypatch):
    """07.12: laptopta açılış 240 sn'yi geçti ve sağlam sürüm gereksiz geri alındı.  Süreç açık kaldıkça beklenir."""
    g = FakeGit()
    monkeypatch.setattr(S, "git", g)
    monkeypatch.setattr(S, "HEALTH_S", 60)
    calls = {"n": 0}

    def health():
        calls["n"] += 1
        return calls["n"] > 4                      # arayüz birkaç kontrol sonra hazır
    S.run(py="py", health=health, sleep=lambda s: None, bot_factory=factory([EXIT_UPDATE, None]))
    st = S.load_state()
    assert st["last_event"]["kind"] == "UPDATED" and "bad_commit" not in st
    assert not any(c[0] == "reset" for c in g.calls)


def test_supervisor_code_change_restarts_the_supervisor_itself(sup, monkeypatch):
    class G(FakeGit):
        def __call__(self, *args, timeout=120):
            if args[0] == "diff":
                return 0, "tools/supervisor.py"
            return super().__call__(*args, timeout=timeout)
    monkeypatch.setattr(S, "git", G())
    rc = S.run(py="py", health=lambda: True, sleep=lambda s: None, bot_factory=factory([EXIT_UPDATE]))
    st = S.load_state()
    assert rc == S.EXIT_RESTART_SUPERVISOR and st["pending_verify"]["new"] == "b" * 40   # yeni bekçi doğrular
    assert "restart_supervisor" not in st


def test_launcher_restarts_supervisor_on_76(monkeypatch):
    import tools.bekci as B
    codes = [76, 76, 0]

    class P:
        def __init__(self, *a, **k):
            self.rc = codes.pop(0)

        def wait(self):
            return self.rc
    monkeypatch.setattr(B.subprocess, "Popen", P)
    assert B.main() == 0 and codes == []


def test_stale_plan_file_is_discarded_not_blocking(sup, monkeypatch):
    class G(FakeGit):
        def __call__(self, *args, timeout=120):
            if args[0] == "checkout":
                self.dirty = ""
            return super().__call__(*args, timeout=timeout)
    g = G(dirty=" M cloud/auto_plan.json")
    monkeypatch.setattr(S, "git", g)
    st = {}
    assert S.do_update(st, "py") is True
    assert ("checkout", "--", "cloud/auto_plan.json") in g.calls and st["pending_verify"]["new"] == "b" * 40
    g2 = G(dirty=" M cloud/auto_plan.json\n M ui/index.html")
    monkeypatch.setattr(S, "git", g2)
    st2 = {}
    assert S.do_update(st2, "py") is False and st2["last_event"]["kind"] == "UPDATE_BLOCKED"
    assert not any(c[0] == "checkout" for c in g2.calls)


def test_watchdog_kills_a_bot_whose_ui_stopped_answering(sup, monkeypatch):
    """07.12: 'Memobot kapandı' sonrası süreç asılı kaldı, bekçi sonsuza kadar bekledi.  Artık hazır olduktan sonra
    arayüz HANG_S boyunca yanıt vermezse öldürülür; bot güncelleme istemişse güncelleme yine yapılır."""
    t = {"now": 0.0}
    killed = []

    class Hung:
        tail = ["Memobot kapandı.\n"]

        def wait(self, timeout=None):
            t["now"] += timeout or 0
            return -9 if killed else None

        def kill(self):
            killed.append(1)
    answers = iter([True, True] + [False] * 100)
    rc = S.watch(Hung(), 0.0, lambda: next(answers), every_s=60, hang_s=600, clock=lambda: t["now"])
    assert killed and rc == -9 and S.load_state()["last_event"]["kind"] == "HUNG"
    # the bot asked for an update before hanging -> supervisor still updates
    monkeypatch.setattr(S, "git", FakeGit())
    os.makedirs(S.DATA, exist_ok=True)
    with open(os.path.join(S.DATA, S.UPDATE_MARK), "w") as fh:
        fh.write("{}")

    S.run(py="py", health=lambda: True, sleep=lambda s: None, bot_factory=factory([-9, None]))
    st = S.load_state()
    assert any(e["kind"] == "UPDATED" for e in st["events"]) and not os.path.exists(os.path.join(S.DATA, S.UPDATE_MARK))


def test_watchdog_does_not_kill_during_slow_first_start(sup):
    t = {"now": 0.0}

    class Slow:
        tail = []
        n = 0

        def wait(self, timeout=None):
            t["now"] += timeout or 0
            self.n += 1
            return 0 if self.n > 50 else None

        def kill(self):
            raise AssertionError("öldürülmemeli")
    assert S.watch(Slow(), 0.0, lambda: False, every_s=60, hang_s=600, clock=lambda: t["now"]) == 0


def test_bot_shutdown_does_not_wait_forever_for_a_stuck_thread(monkeypatch):
    import threading
    import time as T

    import data_agent.main as M
    monkeypatch.setattr(M, "EXECUTOR_JOIN_S", 1)
    gate = threading.Event()

    async def run():
        import asyncio
        asyncio.get_running_loop().run_in_executor(None, gate.wait)      # hiç bitmeyen iş (07.12 asılmasının modeli)
        await asyncio.sleep(0.05)
        return "bitti"
    t0 = T.monotonic()
    assert M._run_loop(run()) == "bitti" and T.monotonic() - t0 < 10     # eskiden 300 sn + sonsuz bekleme
    import io
    buf = io.StringIO()
    stuck = M.report_stuck_threads(buf)
    assert stuck and "wait" in buf.getvalue()
    gate.set()
