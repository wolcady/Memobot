"""Memobot bekçisi: botu başlatır, çökerse yeniden başlatır, güncelleme isteğinde GitHub'dan çeker ve yeni sürüm
sağlıklı açılmazsa bir önceki commit'e geri döner.  Yalnızca Python standart kütüphanesi kullanır (bozuk bir
requirements güncellemesi bekçiyi durdurmasın diye).

    MEMOBOT_BEKCI.bat   (ya da: python -m tools.supervisor)

Akış:
  * bot çıkış kodu 75  = "güncelleme istendi" (Pano'daki buton ya da otomatik mod) -> git fetch + yalnızca ileri sarma
    (fast-forward) + gerekirse pip -> yeniden başlat -> sağlık kontrolü (/api/app 200, en fazla HEALTH_S saniye).
    Sağlıksızsa: önceki commit'e `git reset --hard` (yalnızca güncellemeden hemen önce çalışma ağacı temizken yapılır,
    data/ ve izlenmeyen dosyalara dokunmaz), o commit "kötü" işaretlenir (otomatik mod onu tekrar denemez).
  * bot 0 ile kapanırsa ya da MEMOBOT_DURDUR.bat çalıştırıldıysa (data/durdur.flag) bekçi de kapanır.
  * başka her çıkış = çökme -> artan bekleme ile yeniden başlatma (5 sn ... 5 dk).
Olaylar data/updater_state.json'a yazılır; bot açılınca okuyup Telegram'a bildirir ve Pano'da gösterir."""
from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, "data")
STATE = os.path.join(DATA, "updater_state.json")
LOG = os.path.join(DATA, "bekci.log")
CONSOLE = os.path.join(DATA, "bot_konsol.log")
STOP_FLAG = os.path.join(DATA, "durdur.flag")
EXIT_UPDATE = 75
EXIT_RESTART_SUPERVISOR = 76     # tools/bekci.py bekçiyi (yeni koduyla) yeniden başlatır
PORT = 8787
HANG_S = 600                     # bir kez hazır olduktan sonra arayüz bu kadar süre üst üste yanıt vermezse (süreç
                                 # açık ama asılı) bot öldürülüp yeniden başlatılır
UPDATE_MARK = "update_request.json"   # bot güncelleme isteğini yazar: asılı kalıp öldürülse bile güncelleme yapılır
HEALTH_S = 1200                  # yeni sürüm: süreç AÇIK kaldığı sürece bu kadar beklenir (açılış laptopta dakikalar
                                 # sürebiliyor: 07.12 ilk güncelleme 240 sn'de "yanıt yok" diye gereksiz geri alındı).
                                 # Süreç bu sürede KAPANIRSA (çökme) hemen geri alınır.
BACKOFF = (5, 15, 30, 60, 120, 300)


def now_ms() -> int:
    return int(time.time() * 1000)


