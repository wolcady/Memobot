"""Uzaktan güncelleme (bot tarafı): GitHub'da yeni commit var mı (5 dk'da bir `git fetch`, salt-okunur), Pano'da
"Güncelleme var" bandı, tek tıkla / otomatik "güncelle ve yeniden başlat".

Güncellemenin kendisini bot YAPMAZ: güvenli an doğrulanınca çıkış kodu 75 ile kapanır; MEMOBOT_BEKCI (tools/
supervisor.py) çeker, yeniden başlatır, sağlıksızsa geri alır.  Bekçisiz çalışan bir bot (MEMOBOT_BASLAT.bat) yalnızca
"güncelleme var" der; kendini kapatmaz.

Güvenli an: gönderilmekte olan emir (SENDING) / kapanmakta olan işlem (CLOSING) yok, Backtest ve Otomatik Backtest
koşusu yok.  Açık pozisyonlar engel değildir: stop / hedef emirleri Binance'te durur, açılışta uzlaştırma yapılır."""
from __future__ import annotations

import json
import os
import subprocess
import time

EXIT_UPDATE = 75
CHECK_MS = 5 * 60_000
STABLE_MS = 3 * 60_000          # otomatik mod: origin/main bu kadar süre değişmeden kalmalı (art arda push'larda tek restart)
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _now_ms() -> int:
    return int(time.time() * 1000)


def _git(root, *args, timeout=90):
    try:
        p = subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, timeout=timeout,
                           encoding="utf-8", errors="replace")
        return p.returncode, (p.stdout or "").strip(), (p.stderr or "").strip()
    except (OSError, subprocess.TimeoutExpired) as e:
        return 1, "", f"{type(e).__name__}: {e}"


