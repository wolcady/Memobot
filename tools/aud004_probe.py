"""MQTP AUD-004: kaynak ve gecikme ölçümü (salt okunur; bot çalışırken laptopta koşulur).

Toplar:
  makine  : CPU çekirdek, toplam/boş RAM, veri diskinin boş alanı
  süreçler: python süreçlerinin RAM (working set) ve toplam CPU süresi
  disk    : data klasörü alt klasör ve .db boyutları
  bot     : GET /api/metrics (CPU yükü, gecikmeler, GC, REST, WS) + GET /api/data/pipeline + GET /api/app
Hiçbir ayarı değiştirmez, emir göndermez; yalnız 127.0.0.1'e GET atar. Anahtar/şifre/token/e-posta alanları silinir.

Kullanım (tradebot klasöründe):  python tools/aud004_probe.py
Çıktı: MQTP_AUD004_OLCUM_<tarih>.json  -> Claude'a gönder (repoya koymaya gerek yok).
"""
from __future__ import annotations

import argparse
import ctypes
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

VERSION = "1.1.0"
SECRET_RE = re.compile(r"(key|secret|token|passw|email|e_mail|login|cookie|auth)", re.I)
ENDPOINTS = ("/api/metrics", "/api/data/pipeline", "/api/app")


def redact(v):
    if isinstance(v, dict):
        return {k: ("<silindi>" if SECRET_RE.search(str(k)) else redact(x)) for k, x in v.items()}
    if isinstance(v, list):
        return [redact(x) for x in v]
    return v


def machine(data_dir: str) -> dict:
    out = {"os": platform.platform(), "python": sys.version.split()[0], "cpu_logical": os.cpu_count()}
    try:
        du = shutil.disk_usage(data_dir)
        out["data_disk_gb"] = {"total": round(du.total / 1e9, 1), "free": round(du.free / 1e9, 1)}
    except OSError as e:
        out["data_disk_error"] = str(e)
    if os.name == "nt":
        class MS(ctypes.Structure):
            _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                        ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                        ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                        ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                        ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]
        m = MS()
        m.dwLength = ctypes.sizeof(MS)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m)):
            out["ram_gb"] = {"total": round(m.ullTotalPhys / 1e9, 2), "available": round(m.ullAvailPhys / 1e9, 2),
                             "load_pct": m.dwMemoryLoad}
    else:
        try:
            mi = dict(line.split(":", 1) for line in Path("/proc/meminfo").read_text().splitlines())
            kb = lambda k: int(mi[k].split()[0])  # noqa: E731
            out["ram_gb"] = {"total": round(kb("MemTotal") / 1e6, 2), "available": round(kb("MemAvailable") / 1e6, 2)}
        except (OSError, KeyError, ValueError):
            pass
    return out


def processes() -> list:
    """python süreçleri: pid, RAM (MB), toplam CPU sn, python.exe yolu. Komut satırı alınmaz (anahtar sızmasın).
    Yol, iki bot aynı makinedeyken (MQTP_DONANIM.md) hangisinin süreci olduğunu ayırır: her botun kendi venv'i olmalı."""
    if os.name == "nt":
        ps = ("Get-Process python*,pythonw* -ErrorAction SilentlyContinue | "
              "Select-Object Id,ProcessName,@{n='ws_mb';e={[math]::Round($_.WorkingSet64/1MB,1)}},"
              "@{n='private_mb';e={[math]::Round($_.PrivateMemorySize64/1MB,1)}},"
              "@{n='cpu_s';e={[math]::Round($_.CPU,1)}},@{n='threads';e={$_.Threads.Count}},StartTime,"
              "@{n='path';e={$_.Path}} | "
              "ConvertTo-Json -Compress")
        try:
            r = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True,
                               timeout=30)
            d = json.loads(r.stdout or "[]")
            return [d] if isinstance(d, dict) else d
        except (OSError, ValueError, subprocess.SubprocessError) as e:
            return [{"error": f"{type(e).__name__}: {e}"}]
    out = []
    for p in Path("/proc").iterdir():
        if not p.name.isdigit():
            continue
        try:
            st = dict(line.split(":", 1) for line in (p / "status").read_text().splitlines() if ":" in line)
            if "python" not in st.get("Name", ""):
                continue
            f = (p / "stat").read_text().rsplit(")", 1)[1].split()
            tck = os.sysconf("SC_CLK_TCK")
            out.append({"Id": int(p.name), "ProcessName": st["Name"].strip(),
                        "ws_mb": round(int(st["VmRSS"].split()[0]) / 1024, 1),
                        "cpu_s": round((int(f[11]) + int(f[12])) / tck, 1), "threads": int(st["Threads"]),
                        "path": os.path.realpath(p / "exe")})
        except (OSError, KeyError, ValueError, IndexError):
            continue
    return out


def disk(data_dir: str, top: int = 40) -> dict:
    root = Path(data_dir)
    if not root.is_dir():
        return {"error": f"klasör yok: {data_dir}"}
    t0 = time.time()
    by_top: dict = {}
    dbs = []
    n = 0
    for dp, _dn, fn in os.walk(root):
        rel = Path(dp).relative_to(root).parts
        key = rel[0] if rel else "."
        for f in fn:
            try:
                sz = os.path.getsize(os.path.join(dp, f))
            except OSError:
                continue
            n += 1
            e = by_top.setdefault(key, [0, 0])
            e[0] += sz
            e[1] += 1
            if f.endswith((".db", ".db-wal")):
                dbs.append((str(Path(*rel, f)), sz))
    tops = sorted(by_top.items(), key=lambda kv: -kv[1][0])[:top]
    return {"total_gb": round(sum(v[0] for v in by_top.values()) / 1e9, 2), "files": n,
            "scan_s": round(time.time() - t0, 1),
            "by_folder": [{"name": k, "gb": round(v[0] / 1e9, 3), "files": v[1]} for k, v in tops],
            "databases": [{"file": f, "mb": round(s / 1e6, 1)} for f, s in sorted(dbs, key=lambda x: -x[1])]}


def bot(base: str) -> dict:
    out = {}
    for ep in ENDPOINTS:
        t0 = time.perf_counter()
        try:
            with urllib.request.urlopen(base + ep, timeout=30) as r:
                body = json.loads(r.read().decode("utf-8"))
            out[ep] = {"http_ms": round((time.perf_counter() - t0) * 1000, 1), "data": redact(body)}
        except Exception as e:  # noqa: BLE001 - bot kapalı olabilir; ölçüm yine yazılır
            out[ep] = {"error": f"{type(e).__name__}: {e}"}
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default="data")
    ap.add_argument("--url", default="http://127.0.0.1:8787")
    ap.add_argument("--out", default=None)
    a = ap.parse_args(argv)
    res = {"probe": f"tools/aud004_probe.py {VERSION}", "at": time.strftime("%Y-%m-%d %H:%M:%S %z"),
           "machine": machine(a.data), "processes": processes(), "disk": disk(a.data), "bot": bot(a.url)}
    out = a.out or time.strftime("MQTP_AUD004_OLCUM_%Y%m%d_%H%M.json")
    Path(out).write_text(json.dumps(res, ensure_ascii=False, indent=1, default=str) + "\n", encoding="utf-8")
    ok = sum(1 for v in res["bot"].values() if "data" in v)
    print(f"Yazıldı: {out}  (bot uç noktası {ok}/{len(ENDPOINTS)}, data {res['disk'].get('total_gb')} GB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