def log(msg: str):
    line = time.strftime("%Y-%m-%d %H:%M:%S") + "  " + msg
    print("[bekçi] " + msg, flush=True)
    try:
        os.makedirs(DATA, exist_ok=True)
        with open(LOG, "a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except OSError:
        pass


def load_state() -> dict:
    try:
        with open(STATE, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return {}


def save_state(st: dict):
    os.makedirs(DATA, exist_ok=True)
    tmp = STATE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(st, fh, ensure_ascii=False, indent=1)
    os.replace(tmp, STATE)


def event(st: dict, kind: str, **kw):
    e = {"id": f"{kind}-{now_ms()}", "kind": kind, "at_ms": now_ms(), **kw}
    st.setdefault("events", []).append(e)
    st["events"] = st["events"][-30:]
    st["last_event"] = e
    save_state(st)
    log(f"{kind}: {json.dumps(kw, ensure_ascii=False)[:400]}")
    return e


def git(*args, timeout=120) -> tuple[int, str]:
    try:
        p = subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, timeout=timeout,
                           encoding="utf-8", errors="replace")
        return p.returncode, (p.stdout + p.stderr).strip()
    except (OSError, subprocess.TimeoutExpired) as e:
        return 1, f"{type(e).__name__}: {e}"


def port_busy(port=PORT) -> bool:
    with socket.socket() as s:
        s.settimeout(1)
        return s.connect_ex(("127.0.0.1", port)) == 0


def healthy(port=PORT) -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/app", timeout=5) as r:
            return r.status == 200
    except Exception:                                       # noqa: BLE001
        return False


def ensure_requirements(py) -> tuple[bool, str]:
    req, mark = os.path.join(ROOT, "requirements.txt"), os.path.join(DATA, ".requirements_kurulu.txt")
    try:
        with open(req, "rb") as a:
            cur = a.read()
        with open(mark, "rb") as b:
            if b.read() == cur:
                return True, "güncel"
    except OSError:
        pass
    log("gereklilikler kuruluyor / güncelleniyor (pip)")
    p = subprocess.run([py, "-m", "pip", "install", "--disable-pip-version-check", "-q", "-r", req], cwd=ROOT,
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    if p.returncode != 0:
        return False, (p.stdout + p.stderr)[-800:]
    with open(mark, "wb") as fh:
        fh.write(cur)
    return True, "kuruldu"


# ------------------------------------------------------------------ güncelleme
def branch() -> str:
    """Takip edilen dal = çalışma kopyasının o anki dalı (hedef PC'de mqtp); ayrık HEAD'de main."""
    rc, b = git("rev-parse", "--abbrev-ref", "HEAD")
    return b.strip() if rc == 0 and b.strip() and b.strip() != "HEAD" else "main"


def do_update(st: dict, py) -> bool:
    """True: yeni sürüme geçildi (sağlık kontrolü bekliyor)."""
    rc, prev = git("rev-parse", "HEAD")
    if rc:
        event(st, "UPDATE_FAILED", reason=f"git rev-parse: {prev}")
        return False
    br = branch()
    rc, out = git("fetch", "--quiet", "origin", br)
    if rc:
        event(st, "UPDATE_FAILED", reason=f"git fetch: {out[-300:]}")
        return False
    _, target = git("rev-parse", f"origin/{br}")
    if target == prev:
        event(st, "UPDATE_SKIPPED", reason="zaten güncel")
        return False
    if target == st.get("bad_commit"):
        event(st, "UPDATE_SKIPPED", reason=f"{target[:7]} daha önce geri alındı (kötü sürüm); yeni commit bekleniyor")
        return False
    _, dirty = git("status", "--porcelain", "--untracked-files=no")
    # eski botun yazdığı plan dosyası (artık data/ + GitHub değişkeninde): yerel değişikliği atılır, güncellemeyi
    # durdurmaz.  Başka her değişmiş dosya yine durdurur.
    lines = [x for x in dirty.splitlines() if x.strip()]
    if lines and all(x[3:].strip() == "cloud/auto_plan.json" for x in lines):
        git("checkout", "--", "cloud/auto_plan.json")
        log("cloud/auto_plan.json yerel değişikliği atıldı (plan artık GitHub değişkeninde)")
        _, dirty = git("status", "--porcelain", "--untracked-files=no")
    if dirty:
        event(st, "UPDATE_BLOCKED", reason="yerelde değiştirilmiş dosya var; güncelleme yapılmadı",
              files=dirty.splitlines()[:10])
        return False
    rc, out = git("merge", "--ff-only", f"origin/{br}")
    if rc:
        event(st, "UPDATE_FAILED", reason=f"ileri sarma yapılamadı: {out[-300:]}")
        return False
    ok, why = ensure_requirements(py)
    if not ok:
        git("reset", "--hard", prev)
        st["bad_commit"] = target
        event(st, "ROLLED_BACK", prev=prev, new=target, reason=f"pip kurulumu başarısız: {why[-300:]}")
        return False
    _, subj = git("log", "-1", "--format=%s", target)
    st["pending_verify"] = {"prev": prev, "new": target, "subject": subj, "at_ms": now_ms()}
    save_state(st)
    log(f"güncellendi {prev[:7]} -> {target[:7]} ({subj}); sağlık kontrolü bekleniyor")
    _, changed = git("diff", "--name-only", prev, target, "--", "tools/supervisor.py")
    if changed.strip():
        st["restart_supervisor"] = True
        save_state(st)
    return True


def rollback(st: dict, reason: str, tail: str = ""):
    pv = st.pop("pending_verify", None) or {}
    if pv.get("prev"):
        git("reset", "--hard", pv["prev"])
        st["bad_commit"] = pv.get("new")
    event(st, "ROLLED_BACK", prev=pv.get("prev"), new=pv.get("new"), subject=pv.get("subject"), reason=reason,
          tail=tail[-1500:])


# ------------------------------------------------------------------ bot süreci
class Bot:
    def __init__(self, py, cmd=None):
        self.py = py
        self.cmd = cmd or [py, "-m", "data_agent.main", "--config", "config.yaml"]
        self.p = None
        self.tail: list[str] = []

    def start(self):
        env = {**os.environ, "MEMOBOT_SUPERVISED": "1", "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}
        self.tail = []
        self.p = subprocess.Popen(self.cmd, cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                  text=True, encoding="utf-8", errors="replace", bufsize=1)
        threading.Thread(target=self._pump, daemon=True).start()

    def _pump(self):
        try:
            fh = open(CONSOLE, "a", encoding="utf-8")
        except OSError:
            fh = None
        for line in self.p.stdout:
            print(line, end="", flush=True)
            self.tail.append(line)
            del self.tail[:-60]
            if fh:
                fh.write(line)
                fh.flush()
        if fh:
            fh.close()

    def wait(self, timeout=None):
        try:
            return self.p.wait(timeout)
        except subprocess.TimeoutExpired:
            return None

    def kill(self):
        if self.p and self.p.poll() is None:
            self.p.terminate()
            try:
                self.p.wait(20)
            except subprocess.TimeoutExpired:
                self.p.kill()


CURRENT = {"bot": None}


def watch(bot, started, health, already_ready=False, every_s=15, hang_s=None, clock=time.monotonic):
    """Bot çalışırken: kaç sn'de hazır olduğunu kaydeder; hazır olduktan sonra arayüz hang_s boyunca üst üste yanıt
    vermezse (süreç açık ama asılı - 07.12: kapanışta bitmeyen iş parçacığı) öldürür.  Çıkış kodunu döndürür."""
    hang_s = HANG_S if hang_s is None else hang_s
    ready, bad_since = already_ready, None
    while True:
        rc = bot.wait(every_s)
        if rc is not None:
            return rc
        if health():
            if not ready:
                log(f"bot hazır: {int(clock() - started)} sn")
            ready, bad_since = True, None
        elif ready:
            bad_since = bad_since or clock()
            if clock() - bad_since >= hang_s:
                st = load_state()
                event(st, "HUNG", reason=f"arayüz {int(hang_s // 60)} dk yanıt vermedi, süreç açık: öldürülüp "
                                         "yeniden başlatılıyor", tail="".join(bot.tail)[-1500:])
                bot.kill()
                rc = bot.wait(30)
                return -9 if rc is None else rc


def run(py=None, cmd=None, health=healthy, sleep=time.sleep, max_cycles=None, bot_factory=None):
    py = py or sys.executable
    st = load_state()
    if os.path.exists(STOP_FLAG):
        os.remove(STOP_FLAG)
    if bot_factory is None and cmd is None and port_busy():
        log(f"{PORT} portu dolu: Memobot zaten çalışıyor olabilir. Bekçi başlatılmadı (önce MEMOBOT_DURDUR.bat).")
        return 2
    crashes, cycles = 0, 0
    while max_cycles is None or cycles < max_cycles:
        cycles += 1
        ok, why = ensure_requirements(py)
        if not ok:
            log(f"gereklilikler kurulamadı, mevcut kurulumla devam: {why[-300:]}")
        bot = (bot_factory or Bot)(py, cmd)
        CURRENT["bot"] = bot
        started = time.monotonic()
        log("bot başlatılıyor" + (" (yeni sürüm, sağlık kontrolü)" if st.get("pending_verify") else ""))
        bot.start()
        rc, verified = None, False
        if st.get("pending_verify"):
            deadline, ok = time.monotonic() + HEALTH_S, False
            while time.monotonic() < deadline:
                rc = bot.wait(3)
                if rc is not None:
                    break
                ok = health()                    # TEK kontrol: 07.12'de ikinci bir kontrol ısınma sırasında zaman aşımına
                if ok:                           # uğrayıp sağlam sürüm geri alınmıştı
                    break
            if rc is None and ok:
                verified = True
                pv = st.pop("pending_verify")
                event(st, "UPDATED", prev=pv["prev"], new=pv["new"], subject=pv.get("subject"),
                      startup_s=int(time.monotonic() - started))
            else:
                bot.kill()
                rollback(st, "yeni sürüm sağlıklı açılmadı" + (f" (çıkış kodu {rc})" if rc is not None else
                                                                 f" ({HEALTH_S} sn içinde yanıt yok)"),
                         "".join(bot.tail))
                continue
        if rc is None:
            rc = watch(bot, started, health, already_ready=verified)
            st = load_state()                    # watch() olay yazmış olabilir (HUNG): üstüne yazılmasın
        mark = os.path.join(DATA, UPDATE_MARK)
        if os.path.exists(mark):                 # bot güncelleme istemişti (asılı kalıp öldürülmüş olsa bile)
            os.remove(mark)
            if rc != EXIT_UPDATE:
                log(f"güncelleme isteği bulundu (çıkış kodu {rc}): güncellemeye devam")
                rc = EXIT_UPDATE
        up = time.monotonic() - started
        log(f"bot durdu: kod {rc} ({int(up)} sn çalıştı)")
        if os.path.exists(STOP_FLAG):
            os.remove(STOP_FLAG)
            log("MEMOBOT_DURDUR ile durduruldu; bekçi kapanıyor")
            return 0
        if rc == EXIT_UPDATE:
            crashes = 0
            do_update(st, py)
            if st.pop("restart_supervisor", False):
                save_state(st)
                log("bekçinin kendi kodu da güncellendi: bekçi yeni koduyla yeniden başlatılıyor")
                return EXIT_RESTART_SUPERVISOR
            continue
        if rc == 0:
            log("bot düzgün kapandı; bekçi kapanıyor")
            return 0
        crashes = crashes + 1 if up < 600 else 1
        wait_s = BACKOFF[min(crashes - 1, len(BACKOFF) - 1)]
        event(st, "CRASHED", code=rc, restart_in_s=wait_s, tail="".join(bot.tail)[-1500:])
        sleep(wait_s)
    return 0


def main():
    try:
        return run()
    except KeyboardInterrupt:
        b = CURRENT["bot"]
        if b is not None and b.p is not None and b.p.poll() is None:
            log("Ctrl+C: botun temiz kapanması bekleniyor (en fazla 60 sn)")
            try:
                b.p.wait(60)                 # bot da Ctrl+C aldı; çıktı borusu açık kalsın, kayıtlarını kapatsın
            except (KeyboardInterrupt, subprocess.TimeoutExpired):
                pass
        log("Ctrl+C: bekçi kapandı")
        return 0


if __name__ == "__main__":
    sys.exit(main())
