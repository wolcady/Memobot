"""Bulut (GitHub Actions) Otomatik Backtest senkronu.

  * GitHub'daki "Otomatik Backtest (bulut)" iş akışının başarılı koşularını (günlük zamanlanmış + elle) bulur, şifreli
    sonuç artifact'ını indirir, AES-256-GCM ile çözer ve data/optimizer/<id>.json olarak kaydeder -> Otomatik Backtest
    sekmesindeki "kayıtlı koşu" listesinde "bulut" etiketiyle görünür.
  * Günlük koşunun planını (strateji / sembol / pencere / deneme) cloud/auto_plan.json olarak yazar.
  * GitHub token'ı (yalnızca Actions: read) ve sonuç anahtarı Binance anahtarlarıyla AYNI şifreli depoda (Windows DPAPI
    ya da AES-GCM) saklanır; düz metin yedek yok.  Anahtar GitHub'da yalnızca Secrets -> MEMOBOT_RESULT_KEY'dir.
Hiçbir canlı / demo ayarına dokunmaz; yalnızca sonuç dosyası ekler."""
from __future__ import annotations

import io
import json
import os
import re
import time
import urllib.error
import urllib.request
import zipfile

from binance_link.secret_store import SecretStoreError, pick_backend

WORKFLOW = "otomatik-backtest.yml"
ARTIFACT = "otomatik-backtest-sonuc"
API = "https://api.github.com"
EVERY_MS = 30 * 60_000
TAG = "CLOUD_SYNC"
REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _now_ms() -> int:
    return int(time.time() * 1000)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


def http_get(url, headers=None, timeout=30.0, follow_without_auth=False):
    """(status, headers, body).  Artifact indirme 302 ile blob deposuna yönlenir: yönlendirme elle izlenir ve
    GitHub token'ı o başka sunucuya GÖNDERİLMEZ."""
    op = urllib.request.build_opener(_NoRedirect)
    req = urllib.request.Request(url, headers=headers or {})
    try:
        with op.open(req, timeout=timeout) as r:
            return r.status, dict(r.headers), r.read()
    except urllib.error.HTTPError as e:
        if e.code in (301, 302, 303, 307, 308) and follow_without_auth and e.headers.get("Location"):
            with urllib.request.urlopen(e.headers["Location"], timeout=timeout) as r2:
                return r2.status, dict(r2.headers), r2.read()
        return e.code, dict(e.headers or {}), e.read() if hasattr(e, "read") else b""


def http_send(method, url, headers=None, body=None, timeout=30.0):
    """(status, headers, body) - GitHub API yazma çağrıları (PATCH/POST), yönlendirme izlenmez."""
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method,
                                 headers={**(headers or {}), "Content-Type": "application/json"})
    try:
        with urllib.request.build_opener(_NoRedirect).open(req, timeout=timeout) as r:
            return r.status, dict(r.headers), r.read()
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers or {}), e.read() if hasattr(e, "read") else b""


PLAN_VAR = "MEMOBOT_PLAN"


def _mask(t: str) -> str:
    t = str(t or "")
    return (t[:4] + "…" + t[-4:]) if len(t) > 12 else "…"