class UpdateService:
    def __init__(self, data_dir, root=ROOT, git=None, clock=_now_ms, environ=None, request_exit=None, busy_fn=None,
                 notify=None):
        self.dir, self.root, self.clock = data_dir, root, clock
        self.git = git or (lambda *a, **k: _git(root, *a, **k))
        self.environ = os.environ if environ is None else environ
        self.request_exit = request_exit            # callable(code): botu bu çıkış koduyla temiz kapatır
        self.busy_fn = busy_fn or (lambda: [])      # -> güvenli olmayan nedenler listesi
        self.notify = notify                        # callable(title, lines, event_id)
        self.cfg_path = os.path.join(data_dir, "updater.json")
        self.state_path = os.path.join(data_dir, "updater_state.json")     # bekçinin yazdığı olaylar
        self.cfg = self._load(self.cfg_path, {"auto": False, "notified": []})
        self.info = {"head": None, "head_subject": None, "behind": 0, "commits": [], "origin": None,
                     "origin_seen_ms": None, "last_fetch_ms": None, "fetch_error": None}
        self.applying = None

    @staticmethod
    def _load(path, default):
        try:
            with open(path, encoding="utf-8") as fh:
                return {**default, **json.load(fh)}
        except (OSError, ValueError):
            return dict(default)

    def _save_cfg(self):
        os.makedirs(self.dir, exist_ok=True)
        tmp = self.cfg_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(self.cfg, fh, ensure_ascii=False)
        os.replace(tmp, self.cfg_path)

    @property
    def supervised(self) -> bool:
        return self.environ.get("MEMOBOT_SUPERVISED") == "1"

    def sup_state(self) -> dict:
        return self._load(self.state_path, {})

    # ------------------------------------------------------------------ kontrol
    def check(self) -> dict:
        """Senkron (iş parçacığında çağrılır): git fetch + kaç commit geride."""
        rc_b, br, _ = self.git("rev-parse", "--abbrev-ref", "HEAD")
        br = br.strip() if rc_b == 0 and br.strip() and br.strip() != "HEAD" else "main"   # o anki dal (mqtp)
        self.info["branch"] = br
        rc, _, err = self.git("fetch", "--quiet", "origin", br)
        self.info["last_fetch_ms"] = self.clock()
        if rc:
            self.info["fetch_error"] = err[-300:] or "git fetch başarısız"
            return self.info
        self.info["fetch_error"] = None
        _, head, _ = self.git("rev-parse", "HEAD")
        _, subj, _ = self.git("log", "-1", "--format=%s", "HEAD")
        _, origin, _ = self.git("rev-parse", f"origin/{br}")
        _, cnt, _ = self.git("rev-list", "--count", f"HEAD..origin/{br}")
        _, lg, _ = self.git("log", "--format=%h%x09%ct%x09%s", "-20", f"HEAD..origin/{br}")
        if origin != self.info.get("origin"):
            self.info["origin_seen_ms"] = self.clock()
        commits = []
        for line in lg.splitlines():
            parts = line.split("\t", 2)
            if len(parts) == 3:
                commits.append({"sha": parts[0], "at_ms": int(parts[1]) * 1000, "subject": parts[2]})
        self.info.update(head=head, head_subject=subj, origin=origin, commits=commits,
                         behind=int(cnt) if cnt.isdigit() else 0)
        return self.info

    def unsafe_reasons(self) -> list[str]:
        r = list(self.busy_fn() or [])
        if not self.supervised:
            r.append("bot bekçiyle (MEMOBOT_BEKCI.bat) başlatılmadı: kendini yeniden başlatamaz")
        return r

    def status_view(self) -> dict:
        st = self.sup_state()
        bad = st.get("bad_commit")
        return {**self.info, "supervised": self.supervised, "auto": bool(self.cfg.get("auto")),
                "unsafe": self.unsafe_reasons(), "bad_commit": bad,
                "origin_is_bad": bool(bad and bad == self.info.get("origin")),
                "last_event": st.get("last_event"), "events": (st.get("events") or [])[-8:],
                "applying": self.applying}

    # ------------------------------------------------------------------ uygula
    def apply(self, confirm=False, source="MANUAL"):
        if confirm is not True:
            return 400, {"error": "confirm: true gerekli"}
        if self.applying:
            return 409, {"error": "güncelleme zaten başladı"}
        if not self.info.get("behind"):
            return 409, {"error": "yeni commit yok (önce 'Şimdi kontrol et')"}
        why = self.unsafe_reasons()
        if why:
            return 409, {"error": "şu an güvenli değil", "errors": why}
        if self.request_exit is None:
            return 503, {"error": "yeniden başlatma bağlantısı yok"}
        self.applying = {"at_ms": self.clock(), "source": source, "target": self.info.get("origin")}
        try:                                     # bekçi bunu görürse bot kapanışta asılı kalıp öldürülse bile günceller
            os.makedirs(self.dir, exist_ok=True)
            with open(os.path.join(self.dir, "update_request.json"), "w", encoding="utf-8") as fh:
                json.dump(self.applying, fh)
        except OSError:
            pass
        self.request_exit(EXIT_UPDATE)
        return 202, {"ok": True, "note": "bot kapanıyor; bekçi güncelleyip yeniden başlatacak (1-3 dk)"}

    def save_settings(self, body):
        b = body if isinstance(body, dict) else {}
        if not isinstance(b.get("auto"), bool):
            return 400, {"error": "auto: true/false"}
        self.cfg["auto"] = b["auto"]
        self._save_cfg()
        return 200, self.status_view()

    def auto_due(self) -> bool:
        i = self.info
        return (bool(self.cfg.get("auto")) and self.supervised and i.get("behind", 0) > 0 and not self.applying
                and i.get("origin") != self.sup_state().get("bad_commit")
                and i.get("origin_seen_ms") is not None and self.clock() - i["origin_seen_ms"] >= STABLE_MS
                and not self.unsafe_reasons())

    # ------------------------------------------------------------------ bildirim
    def notify_events(self):
        """Bekçinin yazdığı ve henüz bildirilmemiş olaylar -> Telegram (UPDATED / ROLLED_BACK / UPDATE_BLOCKED /
        UPDATE_FAILED / CRASHED)."""
        if self.notify is None:
            return 0
        done, n = set(self.cfg.get("notified") or []), 0
        titles = {"UPDATED": "Bot güncellendi ve yeniden başladı", "ROLLED_BACK": "GÜNCELLEME GERİ ALINDI",
                  "UPDATE_BLOCKED": "Güncelleme yapılamadı", "UPDATE_FAILED": "Güncelleme başarısız",
                  "CRASHED": "Bot çöktü ve yeniden başlatıldı"}
        for e in (self.sup_state().get("events") or [])[-10:]:
            if e.get("id") in done or e.get("kind") not in titles:
                continue
            lines = []
            if e.get("new"):
                lines.append(f"{(e.get('prev') or '')[:7]} → {(e.get('new') or '')[:7]} {e.get('subject') or ''}".strip())
            if e.get("reason"):
                lines.append(f"Neden: {e['reason']}")
            if e.get("code") is not None:
                lines.append(f"Çıkış kodu: {e['code']} · {e.get('restart_in_s')} sn sonra yeniden başlatıldı")
            if e.get("kind") == "ROLLED_BACK":
                lines.append("Bir önceki sürüm çalışıyor; bu commit otomatik olarak tekrar denenmeyecek.")
            try:
                self.notify(titles[e["kind"]], lines, f"upd:{e['id']}")
            except Exception:                          # noqa: BLE001 - bildirim botu durdurmaz
                continue
            done.add(e["id"])
            n += 1
        self.cfg["notified"] = sorted(done)[-100:]
        self._save_cfg()
        return n

    async def loop(self, stop):
        import asyncio
        try:
            self.notify_events()
        except Exception:                              # noqa: BLE001
            pass
        while not stop.is_set():
            lf = self.info.get("last_fetch_ms")
            if lf is None or self.clock() - lf >= CHECK_MS:
                try:
                    await asyncio.to_thread(self.check)
                except Exception as e:                 # noqa: BLE001
                    self.info["fetch_error"] = f"{type(e).__name__}: {e}"
            if self.auto_due():
                self.apply(True, source="AUTO")
            try:
                await asyncio.wait_for(stop.wait(), 30)
            except asyncio.TimeoutError:
                pass