class CloudSync:
    def __init__(self, data_dir, opt_dir, repo_root=ROOT, http=http_get, backend=None, reason=None, clock=_now_ms,
                 send=http_send):
        self.dir, self.opt_dir, self.root = data_dir, opt_dir, repo_root
        self.http, self.clock, self.send = http, clock, send
        if backend is None and reason is None:
            backend, reason = pick_backend()
        self.backend, self.reason = backend, reason
        self.sec_dir = os.path.join(data_dir, "secrets")
        self.state_path = os.path.join(data_dir, "cloud_sync.json")
        self.state = self._load_state()
        self.busy = False
        self.on_import = None          # callable(doc): içe aktarılan her sonuç (adım 2: memobot/tuner.py kapıları)
        self.baseline_fn = None        # callable(sid) -> mevcut parametreler: bulut koşusu buradan başlar

    # ------------------------------------------------------------------ durum
    def _load_state(self) -> dict:
        d = {"repo": "wolcady/Memobot", "enabled": False, "imported": [], "last_check_ms": None, "last_error": None,
             "last_import": None}
        try:
            with open(self.state_path, encoding="utf-8") as fh:
                d.update(json.load(fh))
        except (OSError, ValueError):
            pass
        return d

    def _save_state(self):
        os.makedirs(self.dir, exist_ok=True)
        tmp = self.state_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(self.state, fh, ensure_ascii=False)
        os.replace(tmp, self.state_path)

    # ------------------------------------------------------------------ gizli bilgiler (token + anahtar)
    def _cred_path(self):
        return os.path.join(self.sec_dir, "cloud.cred")

    def _secrets(self) -> dict:
        p = self._cred_path()
        if self.backend is None or not os.path.exists(p):
            return {}
        with open(p, "rb") as fh:
            d = json.loads(self.backend.decrypt(fh.read(), TAG).decode())
        if d.get("tag") != TAG:
            raise SecretStoreError("kayıt bulut senkronuna ait değil")
        return d

    def _put_secrets(self, **kw):
        if self.backend is None:
            raise SecretStoreError("güvenli kalıcı saklama kurulu değil: " + (self.reason or ""))
        d = {**self._secrets(), **kw, "tag": TAG}
        data = json.dumps(d).encode()
        enc = self.backend.encrypt(data, TAG)
        if self.backend.decrypt(enc, TAG) != data:
            raise SecretStoreError("şifreleme doğrulaması başarısız")
        os.makedirs(self.sec_dir, exist_ok=True)
        tmp = self._cred_path() + ".tmp"
        with open(tmp, "wb") as fh:
            fh.write(enc)
        os.replace(tmp, self._cred_path())

    def save_token(self, token):
        t = str(token or "").strip()
        if not re.match(r"^(github_pat_|ghp_)[A-Za-z0-9_]{20,}$", t):
            return 400, {"error": "GitHub token'ı github_pat_… ya da ghp_… ile başlamalı"}
        try:
            self._put_secrets(token=t)
        except SecretStoreError as e:
            return 409, {"error": str(e)}
        return 200, self.status_view()

    def generate_key(self):
        from tools import cloud_crypto as K
        if self._secrets().get("key"):
            return 409, {"error": "anahtar zaten var; değiştirmek GitHub'daki secret'ı da değiştirmeyi gerektirir "
                                  "(önce 'Anahtarı göster' ile mevcut anahtarı kullanın)"}
        k = K.new_key()
        try:
            self._put_secrets(key=k)
        except SecretStoreError as e:
            return 409, {"error": str(e)}
        return 200, {"key": k, "secret_name": K.ENV, "note": "Bu değeri GitHub -> Settings -> Secrets and variables "
                                                               "-> Actions -> New repository secret olarak ekleyin"}

    def reveal_key(self):
        from tools import cloud_crypto as K
        k = self._secrets().get("key")
        if not k:
            return 404, {"error": "anahtar yok: önce 'Anahtar üret'"}
        return 200, {"key": k, "secret_name": K.ENV}

    def save_settings(self, body):
        b = body if isinstance(body, dict) else {}
        if "repo" in b:
            if not REPO_RE.match(str(b["repo"])):
                return 400, {"error": "repo: sahip/ad biçiminde olmalı (örn. wolcady/Memobot)"}
            self.state["repo"] = str(b["repo"])
        if "enabled" in b:
            if not isinstance(b["enabled"], bool):
                return 400, {"error": "enabled: true/false"}
            self.state["enabled"] = b["enabled"]
        self._save_state()
        return 200, self.status_view()

    # ------------------------------------------------------------------ günlük koşu planı
    def plan_path(self):
        # yerel kopya git DIŞINDA (data/): repodaki izlenen bir dosyayı değiştirmek bekçinin güncellemesini
        # "yerelde değişmiş dosya var" diye durduruyordu.  Asıl kaynak: GitHub Actions değişkeni MEMOBOT_PLAN.
        return os.path.join(self.dir, "cloud_plan.json")

    def read_plan(self):
        for path, src in ((self.plan_path(), "bot"), (os.path.join(self.root, "cloud", "auto_plan.json"), "repo")):
            try:
                with open(path, encoding="utf-8") as fh:
                    return {**json.load(fh), "source": src}   # repo: eski (git'teki) plan, değişken yoksa GitHub bunu kullanır
            except (OSError, ValueError):
                continue
        return None

    def save_plan(self, body):
        from strategy_agent.suite.strategies import CLASSES
        b = body if isinstance(body, dict) else {}
        err = []
        sids = b.get("strategies")
        if not (sids == "ALL" or (isinstance(sids, list) and sids and all(s in CLASSES and CLASSES[s].available
                                                                            for s in sids))):
            err.append("strategies: ALL ya da backtest edilebilir strateji kimlikleri")
        syms = b.get("symbols")
        if not (isinstance(syms, list) and 1 <= len(syms) <= 10 and all(re.match(r"^[A-Z0-9]{3,20}USDT$", str(s))
                                                                       for s in syms)):
            err.append("symbols: 1-10 USDT vadeli sembol")
        b = {**b, "holdout_days": b.get("holdout_days", 30)}
        for k, lo, hi in (("window_days", 7, 400), ("n_trials", 10, 2000), ("folds", 2, 12), ("holdout_days", 0, 120)):
            v = b.get(k)
            if isinstance(v, bool) or not isinstance(v, int) or not lo <= v <= hi:
                err.append(f"{k}: {lo}-{hi} tam sayı")
        if err:
            return 400, {"error": "geçersiz plan", "errors": err}
        plan = {"strategies": sids, "symbols": syms, "window_days": b["window_days"], "n_trials": b["n_trials"],
                "folds": b["folds"], "holdout_days": b["holdout_days"], "updated_ms": self.clock()}
        os.makedirs(os.path.dirname(self.plan_path()), exist_ok=True)
        tmp = self.plan_path() + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(plan, fh, ensure_ascii=False, indent=1)
        os.replace(tmp, self.plan_path())
        ok, msg = self.push_plan(plan)
        self.state["plan_pushed"] = {"at_ms": self.clock(), "ok": ok, "message": msg}
        self._save_state()
        return (200 if ok else 502), {"ok": ok, "plan": plan, "note": msg, "error": None if ok else msg}

    def push_plan(self, plan) -> tuple[bool, str]:
        """Planı GitHub Actions değişkeni MEMOBOT_PLAN olarak yazar (git commit/push YOK).  Token'da
        "Variables: Read and write" izni gerekir."""
        try:
            s = self._secrets()
        except SecretStoreError as e:
            return False, str(e)
        if not s.get("token"):
            return False, "plan yerelde kaydedildi ama GitHub token'ı yok: GitHub'a gönderilmedi"
        repo = self.state["repo"]
        h = {"Authorization": f"Bearer {s['token']}", "Accept": "application/vnd.github+json",
             "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "memobot"}
        body = {k: plan[k] for k in ("strategies", "symbols", "window_days", "n_trials", "folds", "holdout_days")
                if k in plan}
        if self.baseline_fn is not None and isinstance(plan.get("strategies"), list):
            base = {}
            for sid in plan["strategies"]:
                try:
                    p = self.baseline_fn(sid)
                except Exception:                            # noqa: BLE001
                    p = None
                if p:
                    base[sid] = p
            body["baseline"] = base                          # bulut koşusu mevcut ayardan başlar ve onunla kıyaslar
        val = json.dumps(body)
        st, _, _ = self.send("PATCH", f"{API}/repos/{repo}/actions/variables/{PLAN_VAR}", h,
                             {"name": PLAN_VAR, "value": val})
        if st == 404:
            st, _, _ = self.send("POST", f"{API}/repos/{repo}/actions/variables", h, {"name": PLAN_VAR, "value": val})
        if st in (200, 201, 204):
            return True, "plan GitHub'a gönderildi (bir sonraki günlük koşu ve 'PLAN' ile elle koşu bunu kullanır)"
        if st in (401, 403):
            return False, (f"GitHub reddetti (HTTP {st}): token'a 'Variables: Read and write' izni ekleyin "
                           "(GitHub -> Settings -> Developer settings -> token -> Edit)")
        return False, f"plan GitHub'a gönderilemedi: HTTP {st}"

    # ------------------------------------------------------------------ görünüm
    def status_view(self) -> dict:
        try:
            s = self._secrets()
            serr = None
        except SecretStoreError as e:
            s, serr = {}, str(e)
        st = {k: self.state.get(k) for k in ("repo", "enabled", "last_check_ms", "last_error", "last_import",
                                              "plan_pushed")}
        return {**st, "imported_count": len(self.state.get("imported") or []),
                "token_stored": bool(s.get("token")), "token_masked": _mask(s.get("token")) if s.get("token") else None,
                "key_stored": bool(s.get("key")), "secret_error": serr,
                "persistent_available": self.backend is not None, "persistent_reason": self.reason,
                "plan": self.read_plan(), "busy": self.busy, "every_minutes": EVERY_MS // 60_000,
                "workflow": WORKFLOW}

    # ------------------------------------------------------------------ senkron
    def _api(self, token, path):
        st, _, body = self.http(API + path, {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
                                             "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "memobot"})
        if st != 200:
            msg = ""
            try:
                msg = json.loads(body.decode()).get("message", "")
            except (ValueError, AttributeError):
                pass
            raise RuntimeError(f"GitHub API {path.split('?')[0]}: HTTP {st} {msg}".strip())
        return json.loads(body.decode())

    def sync_once(self) -> dict:
        from tools import cloud_crypto as K
        self.busy = True
        out = {"imported": [], "skipped": []}
        try:
            s = self._secrets()
            if not s.get("token") or not s.get("key"):
                raise RuntimeError("GitHub token'ı ve sonuç anahtarı gerekli")
            repo = self.state["repo"]
            runs = self._api(s["token"], f"/repos/{repo}/actions/workflows/{WORKFLOW}/runs?status=success&per_page=15")
            done = set(self.state.get("imported") or [])
            for r in sorted(runs.get("workflow_runs") or [], key=lambda x: x.get("id", 0)):
                rid = r.get("id")
                if rid in done:
                    continue
                arts = self._api(s["token"], f"/repos/{repo}/actions/runs/{rid}/artifacts")
                a = next((x for x in arts.get("artifacts") or [] if x.get("name") == ARTIFACT and not x.get("expired")),
                         None)
                if a is None:
                    out["skipped"].append({"run_id": rid, "why": "sonuç artifact'ı yok / süresi dolmuş"})
                    done.add(rid)
                    continue
                st, _, z = self.http(a["archive_download_url"], {"Authorization": f"Bearer {s['token']}",
                                                                 "User-Agent": "memobot"},
                                     follow_without_auth=True)
                if st != 200:
                    raise RuntimeError(f"artifact indirilemedi: HTTP {st}")
                with zipfile.ZipFile(io.BytesIO(z)) as zf:
                    for name in zf.namelist():
                        if not name.endswith(".enc"):
                            continue
                        doc = json.loads(K.decrypt(s["key"], zf.read(name)).decode())
                        jid = str(doc.get("id") or "")
                        if not re.match(r"^[0-9A-Za-z_-]+$", jid) or not isinstance(doc.get("results"), dict):
                            raise RuntimeError(f"{name}: geçersiz sonuç dosyası")
                        doc["cloud_run"] = {"run_id": rid, "html_url": r.get("html_url"), "event": r.get("event"),
                                            "created_at": r.get("created_at")}
                        os.makedirs(self.opt_dir, exist_ok=True)
                        path = os.path.join(self.opt_dir, jid + ".json")
                        with open(path + ".tmp", "w", encoding="utf-8") as fh:
                            json.dump(doc, fh, ensure_ascii=False)
                        os.replace(path + ".tmp", path)
                        out["imported"].append({"run_id": rid, "id": jid, "strategies": list(doc["results"])})
                        if self.on_import is not None:
                            try:
                                self.on_import(doc)
                            except Exception as e:           # noqa: BLE001 - içe aktarma geçerli kalır
                                out.setdefault("warnings", []).append(f"kapı değerlendirmesi: {type(e).__name__}: {e}")
                done.add(rid)
            self.state["imported"] = sorted(done)[-500:]
            self.state["last_error"] = None
            if out["imported"]:
                self.state["last_import"] = {"at_ms": self.clock(), **out["imported"][-1]}
        except Exception as e:                                      # noqa: BLE001 - görünür kalır
            self.state["last_error"] = f"{type(e).__name__}: {str(e)[:300]}"
            out["error"] = self.state["last_error"]
        finally:
            self.state["last_check_ms"] = self.clock()
            self._save_state()
            self.busy = False
        return out

    def due(self) -> bool:
        lc = self.state.get("last_check_ms")
        return bool(self.state.get("enabled")) and (lc is None or self.clock() - lc >= EVERY_MS)

    async def loop(self, stop):
        import asyncio
        while not stop.is_set():
            if self.due() and not self.busy:
                await asyncio.to_thread(self.sync_once)
            try:
                await asyncio.wait_for(stop.wait(), 60)
            except asyncio.TimeoutError:
                pass
